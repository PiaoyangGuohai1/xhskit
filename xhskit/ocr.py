"""Native macOS Apple Vision OCR wrapper, SDK-resilient Swift builder, and per-image runner."""

from __future__ import annotations

import concurrent.futures
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from xhskit.config import default_ocr_bin

LONG_CARD_OCR_MIN_CHARS = 80
DEFAULT_PER_IMAGE_OCR_TIMEOUT = 30.0

IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".webp", ".png", ".jpg", ".jpeg", ".heic", ".heif", ".bmp", ".tiff", ".tif", ".gif"}
)


def count_non_ws_chars(text: str) -> int:
    """Count non-whitespace characters in OCR text."""
    return len(re.sub(r"\s+", "", text or ""))


def _natural_sort_key(path: Path) -> list[int | str]:
    parts = re.split(r"(\d+)", path.name.lower())
    return [int(p) if p.isdigit() else p for p in parts]


def repo_root_dir() -> Path:
    return Path(__file__).resolve().parents[1]


def locate_vision_ocr_swift_source() -> Path:
    """Locate `VisionOCR/main.swift` in an installed wheel (`xhskit/_macos`) or repo checkout (`macos/`)."""
    pkg_dir = Path(__file__).resolve().parent
    for base in (pkg_dir / "_macos", pkg_dir.parent / "macos"):
        cand = base / "VisionOCR" / "main.swift"
        if cand.is_file():
            return cand
    raise VisionOCRError(
        "Unable to locate packaged Swift source `VisionOCR/main.swift`."
    )


@dataclass(frozen=True)
class SlideOCR:
    path: Path
    ok: bool
    text: str
    chars: int
    is_long_card: bool
    lines: list[dict[str, Any]]
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "ok": self.ok,
            "chars": self.chars,
            "is_long_card": self.is_long_card,
            "text": self.text,
            "lines": self.lines,
            "error": self.error,
        }


class VisionOCRError(RuntimeError):
    """Raised when the Apple Vision OCR helper cannot be built or executed."""


def find_ocr_binary(ocr_bin: Path | None = None) -> Path | None:
    """Return existing executable `xhs-vision-ocr` path if present, without compiling."""
    target = Path(ocr_bin).expanduser() if ocr_bin is not None else default_ocr_bin()
    if target.is_file() and os.access(target, os.X_OK):
        return target
    if ocr_bin is None:
        repo_bin = repo_root_dir() / "bin" / "xhs-vision-ocr"
        if repo_bin.is_file() and os.access(repo_bin, os.X_OK):
            return repo_bin
    return None


def find_swiftc_binary() -> str | None:
    found = shutil.which("swiftc")
    if found:
        return found
    sys_swiftc = Path("/usr/bin/swiftc")
    if sys_swiftc.is_file() and os.access(sys_swiftc, os.X_OK):
        return str(sys_swiftc)
    return None


