"""Xiaohongshu short-link resolver, __INITIAL_STATE__ parser, and fault-tolerant image downloader.

Strict anti-bot boundary: uses normal public HTTP GET with the share URL's own `xsec_token`.
Never attempts to solve, bypass, or defeat any CAPTCHA or risk-control challenge.
"""

from __future__ import annotations

import concurrent.futures
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from xhskit.config import DEFAULT_IPHONE_UA

CN_TZ = timezone(timedelta(hours=8))

XHS_HOSTS = ("xhslink.com", "xhslink.cn", "xiaohongshu.com", "rednote.com")
URL_CANDIDATE_RE = re.compile(r"https?://[^\s\u3000\"'<>，。！？；：、）】》」』]+", re.IGNORECASE)
NOTE_ID_PATH_RE = re.compile(
    r"/(?:(?:discovery/item|explore|item)|user/profile/[^/?#]+)/([0-9a-fA-F]{16,32})(?=[/?#]|$)"
)
JS_STR_OR_UNDEFINED_RE = re.compile(r'"(?:\\.|[^"\\])*"|\bundefined\b')

CHALLENGE_TEXT_RE = re.compile(
    r"安全限制|访问频繁|请完成验证|滑动验证|旋转图片|验证码|异常访问",
    re.IGNORECASE,
)
UNAVAILABLE_TEXT_RE = re.compile(
    r"当前笔记暂时无法浏览|笔记暂时无法浏览|暂时无法浏览|链接已失效|登录后查看",
    re.IGNORECASE,
)
DELETED_TEXT_RE = re.compile(r"笔记不存在|内容不存在|已被删除|作者已删除", re.IGNORECASE)


