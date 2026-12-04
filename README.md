# xhskit

[English](README.md) | [简体中文](README.zh-CN.md)

Xiaohongshu (`小红书` / `REDnote`) share-link Markdown archiver + native macOS **Apple Vision** bilingual slide OCR helper — built entirely on the **Python 3.12+ standard library** (`dependencies = []`) with zero background daemons, zero login cookies, and **Lean CLI + Thin Skill** integration (`skills/xhskit/SKILL.md`).

---

## Platform × Prerequisites

| Platform / Setup | Prerequisites | Capabilities |
|---|---|---|
| **macOS 13.0+ (Full Mode)** | Python 3.12+ & Xcode Command Line Tools (`xcode-select --install`) | Note caption + original slide archiving **plus** native `VNRecognizeTextRequest` bilingual OCR (`zh-Hans`, `zh-Hant`, `en-US`) via `xhskit setup-ocr` and standalone `xhskit ocr`. |
| **macOS (No Xcode CLT) / Linux / Windows** | Python 3.12+ only | Zero-dependency note caption + original slide image archiving (`xhskit fetch` automatically degrades to `ocr.enabled = false` without errors or compile pauses). |
| **Unified Local Search (Optional)** | [`wxkit`](https://github.com/PiaoyangGuohai1/wxkit) on `PATH` | `xhskit init` auto-detects `~/.config/wxkit/config.toml` and shares `archive_dir` so WeChat Official Accounts and Xiaohongshu notes live in one CJK SQLite FTS5 index. |

---

## Why `xhskit`?

Many high-signal technical notes, paper breakdowns, and workflow cheat sheets on Xiaohongshu put only 1–2 teaser lines in the text caption while packing 500–2,000+ words into 5–15 long slide images. At the same time, share URLs carry a short-lived `xsec_token` that expires if not archived promptly. `xhskit` turns fresh share links into durable, searchable local Markdown:

1. **Prompt Share-Link Archiving (`xhskit fetch --save`)**: Resolves `xhslink.com`, `xhslink.cn`, `xiaohongshu.com`, and `rednote.com` share URLs (including `/discovery/item/<id>`, `/explore/<id>`, and `/user/profile/<uid>/<id>`), parses SSR `window.__INITIAL_STATE__` (mobile `noteData` + desktop `noteDetailMap`), downloads original slide images concurrently to `./_assets/<note_id>/slide_XX.<ext>`, and writes clean YAML-frontmatter Markdown compatible with **Obsidian**, **Typora**, and **Orca**.
2. **Shared Native macOS Vision OCR Helper (`xhskit ocr`)**: Compiles a lightweight Swift helper (`xhs-vision-ocr`, packaged inside the Python wheel) around Apple's on-device `VNRecognizeTextRequest` (`.accurate`, `zh-Hans` + `zh-Hant` + `en-US`). Clusters bounding boxes top-to-bottom and left-to-right to reconstruct dense Chinese/English slide cards, and doubles as a **general-purpose local OCR CLI** across the companion suite (for WeChat long-image cards unpacked by `wxshare`/`wxclaw`, slide decks, and screenshots).
3. **Slide-Heavy Detection, Video Accuracy & Obsidian Tags**:
   - Marks `primary_content: "slides"` automatically when caption body (excluding hashtags) is `< 80` chars and slide OCR totals `>= 120` chars, and tags individual slides `>= 80` chars as `（长文卡片）`.
   - Normalizes `#大模型[话题]#` / `#单细胞#` into Obsidian-ready `#大模型` / `#单细胞` in the Markdown body and populates deduplicated YAML `tags: [...]`.
   - Explicitly labels video notes (`note_type: "video"`), archiving the cover image + caption + extracted stream URL metadata without downloading video files or mislabeling the cover as `"配图 1 张"`.
4. **Fault-Tolerant by Design**: Formats publish dates consistently in `Asia/Shanghai` (`UTC+8`, matching `wxkit`), isolates image download failures and Vision OCR timeouts **per slide** (one broken CDN image or slow slide never aborts the note or leaves an orphaned empty `_assets/<id>/` folder), and verifies `wxkit` `archive_dir` alignment before triggering `wxkit index`.

```mermaid
flowchart LR
  Share["Share Snippet / URL (xhslink.com / .cn / xiaohongshu.com / rednote.com)"] -->|"Public HTTP GET with URL xsec_token"| Fetch["xhskit fetch (single / batch / stdin)"]
  Fetch -->|"Per-image fault-tolerant download"| Assets["content/<collection>/_assets/<note_id>/slide_XX.webp"]
  Assets -->|"macOS: xhs-vision-ocr (per-image timeout)"| OCR["Apple Vision OCR (zh-Hans / zh-Hant / en-US)"]
  Fetch -->|"Linux or no binary: graceful no-OCR fallback"| MD["content/<collection>/<YYYY-MM-DD>-<title>.md"]
  OCR --> MD
  MD -.->|"Aligned archive_dir"| WX["Optional wxkit SQLite FTS5 Unified Search"]
```

---

## Companion Suite (WeChat & Xiaohongshu × Local AI Agents)

`xhskit` is part of a 4-repository zero-bloat local knowledge & messaging suite. Each tool works standalone or snaps together cleanly:

| Repository | Role | Platform | How It Connects |
|---|---|---|---|
| **[`wxkit`](https://github.com/PiaoyangGuohai1/wxkit)** | WeChat Official Account (`mp.weixin.qq.com`) search, clean Markdown archiver & WAL-backed CJK SQLite FTS5 search engine | macOS / Linux | Shares `<archive_dir>/content/` with `xhskit` (`xhskit init` auto-detects `wxkit`) for unified full-text queries (`wxkit query`). |
| **[`xhskit`](https://github.com/PiaoyangGuohai1/xhskit)** *(this repo)* | Xiaohongshu / REDnote share-link Markdown archiver + **shared macOS Apple Vision slide OCR CLI** | macOS (full OCR) / Linux (caption + images) | Archives Xiaohongshu notes into `content/小红书收藏/` and provides `xhskit ocr` as a fast local bilingual OCR tool for any image or WeChat screenshot. |
| **[`wxshare`](https://github.com/PiaoyangGuohai1/wxshare)** | Native macOS System Share Extension (`com.apple.share-services`) → Orca, Claude Code, Codex, Antigravity, Gemini CLI, OpenCode, or Clipboard Inbox | macOS 13+ | Right-click forwarded links, chat bundles, or long images in WeChat for Mac → agent invokes `wxkit fetch`, `xhskit fetch`, or `xhskit ocr` automatically. |
| **[`wxclaw`](https://github.com/PiaoyangGuohai1/wxclaw)** | Zero-LLM mobile WeChat ClawBot (official Tencent iLink API) ↔ Orca multi-bot bridge with cited approval cards | macOS / Linux | Forward a Xiaohongshu or WeChat link from your phone on the go → local bot archives it immediately via `xhskit fetch --save` while `xsec_token` is fresh. |

---

## Quick Start

### 1. Install, Initialize & Build Apple Vision OCR (macOS)

```sh
uv tool install git+https://github.com/PiaoyangGuohai1/xhskit
# Or from a local clone:
# uv tool install .

# Create ~/.config/xhskit/config.toml (0600) and archive directories.
# If ~/.config/wxkit/config.toml exists, `xhskit init` automatically reuses its `archive_dir`
# and sets `refresh_wxkit_index = true` (pass `--no-share-wxkit` for an isolated archive).
xhskit init

# macOS with Xcode Command Line Tools: compile packaged Swift Vision OCR helper (~3s)
xhskit setup-ocr

# Verify runtime, config, archive permissions, Vision OCR helper, and wxkit alignment
xhskit doctor
```

> **China mainland PyPI tip**: `xhskit` has **zero** runtime third-party Python dependencies. If installing `pytest` or build backends on a slow network, pass `--index-url https://pypi.tuna.tsinghua.edu.cn/simple` on the command line.

### 2. Connect Your Coding Agent: CLI + Thin Skill (Recommended)

Install [`skills/xhskit/SKILL.md`](skills/xhskit/SKILL.md) so shell-capable coding agents (**Orca**, **Claude Code**, **OpenAI Codex**, **Antigravity**) automatically archive fresh Xiaohongshu share links and run `xhskit ocr` on slide images with near-zero context overhead:

```sh
# Option 1: via skills CLI
npx skills add PiaoyangGuohai1/xhskit

# Option 2: symlink from a local clone
mkdir -p ~/.agents/skills ~/.claude/skills
ln -s "$(pwd)/skills/xhskit" ~/.agents/skills/xhskit
ln -s "$(pwd)/skills/xhskit" ~/.claude/skills/xhskit

# For a specific Orca Bot (~/.orca/bots/<bot>/skills/):
ln -s "$(pwd)/skills/xhskit" ~/.orca/bots/<bot>/skills/xhskit
```

Want your AI agent to handle installation, `wxkit` archive alignment, Vision OCR compilation, and verification for you? Paste **[`docs/AI_SETUP_PROMPT.md`](docs/AI_SETUP_PROMPT.md)** into your agent chat.

---

## CLI Reference

```sh
# 1. Fetch & archive a share snippet or URL (preserves existing notes with same note_id unless --overwrite)
xhskit fetch "78 作者发布了一篇小红书笔记 http://xhslink.com/a/AbCdEf1234 复制本条信息..." --save
xhskit fetch "https://www.xiaohongshu.com/discovery/item/6b11...?xsec_token=..." --save --json
xhskit fetch "https://www.rednote.com/user/profile/5f12.../6b11...?xsec_token=..." --save

# 2. Preview Markdown without saving to archive, or skip OCR explicitly
xhskit fetch "http://xhslink.cn/a/..."
xhskit fetch "http://xhslink.com/a/..." --no-ocr --out ./note.md

# 3. Serial batch archiving with polite delay (JSON Lines output when --json is used with >1 URL)
xhskit fetch "http://xhslink.com/a/one" "http://xhslink.com/a/two" --save --delay 1.5 --json
cat saved_links.txt | xhskit fetch - --save --delay 1.0 --json

# 4. Standalone local Apple Vision OCR (`zh-Hans`, `zh-Hant`, `en-US`) on any image or folder
xhskit ocr ./slide_01.webp
xhskit ocr ./wechat_forwarded_slides/ --timeout 30 --json

# 5. Initialize config, (re)compile Vision OCR helper, and run diagnostics
xhskit init                                        # auto-shares wxkit archive_dir when detected
xhskit init --no-share-wxkit --force               # use isolated ~/.local/share/xhskit
xhskit init --archive-dir "~/Obsidian/Notes"       # custom Obsidian or workspace folder
xhskit setup-ocr                                   # compile xhs-vision-ocr from packaged Swift source
xhskit doctor --json
```

---

## Configuration (4-Layer Precedence)

`xhskit` resolves settings from highest to lowest priority with zero hardcoded personal paths:

1. **CLI flags**: `--config`, `--archive-dir`, `--no-ocr`, `--out`, `--delay`, `--timeout`
2. **Environment variables**:
   - `XHSKIT_CONFIG` — Path to TOML config file (default `~/.config/xhskit/config.toml`)
   - `XHSKIT_ARCHIVE_DIR` — Root archive directory (default `~/.local/share/xhskit`)
   - `XHSKIT_COLLECTION_NAME` — Subfolder under `<archive_dir>/content/` (default `"小红书收藏"`)
   - `XHSKIT_REFRESH_WXKIT_INDEX` — Trigger `wxkit index --json` after `--save` when `archive_dir` matches `wxkit` (`true` / `false`)
   - `XHSKIT_OCR_BIN` — Compiled Vision OCR binary path (default `~/.local/share/xhskit/bin/xhs-vision-ocr`)
   - `XHSKIT_TIMEOUT` / `XHSKIT_MAX_WORKERS` / `XHSKIT_USER_AGENT`
3. **User config file**: `~/.config/xhskit/config.toml` (`0600`, see [`examples/config.example.toml`](examples/config.example.toml))
4. **Built-in defaults**: `~/.local/share/xhskit`

---

## Compliance, Anti-Bot Boundary & Disclaimer

- **Personal Bookmarking & Archiving Only**: `xhskit` is designed strictly for archiving individual public notes that a user explicitly shares or bookmarks for personal reference and research.
- **No Login, No Signature Cracking, No Anti-Bot Bypass**:
  - Uses standard public HTTP `GET` requests carrying only the `xsec_token` already embedded in the user-supplied share URL.
  - Stores **zero** cookies, **zero** account credentials, does **not** reverse-engineer private signing headers (`x-s` / `x-t`), and does **not** drive headless browsers.
  - If a share link's `xsec_token` has expired (`error_code: "token_expired"`) or Xiaohongshu returns a CAPTCHA / slider / rate-limit gate (`error_code: "challenge_blocked"`), `xhskit` stops immediately and exits with a structured error. It **never** attempts to solve, click through, or bypass any verification gate.
- **No Bulk Scraping or Video Downloading**: Does not crawl search results, author profiles, or comments, and does not download video files or strip watermarks. Batch mode processes user-provided URLs serially with a polite delay (`--delay 1.0`).
- **Copyright & Terms of Service**: All archived text and images remain the intellectual property of their original creators. Users are solely responsible for complying with Xiaohongshu / REDnote Terms of Service and applicable copyright laws, and must not redistribute archived content without permission.

---

## Development & Verification

```sh
uv run --no-project --with pytest==9.1.1 python -m pytest -q
python3 scripts/check_sanitized.py
uv build --wheel
```

## License

[MIT](LICENSE)