def candidate_macos_sdks(
    *,
    runner: Any = subprocess.run,
    env: Mapping[str, str] | None = None,
) -> list[Path]:
    """Return ordered, deduplicated macOS SDK paths (`xcrun --show-sdk-path` first, CLT 15.x fallbacks next)."""
    env_map = os.environ if env is None else env
    raw_candidates: list[Path] = []

    env_sdk = env_map.get("XHSKIT_MACOS_SDK", "").strip()
    if env_sdk:
        raw_candidates.append(Path(env_sdk).expanduser())

    xcrun_bin = shutil.which("xcrun") or "/usr/bin/xcrun"
    if os.path.exists(xcrun_bin):
        try:
            xc_proc = runner(
                [xcrun_bin, "--show-sdk-path"],
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            if getattr(xc_proc, "returncode", 1) == 0:
                xc_out = (getattr(xc_proc, "stdout", "") or "").strip()
                if xc_out:
                    raw_candidates.append(Path(xc_out))
        except Exception:
            pass

    for fallback in (
        Path("/Library/Developer/CommandLineTools/SDKs/MacOSX15.5.sdk"),
        Path("/Library/Developer/CommandLineTools/SDKs/MacOSX15.sdk"),
        Path("/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk"),
        Path("/Library/Developer/CommandLineTools/SDKs/MacOSX14.sdk"),
    ):
        raw_candidates.append(fallback)

    deduped: list[Path] = []
    seen: set[str] = set()
    for cand in raw_candidates:
        if not cand.is_dir():
            continue
        key = str(cand.resolve())
        if key not in seen:
            seen.add(key)
            deduped.append(cand)
    return deduped


def resolve_macos_sdk(
    *,
    swiftc_bin: str | None = None,
    runner: Any = subprocess.run,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Pick a macOS SDK verified compatible with `swiftc` + `Vision` (`xcrun` first, `MacOSX15.x` fallback)."""
    swiftc = swiftc_bin or find_swiftc_binary()
    if not swiftc:
        raise VisionOCRError(
            "Xcode Command Line Tools (`swiftc`) not found. Install via `xcode-select --install`."
        )

    candidates = candidate_macos_sdks(runner=runner, env=env)
    if not candidates:
        raise VisionOCRError(
            "No macOS SDK found. Install Xcode Command Line Tools via `xcode-select --install`."
        )

    arch = "arm64" if platform.machine() == "arm64" else "x86_64"
    probe_src = "import Foundation\nimport Vision\nimport CoreGraphics\nimport ImageIO\n"
    for sdk in candidates:
        try:
            probe = runner(
                [
                    swiftc,
                    "-sdk",
                    str(sdk),
                    "-target",
                    f"{arch}-apple-macosx13.0",
                    "-typecheck",
                    "-",
                ],
                input=probe_src,
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            if getattr(probe, "returncode", 1) == 0:
                return sdk
        except Exception:
            continue

    return candidates[0]


def build_vision_ocr_binary(
    out_bin: Path | None = None,
    *,
    swift_src: Path | None = None,
    runner: Any = subprocess.run,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Compile `xhs-vision-ocr` from packaged Swift source into `out_bin` (`xhskit setup-ocr`)."""
    if sys.platform != "darwin":
        raise VisionOCRError(
            f"`xhskit setup-ocr` requires macOS (Apple Vision framework); current platform is `{sys.platform}`."
        )

    swiftc = find_swiftc_binary()
    if not swiftc:
        raise VisionOCRError(
            "Xcode Command Line Tools (`swiftc`) not found. Install via `xcode-select --install`."
        )

    src_file = swift_src if swift_src is not None else locate_vision_ocr_swift_source()
    target = Path(out_bin).expanduser() if out_bin is not None else default_ocr_bin()
    candidates = candidate_macos_sdks(runner=runner, env=env)
    if not candidates:
        raise VisionOCRError(
            "No macOS SDK found. Install Xcode Command Line Tools via `xcode-select --install`."
        )

    # Order candidates starting with the typecheck-verified SDK while preserving remaining fallbacks.
    preferred = resolve_macos_sdk(swiftc_bin=swiftc, runner=runner, env=env)
    ordered_sdks = [preferred, *(s for s in candidates if s != preferred)]

    arch = "arm64" if platform.machine() == "arm64" else "x86_64"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.tmp.", dir=str(target.parent))
    os.close(fd)
    tmp_bin = Path(tmp_name)

    chosen_sdk: Path | None = None
    compile_errors: list[str] = []
    try:
        for sdk in ordered_sdks:
            proc = runner(
                [
                    swiftc,
                    "-sdk",
                    str(sdk),
                    "-target",
                    f"{arch}-apple-macosx13.0",
                    "-swift-version",
                    "5",
                    "-O",
                    str(src_file),
                    "-framework",
                    "Foundation",
                    "-framework",
                    "Vision",
                    "-framework",
                    "CoreGraphics",
                    "-framework",
                    "ImageIO",
                    "-o",
                    str(tmp_bin),
                ],
                capture_output=True,
                text=True,
                check=False,
                timeout=90,
            )
            if getattr(proc, "returncode", 1) == 0 and tmp_bin.is_file():
                chosen_sdk = sdk
                break
            err_msg = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()
            compile_errors.append(f"[{sdk.name}] {err_msg or 'swiftc failed'}")

        if chosen_sdk is None:
            joined = "; ".join(compile_errors) or "unknown swiftc failure"
            raise VisionOCRError(f"Failed to compile Apple Vision OCR helper: {joined}")

        if os.path.exists("/usr/bin/xattr"):
            runner(["/usr/bin/xattr", "-cr", str(tmp_bin)], capture_output=True, text=True, check=False, timeout=10)
        if os.path.exists("/usr/bin/codesign"):
            cs = runner(
                ["/usr/bin/codesign", "--force", "--sign", "-", str(tmp_bin)],
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            if getattr(cs, "returncode", 0) != 0:
                cs_err = (getattr(cs, "stderr", "") or "").strip()
                raise VisionOCRError(f"Ad-hoc codesign failed for {tmp_bin}: {cs_err}")

        tmp_bin.chmod(0o755)
        tmp_bin.replace(target)
    finally:
        if tmp_bin.exists():
            try:
                tmp_bin.unlink()
            except OSError:
                pass

    check_proc = runner(
        [str(target), "--self-check"],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if getattr(check_proc, "returncode", 1) != 0:
        err = (getattr(check_proc, "stderr", "") or "self-check failed").strip()
        raise VisionOCRError(f"Compiled OCR binary failed `--self-check`: {err}")

    try:
        self_check = json.loads((getattr(check_proc, "stdout", "") or "{}").strip() or "{}")
    except json.JSONDecodeError:
        self_check = {"ok": True}

    return {
        "ok": True,
        "binary": str(target),
        "sdk": str(chosen_sdk),
        "arch": arch,
        "source": str(src_file),
        "self_check": self_check,
    }


def ensure_ocr_binary(
    ocr_bin: Path | None = None,
    *,
    auto_build: bool = False,
    runner: Any = subprocess.run,
) -> Path:
    """Locate compiled `xhs-vision-ocr` binary (only building when `auto_build=True` is explicitly set)."""
    existing = find_ocr_binary(ocr_bin)
    if existing is not None:
        return existing

    if sys.platform != "darwin":
        raise VisionOCRError(
            f"Apple Vision OCR is only supported on macOS (darwin); current platform is `{sys.platform}`."
        )

    target = Path(ocr_bin).expanduser() if ocr_bin is not None else default_ocr_bin()
    if auto_build:
        build_vision_ocr_binary(target, runner=runner)
        built = find_ocr_binary(target)
        if built is not None:
            return built

    raise VisionOCRError(
        f"Apple Vision OCR helper not found at {target}. Run `xhskit setup-ocr` to compile it."
    )


def collect_ocr_targets(target: Path) -> list[Path]:
    """Resolve a single image path or a directory of images in natural order."""
    resolved = target.expanduser()
    if not resolved.exists():
        raise VisionOCRError(f"OCR target path does not exist: {resolved}")
    if resolved.is_file():
        return [resolved]
    if resolved.is_dir():
        imgs = [
            p
            for p in resolved.iterdir()
            if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in IMAGE_EXTENSIONS
        ]
        imgs.sort(key=_natural_sort_key)
        if not imgs:
            raise VisionOCRError(f"No supported image files found in directory: {resolved}")
        return imgs
    raise VisionOCRError(f"Unsupported OCR target: {resolved}")


def parse_vision_ocr_stdout(stdout: str, requested_paths: Sequence[Path]) -> list[SlideOCR]:
    """Parse JSON batch output emitted by `xhs-vision-ocr --json`."""
    raw = (stdout or "").strip()
    if not raw:
        raise VisionOCRError("Apple Vision OCR helper returned empty output.")
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise VisionOCRError(f"Invalid JSON from Apple Vision OCR helper: {exc}") from exc

    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise VisionOCRError("Unexpected JSON schema from Apple Vision OCR helper.")

    raw_items: list[dict[str, Any]] = [
        item for item in payload["results"] if isinstance(item, dict)
    ]
    out: list[SlideOCR] = []
    for idx, item in enumerate(raw_items):
        fallback_path = requested_paths[idx] if idx < len(requested_paths) else Path(str(item.get("path") or ""))
        path_val = Path(str(item.get("path") or fallback_path))
        ok = bool(item.get("ok", False))
        text = str(item.get("text") or "").strip()
        chars = count_non_ws_chars(text)
        lines = item.get("lines") if isinstance(item.get("lines"), list) else []
        err = str(item["error"]) if item.get("error") is not None else None
        out.append(
            SlideOCR(
                path=path_val,
                ok=ok,
                text=text,
                chars=chars,
                is_long_card=(chars >= LONG_CARD_OCR_MIN_CHARS),
                lines=lines,
                error=err,
            )
        )
    return out


def _failed_slide_ocr(path: Path, error: str) -> SlideOCR:
    return SlideOCR(
        path=path,
        ok=False,
        text="",
        chars=0,
        is_long_card=False,
        lines=[],
        error=error,
    )


def run_vision_ocr(
    paths: Sequence[Path],
    *,
    ocr_bin: Path | None = None,
    auto_build: bool = False,
    timeout: float = DEFAULT_PER_IMAGE_OCR_TIMEOUT,
    per_image_timeout: float | None = None,
    runner: Any = subprocess.run,
) -> list[SlideOCR]:
    """Run compiled `xhs-vision-ocr` per image with isolated per-image timeout and fault tolerance."""
    if not paths:
        return []
    binary = ensure_ocr_binary(ocr_bin, auto_build=auto_build, runner=runner)
    eff_timeout = float(per_image_timeout if per_image_timeout is not None else timeout)

    def _run_one(img_path: Path) -> SlideOCR:
        cmd = [str(binary), "--json", str(img_path)]
        try:
            proc = runner(
                cmd,
                capture_output=True,
                text=True,
                check=False,
                timeout=eff_timeout,
            )
        except subprocess.TimeoutExpired:
            return _failed_slide_ocr(
                img_path,
                f"Apple Vision OCR timed out after {eff_timeout}s for {img_path.name}",
            )
        except OSError as exc:
            raise VisionOCRError(f"Failed to execute {binary}: {exc}") from exc

        stdout = getattr(proc, "stdout", "") or ""
        stderr = (getattr(proc, "stderr", "") or "").strip()
        if not stdout.strip():
            rc = getattr(proc, "returncode", 1)
            return _failed_slide_ocr(
                img_path,
                f"Apple Vision OCR exited with code {rc}: {stderr or 'no output'}",
            )
        try:
            parsed = parse_vision_ocr_stdout(stdout, [img_path])
        except VisionOCRError as exc:
            return _failed_slide_ocr(img_path, str(exc))
        if not parsed:
            return _failed_slide_ocr(img_path, "Apple Vision OCR returned zero results.")
        return parsed[0]

    workers = 1 if runner is not subprocess.run else max(1, min(4, len(paths)))
    if workers == 1 or len(paths) == 1:
        return [_run_one(p) for p in paths]

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(_run_one, paths))
