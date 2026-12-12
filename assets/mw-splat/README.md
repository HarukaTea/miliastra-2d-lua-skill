# mw_splat 边缘保真扩展 · 工具目录说明

这个目录里放的是 `mw_splat`（边缘保真与局部特征扩展版）的全套文件：

- PowerShell 统一入口：`Fit.ps1`
- Python / C++ 优化管线
- 预编译好的 Windows x64 原生程序：`win64/learn.exe`、`illustration_search.exe`、`illustration_refine.exe`

平时在 Skill 根目录直接跑 `.\run.cmd mw-splat ...` 最省事。怎么选模式、配什么参数、怎么接进千星 `GameRoot` 单文件 Lua，看 [`references/mw-splat.md`](../../references/mw-splat.md)。

## 1. 常用命令速查

**运行环境要求**：

- Windows PowerShell
- Python 3.10+，并装好 `requirements.txt` 里的 `numpy` 和 `Pillow`
- 如需矢量色区分割：额外安装 `vtracer`，或通过环境变量 `MW_VTRACER_DIR` 指定它的路径

```powershell
# 1) 彩色插画、立绘头像、带弯茎/眼神/发梢的素材（1~2500 图元，自动跑局部五官/刘海/尖角精修）
.\Fit.ps1 -Illustration -InputPath .\examples\reeds.png -OutputPath .\out\reeds-192 -Splats 192 -DisplayWidth 142

# 2) 游戏内小尺寸图标：混合硬边几何与柔边光斑，自动试算最省预算并做严格边缘毛刺门禁
.\Fit.ps1 -InputPath .\examples\lens.png -OutputPath .\out\lens-auto -NativeShapes -PreserveInnerDetail -SplitParts -AutoBudget -StartSplats 8 -Splats 24 -DisplayWidth 32

# 3) 带连续明暗体积的透明彩绘小道具（如矿石、药水瓶）
.\Fit.ps1 -InputPath .\素材\矿石.png -OutputPath .\out\ore -PaintedArt -SplitParts -DisplayWidth 48 -WorkingSplats 140 -Splats 180

# 4) 双色平涂线稿起稿（优先保住独立五官小色块）
.\Fit.ps1 -InputPath .\素材\线稿.png -LineArt -WorkingSplats 232 -DisplayWidth 64 -Splats 184 -OutputPath .\out\lineart

# 5) 把已有的高预算 native.json 按实际小显示尺寸二次压缩省控件（可配 -FocusPath 灰度权重图保重点）
.\Fit.ps1 -InputPath .\素材\角色.png -CompressNativePath .\out\avatar-300\native.json -PreserveInnerDetail -DisplayWidth 64 -Splats 120 -OutputPath .\out\avatar-120
```

## 2. 输出文件与严格门禁说明

### 产物清单

| 输出文件 | 用途说明 |
|---|---|
| `native.png` | 最终预览图。用导出的 4 种千星图元（`100001` 方、`100002` 圆、`100003` 三角、`106057` 径向柔边光斑）离线合成 |
| `native.json` | 图元的几何和颜色数据。可手动编辑，也能传给 `-CompressNativePath` 做二次压缩 |
| `native.lua` | 千星绘制模块，返回 `function(D, left, top, width)`（单文件接入适配器见 `references/mw-splat.md`） |
| `illustration-report.json` / `report.json` | 统计报告：记录预算上限 `budget`、实际控件数 `controls`（含非透明背景层），以及局部精修、边缘毛刺门禁（`edge_gate`）、材质细节门禁（`fidelity_gate`）的各项指标 |

### 严格边缘检查失败怎么办

在 `-NativeShapes`、`-PaintedArt` 这类严格模式下，只要所有候选在目标显示宽度或 2 倍宽度下没过关，工具就**不会覆盖正式产物**，而是把诊断图和报告单独存进 `edge-review-*` 文件夹：

- 退出码 `3`：边缘留有超阈值的额外尖刺
- 退出码 `4`：材质细节或实心露底超限

想先放行看一眼候选图，加参数 `-NoRequireCleanEdges`（直接跑 PowerShell 脚本时传 `-RequireCleanEdges:$false`）。

### 底层许可

原生拟合程序源自 [BillGoldenWater/mw_splat](https://github.com/BillGoldenWater/mw_splat)（构建提交 `035483844031c93c954ab3be42e30a80eca3d22e`），遵循同目录的 [MPL-2.0 许可证](MPL-2.0.txt)。
