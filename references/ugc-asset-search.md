# 千星奇域素材搜索与在线预览

感谢沫沫提供原项目 [ugc-asset-search-dsh-plugin](https://github.com/xiaomoL444/ugc-asset-search-dsh-plugin)！

用途：按听感、画面特征或玩法场景，搜索千星奇域的**音效、视觉特效、BGM**，并在线试听/预览。

### 怎么运行

- 命令：`.\run.cmd ugc-search <子命令>`。
- 需要 Node.js 22+。
- 也可以用独立 Node 入口 `node assets/ugc-asset-search/scripts/search.mjs`，参数相同。
- 从游戏工程里调用时，传技能目录下 `run.cmd` 的绝对路径。

### 数据源与缓存

- 素材目录、AI 检索提示词、在线音视频预览，统一走沫沫的公开数据源：`https://oss.xiaomol444.xyz/ugc-tool-data`（网页版见 [千星奇域音效与素材工具](https://tool.xiaomol444.xyz/SoundEffectPlayer)）。
- 检索逻辑在本地跑。
- 索引缓存在用户目录下的 `.cache/ugc-asset-search-v1`。
- 可用 `--cache-dir <目录>` 指定其他缓存位置。后续离线查询沿用同一目录。
- 本地已有缓存就能直接离线检索。只有点开音视频预览时才需要联网。

> 如果只是查自带 UI 图片属性或本地音效表，直接看随包的[图片资产索引](asset-index.md)与[本地音效索引](audio-index.md)，更快。

## 1. 初始化目录与语言设置（`prepare` / `sync`）

### 开始检索前先跑 `prepare`

- 执行 `.\run.cmd ugc-search prepare`。
- 它返回三样东西：当前缓存状态、系统语言、官方 AI Search 的选词指南（`searchGuidance`）。
- 目录与提示词缓存 5 分钟内有效，不必重复拉取。
- 用户要求纯离线运行时，改用 `prepare --offline`。首次对旧缓存离线运行时，会自动从完整目录补建摘要。

### 遇到沙箱断网时

初次同步或缓存过期检查，可能因沙箱禁网报错。常见报错：

- `Initial cloud sync failed: fetch failed`
- `status: "stale"` 伴随 `syncError: "fetch failed"`
- `guidance.syncError: "PROMPT_UNAVAILABLE"`

处理步骤：

1. 按宿主环境的网络审批流程，单独跑一次 `sync`，拉取远端数据、更新本地缓存。
2. 然后切回 `prepare --offline` 离线检索。

补充：

- 本地已有旧目录（`stale`）时，也能直接继续查。
- 万一没拉到远端 `searchGuidance`，就按本文下方的选词规则执行。

### 善用 `searchGuidance`

返回的指南里提到的工具，对应本脚本的子命令如下：

| 指南里的名字 | 本脚本子命令 |
|---|---|
| `search_assets` | `search` |
| `get_assets` | `details` |
| `get_asset_catalog` | `prepare` |

按指南里的选词和筛选套路组织查询。

### 语言

- `locale` 可单独查询 `systemLanguage` 和 `locale`，不需要读取素材目录。
- 支持 `zh-CN`、`zh-TW`、`en-US`、`ja-JP`、`ru-RU`。其他系统语言自动回退到 `en-US`。
- 用户指定了语言就按指定的来；没指定就沿用 `prepare` 返回的 `locale`。
- 后续的 `search`、`details`、`preview` 保持同一语言。
- 用户给出的原始素材名和 ID 原样保留。
- 如果某条关键描述回退成了其他语言，回复时顺口提一句。

## 2. 检索与查看详情（`search` / `details`）

- `search --offline` 默认从标准输入读取 UTF-8 JSON。也可以传 `--input "<JSON文件绝对路径>"`。
- 单次可查一条；也可以用 `{"queries":[...]}` 一次并发最多 8 组查询。

在 Skill 根目录下的 PowerShell 调用示例：

```powershell
[Console]::OutputEncoding = $OutputEncoding = [System.Text.UTF8Encoding]::new($false)
.\run.cmd ugc-search prepare
'{"query":"点击","scope":"sound","matchOn":"audio","includeEffectAudio":false,"locale":"zh-CN"}' | .\run.cmd ugc-search search --offline
'{"ids":["sound:50049"],"locale":"zh-CN"}' | .\run.cmd ugc-search details --offline
```

### 按素材类型选参数

| 要找什么 | 参数 | 说明 |
|---|---|---|
| **纯音效** | `scope: "sound", matchOn: "audio", includeEffectAudio: false` | 只有用户明确接受拿视觉特效自带的音轨当音效用时，才把 `includeEffectAudio` 设为 `true`。 |
| **视觉特效**（按画面长相搜） | `scope: "effect", matchOn: "visual"` | |
| **视觉特效**（专门找自带声音的） | `scope: "effect", matchOn: "audio", filters: {"hasAudio": true}` | |
| **背景音乐（BGM）** | `scope: "bgm", matchOn: "audio"` | 关键词多用节奏快慢、主奏乐器和情绪氛围。 |

### 选词与翻页技巧

**特征词优先**

- 搜具体听感或画面表现：拆成几条简短直接的特征词，设 `searchType: "feature"`。
- 按玩法阶段帮忙推荐素材：可以先用 `searchType: "both"` 搜用途词，再补几组具体的声学/视觉特征词。
- 用户明确要求的类别和时长上限，放进硬过滤条件。
- 像“短促”“清脆”这类相对词，留到挑结果时横向对比。
- 靠用途联想出来的候选，要标明是推荐建议。

**控制条数与翻页**

- 用户没说要几条时，默认每轮最多挑 **15 个**不重复的素材。多组查询共享这个上限。
- 结果太少：换同义词，或把上次返回的 `nextCursor` 填进 `cursor` 翻页。
- 用户说“再来几个”：保持原查询条件不变，把已经推过的 ID 放进 `excludeIds` 排除掉。

**核实详情**

- `details` 每次最多接受 10 个 ID。
- 核对 11–15 个候选时，分两批传入 `ids`；也可用 `cards` 一次查询。
- 用返回的详情核对具体属性，比如：特效到底长什么样、带不带音轨、音轨听起来如何。
- 只向用户报告脚本真实返回的 ID、预览链接和有据可查的信息。**绝不编造编号。**

## 3. 在宿主中展示卡片与在线试听预览

### 卡片数据（`cards`）

- `cards --offline` 接受与 `preview` 相同的 JSON。
- `assets` 可含 1–50 个带 `id` 的对象。
- 返回素材卡片 `items` 和 `missingIds`。

### 优先用内联素材卡片插件

- **条件**：当前环境装有「千星奇域素材卡片」插件（支持 `show_asset_cards`）。
- **做法**：按推荐顺序直接传入真实 ID、简短匹配理由和语言，例如：
  `{"assets":[{"id":"sound:50049","reason":"短促清脆的按钮点击音"}],"locale":"zh-CN"}`
- **可选字段**：
  - 基于玩法场景推测的推荐项，可加 `matchType: "suggestion"`；
  - 命中特效自带音轨的，可加 `audioMatch: true`。

### 导出 HTML

1. 把上面的 JSON 保存为 `selection.json`。
2. 运行 `.\run.cmd ugc-search preview --offline --input selection.json --out preview.html`。
3. 命令写出预览页，返回一段 JSON 后立即退出。JSON 里有绝对路径 `file` 和未匹配编号 `missingIds`。

HTML 可以直接打开。播放云端媒体时需要联网。

### 通过本地 HTTP 试听

- 省略 `--out` 时，`preview` 在 `127.0.0.1` 启动服务，打印含 `url` 的 JSON，并占用前台。
- 默认空闲 1800 秒后退出。传入 `--idle-seconds 60` 可缩短到 60 秒。每次访问预览页会重新计时。
- 自动化调用需要 URL 时，可以在后台运行，然后在浏览器中打开返回的地址。

打不开时：

- Windows 沙箱拦住了内置面板访问本地回环端口：按宿主审批流程，在沙箱外启动这条 `preview --offline` 命令。
- 连浏览器面板都用不了：直接把脚本返回的媒体预览直链和挑选理由发给用户。注意：BGM 能否直接播放，取决于网易云音乐外链播放器的可用状态。