class XhsError(RuntimeError):
    """Structured Xiaohongshu fetch/parse error with machine-readable `error_code`."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        url: str = "",
        resolved_url: str = "",
        hint: str = "",
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.url = url
        self.resolved_url = resolved_url
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "error_code": self.error_code,
            "message": self.message,
        }
        if self.url:
            payload["url"] = self.url
        if self.resolved_url:
            payload["resolved_url"] = self.resolved_url
        if self.hint:
            payload["hint"] = self.hint
        return payload


@dataclass(frozen=True)
class NoteMetadata:
    note_id: str
    title: str
    author: str
    date: str
    desc: str
    note_type: str
    image_urls: list[str]
    input_url: str
    resolved_url: str
    canonical_url: str
    video_url: str | None = None


@dataclass(frozen=True)
class DownloadedSlide:
    index: int
    source_url: str
    local_path: Path | None
    ext: str
    ok: bool = True
    error: str | None = None


def is_xhs_host(hostname: str | None) -> bool:
    host = (hostname or "").lower().strip(".")
    if not host:
        return False
    return any(host == suffix or host.endswith("." + suffix) for suffix in XHS_HOSTS)


def extract_xhs_urls(raw_text: str) -> list[str]:
    """Extract all supported Xiaohongshu / REDnote URLs (`xhslink.com`, `xhslink.cn`, `xiaohongshu.com`, `rednote.com`)."""
    out: list[str] = []
    for match in URL_CANDIDATE_RE.finditer(raw_text or ""):
        cand = match.group(0).rstrip(".,;:!?)]}'\"，。！？；：、）】》」』")
        parsed = urllib.parse.urlparse(cand)
        if parsed.scheme in {"http", "https"} and is_xhs_host(parsed.hostname):
            out.append(cand)
    return out


def extract_xhs_url(raw_text: str) -> str:
    """Extract the first supported Xiaohongshu / REDnote URL from a share snippet or URL."""
    text = (raw_text or "").strip()
    if not text:
        raise XhsError(
            "invalid_url",
            "Empty URL input.",
            hint="Pass a xiaohongshu.com, rednote.com, xhslink.com, or xhslink.cn share link.",
        )

    matches = extract_xhs_urls(text)
    if matches:
        return matches[0]

    raise XhsError(
        "invalid_url",
        f"No Xiaohongshu/REDnote URL found in input: {text[:120]}",
        url=text[:200],
        hint="Pass a valid share link (xhslink.com, xhslink.cn, xiaohongshu.com, or rednote.com).",
    )


def extract_note_id_from_url(url: str) -> str:
    """Extract hex `note_id` from `/discovery/item/<id>`, `/explore/<id>`, `/user/profile/<uid>/<id>`, or `redirectPath`."""
    if not url:
        return ""
    m = NOTE_ID_PATH_RE.search(url)
    if m:
        return m.group(1)
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    for key in ("noteId", "note_id", "redirectPath"):
        for val in qs.get(key, []):
            decoded = urllib.parse.unquote(val)
            m2 = NOTE_ID_PATH_RE.search(decoded)
            if m2:
                return m2.group(1)
            if re.fullmatch(r"[0-9a-fA-F]{16,32}", decoded):
                return decoded
    return ""


def _has_xsec_token(url: str) -> bool:
    if not url:
        return False
    qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    return bool(qs.get("xsec_token", [""])[0].strip())


def _format_publish_date(ms_value: Any) -> str:
    """Format publish date consistently in `Asia/Shanghai` (UTC+8, matching `wxkit`)."""
    if ms_value is not None and not isinstance(ms_value, bool):
        try:
            ts = float(ms_value)
            if ts > 1e11:
                ts /= 1000.0
            if ts > 0:
                return datetime.fromtimestamp(ts, tz=CN_TZ).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OSError):
            pass
    return datetime.now(tz=CN_TZ).strftime("%Y-%m-%d")


def _normalize_image_url(raw_url: str) -> str:
    u = (raw_url or "").replace("\\u002F", "/").replace("\\/", "/").strip()
    if not u:
        return ""
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("http://"):
        return "https://" + u[len("http://") :]
    return u


def _normalize_stream_url(raw_url: str) -> str:
    u = (raw_url or "").replace("\\u002F", "/").replace("\\/", "/").strip()
    if not u:
        return ""
    if u.startswith("//"):
        return "https:" + u
    if u.startswith(("http://", "https://")):
        return u
    return ""


def _extract_video_stream_url(video_obj: Any) -> str | None:
    """Extract primary video stream URL from `note.video` metadata without downloading the stream."""
    if not isinstance(video_obj, dict) or not video_obj:
        return None

    media = video_obj.get("media")
    if isinstance(media, dict):
        stream = media.get("stream")
        if isinstance(stream, dict):
            for codec in ("h264", "h265", "av1", "h266"):
                entries = stream.get(codec)
                if not isinstance(entries, list):
                    continue
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    for key in ("masterUrl", "url", "streamUrl"):
                        norm = _normalize_stream_url(str(entry.get(key) or ""))
                        if norm:
                            return norm
                    backups = entry.get("backupUrls")
                    if isinstance(backups, list):
                        for b in backups:
                            norm = _normalize_stream_url(str(b or ""))
                            if norm:
                                return norm

        inner_video = media.get("video")
        if isinstance(inner_video, dict):
            for key in ("masterUrl", "url", "playUrl", "streamUrl"):
                norm = _normalize_stream_url(str(inner_video.get(key) or ""))
                if norm:
                    return norm

        for key in ("masterUrl", "url", "playUrl", "streamUrl"):
            norm = _normalize_stream_url(str(media.get(key) or ""))
            if norm:
                return norm

    for key in ("masterUrl", "url", "playUrl", "streamUrl", "h264Url"):
        norm = _normalize_stream_url(str(video_obj.get(key) or ""))
        if norm:
            return norm

    return None


def _extract_single_image_dict_url(img: Any) -> str:
    if not isinstance(img, dict):
        return ""
    cand = img.get("urlDefault") or img.get("url") or img.get("urlPre") or img.get("coverUrl") or ""
    if not cand and isinstance(img.get("infoList"), list):
        for info in img["infoList"]:
            if isinstance(info, dict) and info.get("url"):
                cand = info["url"]
                if info.get("imageScene") in {"WB_DFT", "CRD_WM_WEBP"}:
                    break
    norm = _normalize_image_url(str(cand))
    return norm if norm.startswith(("http://", "https://")) else ""


def _extract_initial_state_json(html: str) -> dict[str, Any] | None:
    """Extract and parse `window.__INITIAL_STATE__ = {...}</script>` safely."""
    m = re.search(r"window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*;?\s*</script>", html, re.S)
    if not m:
        return None
    raw_js = m.group(1)
    safe_json = JS_STR_OR_UNDEFINED_RE.sub(
        lambda tok: "null" if tok.group(0) == "undefined" else tok.group(0),
        raw_js,
    )
    try:
        parsed = json.loads(safe_json)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _extract_note_dict_from_state(state: dict[str, Any], hint_note_id: str = "") -> dict[str, Any] | None:
    """Support both mobile SSR (`noteData.data.noteData`) and desktop SSR (`note.noteDetailMap`)."""
    # 1. Mobile SSR structure: state.noteData.data.noteData
    nd_outer = state.get("noteData")
    if isinstance(nd_outer, dict):
        nd_mid = nd_outer.get("data")
        if isinstance(nd_mid, dict):
            nd = nd_mid.get("noteData")
            if isinstance(nd, dict) and nd:
                return nd

    # 2. Desktop SSR structure: state.note.noteDetailMap[<noteId>].note
    note_section = state.get("note")
    if isinstance(note_section, dict):
        detail_map = note_section.get("noteDetailMap")
        if isinstance(detail_map, dict) and detail_map:
            if hint_note_id and isinstance(detail_map.get(hint_note_id), dict):
                cand = detail_map[hint_note_id].get("note")
                if isinstance(cand, dict) and cand:
                    return cand
            for entry in detail_map.values():
                if isinstance(entry, dict) and isinstance(entry.get("note"), dict) and entry["note"]:
                    return entry["note"]

    return None


def _derive_fallback_title(desc: str, note_id: str) -> str:
    cleaned = re.sub(r"#[^#\r\n]+\[话题\]#", "", desc or "")
    cleaned = re.sub(r"#\S+", "", cleaned).strip()
    for line in cleaned.splitlines():
        s = line.strip()
        if s:
            return s[:42].rstrip() + ("…" if len(s) > 42 else "")
    suffix = note_id[:8] if note_id else "unknown"
    return f"小红书笔记-{suffix}"


def _classify_failure(
    *,
    input_url: str,
    resolved_url: str,
    status_code: int,
    html: str,
    state: dict[str, Any] | None,
) -> XhsError:
    parsed_res = urllib.parse.urlparse(resolved_url or input_url)
    path_lower = (parsed_res.path or "").lower()
    query_lower = (parsed_res.query or "").lower()

    # 1. Explicit anti-bot / CAPTCHA / slider gate — NEVER bypass.
    if (
        status_code in {461, 471}
        or "captcha" in path_lower
        or "verifyuuid" in query_lower
        or "verifytype" in query_lower
        or CHALLENGE_TEXT_RE.search(html)
    ):
        return XhsError(
            "challenge_blocked",
            "Blocked by Xiaohongshu anti-bot / CAPTCHA verification gate; refusing to bypass.",
            url=input_url,
            resolved_url=resolved_url,
            hint="Wait before retrying or copy a fresh share link directly from the Xiaohongshu app.",
        )

    # 2. Explicit note deleted
    if DELETED_TEXT_RE.search(html):
        return XhsError(
            "not_found",
            "The Xiaohongshu note does not exist or has been deleted by its author.",
            url=input_url,
            resolved_url=resolved_url,
        )

    # 3. Expired / missing xsec_token, redirect to /404, /explore homepage, bare profile, or login wall
    had_token = _has_xsec_token(input_url) or _has_xsec_token(resolved_url)
    stripped_profile_note = (
        bool(extract_note_id_from_url(input_url))
        and not extract_note_id_from_url(resolved_url)
        and re.fullmatch(r"/user/profile/[^/]+/?", path_lower) is not None
    )
    redirected_away = (
        path_lower in {"/404", "/explore", "/explore/", "/login", "/website-login/error"}
        or path_lower.startswith("/404/")
        or stripped_profile_note
    )
    if redirected_away or UNAVAILABLE_TEXT_RE.search(html) or not had_token:
        reason = (
            "Share link is missing `xsec_token`."
            if not had_token
            else "Share link `xsec_token` has expired or requires login."
        )
        return XhsError(
            "token_expired",
            f"Cannot access Xiaohongshu note: {reason}",
            url=input_url,
            resolved_url=resolved_url,
            hint="Copy a fresh share link (xhslink.com, xhslink.cn, xiaohongshu.com, or rednote.com with xsec_token) and fetch promptly.",
        )

    # 4. Inspect state error hints if any
    if isinstance(state, dict):
        nd_outer = state.get("noteData")
        if isinstance(nd_outer, dict) and nd_outer.get("data", {}).get("noteData") in ({}, None):
            return XhsError(
                "token_expired",
                "Xiaohongshu returned an empty `noteData` payload (`xsec_token` expired or note restricted).",
                url=input_url,
                resolved_url=resolved_url,
                hint="Generate a fresh share link from Xiaohongshu with a valid `xsec_token`.",
            )

    return XhsError(
        "parse_error",
        "Unable to parse `window.__INITIAL_STATE__` note payload from Xiaohongshu page.",
        url=input_url,
        resolved_url=resolved_url,
    )


def parse_note_html(
    html: str,
    *,
    input_url: str,
    resolved_url: str = "",
    status_code: int = 200,
) -> NoteMetadata:
    """Parse Xiaohongshu note HTML into `NoteMetadata` or raise structured `XhsError`."""
    eff_resolved = resolved_url or input_url
    parsed_res = urllib.parse.urlparse(eff_resolved)
    path_lower = (parsed_res.path or "").lower()
    query_lower = (parsed_res.query or "").lower()

    # Immediate check if redirected straight to CAPTCHA
    if "captcha" in path_lower or "verifyuuid" in query_lower or status_code in {461, 471}:
        raise _classify_failure(
            input_url=input_url,
            resolved_url=eff_resolved,
            status_code=status_code,
            html=html,
            state=None,
        )

    hint_id = extract_note_id_from_url(eff_resolved) or extract_note_id_from_url(input_url)
    state = _extract_initial_state_json(html)
    note_dict = _extract_note_dict_from_state(state, hint_note_id=hint_id) if state else None

    if not note_dict:
        raise _classify_failure(
            input_url=input_url,
            resolved_url=eff_resolved,
            status_code=status_code,
            html=html,
            state=state,
        )

    note_id = str(note_dict.get("noteId") or note_dict.get("id") or hint_id or "").strip()
    desc = str(note_dict.get("desc") or "").strip()
    raw_title = str(note_dict.get("title") or "").strip()

    images: list[str] = []
    raw_image_list = note_dict.get("imageList")
    if isinstance(raw_image_list, list):
        for img in raw_image_list:
            norm = _extract_single_image_dict_url(img)
            if norm:
                images.append(norm)

    video_obj = note_dict.get("video")
    has_video = isinstance(video_obj, dict) and bool(video_obj)
    video_url = _extract_video_stream_url(video_obj)

    if not images:
        cover_url = _extract_single_image_dict_url(note_dict.get("cover"))
        if not cover_url and isinstance(video_obj, dict):
            cover_url = _extract_single_image_dict_url(video_obj.get("image")) or _extract_single_image_dict_url(
                video_obj.get("cover")
            )
        if cover_url:
            images.append(cover_url)

    raw_type = str(note_dict.get("type") or "").strip().lower()
    is_video = raw_type in {"video", "vnote"} or has_video or bool(video_url)
    if not raw_title and not desc and not images and not is_video:
        raise _classify_failure(
            input_url=input_url,
            resolved_url=eff_resolved,
            status_code=status_code,
            html=html,
            state=state,
        )

    user_info = note_dict.get("user") if isinstance(note_dict.get("user"), dict) else {}
    author = (
        str(
            user_info.get("nickName")
            or user_info.get("nickname")
            or user_info.get("name")
            or "未知作者"
        ).strip()
        or "未知作者"
    )
    title = raw_title or _derive_fallback_title(desc, note_id)
    date_str = _format_publish_date(note_dict.get("time") or note_dict.get("lastUpdateTime"))
    note_type = "video" if is_video else (raw_type or "normal")
    canonical_url = (
        f"https://www.xiaohongshu.com/discovery/item/{note_id}"
        if note_id
        else urllib.parse.urlunparse((parsed_res.scheme or "https", parsed_res.netloc, parsed_res.path, "", "", ""))
    )

    return NoteMetadata(
        note_id=note_id or "unknown",
        title=title,
        author=author,
        date=date_str,
        desc=desc,
        note_type=note_type,
        image_urls=images,
        input_url=input_url,
        resolved_url=eff_resolved,
        canonical_url=canonical_url,
        video_url=video_url,
    )


class _RedirectRecorder(urllib.request.HTTPRedirectHandler):
    def __init__(self) -> None:
        super().__init__()
        self.visited_urls: list[str] = []

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        self.visited_urls.append(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_note_metadata(
    url_or_text: str,
    *,
    timeout: float = 20.0,
    user_agent: str = DEFAULT_IPHONE_UA,
    http_get: Callable[[str, float, str], tuple[int, str, str]] | None = None,
) -> NoteMetadata:
    """Resolve short link (`xhslink.com` / `xhslink.cn`) and parse Xiaohongshu note metadata."""
    input_url = extract_xhs_url(url_or_text)

    if http_get is not None:
        status_code, final_url, html = http_get(input_url, timeout, user_agent)
        return parse_note_html(
            html,
            input_url=input_url,
            resolved_url=final_url or input_url,
            status_code=status_code,
        )

    recorder = _RedirectRecorder()
    opener = urllib.request.build_opener(recorder)
    req = urllib.request.Request(
        input_url,
        headers={
            "User-Agent": user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh-Hans;q=0.9,en;q=0.8",
        },
    )

    try:
        with opener.open(req, timeout=timeout) as resp:
            status_code = int(getattr(resp, "status", 200) or 200)
            final_url = str(resp.geturl() or (recorder.visited_urls[-1] if recorder.visited_urls else input_url))
            raw_bytes = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
            html = raw_bytes.decode(charset, errors="replace")
    except urllib.error.HTTPError as exc:
        status_code = int(exc.code)
        final_url = str(exc.geturl() or (recorder.visited_urls[-1] if recorder.visited_urls else input_url))
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            err_body = ""
        if status_code in {403, 461, 471, 429} or CHALLENGE_TEXT_RE.search(err_body):
            raise XhsError(
                "challenge_blocked",
                f"Xiaohongshu returned HTTP {status_code} anti-bot / risk-control response; refusing to bypass.",
                url=input_url,
                resolved_url=final_url,
                hint="Wait before retrying or generate a fresh share link from Xiaohongshu.",
            ) from exc
        if status_code == 404:
            raise XhsError(
                "token_expired" if not _has_xsec_token(final_url) else "not_found",
                f"Xiaohongshu returned HTTP 404 for {final_url}.",
                url=input_url,
                resolved_url=final_url,
                hint="Copy a fresh share link carrying a valid `xsec_token`.",
            ) from exc
        raise XhsError(
            "network_error",
            f"HTTP {status_code} while fetching Xiaohongshu note: {exc.reason}",
            url=input_url,
            resolved_url=final_url,
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise XhsError(
            "network_error",
            f"Network error while fetching Xiaohongshu note: {exc}",
            url=input_url,
            resolved_url=recorder.visited_urls[-1] if recorder.visited_urls else "",
        ) from exc

    return parse_note_html(
        html,
        input_url=input_url,
        resolved_url=final_url,
        status_code=status_code,
    )


def _detect_image_extension(data: bytes, content_type: str = "", url: str = "") -> str:
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12] in {b"heic", b"heix", b"mif1", b"msf1"}:
        return ".heic"

    ct = (content_type or "").split(";", 1)[0].strip().lower()
    ct_map = {
        "image/webp": ".webp",
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/gif": ".gif",
        "image/heic": ".heic",
        "image/heif": ".heic",
    }
    if ct in ct_map:
        return ct_map[ct]

    path_ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
    if path_ext in {".webp", ".jpg", ".jpeg", ".png", ".gif", ".heic"}:
        return ".jpg" if path_ext == ".jpeg" else path_ext
    return ".webp"


def _default_image_getter(url: str, timeout: float, user_agent: str) -> tuple[bytes, str]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent,
            "Referer": "https://www.xiaohongshu.com/",
            "Accept": "image/webp,image/apng,image/*,*/*;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        content_type = str(resp.headers.get("Content-Type") or "")
        return resp.read(), content_type


def _cleanup_empty_asset_dir(dest_dir: Path) -> None:
    try:
        if dest_dir.is_dir() and not any(dest_dir.iterdir()):
            dest_dir.rmdir()
        parent = dest_dir.parent
        if parent.name == "_assets" and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        pass


def download_note_images(
    image_urls: Sequence[str],
    dest_dir: Path,
    *,
    timeout: float = 20.0,
    max_workers: int = 6,
    user_agent: str = DEFAULT_IPHONE_UA,
    image_getter: Callable[[str, float, str], tuple[bytes, str]] | None = None,
) -> list[DownloadedSlide]:
    """Download note images concurrently with per-image fault tolerance and zero orphaned `_assets/` dirs."""
    if not image_urls:
        return []
    getter = image_getter or _default_image_getter
    workers = max(1, min(int(max_workers), len(image_urls)))
    pad = max(2, len(str(len(image_urls))))

    def _fetch_one(idx_and_url: tuple[int, str]) -> DownloadedSlide:
        idx, img_url = idx_and_url
        try:
            raw_bytes, content_type = getter(img_url, timeout, user_agent)
            if not raw_bytes:
                raise ValueError("Empty image response")
            ext = _detect_image_extension(raw_bytes, content_type=content_type, url=img_url)
            dest_dir.mkdir(parents=True, exist_ok=True)
            out_path = dest_dir / f"slide_{idx:0{pad}d}{ext}"
            tmp_path = dest_dir / f".slide_{idx:0{pad}d}{ext}.tmp"
            try:
                tmp_path.write_bytes(raw_bytes)
                tmp_path.replace(out_path)
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
            return DownloadedSlide(
                index=idx,
                source_url=img_url,
                local_path=out_path,
                ext=ext,
                ok=True,
                error=None,
            )
        except Exception as exc:
            return DownloadedSlide(
                index=idx,
                source_url=img_url,
                local_path=None,
                ext="",
                ok=False,
                error=str(exc),
            )

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        slides = list(pool.map(_fetch_one, enumerate(image_urls, start=1)))
    slides.sort(key=lambda s: s.index)
    _cleanup_empty_asset_dir(dest_dir)
    return slides
