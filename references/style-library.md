# 参考视频与截图 → 项目风格库

看到别人做的千星奇域作品界面很好看，想留下来当参考时，**别把几百兆的录屏塞进仓库**。原因有三个：

- 视频体积大；
- 涉及他人作品权利；
- AI 也没法直接读视频。

真正能检索、能比对、能抄进代码里的，其实只有三样小东西：

| 存下来的文件 | 体积 | 干什么用 |
|---|---|---|
| 关键帧拼图 `style-cards/<slug>-frames.png` | 几百 KB | 一眼回想这套界面长什么样（跟后续自己跑的 `<slug>.png` Lua 预览图分开存，互不覆盖） |
| 数字化摘要 `style-digest.tsv` | 一行几十字节 | 按明暗、饱和度、线条密度、主色或用途标签快速筛选 |
| 风格卡片 `style-cards/<slug>.md` + `.json` | 2–3 KB | 记清楚画布尺寸、色号、字号间距，以及「哪些能靠千星控件做出来、哪些做不到」 |

原始录屏留在你自己的硬盘里就行。如果用户明确要求把某几张截图收进项目风格库当对照图，要标清楚哪张是原始参考图、哪张是本地渲染预览，别混在一起。

> 如果用户直接点名要「卡通奶油洛克王国风」「星布谷地卡通风」或「复古像素风」，不用自己建库，直接用现成的[配色方案](color-palette.md)、[星布谷地卡通风格](星布谷地卡通风格.md)或[复古像素风格](style-pixel.md)即可。下面这套工具专门用来采集和管理项目自己的参考卡片。

---

## 1. 采集风格卡（`style-ingest`）

在 Skill 根目录下，用 `.\run.cmd style-ingest` 调用。

- 如果在游戏工程目录里跑，把 `run.cmd` 写成绝对路径。
- `--out` 等相对路径，按你当前所在目录解析。

```powershell
# 从录屏抽帧建卡（需要 FFmpeg）
.\run.cmd style-ingest 录像.mp4 --slug neon-sweeper --title "霓虹扫雷" --tags 暗色,霓虹,网格 --out 风格库

# 直接拿现成截图目录或单张图片建卡（无需 FFmpeg，本机有 Pillow 即可）
.\run.cmd style-ingest --frames 截图目录 --slug paper-cut --title "剪纸风" --out 风格库

# 先试跑看一眼会抽到哪几帧（只生成 <slug>-draft.png，不改正式卡片和索引）
.\run.cmd style-ingest 录像.mp4 --slug test --dry-run --out 风格库
```

### 裁剪局部、指定时间点与去重

如果录屏前几秒是黑屏标题，或者只想提取屏幕中间某块面板的配色，可以加上裁剪、定点取帧和去重参数：

```powershell
# 按左上角 (120,80) 裁一块 960×540 的区域，并去掉完全重复的截图
.\run.cmd style-ingest --frames 截图目录 --crop "120,80,960,540" --dedupe --slug panel --title "面板参考" --out 风格库

# 指定抽第 1 秒、2.5 秒和 00:10 三帧，先 --dry-run 检查拼图合不合适
.\run.cmd style-ingest 录像.mp4 --times "1,2.5,00:10" --crop "120,80,960,540" --dedupe --slug panel --dry-run --out 风格库
```

各参数说明：

- **`--title` 与 `--slug`**
  - `--title` 是给人看的中文卡名；`--slug` 是文件名和命令行标识。
  - 不传 `--slug` 时，会自动拿目录名或去掉扩展名的文件名来转换。
  - 重跑同一个 `--slug` 时，只刷新三处：索引行、JSON 里的自动统计字段、Markdown 里 `style:auto:start/end` 标记之间的自动区。
  - 你在标记外手写的分析总结，以及 JSON 里的 `design` 设计参数，都会完好保留。不传 `--title` / `--tags` 时也会沿用旧值。
- **`--crop X,Y,宽,高`**
  - 先按图片 EXIF 方向转正，再从左上角裁出同一块矩形，用它来算拼图、色板和明暗指标。
  - 只要有一张候选图越界，就会报错停下。不会偷偷补黑边或截断。
- **`--times`**
  - 只对视频生效。支持秒数、`MM:SS` 或 `HH:MM:SS`，用逗号分隔。
  - 优先级高于默认的 `--n` 均匀抽帧（默认在视频 `5%～95%` 区间均匀取帧）。
  - 填了超出视频时长的时刻，会直接报错。
