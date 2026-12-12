# 图片资产索引（1543 条，按 ID 查属性）

这是编辑器素材库里 **1543 条 2D 图片资产**的机器可读清单（assetID 100001–112042，无重复、无缺号跳跃以外的空洞）。每条都写了：

- 它长什么样、属于哪一类；
- 能不能染色、能不能裁切、能不能非等比拉伸；
- 该放在哪一层、和哪些素材配套。

它就是[千星 .gia/.gil 文件解析](gia-parse.md)里提到的那份「1543 条 UI_ASSETS」。当时只有网页版，现在有了结构化版本。**像「100053 长什么样、能不能改色」这类问题，查它就能回答，不必去翻索引页图片；合集图只用来确认外观。**

## 先读这段：不要整读数据文件

原始清单有 5.4 MB，直接读进上下文会一次吃掉几十万 token。所以它被拆成三个文件，**只允许用脚本按条件过滤**：

| 文件 | 体积 | 用途 | 能不能直接读 |
|---|---|---|---|
| `assets/asset-digest.tsv.gz` | 65 KB（解压 261 KB） | 每行一个资产：ID、类别、角色、使用方式、可染色、可裁切、拉伸策略、层级、40 字外观摘要 | **不要整读**。用 `query-assets.py` 过滤 |
| `assets/asset-index.jsonl.gz` | 443 KB（解压 2.6 MB） | 完整 JSON，一行一个资产，字段与原文一致 | **不要读**。它是二进制压缩文件，读不出内容，就是为了挡住误整读；要看详情用 `query-assets.py --full` |
| `assets/query-assets.py` | 6 KB | 查询脚本，见下节 | 可以读，读它就知道怎么查 |

```bash
cd <Skill 目录>/assets
python query-assets.py --stats                          # 各字段分布
python query-assets.py --category item --limit 10        # 按类别筛
python query-assets.py --grep 金币 --limit 10            # 关键词搜外观描述
python query-assets.py --tint allow --aspect free --limit 10
python query-assets.py --id 100001,106025 --full         # 看完整 JSON
```

一次只打印 ≤25 条（`--limit` 可调）。筛完再决定要不要去读合集图看外观。

## 数据分三层，可信度不同

| 层 | 条数 | 含义 |
|---|---|---|
| `facts` | 1457 | 从素材本身提取的属性。字段齐全、可批量用 |
| `overrides` | 86 | **人工逐张打开原始 PNG 复核**过的条目：同名 `desc`/`visual_summary` 更准确，另有 `visual{}`（主体、轮廓、填充、透明、主色、方向、烘焙文字）、`render{}`（保比例／可染色／可遮罩／可填充）、`assembly_guidance`（怎么拼）、`tags`、部分还有 `interaction`/`state`/`state_assets`/`relations`/`tier` |
| `verified_scopes` | 9 | 进一步实证过的维度，如 `container_layout`、`state_mapping`、`pairing`、`frontend_adaptation`（见 106033、106053、107001、107089、107146、107214、107215、107229、107253） |

- 同一字段两层都有时，**以 `overrides` 为准**。
- 另有两个字段，可以用来判断这条结论有多硬：`inspection_method`（用了哪些方式看过）、`review_notes`（复核备注）。

`asset-digest.tsv.gz` 已经替你做完了这个合并：

- `render.tintable`（布尔）归一成 `allow`/`forbid`；
- `render.preserve_aspect` 归一成 `preserve`/`free`；
- `overrides` 优先于 `facts`。

所以「86 条 null」在精简表里已经落到 `allow` 或 `forbid`，见下面的 `tint` 计数。

## 关键字段

| 字段 | 取值 | 怎么用 |
|---|---|---|
| `category` / `subcategory` | 见下节分类表 | 先按类别缩小范围，再逐个看描述 |
| `ui_role` | `container_background`、`button_icon`、`item_icon`、`decoration`、`container_border`、`button_background`、`tab_background`、`progress_track`、`primitive_fill`… | 决定它该当底板、图标还是装饰 |
| `usage_mode` | `standalone` 1036 / `container` 464 / `overlay` 43 | `container` 是**底板或容器皮**，不是素材图本身；`overlay` 是叠加光效 |
| `tint` | `forbid` 1236 / `allow` 272 / `monochrome_only` 35 | **最常踩的坑**：绝大多数素材不能改色 |
| `crop` | `forbid` 等 | 能不能裁 |
| `aspect`（TSV 列及 `--aspect` 筛选项） | `preserve` / `free` | `preserve` 需要保留比例。原始记录见 `facts.aspect_ratio`，人工复核见 `overrides.render.preserve_aspect` |
| `resize_policy` / `crop_policy` / `tint_policy` | 自然语言说明 | 描述背后的原因，取更具体的那条 |
| `rotate` / `repeat` | `allow` / `forbid` | 能不能旋转、平铺 |
| `preferred_layer` / `anchor` / `parent_requirement` / `occlusion_policy` | — | 该挂哪层、以哪为锚、需要什么父级、哪些部位不能遮 |
| `pairing` | 自然语言 | 配套素材（按钮底＋按钮框、槽位＋底） |
| `assembly_guidance` | 仅 overrides | 容器类素材的拼装顺序与注意事项 |
| `semantic_action` | 如 `broadcast_voice` | 图标代表的操作语义 |
| `baked_text` | `null` 或文字 | 图上是否已烘焙文字；有文字时不能当可复用图标 |
| `layout` / `container_layout` | 464 / 79 条 | 容器类素材的分区、内边距、可放内容区 |
| `features` / `motifs` / `function_tags` / `style_tags` / `variant_tags` | 数组 | 关键词检索（形状、题材、用途、风格、状态变体） |
| `review_required` | 22 条 | 自动提取存疑、需人工确认 |

