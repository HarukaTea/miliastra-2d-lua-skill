# 运行环境说明（Windows x64）

根目录的 `run.cmd` 是所有本地工具的统一入口：

- **Python**：使用你本机的 **Python 3.10+**；图片相关功能另需 **Pillow**。
- **Lua**：由统一入口自动探测。
- [`mw-splat` 柔边插画拟合](../../references/mw-splat.md)需要 NumPy 和 Pillow。工具包已包含 Windows x64 原生拟合程序。

常用命令一览：

```powershell
.\run.cmd env
.\run.cmd query-assets --id 100002 --full
.\run.cmd check-lua "游戏.lua"
.\run.cmd verify "游戏.lua" --nosignal
.\run.cmd pixel2lua --help
.\run.cmd mw-splat --help
.\run.cmd ugc-search --help
.\run.cmd render-preview "预览.json" "预览.png"
.\run.cmd --help
```

### 解释器查找与路径规则

- **查找顺序**：`run.cmd` 先调用当前 `PATH` 里的 `python`（包括已激活的虚拟环境）；找不到或版本低于 3.10 时，再退回尝试 `py -3`。
- **固定用某套 Python**：把环境变量 `MILIASTRA_PYTHON` 设成 `python.exe` 的完整路径（只填路径，别带参数）。显式指定的解释器不可用时会直接报错，**不会**悄悄切到别的环境。
- **启动参数**：默认带 `-E -B -X utf8`，作用分别是：
  - 忽略外部 `PYTHONHOME` / `PYTHONPATH` 的干扰；
  - 不写 `.pyc` 缓存；
  - 强制 UTF-8 编码。

  依然能正常加载该环境里安装的第三方库。
- **相对路径**：命令里的输入/输出相对路径，一律以你**执行命令时的当前目录**为准。比如风格采集用 `--out` 指定输出目录，检索和导出用 `--db` 指定索引路径。

## Python 与 Pillow

- 本机装好 **Python 3.10 或更高版本**，保证终端里能跑 `python` 或 `py -3` 即可。
- **需要 Pillow 的功能**：生成本地预览图、像素画转 Lua、风格库截图采集与总览生成。
  - 根目录 `requirements.txt` 里验证过的版本是 `12.3.0`。
  - 本机已有能用的 Pillow 就不必重装，也不强制锁死版本号。
- **不需要 Pillow 的功能**：
  - 查看任何命令的 `--help`；
  - 查图片/音效/风格索引；
  - 导出 Lua 主题片段；
  - 解析 `.gia` / `.gil` / 日志；
  - 清点 Scratch `.sb3`（`inventory-sb3`）；
  - Lua 残留扫描（`audit-residue`）；
  - 性能报告汇总（`perf-report`）；
  - 运行 `verify --no-render`。

### `run.cmd env` 会检查什么

运行 `.\run.cmd env` 会：

- 打印实际调用的 Python 和 Pillow 路径；
- 逐一测试 PNG / JPEG / WebP 编解码、WOFF2 中文字体和随包 Lua，并显示实际 Lua 模式；
- 显示 mw-splat 的 Python 依赖和 ugc-search 所需的 Node.js 22+ 是否可用。

退出码：

- 缺少可选依赖时，核心检查仍可返回 `0`。
- 缺 Pillow 时返回 `2`，并给出针对当前 Python 的安装命令（注意别装到另一套 Python 里）。

在默认 Python 环境安装依赖：

```powershell
python -m pip install -r .\requirements.txt
.\run.cmd env
```

指定某套 Python 安装依赖：

```powershell
$env:MILIASTRA_PYTHON = 'C:\你的Python目录\python.exe'
& $env:MILIASTRA_PYTHON -m pip install -r .\requirements.txt
.\run.cmd env
```

> **关于 FFmpeg**：
>
> - 只有从视频抽帧建风格卡时才用得上，平时不需要装。
> - 要用时跑 `.\run.cmd get-ffmpeg`，会按需下载便携版到 `assets/bin/ffmpeg/`。
> - 视频抽帧单次默认超时 60 秒，可用 `style-ingest --timeout 秒数` 调整。
> - 下载后的外部解压默认超时 120 秒，可用 `get-ffmpeg --timeout 秒数` 调整。

