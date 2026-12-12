# mw_splat 柔边插画与小素材原生拟合

`mw_splat`（边缘保真扩展版）适合把下面这些图还原成千星奇域客户端 UI 控件：

- 带柔和明暗过渡的彩色立绘；
- 发光矿石；
- 带细弯枝叶/穗尖的小道具；
- 需要保留眼神高光的角色头像。

这类图用它效果最好。

### 图片转控件时怎么选工具？

| 你的原图长什么样 | 用哪套工具 | 核心原理与产物 |
|---|---|---|
| 严丝合缝的网格像素画 | [`pixel2lua`（像素画还原）](pixel-reconstruction.md) | 按逻辑像素格合并同色缩放矩形（`100001`） |
| **有柔和阴影/高光过渡的插画、自然景物、精细小图标**，直接进 Lua 绘制 | **`mw_splat`（本篇）** | 混合**硬边几何（`100001` 方、`100002` 圆、`100003` 三角）+ 径向柔边光斑（`106057`）**，带眼神、刘海、细茎、尖角与毛刺精修，直接生成 `native.lua` 绘制函数 |

---

## 1. 环境准备与快速上手

### 依赖

- 原生搜索与拟合程序已经随包放在 `assets/mw-splat/win64/` 下（Windows x64 版 `learn.exe`、`illustration_search.exe`、`illustration_refine.exe`）。
- Python 侧只需要装 **NumPy** 和 **Pillow**。
- `vtracer` 可选：用于矢量色区辅助分割，不装也能正常跑。

```powershell
python -m pip install -r .\assets\mw-splat\requirements.txt
```

### 调用方式

- 在 Skill 根目录用 `.\run.cmd mw-splat` 调用。它会自动传入当前选定的 Python 解释器。
- 也可以直接调 `.\assets\mw-splat\Fit.ps1`。

下面用随包自带的透明底芦苇样例试跑，对照 192 和 96 两档预算：

```powershell
$out = Join-Path $env:TEMP 'miliastra-reeds-test'
.\run.cmd mw-splat -Illustration -InputPath .\assets\mw-splat\examples\reeds.png -OutputPath "$out\reeds-192" -Splats 192 -DisplayWidth 142
.\run.cmd mw-splat -Illustration -InputPath .\assets\mw-splat\examples\reeds.png -OutputPath "$out\reeds-96"  -Splats 96  -DisplayWidth 142
```

### 输出目录里的四样东西

| 文件 | 内容 |
|---|---|
| `native.png` | 按真实图元离线合成的效果预览图 |
| `native.json` | 图元几何与颜色的中间数据。之后想压低控件数，可以直接拿它继续压，不用从头训练 |
| `native.lua` | 可直接接入千星 Lua 的绘制函数（接入模板见下文第 5 节） |
| `illustration-report.json`（或 `report.json`） | 记录预算上限 `budget`、实际用到的控件数 `controls`（**不透明底色也会占 1 个控件**），以及各局部精修步骤的取舍结果 |

---

## 2. 四种起稿模式与二次压缩

按原图类型选对应的开关：

| 原图类型 | 模式 | 关键开关 |
|---|---|---|
| 彩色插画、头像、自然景物 | A（最常用） | `-Illustration` |
| 显示尺寸较小的图标 | B | `-NativeShapes` + `-AutoBudget` |
| 有连续明暗体积的透明彩绘小物件 | C | `-PaintedArt` |
| 双色平涂线稿 / 已有高配稿要瘦身 | D | `-LineArt` / `-CompressNativePath` |

### 模式 A：彩色插画、头像与自然景物（`-Illustration`，最常用）

**适合**：带渐变明暗、发束、眼神、衣褶或弯茎穗尖的彩色 PNG / JPG。

**参数**：

- `-Splats`：图元上限，支持 `1–2500`。
- `-DisplayWidth`：控制导出预览宽度，含原图透明留白。

```powershell
.\run.cmd mw-splat -Illustration -InputPath .\素材\头像.png -OutputPath .\out\avatar-300 -Splats 300 -DisplayWidth 256
```

它会在后台自动串起整套局部精修：

- 成对眼睛的虹膜与高光约束；
- 额前刘海发束收尖；
- 连续肤色的柔边过渡；
- 凹口两侧成对尖角修补；
- 细长笔画越界时收短；
- 小预算（`<= 256`）下的混合求解择优。

### 模式 B：小图标自动试算预算与分区调剂（`-NativeShapes` + `-AutoBudget`）

**适合**：游戏内显示尺寸较小（比如 32～80 像素宽）的道具图标、放大镜、状态徽标。

**工作方式**：

