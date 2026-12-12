"""统一工具入口；由根目录 run.cmd 使用系统 Python 调用。"""
import io
import importlib
import shutil
from pathlib import Path
import runpy
import subprocess
import sys
from process_utils import find_lua, run_text

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FONT = HERE / "fonts" / "zh-cn.woff2"
TOOLS = {
    "verify": "verify.py",
    "check-lua": "check_lua.py",
    "query-assets": "query-assets.py",
    "query-audio": "query-audio.py",
    "build-audio-index": "build-audio-index.py",
    "query-style": "query-style.py",
    "style-gallery": "style-gallery.py",
    "style-export": "style-export.py",
    "dump-gia": "dump-gia.py",
    "dump-log": "dump-log.py",
    "pixel2lua": "pixel2lua.py",
    "render-preview": "lua-mock/render_preview.py",
    "style-ingest": "style-ingest.py",
    "get-ffmpeg": "get-ffmpeg.py",
    "inventory-sb3": "inventory-sb3.py",
    "audit-residue": "audit-residue.py",
    "perf-report": "perf-report.py",
    "release-check": "release-check.py",
}


def require_mw_splat_dependencies():
    try:
        for name in ("PIL.Image", "numpy"):
            importlib.import_module(name)
    except (ImportError, OSError) as exc:
        python = sys.executable.replace("'", "''")
        req = str(HERE / "mw-splat" / "requirements.txt").replace("'", "''")
        raise RuntimeError(f"mw-splat 无法加载 {name}：{exc}\n& '{python}' -m pip install -r '{req}'") from exc


def node_command():
    node = shutil.which("node")
    if node:
        rc, out, err = run_text([node, "--version"])
        major = out.strip().lstrip("v").split(".")[0]
        if rc == 0 and major.isdigit() and int(major) >= 22:
            return node, out.strip()
    raise RuntimeError("ugc-search 需要 Node.js 22+，请安装后将 node 加入 PATH。")


def require_pillow():
    try:
        from PIL import Image, ImageFont
    except (ImportError, OSError) as exc:
        python = sys.executable.replace("'", "''")
        requirements = str(ROOT / "requirements.txt").replace("'", "''")
        raise RuntimeError(
            "当前 Python 无法加载 Pillow：" + str(exc)
            + "\n请在 PowerShell 中为此解释器安装依赖，再重试：\n"
            + f"& '{python}' -m pip install -r '{requirements}'"
        ) from exc