## 打包自检

修改工具链或发版前，可以运行 `.\run.cmd release-check`。它会在临时目录里把下面这些全部跑一遍：

- 环境与字体
- 像素图转 Lua
- 翻色棋开局预览
- 风格库采集/查询/导出
- Lua 接收者与残留扫描
- 工具帮助
- 文档相对链接
- 异常回滚、坏卡隔离和截断文件报错

素材搜索帮助需要 Node.js 22+。全部通过返回 `0`，任一失败返回 `1`。

## 默认预览字体

`assets/fonts/zh-cn.woff2` 由用户提供的 `zh-cn.ttf`（内部名 `Default_SC / 85W`）无损压缩而来，是完整字库：

- 保留了全部 33,554 个字形和字符映射；
- 体积从约 11.0 MB 压到了 3.67 MB。

使用说明：

- 本地预览器和风格总览直接通过 Pillow + FreeType 读取这份 WOFF2，运行时不需要额外安装 `fontTools` 或 `Brotli`。
- 可以传 `--font=字体路径` 临时换用别的字体。
- 如果包内默认字体损坏，或当前 Pillow 不支持 WOFF2，`run.cmd env` 和预览器会直接报错提醒，**不会**悄悄退回系统默认字体蒙混过关。

校验信息：

- 原 TTF SHA-256：`13ad510fb4e27281530424c06b7a4141d393da02584bbcbb1e824f923a31d8a0`
- WOFF2 SHA-256：`77ee705c4658ed7e57685359ee398ba8c45044574c0c58315a30eacb2bd96254`

字体本身的权利归原权利人所有，不随本 Skill 的 MIT 许可改变授权。

## 随包 Lua 解释器

本目录下的 `lua.exe` + `lua53.dll` 是 Windows x64 版的 **Lua 5.3.0**（合计约 601 KB）。它专门给没装 Lua 的电脑准备，让 `verify.py` 和 `mock.lua` 开箱就能跑：

```powershell
.\assets\bin\lua.exe .\assets\lua-mock\mock.lua 你的脚本.lua --nosignal
.\run.cmd mock 你的脚本.lua --nosignal
python -B .\assets\verify.py 你的脚本.lua
```

**注意：两个文件必须放在同一目录。** `lua.exe` 启动时动态依赖同目录的 `lua53.dll`，单独拷走 `lua.exe` 会报找不到 DLL。

### Lua 探测顺序

`env`、`mock` 与 `verify` 共用同一套探测顺序。

**显式设置了 `LUA` 时**：只测试该解释器。

- 可以填完整可执行文件路径，或 PATH 中的命令名；
- 可用 Lua 5.3 / 5.4；
- 路径错误、版本不符或无法执行时，会返回具体错误。

**Windows 默认流程**：

1. 先试随包 `lua.exe`。
2. 遇到强制 ASLR / 沙箱下的 WinError 623 等启动错误时，由独立的 64 位 Python 进程通过 `ctypes` 加载同目录的 `lua53.dll`。这条路径会自动对齐 PE 5.2 `setjmp` 栈展开行为，并且入口脚本、`loadfile` 和 `io.open` 都支持中文及 emoji 路径。
3. 随包 EXE 与 DLL 都不可用时，继续查找系统 `PATH` 中的 Lua。所有候选都失败时，`env` 返回 `2`。

其他说明：

- `env` 会实际执行 `pcall` 和语法错误探测。
- `release-check` 会在屏蔽全部原生 Lua 的条件下，单独验收随包 DLL 回退链路。
- 其他平台直接查找系统 Lua。

PowerShell 中可用 `$env:LUA = "C:\工具\lua.exe"` 指定解释器。其他平台的示例：

```bash
LUA=/usr/local/bin/lua python assets/verify.py 你的脚本.lua
```

## 许可

随包附带的 Lua 5.3.0 来自公开分发的 Lua for Windows 构建（2015 年，未做修改）。它与《原神》千星奇域无关，也不含任何游戏资源。Lua 本身采用 MIT 许可，版权归 Lua.org, PUC-Rio：

> Copyright © 1994–2015 Lua.org, PUC-Rio.
>
> Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the Software without restriction, including without limitation the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
>
> The above copyright notice and this permission notice shall be included in all copies or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
