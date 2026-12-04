"""CLI entrypoint for `xhskit` (`fetch`, `ocr`, `init`, `setup-ocr`, `doctor`)."""

from __future__ import annotations

import argparse
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Sequence

from xhskit import __version__
from xhskit.archive import (
    find_existing_note_markdown,
    find_wxkit_binary,
    inspect_wxkit_archive_dir,
    refresh_wxkit_fts_index,
    resolve_save_markdown_path,
)
from xhskit.config import (
    DEFAULT_COLLECTION_NAME,
    XhsConfig,
    default_archive_dir,
    default_config_path,
    load_config,
    read_wxkit_config_archive_dir,
    write_starter_config,
)
from xhskit.fetcher import (
    DownloadedSlide,
    XhsError,
    download_note_images,
    extract_xhs_urls,
    fetch_note_metadata,
)
from xhskit.formatter import (
    SlideContent,
    build_slide_contents,
    extract_hashtags,
    render_note_markdown,
)
from xhskit.ocr import (
    DEFAULT_PER_IMAGE_OCR_TIMEOUT,
    SlideOCR,
    VisionOCRError,
    build_vision_ocr_binary,
    collect_ocr_targets,
    find_ocr_binary,
    run_vision_ocr,
)


def _resolve_fetch_ocr_plan(
    cfg: XhsConfig,
    *,
    no_ocr: bool,
    ocr_runner: Any,
) -> tuple[bool, Path | None, dict[str, Any]]:
    """Determine whether Vision OCR should run during `fetch`, degrading gracefully without compiling."""
    if no_ocr:
        return False, None, {"enabled": False, "reason": "disabled_by_flag"}

    if sys.platform != "darwin" and ocr_runner is subprocess.run:
        return (
            False,
            None,
            {
                "enabled": False,
                "reason": "unsupported_platform",
                "platform": sys.platform,
            },
        )

    binary = find_ocr_binary(cfg.ocr_bin)
    if binary is None:
        return (
            False,
            None,
            {
                "enabled": False,
                "reason": "ocr_binary_missing",
                "expected_path": str(cfg.ocr_bin),
                "hint": "Run `xhskit setup-ocr` on macOS to compile the Apple Vision OCR helper.",
            },
        )

    return True, binary, {"enabled": True, "binary": str(binary)}


def _build_slides_from_downloads(
    image_urls: Sequence[str],
    downloaded: Sequence[DownloadedSlide],
    *,
    save: bool,
    note_id: str,
    ocr_enabled: bool,
    ocr_bin: Path | None,
    ocr_runner: Any,
    per_image_timeout: float = DEFAULT_PER_IMAGE_OCR_TIMEOUT,
) -> tuple[list[SlideContent], bool, dict[str, Any]]:
    """Map downloaded slides + per-image Vision OCR results back to 1-based slide positions."""
    dl_by_idx: dict[int, DownloadedSlide] = {d.index: d for d in downloaded}
    ok_downloads = [d for d in downloaded if d.ok and d.local_path is not None]

    ocr_by_idx: dict[int, SlideOCR] = {}
    eff_ocr_enabled = ocr_enabled
    ocr_meta: dict[str, Any] = {}

    if ocr_enabled and ocr_bin is not None and ok_downloads:
        try:
            ocr_results = run_vision_ocr(
                [d.local_path for d in ok_downloads if d.local_path is not None],
                ocr_bin=ocr_bin,
                auto_build=False,
                per_image_timeout=per_image_timeout,
                runner=ocr_runner,
            )
            for dl_item, ocr_item in zip(ok_downloads, ocr_results):
                ocr_by_idx[dl_item.index] = ocr_item
            failed_ocr = sum(1 for item in ocr_results if not item.ok)
            ocr_meta = {
                "enabled": True,
                "binary": str(ocr_bin),
                "ok": failed_ocr == 0,
                "succeeded": len(ocr_results) - failed_ocr,
                "failed": failed_ocr,
            }
        except VisionOCRError as exc:
            eff_ocr_enabled = False
            ocr_meta = {
                "enabled": False,
                "reason": "ocr_runtime_error",
                "error": str(exc),
            }
    elif ocr_enabled and ocr_bin is not None:
        ocr_meta = {
            "enabled": True,
            "binary": str(ocr_bin),
            "ok": True,
            "succeeded": 0,
            "failed": 0,
        }

    refs: list[str] = []
    ocr_texts: list[str] = []
    dl_oks: list[bool] = []
    dl_errs: list[str | None] = []
    o_oks: list[bool] = []
    o_errs: list[str | None] = []

    for idx, src_url in enumerate(image_urls, start=1):
        dl = dl_by_idx.get(idx)
        if save:
            if dl is not None and dl.ok and dl.local_path is not None:
                refs.append(f"./_assets/{note_id}/{dl.local_path.name}")
                dl_oks.append(True)
                dl_errs.append(None)
            else:
                refs.append(src_url)
                dl_oks.append(False)
                dl_errs.append(dl.error if dl is not None else "image not downloaded")
        else:
            refs.append(src_url)
            if dl is not None and not dl.ok:
                dl_oks.append(False)
                dl_errs.append(dl.error)
            else:
                dl_oks.append(True)
                dl_errs.append(None)

        ocr_res = ocr_by_idx.get(idx)
        if eff_ocr_enabled and ocr_res is not None:
            ocr_texts.append(ocr_res.text if ocr_res.ok else "")
            o_oks.append(ocr_res.ok)
            o_errs.append(ocr_res.error)
        else:
            ocr_texts.append("")
            o_oks.append(True)
            o_errs.append(None)

    slides = build_slide_contents(
        refs,
        ocr_texts if eff_ocr_enabled else None,
        download_oks=dl_oks,
        download_errors=dl_errs,
        ocr_oks=o_oks,
        ocr_errors=o_errs,
    )
    return slides, eff_ocr_enabled, ocr_meta


