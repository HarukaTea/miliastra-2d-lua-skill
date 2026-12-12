---
name: miliastra-2d-lua
description: 开发、美化与排查《原神》千星奇域（Miliastra）2D 单人 Lua 小游戏，支持 GameRoot 脚本、本地验证、Scratch .sb3 移植、.gia / .gil 导出包与 Beyond_Debug_Log 日志解析。可检索预览 UI 图标、音效、特效与 BGM，准备上架物料，将像素画和柔边插画转为控件。
license: MIT
---

# 千星奇域 2D 单人小游戏

这个 Skill 用来做《原神》千星奇域里的 2D 单人 Lua 小游戏：出方案、写代码、调美术、修 Bug、找素材、准备上架，都能管。

**谁干什么**

- **AI**：在工作区写好完整代码，并说清楚编辑器里要怎么配。
- **用户**：自己在千星编辑器里搭容器、贴脚本、上传试玩。
- 默认按 PC 键鼠操作来设计。
- 用户没明确要求，就**别碰《原神》的本地数据目录**。

---

## 按任务找入口

### 先出方案，暂不写代码

照[关卡设计稿模板](references/level-design.md)把规则、操作、数值和一局怎么玩写清楚，标准是：别人拿着这份稿子就能做出来、玩得通。

用户说要先看方案的话，交完稿就停下，等确认了再写代码。

### 做新游戏 / 换玩法 / 从 Scratch 搬过来

1. 写 Lua 之前先读[编码指南](references/coding-guide.md)。
2. 手上有 `.sb3` 原稿，先用 `inventory-sb3` 把角色和广播清点一遍（见[工程辅助工具](references/project-tools.md)）。
3. 搭环境看[编辑器指南](references/editor-guide.md)：
   - 全新工程 → 看第一部分；
   - 已经有宿主和模板 → 看第二部分，模板索引沿用工程里现成的。

### 改脚本 / 修 Bug / 查卡顿

1. 先读三样：当前挂着的脚本、`progress/PROJECT_STATUS.md`（有的话）、[编码指南](references/coding-guide.md)。
2. 按现象翻[故障案例库](references/casebook.md)和[项目错题集](references/mistake-notebook.md)，看以前有没有踩过。
3. 用工具查（用法都在[工程辅助工具](references/project-tools.md)）：
   - `check-lua`：查调用写错、生命周期出错；
   - `audit-residue` + `perf-report`：查越玩越卡、东西没清干净。

### 看试玩日志 / 拆导出包

| 文件 | 命令 | 参考 |
|---|---|---|
| `Beyond_Debug_Log` 里的试玩日志 `.gia` | `dump-log <文件> --dedupe` | [日志格式](references/log-format.md) |
| 编辑器导出的素材组 `.gia`、场景 `.gil` | `dump-gia <文件> --stats` | [导出文件解析](references/gia-parse.md)（含原样复刻规则） |

### 查 API / 对编辑器操作 / 本地预览

- 函数怎么调、字段能不能读写 → [客户端 Lua API](references/lua-client-control-api.md)
- 控件怎么运作、怎么互相通信 → [客户端控件及脚本指南](references/client-control-script-guide.md)
- 菜单在哪、线怎么接 → [编辑器指南](references/editor-guide.md)
- 代码改完 → 用 [`verify`](references/local-preview.md) 在本地跑一遍。入口信号、模板索引、期望看到的界面，都要填**真实值**。

### 找游戏自带的图片、图标、音效

- **图片 / 图标**：用 `query-assets` 筛[图片资产索引](references/asset-index.md)，重点看能不能染色、能不能拉伸；再按编号打开对应的[图标合集页](references/icon-catalog.md)确认长相。
- **音效**：用 `query-audio` 查[本地音效索引](references/audio-index.md)。
- 回复时写清楚：**名称、ID、用途**。

### 按感觉搜音效 / 特效 / BGM，并在线试听

用 `ugc-search`，按 `prepare` → `search` → `details` → `preview` 四步走，详见[素材搜索与预览](references/ugc-asset-search.md)。

只是来找素材的话，看这一篇就够了，上面那些 Lua 开发资料都不用读。

### 准备上架

照[上架发布素材与成就清单](references/publication-materials.md)逐项准备、逐项核对：

- 图：1 张封面 + 4 张展示图 + 1 张 `.jpg` 加载教学图
- 文案：玩法说明（200 字以内）+ 关卡描述（5000 字以内）
- 成就：5 个普通成就 + 1 个极致成就

---

## 图片处理与进阶专题

### 配色与风格参考

| 风格 / 需求 | 看这个 |
|---|---|
| 复古像素 | [复古像素风格](references/style-pixel.md) |
| 卡通奶油洛克王国风 | [配色方案](references/color-palette.md) |
| 星布谷地温馨生活卡通风 | [星布谷地卡通风格](references/星布谷地卡通风格.md) |
| 从参考视频或截图里提取配色卡 | [风格库](references/style-library.md) |

### 把一张图变成控件拼图（按画风选一个）

| 原图长什么样 | 用哪个工具 |
|---|---|
| 规整的网格像素画 | [`pixel2lua` 像素画还原](references/pixel-reconstruction.md) |
| 有柔和明暗过渡的立绘、发光小物件，且五官眼神、细茎这类细节必须保住 | [`mw_splat` 柔边插画拟合](references/mw-splat.md) |

### 其他专题

- **布局还原、移动手感、动效配音效、官方成功结算** → [Lua 实现专题](references/lua-topics.md)，只读这次用得上的小节。
- **手柄**：千星原生手柄导航、焦点框、四边安全区 → [手柄优化](references/controller-optimization.md)
- **网页版**：把小游戏同步做一份浏览器能玩的版本（支持网页手柄）→ [HTML 试玩版还原](references/html-playable-preview.md)

---

## 命令行工具怎么跑

在 Skill 根目录打开 PowerShell：

```powershell
.\run.cmd <工具名> --help
```

在游戏工程目录里调用：

```powershell
& "<Skill绝对路径>\run.cmd" <工具名> [参数]
```

输入输出的相对路径，一律按**当前所在目录**算。

**额外依赖**

- `ugc-search` 需要 Node.js 22+。
  - `preview` 默认在前台开一个本地 HTTP 服务，闲置 1800 秒自动退出，可用 `--idle-seconds` 改。
  - 自动化调用时用 `--out <html文件>` 直接写出预览页然后退出；确实要访问本地 URL，再把服务放到后台跑。
- 使用 `mw-splat` 前，用运行工具的 Python 解释器安装[拟合依赖](assets/mw-splat/requirements.txt)。

  ```powershell
  python -m pip install -r assets/mw-splat/requirements.txt
  ```

---

## 注意事项

- **别把大的 `.tsv` / `.gz` 索引整份读进上下文。** 先用查询脚本或日志脚本过滤；图标合集也只打开查到的那一页。
- 改了这个 Skill 之后，跑一次 `.\run.cmd release-check` 做离线自检。
- 第一次用 → [五分钟上手](QUICKSTART.md)
- Python、Pillow、自带 Lua 或预览字体出问题 → [运行环境说明](assets/bin/README.md)