- **`--dedupe [容差]`**：裁剪后执行去重。
  - 不带数值：只合并尺寸、可见像素 RGB 和透明度完全一致的帧（忽略全透明像素底下的隐藏 RGB）。
  - 带数值，如 `--dedupe 1.5`（范围 `0–255`）：把图缩成 `64×64`，比较预乘 Alpha 后的平均色差，过滤掉几乎没动的画面。
  - **注意**：容差设太大，可能把只有小字变化的帧也滤掉，建议先加 `--dry-run` 看一眼。去重减少的帧数不会自动补抽。

跑完后会在 `--out` 目录下生成这套结构：

```text
风格库/
├── style-digest.tsv                 ← 一行一卡，供检索脚本快速扫描
└── style-cards/
    ├── neon-sweeper.md              ← 人读的风格分析卡
    ├── neon-sweeper.json            ← 机器读的采样统计（selection/metrics）与设计参数（design）
    └── neon-sweeper-frames.png      ← 关键帧横向拼图（每帧宽 480）
```

### 自动计算的画面指标怎么看

| 指标字段 | 怎么算出来的 | 读数参考 |
|---|---|---|
| `brightness` | 画面亮度均值（`0–255`） | `< 60` 明显偏暗，`> 180` 明快浅底 |
| `saturation` | HSV 饱和度均值（`0–1`） | `< 0.2` 接近黑白灰，`> 0.6` 高彩鲜艳 |
| `contrast` | 亮度标准差 | `< 30` 柔和低反差，`> 70` 明暗硬朗 |
| `density` | 边缘梯度 `> 12` 的像素占比 | 反映线条/描边有多密（满屏网格线密度会很高，不代表文字信息量） |
| `dark_ratio` | 亮度 `< 60` 的像素占比 | 深色区域占画面的比例 |
| `palette` | 最多 3 个主色 + 3 个强调色 | 帧内按不透明度加权，跨帧等权平均（全透明图色板为空；细到 1–2px 的霓虹线在缩略量化时可能会被底色吃掉，精准取色请直接看拼图原图） |

### 没装 FFmpeg 怎么办？

只有抽视频帧才用得到 FFmpeg。按省事程度选一条就行：

1. **一键拉取便携版（推荐）**：跑 `.\run.cmd get-ffmpeg`，自动下载到 `assets/bin/ffmpeg/`，只供本 Skill 使用，不污染系统环境变量。
   - 国内下得慢，可加 `--source btbn`；
   - 只想看装没装，加 `--check`。
2. **不装，直接截几张图**：播放器暂停，用 `Win + Shift + S` 截 3～5 张代表画面（主菜单、游玩中、弹窗/结算），放进文件夹跑 `--frames` 即可。零额外依赖，还能精准挑出最想学的那几帧。
3. **手动安装**：运行 `winget install --id Gyan.FFmpeg`；或者把下载解压出的 `ffmpeg.exe` / `ffprobe.exe` 放进 `assets/bin/ffmpeg/`。缺 `ffprobe` 也能抽帧，只是少了时长和帧率信息。

---

## 2. 检索风格卡与生成总览（`query-style` / `style-gallery`）

建好几张卡之后，用 `--db 风格库/style-digest.tsv` 筛选。可以按用途、题材、氛围、关键词、明暗或相近色号筛，也可以一键生成图文总览表：

```powershell
# 按设计维度筛选（同一参数内逗号代表“或”，不同参数之间取“且”）
.\run.cmd query-style --db 风格库/style-digest.tsv --use 菜单 --theme 动物
.\run.cmd query-style --db 风格库/style-digest.tsv --use 棋盘 --mood 安静

# 按关键词命中数检索（空格或逗号分词，会打印命中了哪些词）
.\run.cmd query-style --db 风格库/style-digest.tsv --search "糖果色 回合 时间轴" --limit 2

# 按客观画面指标筛选
.\run.cmd query-style --db 风格库/style-digest.tsv --dark                      # 偏暗风格（亮度<80 或暗部>40%）
.\run.cmd query-style --db 风格库/style-digest.tsv --tag 霓虹,网格              # 命中任一标签
.\run.cmd query-style --db 风格库/style-digest.tsv --density-min 0.03          # 线条/描边较密
.\run.cmd query-style --db 风格库/style-digest.tsv --palette-near "#FF3B7A"    # 按最近色距排序

# 查看单张卡片的设计参数或完整内容
.\run.cmd query-style --db 风格库/style-digest.tsv --slug panel --params
.\run.cmd query-style --db 风格库/style-digest.tsv --slug neon-sweeper --full

# 生成可视化总览（默认输出到索引同目录的 gallery.png 和 gallery.md，也可加 --out 另存）
.\run.cmd style-gallery --db 风格库/style-digest.tsv
```