1. 从低档往上自动试探预算。
2. 每一档都要同时过两道门禁：严格的边缘毛刺门禁（`edge_gate`）和内部细节门禁（`fidelity_gate`）。
3. 在都过关的档位里，挑最省控件的一档。

```powershell
.\run.cmd mw-splat -InputPath .\assets\mw-splat\examples\lens.png -OutputPath "$env:TEMP\lens-auto" `
  -NativeShapes -PreserveInnerDetail -SplitParts -AutoBudget -StartSplats 8 -Splats 24 -DisplayWidth 32
```

> 想重点保住某块细节（比如角色脸部或武器铭文），可以额外传一张与原图等大的灰度权重图：`-FocusPath 权重.png`。越亮的地方分到的权重越高。

### 模式 C：带连续明暗体积的透明彩绘小物件（`-PaintedArt`）

**适合**：矿石、药水瓶、宝石这类透明底素材——最长边不大，但内部有细腻的明暗冷暖过渡。

**参数**：

- `-WorkingSplats`：起稿时的工作预算。
- `-Splats`：最终导出上限。

```powershell
.\run.cmd mw-splat -InputPath .\素材\矿石.png -OutputPath .\out\ore -PaintedArt -SplitParts -DisplayWidth 48 -WorkingSplats 140 -Splats 180
```

### 模式 D：双色平涂线稿（`-LineArt`）与已有高配稿二次瘦身（`-CompressNativePath`）

- **双色透明底线稿起稿**：会自动优先保住眼睛、嘴形等独立小色块。
  ```powershell
  .\run.cmd mw-splat -InputPath .\素材\线稿.png -LineArt -WorkingSplats 232 -DisplayWidth 64 -Splats 184 -OutputPath .\out\lineart
  ```
- **已有高配稿二次瘦身**：手里已经有一份效果很好的高预算 `native.json`，想按游戏内实际的小显示尺寸把控件数压下来（比如同屏要刷十几个小怪）：
  ```powershell
  .\run.cmd mw-splat -InputPath .\素材\角色.png -CompressNativePath .\out\avatar-300\native.json `
    -PreserveInnerDetail -DisplayWidth 64 -Splats 120 -OutputPath .\out\avatar-120
  ```

---

## 3. 图元预算怎么定才不浪费？

**黄金原则：先按游戏里的实际显示大小，做一版够清楚的参照稿；再结合同屏峰值往回省。**

| 素材在画面里的角色 | 建议先试哪几档 `-Splats` | 肉眼重点看什么 |
|---|---|---|
| 32～48px 简单几何小图标 | `-AutoBudget` 上限给 `24～48` | 镂空圆孔透不透底、细框线有没有断 |
| 带弯茎、叶脉、五官的小物件/小怪 | 先比 `96` 与 `192`（极简剪影可试 `32～60`） | 细枝连不连贯、耳尖/翼膜弧线有没有变方头（例如芦苇 40 档会断茎，近景看选 192 档，缩到 44px 做远景装饰 96 档就够） |
| 近景半身头像、主视觉道具 | 先比 `300 / 600 / 900`（特写大图可试 `1200～1800`） | 眼神高光、手指、发梢层次与脸颊柔和明暗 |
| 大幅背景插画或复杂建筑 | 挑玩家视线集中的区域比 `600 / 900 / 1800` | 在目标分辨率下对比台座、灯沿等关键转折的清晰度 |

### 算同屏总账，别漏项

整场控件峰值 = **单个素材的 `controls` × 同屏最大同时出现个数** + 界面 HUD / 血条 / 弹道池 / 父容器节点。

例子：同屏有 8 只蝙蝠，每只从 12 个图元加到 32 个，就会多吃掉 160 个活跃控件。

分配建议：

- 主角和近景立绘：大方给预算。
- 成群刷新的杂兵和远景挂件：用 `-CompressNativePath` 压到刚好看清轮廓即可。

---

## 4. 常见问题调优与透明/动作避坑

### 耳尖变平头、细茎断掉、眼睛或叶脉没了

1. 同一张图先明显调高一档 `-Splats`，看是不是单纯预算不够。
2. 如果总预算够了、唯独一处糊：
   - 用灰度图传 `-FocusPath`，给那块加权；
   - 或者把前景/人物/背景拆层分别拟合，再按锚点拼回去。

### 实心肚子隐约透出背景色、边缘长小毛刺

- 把原图和 `native.png` 同时垫在**纯黑深底**和**纯白浅底**上对比看。
- 小素材开 `-NativeShapes` 时，默认启用严格边缘检查。没过关的候选会隔离进 `edge-review-*` 诊断目录，不会污染正式输出。
- 想查看未过门禁的候选：
  - 通过 `run.cmd mw-splat` 调用时，加 `-NoRequireCleanEdges`；
  - 直接在 PowerShell 调 `Fit.ps1` 时，也支持 `-RequireCleanEdges:$false`。

