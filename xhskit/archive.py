"""Safe archive writer (`content/<collection_name>/`) and aligned `wxkit index` hook."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Mapping

from xhskit.config import read_wxkit_config_archive_dir
from xhskit.formatter import sanitize_filename_title


def _file_matches_note_id(md_path: Path, note_id: str) -> bool:
    if not note_id or note_id == "unknown" or not md_path.is_file():
        return False
    try:
        head = md_path.read_text(encoding="utf-8", errors="replace")[:4096]
    except OSError:
        return False
    return (
        f'note_id: "{note_id}"' in head
        or f"note_id: {note_id}" in head
        or f"/item/{note_id}" in head
        or f"/explore/{note_id}" in head
        or f"/{note_id}" in head
        or f"_assets/{note_id}/" in head
    )


def find_existing_note_markdown(collection_dir: Path, note_id: str) -> Path | None:
    """Return an existing `.md` file in `collection_dir` that already archives `note_id`, if any."""
    if not note_id or note_id == "unknown" or not collection_dir.is_dir():
        return None
    for md_path in sorted(collection_dir.glob("*.md")):
        if _file_matches_note_id(md_path, note_id):
            return md_path
    return None


def resolve_save_markdown_path(
    collection_dir: Path,
    *,
    date_str: str,
    title: str,
    note_id: str,
) -> Path:
    """Compute `<YYYY-MM-DD>-<sanitized_title>.md`, disambiguating collisions with unrelated notes."""
    safe_title = sanitize_filename_title(title)
    candidate = collection_dir / f"{date_str}-{safe_title}.md"
    if not candidate.exists() or _file_matches_note_id(candidate, note_id):
        return candidate

    short_id = (note_id or "note")[:8]
    disambiguated = collection_dir / f"{date_str}-{safe_title}-{short_id}.md"
    if not disambiguated.exists() or _file_matches_note_id(disambiguated, note_id):
        return disambiguated

    counter = 2
    while True:
        alt = collection_dir / f"{date_str}-{safe_title}-{short_id}-{counter}.md"
        if not alt.exists():
            return alt
        counter += 1


def find_wxkit_binary(home: Path | None = None) -> str | None:
    found = shutil.which("wxkit")
    if found:
        return found
    base_home = (home if home is not None else Path.home()).expanduser()
    local_cand = base_home / ".local" / "bin" / "wxkit"
    if local_cand.is_file() and os.access(local_cand, os.X_OK):
        return str(local_cand)
    return None


def inspect_wxkit_archive_dir(
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    wxkit_bin: str | None = None,
    runner: Any = subprocess.run,
) -> dict[str, Any]:
    """Resolve `wxkit`'s effective `archive_dir` via config/env first, `wxkit doctor --json`, then safe fallback."""
    base_home = (home if home is not None else Path.home()).expanduser()
    cfg_arch, wx_cfg_path = read_wxkit_config_archive_dir(home=base_home, env=env)
    if cfg_arch is not None:
        env_map = os.environ if env is None else env
        src = "env:WXKIT_ARCHIVE_DIR" if env_map.get("WXKIT_ARCHIVE_DIR", "").strip() else f"config:{wx_cfg_path}"
        return {
            "found": True,
            "archive_dir": cfg_arch.expanduser().resolve(),
            "source": src,
        }

    if wx_cfg_path is not None:
        # `~/.config/wxkit/config.toml` exists without an explicit `archive_dir` key -> wxkit's built-in default
        return {
            "found": True,
            "archive_dir": (base_home / ".local" / "share" / "wxkit").resolve(),
            "source": f"config_default:{wx_cfg_path}",
        }

    if wxkit_bin:
        try:
            proc = runner(
                [wxkit_bin, "doctor", "--json"],
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
            )
            if getattr(proc, "returncode", 1) == 0:
                payload = json.loads((getattr(proc, "stdout", "") or "{}").strip() or "{}")
                if isinstance(payload, dict):
                    checks = payload.get("checks") if isinstance(payload.get("checks"), dict) else {}
                    arch_chk = checks.get("archive") if isinstance(checks.get("archive"), dict) else {}
                    cfg_chk = checks.get("config") if isinstance(checks.get("config"), dict) else {}
                    resolved_cfg = cfg_chk.get("resolved") if isinstance(cfg_chk.get("resolved"), dict) else {}
                    raw_dir = arch_chk.get("archive_dir") or resolved_cfg.get("archive_dir")
                    if isinstance(raw_dir, str) and raw_dir.strip():
                        return {
                            "found": True,
                            "archive_dir": Path(raw_dir.strip()).expanduser().resolve(),
                            "source": "wxkit_doctor",
                        }
        except Exception:
            pass

        return {
            "found": True,
            "archive_dir": (base_home / ".local" / "share" / "wxkit").resolve(),
            "source": "wxkit_default",
        }

    return {
        "found": False,
        "archive_dir": None,
        "source": "unavailable",
    }


def refresh_wxkit_fts_index(
    *,
    xhskit_archive_dir: Path | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    wxkit_bin: str | None = None,
    runner: Any = subprocess.run,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Verify `archive_dir` alignment and run `wxkit index --json` to update `data/wxkit_fts.db`."""
    binary = wxkit_bin if wxkit_bin is not None else find_wxkit_binary(home=home)
    if not binary:
        return {"attempted": False, "ok": False, "reason": "wxkit_not_in_path"}

    wxkit_dir_str: str | None = None
    if xhskit_archive_dir is not None:
        resolved_xhs = xhskit_archive_dir.expanduser().resolve()
        wx_info = inspect_wxkit_archive_dir(
            home=home,
            env=env,
            wxkit_bin=binary,
            runner=runner,
        )
        wx_dir: Path | None = wx_info.get("archive_dir")
        if wx_dir is not None:
            wxkit_dir_str = str(wx_dir)
            if wx_dir != resolved_xhs:
                return {
                    "attempted": False,
                    "ok": False,
                    "reason": "archive_dir_mismatch",
                    "xhskit_archive_dir": str(resolved_xhs),
                    "wxkit_archive_dir": wxkit_dir_str,
                    "source": wx_info.get("source"),
                    "hint": (
                        "Align `archive_dir` in `~/.config/xhskit/config.toml` with `wxkit` "
                        "(or run `xhskit init --share-wxkit --force`)."
                    ),
                }

    try:
        proc = runner(
            [binary, "index", "--json"],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except Exception as exc:
        return {"attempted": True, "ok": False, "reason": f"exception:{exc}"}

    rc = getattr(proc, "returncode", 1)
    result: dict[str, Any] = {
        "attempted": True,
        "ok": rc == 0,
        "returncode": rc,
    }
    if wxkit_dir_str is not None:
        result["wxkit_archive_dir"] = wxkit_dir_str
    return result
