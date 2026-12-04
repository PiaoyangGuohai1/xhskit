# `xhskit` AI 一键安装与接入提示词

[English](AI_SETUP_PROMPT.md) | [简体中文](AI_SETUP_PROMPT.zh-CN.md)

把下面整段提示词直接复制发给你本地拥有终端权限的 AI 助手（**Orca**、**Claude Code**、**OpenAI Codex**、**Antigravity** 等），它会先和你确认归档目录（支持自动复用 `wxkit` 归档库实现微信 + 小红书统一全文检索）与薄 Skill 挂载位置，再自动完成安装、macOS 原生 Apple Vision OCR 编译与健康自检。

---

## 复制以下内容发给你的 AI

````markdown
请帮我在本机安装并接入开源小红书分享链接归档与 macOS Apple Vision 长图 OCR 工具 `xhskit`（`https://github.com/PiaoyangGuohai1/xhskit`），全程遵循最小改动与安全优先原则。

### 第一步：动手前先检查环境并确认 2 个偏好问题
请先检查本机操作系统（`uname -s`）、`uv`、`python3`（需 >= 3.12）、`swiftc`（macOS 下 Xcode Command Line Tools）以及本机是否已配置 `wxkit`（`~/.config/wxkit/config.toml`），然后向我简要确认 2 个问题：
1. **归档目录（`archive_dir`）**：
   - 若本机已安装 `wxkit`，是否直接复用 `wxkit` 的 `archive_dir`（`xhskit init` 默认行为），让微信公众号与小红书收藏共用同一个本地 SQLite FTS5 全文检索库？
   - 还是使用独立目录（`--no-share-wxkit` 默认 `~/.local/share/xhskit`，或通过 `--archive-dir` 指定我的 Obsidian 笔记库目录）？
2. **薄 Skill 挂载范围**：需要将 `skills/xhskit` 挂载到哪些编码 Agent 目录（如 `~/.agents/skills/`、`~/.claude/skills/`、`~/.orca/bots/<bot>/skills/`）？

### 第二步：安装 `xhskit`、初始化配置并编译 Apple Vision OCR（macOS）
拿到我的确认后：
1. 运行 `uv tool install git+https://github.com/PiaoyangGuohai1/xhskit`（若当前已在本地克隆仓库则用 `uv tool install .`），确认 `xhskit --version` 可正常执行。
2. 运行 `xhskit init`（若我指定了独立目录或自定义目录则加上 `--no-share-wxkit` 或 `--archive-dir "<目录路径>"`），生成权限为 `0600` 的 `~/.config/xhskit/config.toml` 并创建归档目录。
3. 若本机为 macOS 且存在 `swiftc`，运行 `xhskit setup-ocr` 从内置 Swift 源码编译 `xhs-vision-ocr`。（若为 Linux 或未装 Xcode CLT 可跳过，`xhskit fetch` 会自动无感降级为仅保存配文与原图。）

### 第三步：接入薄 Skill（`skills/xhskit/SKILL.md`）
将 `skills/xhskit` 安装或软链接到我选定的 Agent 技能目录（如 `npx skills add PiaoyangGuohai1/xhskit`，或软链至 `~/.agents/skills/xhskit`、`~/.claude/skills/xhskit`、`~/.orca/bots/<bot>/skills/xhskit`）。

### 第四步：运行健康自检并汇报结果
运行 `xhskit doctor --json`，确认 `ok: true`（若开启了 `refresh_wxkit_index`，同时确认 `checks.wxkit.archive_dir_aligned` 为 `true`），最后向我汇总：
- 当前生效的配置文件路径（`0600`）、`archive_dir` 与 `collection_dir`
- Apple Vision OCR 就绪状态（macOS 原生 OCR 可用 vs 跨平台配文+原图归档模式）
- 是否已与 `wxkit` 打通统一全文检索
````
