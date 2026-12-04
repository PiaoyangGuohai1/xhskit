"""4-layer configuration loader & starter config writer for xhskit (defaults < config.toml < XHSKIT_* env < CLI args)."""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

DEFAULT_COLLECTION_NAME = "小红书收藏"
DEFAULT_TIMEOUT_SECONDS = 20.0
DEFAULT_MAX_WORKERS = 6
DEFAULT_IPHONE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)


def default_config_path(home: Path | None = None) -> Path:
    base = home if home is not None else Path.home()
    return base / ".config" / "xhskit" / "config.toml"


def default_archive_dir(home: Path | None = None) -> Path:
    base = home if home is not None else Path.home()
    return base / ".local" / "share" / "xhskit"


def default_ocr_bin(home: Path | None = None) -> Path:
    base = home if home is not None else Path.home()
    return base / ".local" / "share" / "xhskit" / "bin" / "xhs-vision-ocr"


def default_wxkit_config_path(home: Path | None = None) -> Path:
    base = home if home is not None else Path.home()
    return base / ".config" / "wxkit" / "config.toml"


def read_wxkit_config_archive_dir(
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[Path | None, Path | None]:
    """Inspect `WXKIT_ARCHIVE_DIR` or `~/.config/wxkit/config.toml` for `wxkit`'s `archive_dir`.

    Returns `(archive_dir_or_none, wxkit_config_path_if_exists_or_none)`.
    """
    env_map = os.environ if env is None else env
    base_home = (home if home is not None else Path.home()).expanduser()

    raw_wx_cfg = env_map.get("WXKIT_CONFIG", "").strip()
    wx_cfg_path = (
        Path(os.path.expandvars(raw_wx_cfg)).expanduser()
        if raw_wx_cfg
        else default_wxkit_config_path(base_home)
    )
    cfg_exists_path = wx_cfg_path if wx_cfg_path.is_file() else None

    env_arch = env_map.get("WXKIT_ARCHIVE_DIR", "").strip()
    if env_arch:
        return Path(os.path.expandvars(env_arch)).expanduser(), cfg_exists_path

    if cfg_exists_path is None:
        return None, None

    try:
        data = tomllib.loads(cfg_exists_path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None, cfg_exists_path

    if not isinstance(data, dict):
        return None, cfg_exists_path

    archive_tbl = data.get("archive") if isinstance(data.get("archive"), dict) else {}
    for candidate in (
        data.get("archive_dir"),
        archive_tbl.get("archive_dir"),
        archive_tbl.get("dir"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return Path(os.path.expandvars(candidate.strip())).expanduser(), cfg_exists_path

    return None, cfg_exists_path


def _parse_bool(val: Any, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        token = val.strip().lower()
        if token in {"1", "true", "yes", "on"}:
            return True
        if token in {"0", "false", "no", "off"}:
            return False
    return default


def _parse_float(val: Any, default: float) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        parsed = float(val)
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


def _parse_int(val: Any, default: int) -> int:
    if val is None or isinstance(val, bool):
        return default
    try:
        parsed = int(val)
        return parsed if parsed > 0 else default
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class XhsConfig:
    archive_dir: Path
    collection_name: str
    refresh_wxkit_index: bool
    ocr_bin: Path
    timeout_seconds: float
    max_workers: int
    user_agent: str
    config_path: Path
    home_dir: Path = field(default_factory=Path.home)

    @property
    def collection_dir(self) -> Path:
        return self.archive_dir / "content" / self.collection_name

    def to_dict(self) -> dict[str, Any]:
        return {
            "archive_dir": str(self.archive_dir),
            "collection_name": self.collection_name,
            "collection_dir": str(self.collection_dir),
            "refresh_wxkit_index": self.refresh_wxkit_index,
            "ocr_bin": str(self.ocr_bin),
            "timeout_seconds": self.timeout_seconds,
            "max_workers": self.max_workers,
            "config_path": str(self.config_path),
            "config_exists": self.config_path.is_file(),
        }


def load_config(
    *,
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
    archive_dir: str | Path | None = None,
    collection_name: str | None = None,
    refresh_wxkit_index: bool | None = None,
    ocr_bin: str | Path | None = None,
    timeout_seconds: float | None = None,
    max_workers: int | None = None,
    user_agent: str | None = None,
) -> XhsConfig:
    """Resolve effective config across 4 layers: defaults < config.toml < XHSKIT_* env < CLI args."""
    env_map = os.environ if env is None else env
    base_home = (home if home is not None else Path.home()).expanduser()

    # Determine config file path (CLI > XHSKIT_CONFIG > ~/.config/xhskit/config.toml)
    if config_path is not None:
        eff_cfg_path = Path(config_path).expanduser()
    elif env_map.get("XHSKIT_CONFIG", "").strip():
        eff_cfg_path = Path(env_map["XHSKIT_CONFIG"].strip()).expanduser()
    else:
        eff_cfg_path = default_config_path(base_home)

    # Layer 1: Generic defaults (zero personal hardcoded paths)
    raw_archive: str | Path = default_archive_dir(base_home)
    raw_collection: str = DEFAULT_COLLECTION_NAME
    raw_refresh: bool = False
    raw_ocr_bin: str | Path = default_ocr_bin(base_home)
    raw_timeout: float = DEFAULT_TIMEOUT_SECONDS
    raw_workers: int = DEFAULT_MAX_WORKERS
    raw_ua: str = DEFAULT_IPHONE_UA

    # Layer 2: TOML config file (top-level keys or optional [xhskit] section)
    if eff_cfg_path.is_file():
        data = tomllib.loads(eff_cfg_path.read_text(encoding="utf-8"))
        section: dict[str, Any] = {}
        if isinstance(data.get("xhskit"), dict):
            section.update(data["xhskit"])
        for k, v in data.items():
            if k != "xhskit" and not isinstance(v, dict):
                section[k] = v

        if section.get("archive_dir"):
            raw_archive = str(section["archive_dir"])
        if section.get("collection_name"):
            raw_collection = str(section["collection_name"]).strip() or raw_collection
        if "refresh_wxkit_index" in section:
            raw_refresh = _parse_bool(section["refresh_wxkit_index"], raw_refresh)
        if section.get("ocr_bin"):
            raw_ocr_bin = str(section["ocr_bin"])
        if "timeout_seconds" in section:
            raw_timeout = _parse_float(section["timeout_seconds"], raw_timeout)
        if "max_workers" in section:
            raw_workers = _parse_int(section["max_workers"], raw_workers)
        if section.get("user_agent"):
            raw_ua = str(section["user_agent"]).strip() or raw_ua

    # Layer 3: XHSKIT_* environment overrides
    if env_map.get("XHSKIT_ARCHIVE_DIR", "").strip():
        raw_archive = env_map["XHSKIT_ARCHIVE_DIR"].strip()
    if env_map.get("XHSKIT_COLLECTION_NAME", "").strip():
        raw_collection = env_map["XHSKIT_COLLECTION_NAME"].strip()
    if env_map.get("XHSKIT_REFRESH_WXKIT_INDEX", "").strip():
        raw_refresh = _parse_bool(env_map["XHSKIT_REFRESH_WXKIT_INDEX"], raw_refresh)
    if env_map.get("XHSKIT_OCR_BIN", "").strip():
        raw_ocr_bin = env_map["XHSKIT_OCR_BIN"].strip()
    if env_map.get("XHSKIT_TIMEOUT", "").strip():
        raw_timeout = _parse_float(env_map["XHSKIT_TIMEOUT"], raw_timeout)
    if env_map.get("XHSKIT_MAX_WORKERS", "").strip():
        raw_workers = _parse_int(env_map["XHSKIT_MAX_WORKERS"], raw_workers)
    if env_map.get("XHSKIT_USER_AGENT", "").strip():
        raw_ua = env_map["XHSKIT_USER_AGENT"].strip()

    # Layer 4: Explicit CLI / caller arguments
    if archive_dir is not None:
        raw_archive = archive_dir
    if collection_name is not None and collection_name.strip():
        raw_collection = collection_name.strip()
    if refresh_wxkit_index is not None:
        raw_refresh = bool(refresh_wxkit_index)
    if ocr_bin is not None:
        raw_ocr_bin = ocr_bin
    if timeout_seconds is not None and timeout_seconds > 0:
        raw_timeout = float(timeout_seconds)
    if max_workers is not None and max_workers > 0:
        raw_workers = int(max_workers)
    if user_agent is not None and user_agent.strip():
        raw_ua = user_agent.strip()

    return XhsConfig(
        archive_dir=Path(raw_archive).expanduser(),
        collection_name=raw_collection,
        refresh_wxkit_index=raw_refresh,
        ocr_bin=Path(raw_ocr_bin).expanduser(),
        timeout_seconds=raw_timeout,
        max_workers=raw_workers,
        user_agent=raw_ua,
        config_path=eff_cfg_path,
        home_dir=base_home,
    )


def render_starter_config_toml(
    *,
    archive_dir: str = "~/.local/share/xhskit",
    collection_name: str = DEFAULT_COLLECTION_NAME,
    refresh_wxkit_index: bool = False,
) -> str:
    """Render clean starter `~/.config/xhskit/config.toml` content."""
    escaped_archive = json.dumps(archive_dir, ensure_ascii=False)
    escaped_collection = json.dumps(collection_name, ensure_ascii=False)
    refresh_literal = "true" if refresh_wxkit_index else "false"
    return "\n".join(
        [
            "# xhskit configuration (~/.config/xhskit/config.toml)",
            "# Precedence: CLI flags > XHSKIT_* environment variables > config.toml > defaults.",
            "",
            "# Root directory storing `content/<collection_name>/<YYYY-MM-DD>-<title>.md`.",
            "# Point this to the same `archive_dir` as `wxkit` (e.g. ~/.local/share/wxkit or an Obsidian vault)",
            "# and set `refresh_wxkit_index = true` for unified WeChat + Xiaohongshu full-text search.",
            f"archive_dir = {escaped_archive}",
            f"collection_name = {escaped_collection}",
            f"refresh_wxkit_index = {refresh_literal}",
            "",
            "# Optional custom path to compiled macOS Apple Vision OCR helper (`XHSKIT_OCR_BIN`).",
            '# ocr_bin = "~/.local/share/xhskit/bin/xhs-vision-ocr"',
            "",
            "# Network and concurrency settings",
            f"timeout_seconds = {DEFAULT_TIMEOUT_SECONDS}",
            f"max_workers = {DEFAULT_MAX_WORKERS}",
            "",
        ]
    )


def write_starter_config(
    config_path: Path,
    *,
    archive_dir: str | Path | None = None,
    collection_name: str = DEFAULT_COLLECTION_NAME,
    refresh_wxkit_index: bool = False,
    overwrite: bool = False,
) -> tuple[Path, bool]:
    """Create or update `config.toml` with restrictive user-only permissions (`0600`).

    Returns `(resolved_config_path, created_or_updated)`.
    """
    target = config_path.expanduser()
    if target.exists() and not overwrite:
        return target, False

    target.parent.mkdir(parents=True, exist_ok=True)
    archive_display = str(archive_dir) if archive_dir is not None else "~/.local/share/xhskit"
    content = render_starter_config_toml(
        archive_dir=archive_display,
        collection_name=collection_name,
        refresh_wxkit_index=refresh_wxkit_index,
    )
    tmp_path = target.parent / f".{target.name}.tmp"
    tmp_path.write_text(content, encoding="utf-8")
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    tmp_path.replace(target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target, True
