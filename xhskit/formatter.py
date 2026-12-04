"""Structured Markdown renderer for Xiaohongshu notes, video metadata, hashtags, and slide OCR."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Sequence

from xhskit.fetcher import CN_TZ, NoteMetadata
from xhskit.ocr import LONG_CARD_OCR_MIN_CHARS, count_non_ws_chars

PRIMARY_SLIDES_DESC_MAX_CHARS = 80
PRIMARY_SLIDES_OCR_MIN_CHARS = 120

_BRACKET_TOPIC_RE = re.compile(r"#([^#\r\n]+?)\[话题\]#")
_PAIRED_HASH_RE = re.compile(r"(?<![A-Za-z0-9_/])#([^#\s\r\n]+)#")
_SINGLE_HASH_RE = re.compile(
    r"(?<![A-Za-z0-9_/#])#([^\s#，。！？；：、（）【】《》“”‘’\"',.;:!?\)\]\}]+)"
)


@dataclass(frozen=True)
class SlideContent:
    index: int
    image_ref: str
    ocr_text: str = ""
    ocr_chars: int = 0
    is_long_card: bool = False
    download_ok: bool = True
    download_error: str | None = None
    ocr_ok: bool = True
    ocr_error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "index": self.index,
            "image_ref": self.image_ref,
            "ocr_chars": self.ocr_chars,
            "is_long_card": self.is_long_card,
            "ocr_text": self.ocr_text,
            "download_ok": self.download_ok,
            "ocr_ok": self.ocr_ok,
        }
        if self.download_error is not None:
            payload["download_error"] = self.download_error
        if self.ocr_error is not None:
            payload["ocr_error"] = self.ocr_error
        return payload


@dataclass(frozen=True)
class RenderedNote:
    markdown: str
    primary_content: str
    desc_body_chars: int
    ocr_chars: int
    image_count: int
    slides: list[SlideContent]
    note_type: str = "normal"
    tags: list[str] = field(default_factory=list)


def extract_hashtags(desc: str) -> list[str]:
    """Extract deduplicated hashtags from Xiaohongshu `#话题[话题]#`, `#话题#`, and `#hashtag` tokens."""
    text = desc or ""
    if not text:
        return []

    found_with_pos: list[tuple[int, str]] = []
    masked = list(text)

    def _mask_span(start: int, end: int) -> None:
        for i in range(start, end):
            masked[i] = " "

    for m in _BRACKET_TOPIC_RE.finditer(text):
        tag = re.sub(r"\s+", " ", m.group(1)).strip()
        if tag:
            found_with_pos.append((m.start(), tag))
        _mask_span(m.start(), m.end())

    after_bracket = "".join(masked)
    for m in _PAIRED_HASH_RE.finditer(after_bracket):
        tag = m.group(1).strip()
        if tag:
            found_with_pos.append((m.start(), tag))
        _mask_span(m.start(), m.end())

    after_paired = "".join(masked)
    for m in _SINGLE_HASH_RE.finditer(after_paired):
        tag = m.group(1).strip()
        if tag:
            found_with_pos.append((m.start(), tag))

    found_with_pos.sort(key=lambda item: item[0])
    deduped: list[str] = []
    seen: set[str] = set()
    for _, tag in found_with_pos:
        if tag not in seen:
            seen.add(tag)
            deduped.append(tag)
    return deduped


def normalize_hashtags_for_markdown(desc: str) -> str:
    """Convert Xiaohongshu `#大模型[话题]#` / `#单细胞#` into Obsidian-friendly `#大模型` / `#单细胞`."""
    text = desc or ""
    if not text:
        return ""

    def _fmt_obs_tag(raw_tag: str) -> str:
        compact = re.sub(r"\s+", "_", raw_tag.strip())
        return f"#{compact}" if compact else ""

    # 1. `#大模型[话题]#` -> `#大模型` (inserting space when immediately followed by another `#`)
    text = re.sub(
        r"#([^#\r\n]+?)\[话题\]#(?=#)",
        lambda m: (_fmt_obs_tag(m.group(1)) + " ").lstrip() if _fmt_obs_tag(m.group(1)) else "",
        text,
    )
    text = _BRACKET_TOPIC_RE.sub(lambda m: _fmt_obs_tag(m.group(1)), text)

    # 2. Paired `#单细胞#` -> `#单细胞` (inserting space when immediately followed by another `#`)
    text = re.sub(r"(?<![A-Za-z0-9_/])#([^#\s\r\n]+)#(?=#)", r"#\1 ", text)
    text = _PAIRED_HASH_RE.sub(r"#\1", text)
    return text


def strip_hashtags_and_whitespace(desc: str) -> str:
    """Strip Xiaohongshu `#话题[话题]#` / `#hashtag` tags and all whitespace for length gating."""
    text = desc or ""
    text = _BRACKET_TOPIC_RE.sub("", text)
    text = _PAIRED_HASH_RE.sub("", text)
    text = _SINGLE_HASH_RE.sub("", text)
    return re.sub(r"\s+", "", text)


def classify_primary_content(desc: str, total_ocr_chars: int, *, note_type: str = "normal") -> str:
    """Set `slides` for image notes when caption (minus hashtags/whitespace) < 80 chars AND OCR >= 120 chars."""
    if note_type == "video":
        return "text"
    desc_chars = len(strip_hashtags_and_whitespace(desc))
    if desc_chars < PRIMARY_SLIDES_DESC_MAX_CHARS and total_ocr_chars >= PRIMARY_SLIDES_OCR_MIN_CHARS:
        return "slides"
    return "text"


def sanitize_filename_title(title: str, max_len: int = 60) -> str:
    """Sanitize note title for `<YYYY-MM-DD>-<sanitized_title>.md` without losing CJK readability."""
    s = re.sub(r"[\r\n\t]+", " ", (title or "").strip())
    s = s.replace(":", "：").replace("/", "／").replace("\\", "＼")
    s = re.sub(r'[*?"<>|\x00-\x1f]', "", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" .")
    if not s:
        s = "小红书笔记"
    if len(s) > max_len:
        s = s[:max_len].rstrip(" .")
    return s


def _yaml_quote(value: str) -> str:
    escaped = (value or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{escaped}"'


def _yaml_string_list(values: Sequence[str]) -> str:
    if not values:
        return "[]"
    return "[" + ", ".join(_yaml_quote(v) for v in values) + "]"


def build_slide_contents(
    image_refs: Sequence[str],
    ocr_texts: Sequence[str] | None = None,
    *,
    download_oks: Sequence[bool] | None = None,
    download_errors: Sequence[str | None] | None = None,
    ocr_oks: Sequence[bool] | None = None,
    ocr_errors: Sequence[str | None] | None = None,
) -> list[SlideContent]:
    slides: list[SlideContent] = []
    for idx, ref in enumerate(image_refs, start=1):
        raw_ocr = (ocr_texts[idx - 1] if ocr_texts and idx - 1 < len(ocr_texts) else "") or ""
        cleaned = raw_ocr.strip()
        chars = count_non_ws_chars(cleaned)
        dl_ok = bool(download_oks[idx - 1]) if download_oks and idx - 1 < len(download_oks) else True
        dl_err = download_errors[idx - 1] if download_errors and idx - 1 < len(download_errors) else None
        o_ok = bool(ocr_oks[idx - 1]) if ocr_oks and idx - 1 < len(ocr_oks) else True
        o_err = ocr_errors[idx - 1] if ocr_errors and idx - 1 < len(ocr_errors) else None
        slides.append(
            SlideContent(
                index=idx,
                image_ref=ref,
                ocr_text=cleaned,
                ocr_chars=chars,
                is_long_card=(chars >= LONG_CARD_OCR_MIN_CHARS),
                download_ok=dl_ok,
                download_error=dl_err,
                ocr_ok=o_ok,
                ocr_error=o_err,
            )
        )
    return slides


def render_note_markdown(
    note: NoteMetadata,
    slides: Sequence[SlideContent],
    *,
    collection_name: str = "小红书收藏",
    ocr_enabled: bool = True,
    fetched_at: str | None = None,
) -> RenderedNote:
    """Render structured YAML frontmatter + 2-section Markdown (Typora, Obsidian & Orca compatible)."""
    ts = fetched_at or datetime.now(tz=CN_TZ).isoformat(timespec="seconds")
    total_ocr_chars = sum(s.ocr_chars for s in slides)
    desc_clean_chars = len(strip_hashtags_and_whitespace(note.desc))
    note_type = (note.note_type or "normal").strip() or "normal"
    is_video = note_type == "video"
    primary = classify_primary_content(note.desc, total_ocr_chars, note_type=note_type)
    tags = extract_hashtags(note.desc)
    normalized_desc = normalize_hashtags_for_markdown(note.desc).strip()
    img_count = len(slides)

    lines: list[str] = [
        "---",
        f"title: {_yaml_quote(note.title)}",
        f"account: {_yaml_quote(collection_name)}",
        f"author: {_yaml_quote(note.author)}",
        f"date: {_yaml_quote(note.date)}",
        f"url: {_yaml_quote(note.canonical_url)}",
        f"note_id: {_yaml_quote(note.note_id)}",
        'source: "xiaohongshu"',
        f"note_type: {_yaml_quote(note_type)}",
        f"tags: {_yaml_string_list(tags)}",
        f"primary_content: {_yaml_quote(primary)}",
        f"image_count: {img_count}",
        f"ocr_chars: {total_ocr_chars}",
        f"fetched_at: {_yaml_quote(ts)}",
        "---",
        "",
        f"# {note.title}",
        "",
    ]

    ocr_summary = (
        f"Apple Vision OCR 提取共 {total_ocr_chars} 字" if ocr_enabled else "未启用 OCR"
    )
    if is_video:
        cover_note = f"封面图 {img_count} 张，{ocr_summary}" if img_count else "无封面图"
        lines.append(
            f"> 来源：小红书 `@{note.author}` ｜ 发布日期：{note.date} ｜ 类型：视频笔记（已归档封面与配文，视频未下载；{cover_note}）"
        )
    else:
        lines.append(
            f"> 来源：小红书 `@{note.author}` ｜ 发布日期：{note.date} ｜ 配图：{img_count} 张（{ocr_summary}）"
        )

    if primary == "slides":
        lines.append("")
        lines.append("> 提示：核心长文位于下方「配图与长图文字逐页提取」区。")

    lines.extend(
        [
            "",
            "## 1. 笔记配文正文",
            "",
            normalized_desc if normalized_desc else "（无正文配文）",
            "",
        ]
    )

    if is_video:
        lines.extend(
            [
                "## 2. 视频封面与文字提取",
                "",
                "> 说明：本篇为小红书视频笔记，已归档封面图与配文正文，视频文件本体未下载。",
                "",
            ]
        )
        if not slides:
            lines.append("（本篇视频笔记未提供封面图）")
            lines.append("")
        else:
            total = len(slides)
            for slide in slides:
                heading = "### 视频封面" if total == 1 else f"### 视频封面 {slide.index}/{total}"
                lines.append(heading)
                lines.append("")
                if slide.download_ok:
                    lines.append(f"![视频封面]({slide.image_ref})")
                else:
                    lines.append(f"（封面图下载失败：{slide.download_error or 'network error'}；[原始封面链接]({slide.image_ref})）")
                lines.append("")
                if ocr_enabled and slide.download_ok:
                    if not slide.ocr_ok and slide.ocr_error:
                        lines.append(f"（OCR 提取失败：{slide.ocr_error}）")
                    elif slide.ocr_text:
                        lines.append(slide.ocr_text)
                    else:
                        lines.append("（未识别到文字）")
                    lines.append("")
    else:
        lines.extend(
            [
                "## 2. 配图与长图文字逐页提取",
                "",
            ]
        )
        if not slides:
            lines.append("（本篇笔记无配图）")
            lines.append("")
        else:
            total = len(slides)
            for slide in slides:
                tag = "（长文卡片）" if slide.is_long_card else ""
                lines.append(f"### 图 {slide.index}/{total}{tag}")
                lines.append("")
                if slide.download_ok:
                    lines.append(f"![图 {slide.index}]({slide.image_ref})")
                else:
                    lines.append(
                        f"（第 {slide.index} 张配图下载失败：{slide.download_error or 'network error'}；[原图链接]({slide.image_ref})）"
                    )
                lines.append("")
                if ocr_enabled and slide.download_ok:
                    if not slide.ocr_ok and slide.ocr_error:
                        lines.append(f"（OCR 提取失败：{slide.ocr_error}）")
                    elif slide.ocr_text:
                        lines.append(slide.ocr_text)
                    else:
                        lines.append("（未识别到文字）")
                    lines.append("")

    markdown = "\n".join(lines).rstrip() + "\n"
    return RenderedNote(
        markdown=markdown,
        primary_content=primary,
        desc_body_chars=desc_clean_chars,
        ocr_chars=total_ocr_chars,
        image_count=img_count,
        slides=list(slides),
        note_type=note_type,
        tags=tags,
    )