## 分类分布（按条数）

| 类别 | 条数 | ID 区间 | allow | monochrome_only | 主要 ui_role（最多两项） |
|---|---:|---|---:|---:|---|
| `frame_background` | 443 | 106001–107402 | 37 | 1 | `container_background` 220、`button_background` 97 |
| `sprite` | 327 | 104001–105317 | 0 | 0 | `decoration` 327 |
| `icon_action` | 186 | 100101–110053 | 78 | 33 | `button_icon` 186 |
| `item` | 139 | 111001–111139 | 0 | 0 | `item_icon` 139 |
| `icon_element` | 106 | 102001–103132 | 0 | 0 | `element_icon` 106 |
| `text_symbol` | 75 | 109001–109075 | 75 | 0 | `decoration` 75 |
| `button_art` | 71 | 101001–106053 | 0 | 1 | `button_icon` 70、`button_background` 1 |
| `icon_event` | 60 | 101071–103148 | 0 | 0 | `decoration` 60 |
| `avatar` | 42 | 112001–112042 | 0 | 0 | `item_icon` 42 |
| `frame_border` | 34 | 106002–106090 | 30 | 0 | `container_border` 34 |
| `frame_decoration` | 24 | 106047–108020 | 19 | 0 | `decoration` 21、`foreground_decoration` 3 |
| `status_icon` | 15 | 100122–100170 | 15 | 0 | `warning_indicator` 2、`time_indicator` 2 |
| `overlay` | 7 | 100118–106060 | 4 | 0 | `foreground_decoration` 7 |
| `indicator` | 6 | 100111–100142 | 6 | 0 | `state_indicator` 3、`quest_or_attention_indicator` 2 |
| `shape_primitive` | 5 | 100001–100005 | 5 | 0 | `primitive_fill` 3、`decoration` 1 |
| `map_marker` | 2 | 100128–100167 | 2 | 0 | `position_indicator` 2 |
| `frame` | 1 | 100006 | 1 | 0 | `container_border` 1 |

## 四条硬规则

1. **`tint: forbid` 的 1236 条一律不可改色。**
   - 想换配色只能换素材，不能靠 `imageColor` 硬拽。
   - `monochrome_only` 只能单色染色。
   - `null` 表示没标注，**不等于允许**，要以 `desc`/`visual_summary` 佐证并实机确认。
2. **`usage_mode: container` 的 464 条是底板/容器皮**，几乎全在 `frame_background`（429）与 `frame_border`（34）。
   - 别把底板当图标用。
   - 也别把它当成可拉伸任意比例的图。
3. **`crop: forbid` 不能裁**；`aspect_ratio: preserve` 不能非等比拉伸。要拉伸成任意长宽比，先确认它是 `free`。
4. **画直角像素底板用 `100001` 实心正方形。** 这些底板会改变边缘外观：106002–106030 这批「软边/圆角轮廓」，以及 106045、106053 这类带圆角或深色底的底板。

## 怎么查

纯白可拉伸底、可改色的直角方块只有 `100001`：256×256 纯白实心正方形，四边贴满画布，无描边，可非等比拉伸。

从技能目录按界面角色、染色和拉伸条件筛选：

```powershell
.\run.cmd query-assets --tint allow --aspect free --ui-role container_background --limit 20
.\run.cmd query-assets --id 106025,106033 --full          # 指定 ID 看完整 JSON
```

需要在 Python 里做更复杂的组合时，读精简表即可，别读 `.gz`：

```python
import csv, gzip, pathlib
with gzip.open(pathlib.Path(r"<Skill 目录>/assets/asset-digest.tsv.gz"), "rt", encoding="utf-8") as fh:
    rows = list(csv.DictReader(fh, delimiter="\t"))

# 例：找可改色、可非等比拉伸的底板
for r in rows:
    if r["tint"] in ("allow", "monochrome_only") and r["aspect"] == "free" \
       and r["ui_role"] in ("container_background", "button_background"):
        print(r["assetID"], r["category"], r["desc"])
```

需要 `facts`/`overrides` 的原始嵌套字段（`layout`、`assembly_guidance`、`interaction` 等）时，用 `query-assets.py --id <ID> --full` 单取，不要解压整个文件。

## 与图标合集索引怎么分工

- **先查本清单**：确定 ID 存在、类别对不对、能不能染色/裁切/拉伸、该放哪层、和谁配套。这一步不用读图。
- **再读[图标合集索引](icon-catalog.md) 的合集图**：确认外观、风格、细节，挑出要用的编号。
- **最后报给用户**：编号 + 外观描述 + 用途，让用户确认；引用以编辑器资源选择器实际可选为准。

清单里 `visual_summary` 平均只有 32 个字，够判断类型，不够判断美观。所以**不能只靠它挑「好看的那个」**。
