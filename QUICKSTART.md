# 五分钟上手

在 Skill 根目录打开 PowerShell，先跑一次环境自检。它会确认 Python、随包 Lua、Pillow 和中文字体都能正常加载。报错怎么排查，见[运行环境](assets/bin/README.md)。

```powershell
.\run.cmd env
```

## 1. 查图片和音效素材

```powershell
.\run.cmd query-assets --id 100002
.\run.cmd query-assets --id 100002 --full
.\run.cmd query-audio --grep 点击 --limit 3
.\run.cmd ugc-search --help
```

### 怎么看查询结果

**图片摘要里的字段：**

| 字段 | 含义 | 筛选参数 |
|---|---|---|
| `tint` | 染色策略 | `--tint` |
| `aspect` | 是否保留比例 | `--aspect` |

**加 `--full` 时：**

- 打印原始 JSON。
- 具体条目里可能有 `facts`、`overrides`。
- 例如 `100002` 的人工复核结果，见 `overrides.render.tintable` 和 `overrides.render.preserve_aspect`。

**查音效时：** 看资源 ID 和时长。

### 想做更多

- 按听感描述搜音效、找特效/BGM，或直接在线试听预览：看[素材搜索与预览](references/ugc-asset-search.md)。
- 把图片转成控件时，网格像素画用 [`pixel2lua`](references/pixel-reconstruction.md)，柔边插画用 [`mw-splat`](references/mw-splat.md)。

## 2. 本地跑通「翻色棋」开局预览

包内自带一份翻色棋样例脚本。它要收到开局信号后才会创建棋盘。

下面这条命令会：

1. 模拟发送开局信号；
2. 声明两个控件模板；
3. 检查开局提示文案有没有正常显示；
4. 把预览结果输出到系统临时目录。

```powershell
$game = '.\references\ProjectTimeTwo\FlipGame.lua'
$out = Join-Path $env:TEMP 'miliastra-preview'
.\run.cmd check-lua $game
.\run.cmd verify $game '--signal=[Lua]EnterFlipGame' --prefab=1073742200:widget --prefab=1073742204:image --expect-text '鼠标移到格子上，预览翻转范围。' --out $out
```

跑完后：

- 看终端输出的三档结论，核对信号、命中文字和可见控件数。
- 生成的控件树 JSON 和预览 PNG 都在 `$out` 目录里。
- 只想查逻辑和控件树、不想生成图片，加上 `--no-render` 即可。

想单独重画一张超采样的高清深色底预览图，接着跑：

```powershell
.\run.cmd render-preview "$out\FlipGame-preview.json" "$out\shot.png" --bg=dark --scale=2
```

## 3. 换成你自己的游戏脚本

把上面命令里的脚本路径、`--signal`、`--prefab` 和 `--expect-text` 换成你自己工程的值就行。几种常见情况：

| 情况 | 怎么改 |
|---|---|
| 脚本一进游戏就自动建界面（不等服务器信号） | 把 `--signal=...` 换成 `--nosignal`。 |
| 纯图形界面，没有提示文字 | 去掉 `--expect-text`，直接看导出的控件树和预览图。 |

每次交付时，照实记录**静态检查、本地模拟、实机验证**三档结果。**只要还没进《原神》编辑器试玩过，实机那一栏就写「未验证」。** 详见[本地模拟与预览](references/local-preview.md)。