`style-gallery` 生成总览封面时，按页面顺序挑第一个有图的视图展示。同一个页面里，如果有跑出来的 Lua 预览图，会优先于原始参考图。

---

## 3. 维护统一设计参数与导出 Lua 主题片段（`style-export`）

刚采集出来的卡片只有客观颜色统计。工具不会自作主张把排第一的色号当背景色。

真正要复用到代码里时，由人（或看过参考图的 AI）在 `style-cards/<slug>.json` 的 `design` 对象里填好结构化设计参数（`schema_version: 1`）：

| `design` 字段 | 记录什么 |
|---|---|
| `uses / themes / moods / summary` | 适用界面类型、题材、氛围词、一句话可复用特点 |
| `views[]` | 按页面分开记（比如主界面、设置弹窗各占一项，别把不同页面的尺寸配色混成一锅） |
| `reference / preview / example` | 相对索引目录的参考原图、Lua 预览图和示例脚本路径（没有就填 `null`） |
| `canvas` | 设计画布 `[宽, 高]`，换分辨率时据此等比缩放居中 |
| `tokens.colors` | `background`、面板、文字、强调色等语义色号（`#RRGGBB`） |
| `tokens.font_sizes / spacing / shape` | 字号（填数组代表字号区间）、间距与组件宽高/偏移 |
| `tokens.states` | 选中、按下、禁用等交互状态变化，用 `scope` 标明作用在哪个组件上 |
| `evidence / validation` | 色号是吸管采的还是目测估的、本地预览验证到了哪一步、用了多少控件 |

> 看不见的交互状态，老老实实填 `null`（代表未记录/未验证）。**别硬编默认值。**

填好 `design` 后，一条命令就能把指定页面的配色和尺寸导出成现成的 Lua 表片段：

```powershell
# 单页面卡片可省略 --view
.\run.cmd style-export --db 风格库/style-digest.tsv --slug panel --out panel-theme.lua

# 多页面卡片用 --view 指定要导出的页面 ID
.\run.cmd style-export --db 风格库/style-digest.tsv --slug menu --view settings --out settings-theme.lua
```

导出的文件是一段干净的 `local THEME = { ... }` 静态配置表：

- 十六进制色号已经自动转成 `Color(r, g, b, 255)`；
- 数值原样保留；
- `null` 会转成带注释提醒的 `nil`。Lua 表里访问 `nil` 键得到的就是空，**用之前记得补齐**；
- 字号如果是区间数组，先挑定一个具体字号，再赋给文本框。

把它直接贴进游戏脚本顶部，就能用 `THEME.colors.background` 等字段引用。不需要任何 `require` 或运行时主题框架。

### 容错与整库体检

- **更新是成组替换的**：每次更新卡片或总览，都先在临时文件里生成完，再成组替换。
  - 万一中途遇到文件被别的程序锁住、导致替换失败，会自动回滚；或者把未完成的备份留在 `.style-update-*/recovery.json` 里，供对照恢复。
  - **同一份风格库请串行更新**，别让多个写任务同时改。
- **整库体检**：平时可以跑 `.\run.cmd query-style --db 风格库/style-digest.tsv --check`，检查损坏的 JSON、非法色号，以及漏进 TSV 索引的孤立卡片。
  - 如果库里混进了坏卡，日常检索和总览会自动跳过坏卡，并打印具体报错字段。不会因为一张卡写错让整座库瘫痪。

---

## 4. 实战使用原则

1. **只学配色与排版节奏，绝不抠图盗用素材**。
   - 风格卡只用来参考明暗层次、字号比例和配色关系。
   - 别人视频里的角色立绘、专属纹样和字体都涉及权利归属。
   - 游戏里要用图片，请去本包的[图片资产索引](asset-index.md)挑官方自带素材，或按[布局与概念图](lua-topics.md#布局与概念图)用基础图元自己拼。
2. **一部作品合建一张卡**：别一帧建一张卡。卡建碎了，就没法做整体检索。
3. **帮用户挑风格时，先摆图和色号**：如果目标画风还没定、需要用户拍板，优先把候选卡的拼图、中文名、核心色板和布局特点摆出来，让用户直观地选。只追问真正影响落地的偏好：底色、圆角或信息密度。