def execute_fetch(
    url_or_text: str,
    *,
    cfg: XhsConfig,
    save: bool = False,
    overwrite: bool = False,
    no_ocr: bool = False,
    out_path: Path | None = None,
    http_get: Any = None,
    image_getter: Any = None,
    ocr_runner: Any = subprocess.run,
    index_runner: Any = subprocess.run,
) -> dict[str, Any]:
    """Execute end-to-end Xiaohongshu note fetch, graceful Vision OCR, and optional archive save."""
    note = fetch_note_metadata(
        url_or_text,
        timeout=cfg.timeout_seconds,
        user_agent=cfg.user_agent,
        http_get=http_get,
    )

    collection_dir = cfg.collection_dir
    existing_md = find_existing_note_markdown(collection_dir, note.note_id) if save else None

    # Preserve existing archived notes unless `--overwrite` is explicitly requested!
    if save and existing_md is not None and not overwrite:
        existing_text = existing_md.read_text(encoding="utf-8", errors="replace")
        if out_path is not None:
            out_path.expanduser().parent.mkdir(parents=True, exist_ok=True)
            out_path.expanduser().write_text(existing_text, encoding="utf-8")
        return {
            "ok": True,
            "note_id": note.note_id,
            "title": note.title,
            "author": note.author,
            "date": note.date,
            "url": note.canonical_url,
            "resolved_url": note.resolved_url,
            "source": "xiaohongshu",
            "note_type": note.note_type,
            "video_url": note.video_url,
            "tags": extract_hashtags(note.desc),
            "image_count": len(note.image_urls),
            "ocr": {"enabled": False, "reason": "already_archived"},
            "saved": True,
            "already_existed": True,
            "saved_path": str(existing_md),
            "out_path": str(out_path.expanduser()) if out_path else None,
            "wxkit_index": {"attempted": False, "ok": True, "reason": "already_archived"},
            "markdown": existing_text,
        }

    ocr_enabled, resolved_ocr_bin, ocr_status = _resolve_fetch_ocr_plan(
        cfg,
        no_ocr=no_ocr,
        ocr_runner=ocr_runner,
    )
    saved_md_path: Path | None = None
    wxkit_index_status: dict[str, Any] = {"attempted": False, "ok": False, "reason": "disabled"}

    if save:
        collection_dir.mkdir(parents=True, exist_ok=True)
        asset_dir = collection_dir / "_assets" / note.note_id
        downloaded = download_note_images(
            note.image_urls,
            asset_dir,
            timeout=cfg.timeout_seconds,
            max_workers=cfg.max_workers,
            user_agent=cfg.user_agent,
            image_getter=image_getter,
        )
        slides, eff_ocr_enabled, run_ocr_meta = _build_slides_from_downloads(
            note.image_urls,
            downloaded,
            save=True,
            note_id=note.note_id,
            ocr_enabled=ocr_enabled,
            ocr_bin=resolved_ocr_bin,
            ocr_runner=ocr_runner,
            per_image_timeout=max(DEFAULT_PER_IMAGE_OCR_TIMEOUT, cfg.timeout_seconds),
        )
        if run_ocr_meta:
            ocr_status = run_ocr_meta

        rendered = render_note_markdown(
            note,
            slides,
            collection_name=cfg.collection_name,
            ocr_enabled=eff_ocr_enabled,
        )

        target_md = existing_md or resolve_save_markdown_path(
            collection_dir,
            date_str=note.date,
            title=note.title,
            note_id=note.note_id,
        )
        tmp_md = target_md.parent / f".{target_md.name}.tmp"
        tmp_md.write_text(rendered.markdown, encoding="utf-8")
        tmp_md.replace(target_md)
        saved_md_path = target_md

        if cfg.refresh_wxkit_index:
            wxkit_bin = find_wxkit_binary(home=cfg.home_dir)
            if wxkit_bin is None and index_runner is not subprocess.run:
                wxkit_bin = find_wxkit_binary()
            wxkit_index_status = refresh_wxkit_fts_index(
                xhskit_archive_dir=cfg.archive_dir,
                home=cfg.home_dir,
                wxkit_bin=wxkit_bin,
                runner=index_runner,
            )
    else:
        with tempfile.TemporaryDirectory(prefix="xhskit-") as tmp_dir:
            temp_asset_dir = Path(tmp_dir) / note.note_id
            downloaded = (
                download_note_images(
                    note.image_urls,
                    temp_asset_dir,
                    timeout=cfg.timeout_seconds,
                    max_workers=cfg.max_workers,
                    user_agent=cfg.user_agent,
                    image_getter=image_getter,
                )
                if (ocr_enabled and note.image_urls)
                else []
            )
            slides, eff_ocr_enabled, run_ocr_meta = _build_slides_from_downloads(
                note.image_urls,
                downloaded,
                save=False,
                note_id=note.note_id,
                ocr_enabled=ocr_enabled,
                ocr_bin=resolved_ocr_bin,
                ocr_runner=ocr_runner,
                per_image_timeout=max(DEFAULT_PER_IMAGE_OCR_TIMEOUT, cfg.timeout_seconds),
            )
            if run_ocr_meta:
                ocr_status = run_ocr_meta

            rendered = render_note_markdown(
                note,
                slides,
                collection_name=cfg.collection_name,
                ocr_enabled=eff_ocr_enabled,
            )

    if out_path is not None:
        resolved_out = out_path.expanduser()
        resolved_out.parent.mkdir(parents=True, exist_ok=True)
        resolved_out.write_text(rendered.markdown, encoding="utf-8")

    failed_downloads = sum(1 for s in rendered.slides if not s.download_ok)
    return {
        "ok": True,
        "note_id": note.note_id,
        "title": note.title,
        "author": note.author,
        "date": note.date,
        "url": note.canonical_url,
        "resolved_url": note.resolved_url,
        "source": "xiaohongshu",
        "note_type": rendered.note_type,
        "video_url": note.video_url,
        "tags": rendered.tags,
        "primary_content": rendered.primary_content,
        "image_count": rendered.image_count,
        "failed_images": failed_downloads,
        "ocr_chars": rendered.ocr_chars,
        "ocr": ocr_status,
        "saved": save,
        "already_existed": False,
        "saved_path": str(saved_md_path) if saved_md_path else None,
        "out_path": str(out_path.expanduser()) if out_path else None,
        "wxkit_index": wxkit_index_status,
        "slides": [s.to_dict() for s in rendered.slides],
        "markdown": rendered.markdown,
    }


