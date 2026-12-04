# One-Paste AI Setup Prompt for `xhskit`

[English](AI_SETUP_PROMPT.md) | [简体中文](AI_SETUP_PROMPT.zh-CN.md)

Copy the prompt block below and paste it into your local AI coding assistant (**Orca**, **Claude Code**, **OpenAI Codex**, **Antigravity**, or similar) to install `xhskit`, align your archive folder (optionally unified with `wxkit`), compile the macOS Apple Vision OCR helper, wire up the Thin Skill, and run end-to-end health checks.

---

## Copy & Paste to Your AI Agent

````markdown
Please install and set up the open-source Xiaohongshu / REDnote share-link archiver & macOS Apple Vision OCR toolkit `xhskit` (`https://github.com/PiaoyangGuohai1/xhskit`) on my machine, following a minimal-change and safety-first workflow.

### Step 1: Check Environment & Confirm My Preferences Before Changing Anything
First check my OS (`uname -s`), `uv`, `python3` (>= 3.12), `swiftc` (if on macOS), and whether `wxkit` (`~/.config/wxkit/config.toml`) is already installed, then briefly confirm 2 questions with me:
1. **Archive directory (`archive_dir`)**:
   - If `wxkit` is installed, reuse `wxkit`'s `archive_dir` (`xhskit init` default) so WeChat Official Accounts and Xiaohongshu notes share one unified SQLite FTS5 full-text index?
   - Or store Xiaohongshu notes in an isolated folder (default `~/.local/share/xhskit` via `--no-share-wxkit`, or a custom Obsidian vault path via `--archive-dir`)?
2. **Thin Skill targets**: Which coding agent skill folders (`~/.agents/skills/`, `~/.claude/skills/`, `~/.orca/bots/<bot>/skills/`) should link `skills/xhskit`?

### Step 2: Install `xhskit`, Initialize Config & Build Apple Vision OCR (macOS)
Once I confirm:
1. Install `xhskit` with `uv tool install git+https://github.com/PiaoyangGuohai1/xhskit` (or `uv tool install .` from a local clone), and verify `xhskit --version` is on `PATH`.
2. Run `xhskit init` (passing `--archive-dir "<chosen_path>"` or `--no-share-wxkit` if I asked for a custom or isolated archive) to create `~/.config/xhskit/config.toml` (`0600`) and `<archive_dir>/content/<collection_name>/`.
3. If running on macOS and `swiftc` (Xcode Command Line Tools) is available, run `xhskit setup-ocr` to compile the packaged `xhs-vision-ocr` Swift helper into `~/.local/share/xhskit/bin/xhs-vision-ocr`. (On Linux or macOS without Xcode CLT, skip `setup-ocr` — `xhskit fetch` gracefully archives captions and images without OCR.)

### Step 3: Wire Up the Thin Skill (`skills/xhskit/SKILL.md`)
Install or symlink `skills/xhskit` into my selected coding agent skill directories (`npx skills add PiaoyangGuohai1/xhskit`, or symlink `skills/xhskit` to `~/.agents/skills/xhskit` / `~/.claude/skills/xhskit` / `~/.orca/bots/<bot>/skills/xhskit`).

### Step 4: Run Health Diagnostics & Summarize
Run `xhskit doctor --json` and verify `ok: true` (and if `refresh_wxkit_index` is enabled, confirm `checks.wxkit.archive_dir_aligned` is `true`). Summarize:
- Active `config.toml` path (`0600`), `archive_dir`, and `collection_dir`
- Apple Vision OCR status (`xhskit ocr` ready on macOS vs graceful caption+image mode)
- Whether unified `wxkit` FTS5 indexing is active
````