常用搜索参数：

| 参数 | 作用 |
|---|---|
| `-Attempts` | 尝试次数 |
| `-Iterations` | 迭代轮数 |
| `-Refine` | 精修轮数 |
| `-SkipLowCount` | 预算不超过 64 个图元时，跳过额外的材质拟合与压缩 |

### 真透明凹口别拿“背景色块”假装挖洞

- 角色腋下、圆环内孔，**必须是真透明留空**。
- **别偷懒**拿一块跟当前背景同色的矩形盖上去“假挖孔”。角色一走到花纹地板上，或做淡出动画时，就会露出大补丁。

### 多帧角色动作统一脚底/画布锚点

给角色的多帧动作分别做图元拟合时：

- 所有帧**必须共用同一套原画框尺寸和脚底锚点**。
- **千万别逐帧紧贴非透明像素裁包围盒再居中。** 否则角色一挥长剑，包围盒变宽，整个人就会忽大忽小。
- 独立拟合出来的两帧之间，图元下标没有对应关系。切帧时：
  - 可以直接显隐切换；
  - 或者对拆好的语义父容器做骨骼旋转平移；
  - **不要**跨帧对图元数组做逐下标线性插值。

---

## 5. 把 `native.lua` 接进千星 `GameRoot` 单文件脚本

`mw_splat` 生成的 `native.lua` 用到四个内置图片资产 ID：

| ID | 图元 |
|---|---|
| **`100001`** | 纯白实心方块 |
| **`100002`** | 实心圆 |
| **`100003`** | 等腰三角形 |
| **`106057`** | 192px 径向柔边光斑 |

文件末尾返回 `function(D, left, top, width)`。

千星客户端默认交付单文件 Lua，没有外部 `require`。所以接入步骤是：

1. 把 `native.lua` 里的 `layers`、`aspect` 直接拷进你的脚本。
2. 配上下面这段 `D.rect` 适配器（与 `native_layers.py` 严格对齐）。
3. 在首个 `OnUpdate` 里画出来。

```lua
local IMAGE_PREFAB_ID = 1073741852 -- 换成你当前工程的 ImageControl 模板根索引

local function hexToColor(hex)
    local r = tonumber(string.sub(hex, 2, 3), 16) or 255
    local g = tonumber(string.sub(hex, 4, 5), 16) or 255
    local b = tonumber(string.sub(hex, 6, 7), 16) or 255
    local a = tonumber(string.sub(hex, 8, 9), 16) or 255
    return Color(r, g, b, a)
end

-- 创建适配 mw_splat 的绘制器 D（左上角像素坐标系 -> GameRoot 中心锚点坐标系）
local function makeSplatDrawer(parent, canvasW, canvasH)
    return {
        rect = function(cx, cy, w, h, hexRgba, deg, assetId, sx, sy)
            local img = game.InstantiateClientUIControl(IMAGE_PREFAB_ID, parent)
            img:SetAnchorMin(0.5, 0.5)
            img:SetAnchorMax(0.5, 0.5)
            img:SetPivot(0.5, 0.5)
            img:SetImage(Enum.ImageSource.StaticReference, assetId)
            img.imageType = Enum.ImageType.Stretch
            img.imageColor = hexToColor(hexRgba)
            img:SetSizeDelta(w * (sx or 1), h * (sy or 1))
            if deg and deg ~= 0 then
                img:SetLocalRotation(0, 0, deg)
            end
            img:SetAnchoredPosition(cx - canvasW * 0.5, canvasH * 0.5 - cy)
            return img
        end
    }
end

-- 使用示例（把 native.lua 的返回函数赋给 local drawArt = ...，在首个 OnUpdate 的 build() 中调用）：
-- local W, H = game.GetUICanvasSize()
-- local D = makeSplatDrawer(script.object, W, H)
-- drawArt(D, 200, 150, 320)  -- 在距左 200、距顶 150 处按 320 宽度绘制
```

> **提示**：
>
> - 写进正式脚本前，建议用 `.\run.cmd query-assets --id 100001,100002,100003,106057` 核对属性。
> - 在编辑器里试玩，看一眼 `106057` 柔边光斑在实机深浅背景下的叠色质感。
> - 底层拟合器源自 [BillGoldenWater/mw_splat](https://github.com/BillGoldenWater/mw_splat)，采用 MPL-2.0 许可，详见 `assets/mw-splat/MPL-2.0.txt`。