def parse_stdin_fetch_inputs(raw_stdin: str) -> list[str]:
    """Extract URLs or line inputs from stdin (`xhskit fetch -`), handling multi-line share snippets cleanly."""
    items: list[str] = []
    non_url_lines: list[str] = []

    for raw_line in (raw_stdin or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#") and "http://" not in line.lower() and "https://" not in line.lower():
            continue
        xhs_urls = extract_xhs_urls(line)
        if xhs_urls:
            items.extend(xhs_urls)
        elif "http://" in line.lower() or "https://" in line.lower():
            items.append(line)
        else:
            non_url_lines.append(line)

    if not items and non_url_lines:
        return non_url_lines
    return items


def resolve_fetch_inputs(raw_args: Sequence[str], *, stdin_text: str | None = None) -> list[str]:
    """Expand positional `URL` arguments, expanding `'-'` from `sys.stdin`."""
    resolved: list[str] = []
    stdin_consumed = False
    for token in raw_args:
        if token == "-":
            if not stdin_consumed:
                stdin_consumed = True
                data = sys.stdin.read() if stdin_text is None else stdin_text
                parsed = parse_stdin_fetch_inputs(data)
                if not parsed:
                    raise XhsError(
                        "invalid_url",
                        "No URLs found on stdin.",
                        hint="Pipe one or more Xiaohongshu share links into `xhskit fetch -`.",
                    )
                resolved.extend(parsed)
        else:
            resolved.append(token)
    return resolved


def run_init_command(
    *,
    config_path: Path | None = None,
    archive_dir: Path | None = None,
    collection_name: str | None = None,
    share_wxkit: bool | None = None,
    force: bool = False,
    home: Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Create `~/.config/xhskit/config.toml` (`0600`) and archive dirs, auto-detecting `wxkit`'s `archive_dir`."""
    env_map = os.environ if env is None else env
    base_home = (home if home is not None else Path.home()).expanduser()

    if config_path is not None:
        target_cfg_path = Path(config_path).expanduser()
    elif env_map.get("XHSKIT_CONFIG", "").strip():
        target_cfg_path = Path(env_map["XHSKIT_CONFIG"].strip()).expanduser()
    else:
        target_cfg_path = default_config_path(base_home)

    wx_arch, wx_cfg_path = read_wxkit_config_archive_dir(home=base_home, env=env_map)
    explicit_override = any(
        x is not None for x in (archive_dir, collection_name, share_wxkit)
    )
    should_overwrite = bool(force or explicit_override)

    shared_with_wxkit = False
    chosen_archive: Path
    refresh_wxkit = False

    if archive_dir is not None:
        chosen_archive = Path(archive_dir).expanduser()
        if wx_arch is not None and chosen_archive.resolve() == wx_arch.resolve():
            shared_with_wxkit = True
            refresh_wxkit = True
        elif share_wxkit is True:
            refresh_wxkit = True
    elif share_wxkit is False:
        chosen_archive = default_archive_dir(base_home)
        refresh_wxkit = False
    elif share_wxkit is True:
        if wx_arch is not None:
            chosen_archive = wx_arch
        else:
            chosen_archive = base_home / ".local" / "share" / "wxkit"
        shared_with_wxkit = True
        refresh_wxkit = True
    else:
        # Default UX: if `~/.config/wxkit/config.toml` defines `archive_dir`, reuse it automatically!
        if wx_arch is not None:
            chosen_archive = wx_arch
            shared_with_wxkit = True
            refresh_wxkit = True
        else:
            chosen_archive = default_archive_dir(base_home)
            refresh_wxkit = False

    eff_collection = (collection_name or "").strip() or DEFAULT_COLLECTION_NAME
    written_cfg_path, config_written = write_starter_config(
        target_cfg_path,
        archive_dir=chosen_archive,
        collection_name=eff_collection,
        refresh_wxkit_index=refresh_wxkit,
        overwrite=should_overwrite,
    )

    cfg = load_config(
        config_path=written_cfg_path,
        home=base_home,
        env=env_map,
        archive_dir=archive_dir,
        collection_name=collection_name,
    )
    cfg.collection_dir.mkdir(parents=True, exist_ok=True)
    mode_bits = stat.S_IMODE(cfg.config_path.stat().st_mode)

    return {
        "ok": True,
        "config_path": str(cfg.config_path),
        "config_written": config_written,
        "mode": f"0{mode_bits:o}",
        "archive_dir": str(cfg.archive_dir),
        "collection_dir": str(cfg.collection_dir),
        "collection_name": cfg.collection_name,
        "refresh_wxkit_index": cfg.refresh_wxkit_index,
        "shared_with_wxkit": shared_with_wxkit and (
            wx_arch is None or cfg.archive_dir.resolve() == wx_arch.resolve()
        ),
        "detected_wxkit_config": str(wx_cfg_path) if wx_cfg_path else None,
        "detected_wxkit_archive_dir": str(wx_arch) if wx_arch else None,
    }


def run_doctor_checks(
    cfg: XhsConfig,
    *,
    auto_build_ocr: bool = False,
    runner: Any = subprocess.run,
) -> dict[str, Any]:
    """Audit Python runtime, config file, archive directory, Apple Vision OCR helper, and wxkit alignment."""
    checks: dict[str, Any] = {}
    errors: list[str] = []
    warnings: list[str] = []

    # 1. Python version
    py_ok = sys.version_info >= (3, 12)
    checks["python"] = {
        "ok": py_ok,
        "version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "executable": sys.executable,
    }
    if not py_ok:
        errors.append(f"Python >= 3.12 required, got {checks['python']['version']}")

    # 2. Config file
    cfg_exists = cfg.config_path.is_file()
    cfg_mode: str | None = None
    if cfg_exists:
        mode_bits = stat.S_IMODE(cfg.config_path.stat().st_mode)
        cfg_mode = f"0{mode_bits:o}"
        if mode_bits & 0o077:
            warnings.append(f"Config {cfg.config_path} has mode {cfg_mode} (recommended 0600)")
    checks["config"] = {
        "ok": True,
        "path": str(cfg.config_path),
        "exists": cfg_exists,
        "mode": cfg_mode,
        "archive_dir": str(cfg.archive_dir),
        "collection_name": cfg.collection_name,
        "refresh_wxkit_index": cfg.refresh_wxkit_index,
    }

    # 3. Archive dir check
    arch_exists = cfg.archive_dir.exists()
    coll_exists = cfg.collection_dir.exists()
    parent_writable = False
    probe = cfg.collection_dir if coll_exists else (cfg.archive_dir if arch_exists else cfg.archive_dir.parent)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    if probe.exists():
        parent_writable = os.access(probe, os.W_OK)
    checks["archive"] = {
        "ok": parent_writable,
        "archive_dir": str(cfg.archive_dir),
        "archive_exists": arch_exists,
        "collection_dir": str(cfg.collection_dir),
        "collection_exists": coll_exists,
        "writable": parent_writable,
    }
    if not parent_writable:
        errors.append(f"Archive path is not writable: {cfg.archive_dir}")

    # 4. Compiled Apple Vision OCR binary (graceful note if not built yet or non-macOS)
    ocr_info: dict[str, Any] = {"path": str(cfg.ocr_bin), "platform": sys.platform}
    if sys.platform != "darwin":
        ocr_info.update(
            {
                "ok": False,
                "supported": False,
                "built": False,
                "note": "Apple Vision OCR is macOS-only; `xhskit fetch` saves captions + images without OCR.",
            }
        )
    else:
        resolved_bin = find_ocr_binary(cfg.ocr_bin)
        if resolved_bin is None and auto_build_ocr:
            try:
                build_vision_ocr_binary(cfg.ocr_bin, runner=runner)
                resolved_bin = find_ocr_binary(cfg.ocr_bin)
            except Exception as exc:
                ocr_info.update({"ok": False, "supported": True, "built": False, "error": str(exc)})
                errors.append(f"Apple Vision OCR build failed: {exc}")

        if resolved_bin is None:
            if "error" not in ocr_info:
                note_msg = (
                    f"Apple Vision OCR binary not built yet at {cfg.ocr_bin}; "
                    "run `xhskit setup-ocr` to enable slide OCR (`fetch` will archive captions + images without OCR)."
                )
                ocr_info.update(
                    {
                        "ok": False,
                        "supported": True,
                        "built": False,
                        "note": note_msg,
                    }
                )
                warnings.append(note_msg)
        else:
            try:
                proc = runner(
                    [str(resolved_bin), "--self-check"],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=10,
                )
                if getattr(proc, "returncode", 1) == 0:
                    meta = json.loads((getattr(proc, "stdout", "") or "{}").strip() or "{}")
                    ocr_ok = bool(meta.get("ok", True))
                    ocr_info.update(
                        {
                            "ok": ocr_ok,
                            "supported": True,
                            "built": True,
                            "path": str(resolved_bin),
                            "self_check": meta,
                        }
                    )
                    if not ocr_ok:
                        errors.append(f"Apple Vision OCR `--self-check` reported ok=false: {resolved_bin}")
                else:
                    err_txt = (getattr(proc, "stderr", "") or "self-check failed").strip()
                    ocr_info.update(
                        {
                            "ok": False,
                            "supported": True,
                            "built": True,
                            "path": str(resolved_bin),
                            "error": err_txt,
                        }
                    )
                    errors.append(f"Apple Vision OCR helper check failed: {err_txt}")
            except Exception as exc:
                ocr_info.update(
                    {
                        "ok": False,
                        "supported": True,
                        "built": True,
                        "path": str(resolved_bin),
                        "error": str(exc),
                    }
                )
                errors.append(f"Apple Vision OCR helper check failed: {exc}")
    checks["vision_ocr"] = ocr_info

    # 5. wxkit availability + archive_dir alignment check
    wxkit_path = find_wxkit_binary(home=cfg.home_dir)
    wx_info = inspect_wxkit_archive_dir(
        home=cfg.home_dir,
        wxkit_bin=wxkit_path,
        runner=runner,
    )
    wx_arch: Path | None = wx_info.get("archive_dir")
    aligned: bool | None = (
        (wx_arch == cfg.archive_dir.expanduser().resolve()) if wx_arch is not None else None
    )

    wx_ok = True
    if cfg.refresh_wxkit_index:
        if not wxkit_path:
            wx_ok = False
            warnings.append("refresh_wxkit_index is true, but `wxkit` was not found on PATH")
        elif aligned is False:
            wx_ok = False
            warnings.append(
                f"refresh_wxkit_index is true, but xhskit archive_dir ({cfg.archive_dir}) "
                f"does not match wxkit archive_dir ({wx_arch}); `wxkit index` will not index saved Xiaohongshu notes."
            )

    checks["wxkit"] = {
        "ok": wx_ok,
        "available": bool(wxkit_path),
        "path": wxkit_path,
        "required_by_config": cfg.refresh_wxkit_index,
        "wxkit_archive_dir": str(wx_arch) if wx_arch is not None else None,
        "archive_dir_aligned": aligned,
        "source": wx_info.get("source"),
    }

    return {
        "ok": len(errors) == 0,
        "version": __version__,
        "checks": checks,
        "errors": errors,
        "warnings": warnings,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="xhskit",
        description="Xiaohongshu (REDnote) share-link Markdown archiver + native macOS Apple Vision slide OCR CLI.",
    )
    parser.add_argument("--version", action="version", version=f"xhskit {__version__}")
    parser.add_argument("--config", type=Path, default=None, help="Override path to config.toml.")

    sub = parser.add_subparsers(dest="cmd", required=True)

    p_fetch = sub.add_parser(
        "fetch",
        help="Fetch Xiaohongshu/REDnote share link(s) (or '-' for stdin) with optional Vision slide OCR.",
    )
    p_fetch.add_argument(
        "urls",
        nargs="+",
        metavar="URL",
        help="One or more Xiaohongshu share URLs / snippets (`xhslink.com`, `xhslink.cn`, `xiaohongshu.com`, `rednote.com`), or '-' for stdin.",
    )
    p_fetch.add_argument(
        "--save",
        action="store_true",
        help="Save original slide images + Markdown into `<archive_dir>/content/<collection_name>/`.",
    )
    p_fetch.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow overwriting an already-archived note with the same `note_id` when `--save` is used.",
    )
    p_fetch.add_argument("--no-ocr", action="store_true", help="Skip Apple Vision OCR on slide images.")
    p_fetch.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Polite delay in seconds between serial batch requests (default: 1.0).",
    )
    p_fetch.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON (pretty JSON for 1 URL; JSON Lines for multiple URLs).",
    )
    p_fetch.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Write rendered Markdown to an explicit file path (single URL only).",
    )
    p_fetch.add_argument("--archive-dir", type=Path, default=None, help="Override configured archive root dir.")

    p_ocr = sub.add_parser(
        "ocr",
        help="Run native macOS Apple Vision OCR (`zh-Hans`, `zh-Hant`, `en-US`) on an image or directory.",
    )
    p_ocr.add_argument("target", type=Path, help="Path to an image file or a directory of slide images.")
    p_ocr.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_PER_IMAGE_OCR_TIMEOUT,
        help=f"Per-image Vision OCR timeout in seconds (default: {DEFAULT_PER_IMAGE_OCR_TIMEOUT:g}).",
    )
    p_ocr.add_argument("--json", action="store_true", help="Emit structured JSON output.")

    p_init = sub.add_parser(
        "init",
        help="Create `~/.config/xhskit/config.toml` (0600) and archive dirs (auto-shares `wxkit` archive if detected).",
    )
    p_init.add_argument(
        "--archive-dir",
        type=Path,
        default=None,
        help="Explicit archive root directory (overrides automatic `wxkit` archive sharing).",
    )
    p_init.add_argument(
        "--collection-name",
        type=str,
        default=None,
        help=f"Collection subfolder under `<archive_dir>/content/` (default: {DEFAULT_COLLECTION_NAME}).",
    )
    p_init.add_argument(
        "--share-wxkit",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Reuse `~/.config/wxkit/config.toml` `archive_dir` + enable `refresh_wxkit_index` for unified search (auto-enabled when detected unless `--no-share-wxkit` or `--archive-dir` is passed).",
    )
    p_init.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing `config.toml` even when no explicit path flags are passed.",
    )
    p_init.add_argument("--json", action="store_true", help="Emit structured JSON output.")

    p_setup_ocr = sub.add_parser(
        "setup-ocr",
        help="Compile native macOS Apple Vision OCR helper (`xhs-vision-ocr`) from packaged Swift source.",
    )
    p_setup_ocr.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Explicit output binary path (defaults to configured `ocr_bin`).",
    )
    p_setup_ocr.add_argument("--json", action="store_true", help="Emit structured JSON output.")

    p_doc = sub.add_parser(
        "doctor",
        help="Verify Python, config, archive directory, Apple Vision OCR helper binary, and `wxkit` alignment.",
    )
    p_doc.add_argument("--json", action="store_true", help="Emit structured JSON output.")

    return parser