def check_environment():
    print('Python:', sys.version.split()[0], sys.executable)
    print('[可用] 命令帮助、素材 / 音效 / 主题查询、主题导出、GIA / GIL / 日志解析、SB3 清点、残留审计、性能报告（仅需 Python）')
    image_ok, font_ok, lua_ok = True, True, True
    pillow_ok = False
    try:
        require_pillow()
        pillow_ok = True
        import PIL
        from PIL import Image, ImageFont
        print('Pillow:', PIL.__version__, PIL.__file__)
        for fmt, mode in (("PNG", "RGBA"), ("JPEG", "RGB"), ("WEBP", "RGBA")):
            pixels = io.BytesIO()
            Image.new(mode, (2, 2)).save(pixels, format=fmt)
            pixels.seek(0)
            with Image.open(pixels) as decoded:
                decoded.load()
                if decoded.size != (2, 2) or decoded.format != fmt:
                    raise RuntimeError(fmt + ' 编解码检查失败')
        print('[通过] PNG / JPEG / WebP 编解码')
    except (ImportError, OSError, RuntimeError) as exc:
        image_ok = False
        print('[缺少图片能力] ' + str(exc))
    try:
        if not pillow_ok:
            raise RuntimeError('当前 Pillow 不可用，未执行字体检查；安装方法见上方提示')
        from PIL import ImageFont
        font = ImageFont.truetype(str(FONT), 24)
        font.getmask('千星奇域：中文字体检查')
        print('[通过] WOFF2 中文字体：', FONT)
    except (ImportError, OSError, RuntimeError) as exc:
        font_ok = False
        print('[字体不可用] ' + str(exc))
    try:
        _, label, version = find_lua()
        print(f'[通过] Lua: {version}（{label}）')
    except (OSError, RuntimeError) as exc:
        lua_ok = False
        print('[Lua 不可用] ' + str(exc))
    for label, ready in (
        ('截图采集 / 像素转换', image_ok),
        ('风格总览 / 图片预览', image_ok and font_ok),
        ('mock / verify --no-render', lua_ok),
        ('verify 完整预览', lua_ok and image_ok and font_ok),
    ):
        print(('[可用] ' if ready else '[不可用] ') + label)
    try:
        require_mw_splat_dependencies()
        print('[可选 · 可用] mw-splat Python 依赖')
    except RuntimeError as exc:
        print(f'[可选 · 不可用] {exc}')
    try:
        _, version = node_command()
        print(f'[可选 · 可用] ugc-search (Node.js {version})')
    except (RuntimeError, OSError) as exc:
        print(f'[可选 · 不可用] {exc}')
    print('[按需检查] 视频抽帧另需 FFmpeg：run.cmd get-ffmpeg --check（不下载）')
    return 0 if image_ok and font_ok and lua_ok else 2


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if sys.version_info < (3, 10):
        print("需要 Python 3.10 或更新版本；当前解释器：" + sys.executable, file=sys.stderr)
        return 2
    if not args or args[0] in ("-h", "--help", "help"):
        print("用法：run.cmd <工具> [参数]，文件参数相对当前工作目录解析。")
        print("工具：env, mock, mw-splat, ugc-search, " + ", ".join(TOOLS))
        print("例如：run.cmd verify 游戏.lua --nosignal")
        return 0
    command, params = args[0], args[1:]
    standalone = ("env", "mock", "mw-splat", "ugc-search")
    if command not in TOOLS and command not in standalone:
        print("未知工具：" + command + "；运行 run.cmd --help 查看工具列表。", file=sys.stderr)
        return 2
    options = params[:params.index('--')] if '--' in params else params
    help_requested = any(p in ('-h', '--help', '-?') for p in options)
    try:
        if command == "env":
            if help_requested:
                print('用法：run.cmd env（检查环境与各功能可用性）')
                return 0
            return check_environment()
        if command == "mock":
            if help_requested:
                print('用法：run.cmd mock 游戏.lua [秒数] [输出.json] '
                      '[--host=名字] [--host-size=WxH] [--canvas=WxH] [--nosignal | --signal=信号名[:参数]] '
                      '[--param=a,b] [--signalat=秒:信号[:参数]] [--prefab=索引:种类]（时间表和模板可重复）')
                return 0
            lua, _, _ = find_lua()
            return subprocess.run([*lua, str(HERE / "lua-mock" / "mock.lua"), *params], timeout=180).returncode
        if command == "ugc-search":
            try:
                node, _ = node_command()
            except RuntimeError as exc:
                if not help_requested:
                    raise
                print('用法：run.cmd ugc-search locale|prepare|sync|search|details|cards|preview '
                      '[--input JSON_FILE] [--offline] [--cache-dir DIRECTORY]')
                print('preview [--out HTML_FILE] [--idle-seconds N]')
                print(exc)
                return 0
            return subprocess.run([node, str(HERE / "ugc-asset-search/scripts/search.mjs"), *params]).returncode
        if command == "mw-splat":
            if help_requested:
                print('用法：run.cmd mw-splat -InputPath 原图.png -OutputPath 输出目录 -Splats 150 '
                      '[-Illustration | -NativeShapes | -PaintedArt | -LineArt | -CompressNativePath 旧稿/native.json] '
                      '[-DisplayWidth 像素宽] [-Attempts 次数] [-Iterations 轮数] [-Refine 轮数] '
                      '[-SkipLowCount] [-NoRequireCleanEdges]')
                print('通过 run.cmd 关闭严格边缘检查时请用 -NoRequireCleanEdges。完整说明见 references/mw-splat.md')
                return 0
            require_mw_splat_dependencies()
            extra = [] if any(p.lower() == "-pythonpath" for p in params) else ["-PythonPath", sys.executable]
            return subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(HERE / "mw-splat" / "Fit.ps1"), *extra, *params], timeout=900,
            ).returncode
        script = HERE / TOOLS[command]
        image_tool = command in ("pixel2lua", "render-preview", "style-ingest", "style-gallery")
        if not help_requested and image_tool:
            require_pillow()
    except (ImportError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"{command}：{exc}", file=sys.stderr)
        return 2

    sys.argv = [str(script), *params]
    sys.path.insert(0, str(script.parent))
    runpy.run_path(str(script), run_name="__main__")
    return 0


if __name__ == "__main__":
    sys.exit(main())
