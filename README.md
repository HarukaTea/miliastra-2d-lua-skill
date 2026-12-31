# 千星奇域 2D Lua 开发工具包（`miliastra-2d-lua`）

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Platform: Windows x64](https://img.shields.io/badge/Platform-Windows%20x64-0078D6.svg)](assets/bin/README.md)
[![Agent Skill](https://img.shields.io/badge/Agent%20Skill-Codex%20%7C%20Antigravity%20%7C%20Claude%20Code-7C3AED.svg)](SKILL.md)

面向《原神》千星奇域（Miliastra）客户端 UI 的 **2D 单人 Lua 小游戏 AI Agent Skill 与本地工具链**。

写完 Lua 不用反复上传编辑器看效果——在本地就能直接完成**静态检查、离线模拟运行、UI 渲染预览、素材/音效/特效检索试听、像素画与插画转控件、日志与导出包解析**，也可以单独当作千星素材检索工具使用。

<p align="center">
  <img src="docs/flipgame-preview.png" alt="内置翻色棋样例通过本地离线模拟器与渲染器生成的 UI 预览图" width="820" />
  <br />
  <sub>示例：包内自带样例 <a href="references/ProjectTimeTwo/FlipGame.lua">FlipGame.lua</a> 由 <code>.\run.cmd verify</code> 离线模拟并渲染出的 1600×900 界面预览（无需打开游戏编辑器）</sub>
</p>

---

## 核心能力

| 场景 | 你能直接让 AI / 工具链帮你做什么 |
|---|---|
| **从零做游戏 / 移植玩法** | 按模板先出关卡设计稿，再编写符合千星客户端 UI 规范的 Lua 脚本；支持清点并移植 Scratch `.sb3` 工程，或同步产出浏览器可玩的 HTML 试玩版。 |
| **离线验证与视觉预览** | 随包附带 Windows x64 **Lua 5.3.0** 与中文字体，开箱即可执行静态检查（`check-lua`）、离线模拟器运行（`verify`）、控件树导出与 Pillow UI 截图渲染，还能查残留和帧耗时（`audit-residue` / `perf-report`）。 |
| **找图片、图标、音效、特效与 BGM** | 本地秒查已复核的 UI 图片索引（含染色/拉伸属性与图标合集页）和音效表；通过 `ugc-search` 接入[沫沫素材站](https://tool.xiaomol444.xyz/SoundEffectPlayer)，按听感/画面/玩法场景搜索并生成在线试听预览页。 |
| **图片转千星 UI 控件** | 规整网格像素画用 [`pixel2lua`](references/pixel-reconstruction.md) 一键还原；带柔和明暗过渡的立绘与小物件用 [`mw-splat`](references/mw-splat.md) 拟合为控件拼图。 |
| **拆包与日志排错** | 解析编辑器导出的 `.gia` / `.gil` 素材包与场景（`dump-gia`），以及 `Beyond_Debug_Log` 试玩日志（`dump-log`），配套踩坑案例库与错题集。 |
| **风格提炼与上架准备** | 从参考视频或截图中提取色板与风格卡并导出 Lua 主题表（`style-ingest` / `style-export`）；附手柄导航适配指南与完整上架物料/成就清单。 |

---

## 快速安装

本仓库符合标准 Agent Skill 目录结构（根目录含 [SKILL.md](SKILL.md)），可在 **Codex、Antigravity、Claude Code** 等支持 Skills 的客户端中直接使用：

### 方式 1：Git 克隆（推荐，方便后续 `git pull` 更新）

```powershell
# Codex（默认位置）
git clone https://github.com/HarukaTea/miliastra-2d-lua-skill.git "$HOME\.codex\skills\miliastra-2d-lua"

# Antigravity（若已与 Codex 共用目录，可直接建软链接或克隆到下面路径）
git clone https://github.com/HarukaTea/miliastra-2d-lua-skill.git "$HOME\.gemini\config\skills\miliastra-2d-lua"

# Claude Code
git clone https://github.com/HarukaTea/miliastra-2d-lua-skill.git "$HOME\.claude\skills\miliastra-2d-lua"
```

### 方式 2：不装 Git，直接下载压缩包

点击仓库右上角 **Code → Download ZIP**（或从 Releases 下载压缩包），解压后将整个文件夹重命名为 `miliastra-2d-lua`，放到你所用 AI 客户端的 `skills` 目录下即可。

### 安装后检查环境

在 Skill 根目录打开 PowerShell，运行一次自检：

```powershell
.\run.cmd env
```

> 基础查询、静态检查与无图模拟仅需本机 **Python 3.10+**（Lua 5.3.0 已随包内置）。需要生成本地预览图或图片转控件时，安装 Pillow 即可：`python -m pip install -r .\requirements.txt`。

---

## 安装后可以这样对 AI 说

装好 Skill 后，在你的游戏工程目录里直接用自然语言提需求即可：

- **做新游戏**：「帮我设计一个千星奇域 2D 翻色解谜小游戏，先出关卡设计方案，确认后再写 Lua 并本地预览。」
- **找素材与试听**：「帮我找 10 个清脆短促的按钮点击音效和 5 个通关庆祝特效，生成一份试听预览页。」
- **图片转控件**：「把这张像素图标用 `pixel2lua` 转成千星 Lua 控件，并在本地渲染一张预览图看看效果。」
- **排查报错或卡顿**：「帮我解析这份 `Beyond_Debug_Log` 里的 `.gia` 日志，顺便用 `check-lua` 和 `audit-residue` 扫一遍当前脚本。」

想自己手动体验工具链，请照着 **[五分钟上手（QUICKSTART.md）](QUICKSTART.md)** 跑一遍素材查询和自带「翻色棋」的本地预览；完整任务路由见 **[SKILL.md](SKILL.md)**。

---

## 运行环境与常用命令

在 Windows x64 下，从游戏工程里这样调用：`& "<Skill绝对路径>\run.cmd" <工具> [参数]`。相对路径按当前目录解析。

| 用途 | 需要什么 / 怎么用 |
|---|---|
| **基础依赖** | 本机需 Python 3.10+。Lua 5.3.0 解释器已随包附带，无需另装。素材/音效查询、GIA/日志解析、`inventory-sb3`、`audit-residue`、`perf-report` 仅依赖 Python 标准库。 |
| **本地渲染预览** | 生成预览图、像素转换、风格采集需要 Pillow（`pip install -r requirements.txt`）。不想出图时，可用 `verify --no-render` 做无图模拟。 |
| **图片转控件** | 规则网格像素画用 [`pixel2lua`](references/pixel-reconstruction.md)；[柔边插画拟合](references/mw-splat.md)随包附带 Windows x64 原生程序，另需安装 [`mw-splat` 依赖](assets/mw-splat/requirements.txt)。 |
| **云端素材搜索与试听** | 用 `.\run.cmd ugc-search`，需要 Node.js 22+（数据源见[素材搜索与预览](references/ugc-asset-search.md)）。 |
| **游戏脚本静态检查** | 用 `.\run.cmd check-lua 游戏.lua`。 |
| **修改工具链后自检** | 运行 `.\run.cmd release-check`（22 项离线回归测试）。 |

其他平台、指定 Python 解释器及内置预览字体的详细说明，见[运行环境说明](assets/bin/README.md)。

---

## 作品展示与反馈

如果你用这套 Skill 做出了千星奇域 2D 小游戏，或在使用中遇到新版本千星编辑器 API 变化、工具 Bug，欢迎提交 **Issue** 或 **PR** 分享关卡与改进建议！

---

## 资料来源与许可

### 官方离线文档

内置两份米哈游官方文档快照（2026-10-20 版）：

- [客户端 Lua API](references/lua-client-control-api.md)
- [客户端控件及脚本使用指南](references/client-control-script-guide.md)

编辑器更新后，如果字段或表现对不上，以对应版本的官方文档为准。

### 内置索引与样例

- 图片与音效索引：整理自游戏配置，并经过人工复核。
- 图标合集截图：用来核对外观。
- 包内另附：
  - 基础控件导入包（`[PACKAGE]LUA2D_UIBases.gia`）
  - 本地验证用的翻色棋样例（[FlipGame.lua](references/ProjectTimeTwo/FlipGame.lua)）
  - 拟合测试小样
- 相关游戏素材和字体的权利归各自权利人所有。

### 致谢与第三方组件

- 搭建、排错和上架清单整理自实战项目记录。
- 柔边插画拟合器 `mw_splat` 源自 [BillGoldenWater/mw_splat](https://github.com/BillGoldenWater/mw_splat)，遵循 [`MPL-2.0`](assets/mw-splat/MPL-2.0.txt) 许可。
- [云端素材搜索与预览](references/ugc-asset-search.md)（`ugc-asset-search`）源自 [ugc-asset-search-dsh-plugin](https://github.com/xiaomoL444/ugc-asset-search-dsh-plugin)，公开素材数据与在线页面由沫沫的 [千星奇域音效与素材工具](https://tool.xiaomol444.xyz/SoundEffectPlayer) 提供。感谢沫沫！

### 开源许可

- 本社区项目主体采用 [MIT License](LICENSE) 分发。第三方组件的许可见各自的原项目或随附说明。
- 随包附带的 Lua 二进制，版权与许可说明见[运行环境 · 许可](assets/bin/README.md#许可)。
- `assets/mw-splat/` 保留 MPL-2.0 许可。
