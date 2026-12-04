# xhskit

[English](README.md) | [简体中文](README.zh-CN.md)

小红书（`Xiaohongshu` / `REDnote`）分享链接干净 Markdown 归档与 macOS 原生 **Apple Vision** 中英混排长图 OCR 工具 —— **100% 基于 Python 3.12+ 标准库实现**（`dependencies = []`，无后台常驻进程、无需登录 Cookie），采用 **Lean CLI + 薄 Skill**（`skills/xhskit/SKILL.md`）接入本地编码 Agent。

---

## 平台支持与前置条件（Platform × Prerequisites）

| 运行平台 / 模式 | 前置条件 | 支持能力 |
|---|---|---|
| **macOS 13.0+（完整图文 + 长图 OCR 模式）** | Python 3.12+ 及 Xcode Command Line Tools（`xcode-select --install`） | 笔记配文 + 原图归档，并通过 `xhskit setup-ocr` 编译调用系统原生 `VNRecognizeTextRequest`（`zh-Hans` / `zh-Hant` / `en-US`）高精度提取长图卡片文字，同时提供独立 `xhskit ocr` 命令。 |
| **macOS（未装 Xcode CLT）/ Linux / Windows** | 仅需 Python 3.12+ | 零依赖完成笔记配文 + 原图下载归档；`xhskit fetch` 自动无感降级为 `ocr.enabled = false`，绝不报错中断或触发后台编译阻塞。 |
| **微信 + 小红书统一全文检索（可选）** | 本机已安装 [`wxkit`](https://github.com/PiaoyangGuohai1/wxkit) | `xhskit init` 自动检测 `~/.config/wxkit/config.toml` 并复用同一 `archive_dir`，归档后自动刷新 SQLite FTS5 索引，用 `wxkit query` 一次搜遍公众号与小红书收藏。 |

---

## 解决什么问题

小红书上大量高信息密度的技术拆解、论文精读、行业图谱与实操清单都采用「短配文引子 + 5～15 张长图知识卡片」的形式发布，同时分享链接中的 `xsec_token` 具有较短时效性。`xhskit` 用纯标准库 + 系统原生视觉能力把单次分享转化为可长期检索的本地知识资产：

1. **趁 `xsec_token` 有效直抓归档（`xhskit fetch --save`）**：原生支持 `xhslink.com`、`xhslink.cn`、`xiaohongshu.com`、`rednote.com` 分享链接与口令文案（含 `/discovery/item/<id>`、`/explore/<id>` 与 `/user/profile/<uid>/<id>` 路径），解析移动端 `noteData` 与桌面端 `noteDetailMap` SSR 状态，并发下载原图至 `./_assets/<note_id>/slide_XX.<ext>`，输出兼容 **Obsidian**、**Typora** 与 **Orca** 预览的标准 Markdown。
2. **全套件共用的本地 macOS Vision OCR 助手（`xhskit ocr`）**：Wheel 包内置 Swift 源码，运行一次 `xhskit setup-ocr` 即可编译出 `xhs-vision-ocr`（自动优先使用 `xcrun --show-sdk-path`，若遇新版 CLT SDK 兼容问题自动回退 `MacOSX15.x` SDK），按视觉行从上到下、行内从左到右重组简繁中英混排正文；不仅服务小红书幻灯片，也可直接作为 `wxshare` / `wxclaw` 转发微信长图、海报截图与本地图片目录的通用离线 OCR 工具。
3. **长图主内容判别、视频笔记准确标记与 Obsidian 双链标签**：
   - 配文去除 `#话题#` 标签后不足 80 字且图片 OCR 总字数 `>= 120` 字时，自动标记 `primary_content: "slides"` 并在文首置顶提示；单张图片 OCR `>= 80` 字自动标注 `（长文卡片）`。
   - 自动将正文中的 `#大模型[话题]#`、`#单细胞#` 规范化为 Obsidian 友好的 `#大模型`、`#单细胞`，同时去重写入 YAML frontmatter `tags: [...]`。
   - 准确识别视频笔记（`note_type: "video"`）：正文明确标注「视频笔记（已归档封面与配文，视频未下载）」，避免将单张封面误标为「配图 1 张」，并在 JSON 元数据中保留解析出的视频流地址（不下载视频文件）。
4. **单图级容错与固定时区**：发布日期统一按 `Asia/Shanghai`（`UTC+8`，与 `wxkit` 一致）格式化；图片下载与 Vision OCR 超时均按**单张图片独立隔离**（某张图失效或超时绝不拖垮整篇笔记，全部图片失败时也绝不残留空的 `_assets/<id>/` 目录）；触发 `wxkit index` 前严格校验双方 `archive_dir` 是否一致。

```mermaid
flowchart LR
  Share["分享口令或链接 (xhslink.com / .cn / xiaohongshu.com / rednote.com)"] -->|"携带链接自带 xsec_token 公开请求"| Fetch["xhskit fetch (单条 / 批量 / stdin)"]
  Fetch -->|"单图级容错并发下载"| Assets["content/<收藏夹>/_assets/<note_id>/slide_XX.webp"]
  Assets -->|"macOS: xhs-vision-ocr (按单图独立超时)"| OCR["Apple Vision OCR (简繁中文 + 英文)"]
  Fetch -->|"Linux 或未编译二进制: 无感降级保留图文"| MD["content/<收藏夹>/<YYYY-MM-DD>-<标题>.md"]
  OCR --> MD
  MD -.->|"校验 archive_dir 一致后刷新"| WX["可选 wxkit SQLite FTS5 统一全文检索"]
```

---

## 同系列四件套（微信 & 小红书 × 本地 AI 协作套件）

`xhskit` 属于零冗余本地知识归档与消息桥接四件套，四个仓库既可独立安装使用，也可无缝组合：

| 仓库 | 定位 | 支持平台 | 联动方式 |
|---|---|---|---|
| **[`wxkit`](https://github.com/PiaoyangGuohai1/wxkit)** | 微信公众号（`mp.weixin.qq.com`）全网搜索、干净 Markdown 归档与 WAL 模式中文 SQLite FTS5 全文检索引擎 | macOS / Linux | 与 `xhskit` 共用 `<archive_dir>/content/`（`xhskit init` 自动识别对齐），用 `wxkit query` 统一检索公众号文章与小红书长图笔记。 |
| **[`xhskit`](https://github.com/PiaoyangGuohai1/xhskit)** *(本仓库)* | 小红书 / REDnote 分享链接图文归档 + **全套件共用的 macOS 原生 Apple Vision 长图 OCR 工具** | macOS（完整 OCR）/ Linux（配文 + 原图） | 将小红书图文落盘至 `content/小红书收藏/`，并提供 `xhskit ocr` 供任意本地长图、截图与微信转发图片直接提取文字。 |
| **[`wxshare`](https://github.com/PiaoyangGuohai1/wxshare)** | macOS 原生系统分享扩展（Share Extension）→ 直投 Orca、Claude Code、Codex、Antigravity、Gemini CLI、OpenCode 或剪贴板收件箱 | macOS 13+ | 桌面端微信右键合并转发聊天记录、文章卡片或长图 → Agent 按类型自动调用 `wxkit fetch`、`xhskit fetch` 或 `xhskit ocr`。 |
| **[`wxclaw`](https://github.com/PiaoyangGuohai1/wxclaw)** | 零 LLM、零 Shell 执行的手机微信 ClawBot（腾讯官方 iLink API）↔ Orca 多 Bot 桥接器（支持引用确认审批卡） | macOS / Linux | 手机刷到小红书或公众号随手转发给微信助手 → 趁 `xsec_token` 新鲜自动调用 `xhskit fetch --save` 归档入库。 |

---

## 快速上手

### 1. 安装、初始化并编译 Apple Vision OCR（macOS）

```sh
uv tool install git+https://github.com/PiaoyangGuohai1/xhskit
# 或在本地克隆目录安装：
# uv tool install .

# 生成 ~/.config/xhskit/config.toml（权限 0600）与归档目录。
# 若检测到 ~/.config/wxkit/config.toml，默认自动复用其 archive_dir 并开启 refresh_wxkit_index = true
# （如需独立存储，加 --no-share-wxkit 即可）。
xhskit init

# macOS（已装 Xcode Command Line Tools）：从内置 Swift 源码编译原生 Vision OCR 助手（约 3 秒）
xhskit setup-ocr

# 自检 Python 环境、配置文件权限、归档目录读写、Vision OCR 二进制及 wxkit 路径对齐状态
xhskit doctor
```

> **国内网络提示**：`xhskit` 运行时无任何第三方包依赖；开发测试安装 `pytest` 或构建后端时若官方 PyPI 较慢，可在命令行临时加 `--index-url https://pypi.tuna.tsinghua.edu.cn/simple`。

### 2. 接入编码 Agent：CLI + 薄 Skill（默认推荐）

为具备终端执行能力的编码 Agent（**Orca**、**Claude Code**、**OpenAI Codex**、**Antigravity**）安装薄 Skill [`skills/xhskit/SKILL.md`](skills/xhskit/SKILL.md)，平时几乎不占上下文窗口，收到小红书分享链接或长图时自动按规范归档提取：

```sh
# 方式一：使用 skills CLI 一键安装
npx skills add PiaoyangGuohai1/xhskit

# 方式二：从本地克隆目录软链接到 Agent 的 skills 目录
mkdir -p ~/.agents/skills ~/.claude/skills
ln -s "$(pwd)/skills/xhskit" ~/.agents/skills/xhskit
ln -s "$(pwd)/skills/xhskit" ~/.claude/skills/xhskit

# 挂载给指定的 Orca Bot（~/.orca/bots/<bot>/skills/）：
ln -s "$(pwd)/skills/xhskit" ~/.orca/bots/<bot>/skills/xhskit
```

希望让你的本地 AI 助手自动完成安装、与 `wxkit` 归档目录对齐、Vision OCR 编译及全套自检？直接把 **[`docs/AI_SETUP_PROMPT.zh-CN.md`](docs/AI_SETUP_PROMPT.zh-CN.md)** 粘贴给它即可。

---

## 常用命令速查

```sh
# 1. 抓取分享口令或链接并归档入库（同 note_id 已归档笔记默认保护不覆盖，强制更新加 --overwrite）
xhskit fetch "78 作者发布了一篇小红书笔记 http://xhslink.com/a/AbCdEf1234 复制本条信息..." --save
xhskit fetch "https://www.xiaohongshu.com/discovery/item/6b11...?xsec_token=..." --save --json
xhskit fetch "https://www.rednote.com/user/profile/5f12.../6b11...?xsec_token=..." --save

# 2. 仅在终端预览 Markdown（不写入归档库），或显式跳过 OCR
xhskit fetch "http://xhslink.cn/a/..."
xhskit fetch "http://xhslink.com/a/..." --no-ocr --out ./note.md

# 3. 礼貌串行批量归档（支持多参数或 stdin '-'；多条输入配合 --json 时按行输出 JSON Lines）
xhskit fetch "http://xhslink.com/a/one" "http://xhslink.com/a/two" --save --delay 1.5 --json
cat saved_links.txt | xhskit fetch - --save --delay 1.0 --json

# 4. 独立调用本地 Apple Vision OCR（简繁中英混排，支持单张图片或整个图片目录）
xhskit ocr ./slide_01.webp
xhskit ocr ./wechat_forwarded_slides/ --timeout 30 --json

# 5. 初始化配置、编译 Vision OCR 助手与健康诊断
xhskit init                                        # 检测到 wxkit 时自动共用 archive_dir
xhskit init --no-share-wxkit --force               # 使用独立的 ~/.local/share/xhskit 目录
xhskit init --archive-dir "~/Obsidian/Notes"       # 指定 Obsidian 库或自定义知识库目录
xhskit setup-ocr                                   # 从内置 Swift 源码编译 xhs-vision-ocr
xhskit doctor --json
```

---

## 四层配置优先级

`xhskit` 按从高到低的四层优先级解析配置，代码内置零个人路径硬编码：

1. **命令行参数**：`--config`、`--archive-dir`、`--no-ocr`、`--out`、`--delay`、`--timeout`
2. **环境变量**：
   - `XHSKIT_CONFIG` — 配置文件路径（默认 `~/.config/xhskit/config.toml`）
   - `XHSKIT_ARCHIVE_DIR` — 归档根目录（默认 `~/.local/share/xhskit`）
   - `XHSKIT_COLLECTION_NAME` — `content/` 下的子目录名（默认 `"小红书收藏"`）
   - `XHSKIT_REFRESH_WXKIT_INDEX` — `--save` 后若与 `wxkit` `archive_dir` 对齐，是否自动调用 `wxkit index --json`（`true` / `false`）
   - `XHSKIT_OCR_BIN` — 编译后的 Vision OCR 可执行文件路径（默认 `~/.local/share/xhskit/bin/xhs-vision-ocr`）
   - `XHSKIT_TIMEOUT` / `XHSKIT_MAX_WORKERS` / `XHSKIT_USER_AGENT`
3. **用户配置文件**：`~/.config/xhskit/config.toml`（权限 `0600`，完整注释模板见 [`examples/config.example.toml`](examples/config.example.toml)）
4. **内置安全默认值**：`~/.local/share/xhskit`

---

## 合规说明、反爬红线与免责声明

- **仅限个人书签与学习资料归档**：`xhskit` 仅用于将用户本人主动分享或收藏的单篇公开笔记整理为本地个人笔记，便于离线阅读与个人知识库检索。
- **无登录态、无私有签名逆向、严守反爬与验证码红线**：
  - 仅通过普通公开 HTTP `GET` 请求访问用户提供的分享链接（依赖链接自身携带的短期 `xsec_token`）。
  - **不保存或读取任何登录 Cookie / 账号凭据**，**不逆向伪造 `x-s` / `x-t` 等私有接口签名**，**不使用无头浏览器自动化**。
  - 当 `xsec_token` 缺失/过期（`error_code: "token_expired"`）或遇到滑块、验证码、频控拦截（`error_code: "challenge_blocked"`）时，立即停止并返回结构化错误提示用户重新复制分享链接，**绝不尝试计算、点击或绕过任何验证与反爬机制**。
- **不做批量爬虫与视频下载**：不提供关键词搜索抓取、作者主页全量抓取、评论抓取、去水印或视频文件下载功能；多链接输入仅按礼貌间隔（默认 `--delay 1.0` 秒）串行处理用户显式传入的链接。
- **版权与平台条款**：归档笔记的文字与图片著作权均归原作者所有。请严格遵守小红书（Xiaohongshu / REDnote）平台服务协议及相关法律法规，切勿未经授权公开传播或将归档内容用于商业用途。

---

## 本地开发与验证

```sh
uv run --no-project --with pytest==9.1.1 python -m pytest -q
python3 scripts/check_sanitized.py
uv build --wheel
```

## 开源许可

[MIT](LICENSE)