def _emit_single_fetch_error(exc: Exception, *, as_json: bool, json_lines: bool = False, raw_input: str = "") -> None:
    if isinstance(exc, XhsError):
        err_dict = exc.to_dict()
        if raw_input and "url" not in err_dict:
            err_dict["url"] = raw_input
        if as_json:
            if json_lines:
                print(json.dumps(err_dict, ensure_ascii=False))
            else:
                print(json.dumps(err_dict, ensure_ascii=False, indent=2))
        else:
            print(f"[xhskit] ERROR ({exc.error_code}): {exc.message}", file=sys.stderr)
            if exc.hint:
                print(f"[xhskit] HINT: {exc.hint}", file=sys.stderr)
        return

    err_dict = {
        "ok": False,
        "error_code": "ocr_error" if isinstance(exc, VisionOCRError) else "internal_error",
        "message": str(exc),
    }
    if raw_input:
        err_dict["url"] = raw_input
    if as_json:
        if json_lines:
            print(json.dumps(err_dict, ensure_ascii=False))
        else:
            print(json.dumps(err_dict, ensure_ascii=False, indent=2))
    else:
        print(f"[xhskit] ERROR ({err_dict['error_code']}): {exc}", file=sys.stderr)


def main(
    argv: list[str] | None = None,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.cmd == "init":
        payload = run_init_command(
            config_path=args.config,
            archive_dir=args.archive_dir,
            collection_name=args.collection_name,
            share_wxkit=args.share_wxkit,
            force=bool(args.force),
        )
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        action = "Created/updated" if payload["config_written"] else "Kept existing"
        print(f"[xhskit] {action} config ({payload['mode']}): {payload['config_path']}")
        print(f"[xhskit] Initialized collection dir: {payload['collection_dir']}")
        if payload["shared_with_wxkit"]:
            print(
                f"[xhskit] Shared `archive_dir` with `wxkit` ({payload['archive_dir']}, refresh_wxkit_index=true) "
                "for unified WeChat + Xiaohongshu search (pass `--no-share-wxkit --force` for an isolated archive)."
            )
        if sys.platform == "darwin" and find_ocr_binary() is None:
            print("[xhskit] Tip: run `xhskit setup-ocr` to compile the macOS Apple Vision slide OCR helper.")
        return 0

    cfg = load_config(
        config_path=args.config,
        archive_dir=getattr(args, "archive_dir", None),
    )

    if args.cmd == "setup-ocr":
        target_bin = args.out.expanduser() if args.out is not None else cfg.ocr_bin
        try:
            res = build_vision_ocr_binary(target_bin)
        except VisionOCRError as exc:
            err_code = "unsupported_platform" if sys.platform != "darwin" else "ocr_build_error"
            if args.json:
                print(
                    json.dumps(
                        {"ok": False, "error_code": err_code, "message": str(exc)},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print(f"[xhskit] ERROR ({err_code}): {exc}", file=sys.stderr)
            return 1

        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"[xhskit] Built Apple Vision OCR helper: {res['binary']} (sdk={Path(res['sdk']).name}, arch={res['arch']})")
        return 0

    if args.cmd == "fetch":
        try:
            inputs = resolve_fetch_inputs(args.urls)
        except XhsError as exc:
            _emit_single_fetch_error(exc, as_json=bool(args.json), json_lines=False)
            return 1

        is_batch = len(inputs) > 1
        if is_batch and args.out is not None:
            err = XhsError(
                "invalid_arguments",
                "`--out` can only be used with a single URL; use `--save` when fetching multiple URLs.",
            )
            _emit_single_fetch_error(err, as_json=bool(args.json), json_lines=False)
            return 2

        if not is_batch:
            try:
                res = execute_fetch(
                    inputs[0],
                    cfg=cfg,
                    save=bool(args.save),
                    overwrite=bool(args.overwrite),
                    no_ocr=bool(args.no_ocr),
                    out_path=args.out,
                )
            except (XhsError, VisionOCRError) as exc:
                _emit_single_fetch_error(exc, as_json=bool(args.json), json_lines=False, raw_input=inputs[0])
                return 1

            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                if args.out is None:
                    sys.stdout.write(res["markdown"])
                else:
                    print(f"[xhskit] Wrote Markdown: {res['out_path']}", file=sys.stderr)
                if res.get("saved_path"):
                    status_tag = "already archived (preserved)" if res.get("already_existed") else "archived"
                    print(f"[xhskit] {status_tag}: {res['saved_path']}", file=sys.stderr)
                wx_idx = res.get("wxkit_index") or {}
                if cfg.refresh_wxkit_index and wx_idx.get("reason") == "archive_dir_mismatch":
                    print(
                        f"[xhskit] WARN: wxkit index skipped (archive_dir mismatch: "
                        f"xhskit={wx_idx.get('xhskit_archive_dir')} vs wxkit={wx_idx.get('wxkit_archive_dir')})",
                        file=sys.stderr,
                    )
            return 0

        # Serial batch mode (multiple URLs or multi-URL stdin): polite delay + JSONL when `--json`
        delay_sec = max(0.0, float(args.delay))
        any_failed = False
        printed_md = 0
        for idx, item_url in enumerate(inputs):
            if idx > 0 and delay_sec > 0:
                sleep_fn(delay_sec)
            try:
                res = execute_fetch(
                    item_url,
                    cfg=cfg,
                    save=bool(args.save),
                    overwrite=bool(args.overwrite),
                    no_ocr=bool(args.no_ocr),
                    out_path=None,
                )
            except (XhsError, VisionOCRError) as exc:
                any_failed = True
                _emit_single_fetch_error(exc, as_json=bool(args.json), json_lines=True, raw_input=item_url)
                continue

            if args.json:
                print(json.dumps(res, ensure_ascii=False))
            else:
                if printed_md > 0:
                    sys.stdout.write("\n")
                sys.stdout.write(res["markdown"])
                printed_md += 1
                if res.get("saved_path"):
                    status_tag = "already archived (preserved)" if res.get("already_existed") else "archived"
                    print(f"[xhskit] {status_tag}: {res['saved_path']}", file=sys.stderr)
        return 1 if any_failed else 0

    if args.cmd == "ocr":
        try:
            targets = collect_ocr_targets(args.target)
            slides = run_vision_ocr(targets, ocr_bin=cfg.ocr_bin, per_image_timeout=args.timeout)
        except VisionOCRError as exc:
            if args.json:
                print(
                    json.dumps(
                        {"ok": False, "error_code": "ocr_error", "message": str(exc)},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print(f"[xhskit] ERROR (ocr_error): {exc}", file=sys.stderr)
            return 1

        all_ok = all(s.ok for s in slides)
        total_chars = sum(s.chars for s in slides)
        if args.json:
            print(
                json.dumps(
                    {
                        "ok": all_ok,
                        "count": len(slides),
                        "total_chars": total_chars,
                        "items": [s.to_dict() for s in slides],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            if len(slides) == 1:
                s = slides[0]
                if not s.ok:
                    print(f"[xhskit] ERROR: {s.error}", file=sys.stderr)
                elif s.text:
                    print(s.text)
            else:
                for idx, s in enumerate(slides):
                    if idx > 0:
                        print()
                    tag = "（长文卡片）" if s.is_long_card else ""
                    print(f"### {s.path.name}（{s.chars} 字）{tag}")
                    if s.ok:
                        print(s.text or "（未识别到文字）")
                    else:
                        print(f"[ERROR] {s.error}")
        return 0 if all_ok else 1

    if args.cmd == "doctor":
        report = run_doctor_checks(cfg, auto_build_ocr=False)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(f"xhskit {report['version']} doctor")
            print(
                f"  python:      {report['checks']['python']['version']} "
                f"({'ok' if report['checks']['python']['ok'] else 'FAIL'})"
            )
            cfg_chk = report["checks"]["config"]
            cfg_state = f"loaded ({cfg_chk['mode']})" if cfg_chk["exists"] else "defaults (no config.toml)"
            print(f"  config:      {cfg_chk['path']} [{cfg_state}]")
            arch_chk = report["checks"]["archive"]
            print(
                f"  archive_dir: {arch_chk['collection_dir']} "
                f"({'writable' if arch_chk['writable'] else 'NOT WRITABLE'})"
            )
            ocr_chk = report["checks"]["vision_ocr"]
            if not ocr_chk.get("supported", True):
                ocr_label = f"skipped (macOS-only; platform={ocr_chk.get('platform')})"
            elif not ocr_chk.get("built", False):
                ocr_label = f"{ocr_chk['path']} (not built — run `xhskit setup-ocr`)"
            elif ocr_chk.get("ok"):
                ocr_label = f"{ocr_chk['path']} (ok)"
            else:
                ocr_label = f"{ocr_chk['path']} (FAIL)"
            print(f"  vision_ocr:  {ocr_label}")
            wx_chk = report["checks"]["wxkit"]
            wx_label = wx_chk["path"] if wx_chk["available"] else "not found"
            align_note = ""
            if wx_chk.get("archive_dir_aligned") is False:
                align_note = f", MISMATCH wxkit_archive_dir={wx_chk.get('wxkit_archive_dir')}"
            elif wx_chk.get("archive_dir_aligned") is True:
                align_note = ", aligned"
            print(f"  wxkit:       {wx_label} (refresh_wxkit_index={cfg.refresh_wxkit_index}{align_note})")
            for w in report["warnings"]:
                print(f"  [WARN] {w}")
            for e in report["errors"]:
                print(f"  [ERR]  {e}")
        return 0 if report["ok"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
