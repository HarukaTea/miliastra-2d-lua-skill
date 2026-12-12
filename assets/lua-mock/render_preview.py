"""把 mock.lua 导出的 preview.json 画成 PNG，用来人眼核对布局。

它只画矩形、圆、三角、文字和旋转，不还原贴图与字体排版，
所以能看的是：位置、尺寸、层级、显隐、颜色、层级关系、整体构图。

用法：
    python assets/lua-mock/render_preview.py preview.json 输出.png
        [--canvas WxH] [--zoom 1.0] [--bg dark|light|warm|#RRGGBB]
        [--no-label] [--scale=2] [--font=字体.woff2]

坐标约定：画布左下角为原点、Y 向上，脚本导出时已级联父级缩放。
"""
import argparse
from functools import lru_cache
import json
import math
import os
import re
import sys

BG = {"dark": (24, 26, 33), "light": (244, 245, 247), "warm": (240, 232, 216)}
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from process_utils import validate_output_paths

BUNDLED_FONT = os.path.normpath(os.path.join(HERE, "..", "fonts", "zh-cn.woff2"))
FONT_CANDIDATES = [BUNDLED_FONT, "msyh.ttc", "msyhbd.ttc", "simhei.ttf", "arial.ttf", "DejaVuSans.ttf"]
FONT_FILE = [None]  # --font 指定时优先


def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('src')
    ap.add_argument('dst')
    ap.add_argument('--canvas', metavar='WxH')
    ap.add_argument('--zoom', type=float, default=1.0)
    ap.add_argument('--scale', type=int, default=2)
    ap.add_argument('--bg', default='dark')
    ap.add_argument('--font')
    ap.add_argument('--no-label', dest='label', action='store_false')
    opt = vars(ap.parse_args(argv))
    if opt['scale'] < 1 or not math.isfinite(opt['zoom']) or opt['zoom'] <= 0:
        ap.error('--scale 必须为正整数，--zoom 必须为有限正数')
    if opt['bg'] not in BG and not re.fullmatch(r'#[0-9a-fA-F]{6}', opt['bg']):
        ap.error('--bg 需要 dark、light、warm 或 #RRGGBB')
    try:
        validate_output_paths({'src': opt['src']}, {'dst': opt['dst']})
    except ValueError as exc:
        ap.error(str(exc))
    if opt['canvas']:
        try:
            w, h = map(int, opt['canvas'].lower().split('x'))
            if min(w, h) <= 0:
                raise ValueError()
            opt['canvas'] = (w, h)
        except ValueError:
            ap.error('--canvas 使用正整数尺寸，如 1600x900')
    return opt.pop('src'), opt.pop('dst'), opt


def color(c, default=(255, 255, 255, 255)):
    if not c or len(c) < 4:
        return tuple(default)
    return tuple(max(0, min(255, int(round(v)))) for v in c[:4])


@lru_cache(maxsize=16)
def font(size):
    names = ([FONT_FILE[0]] if FONT_FILE[0] else []) + FONT_CANDIDATES
    for name in names:
        try:
            return ImageFont.truetype(name, max(6, int(size)))
        except OSError as exc:
            if FONT_FILE[0]:
                raise OSError(f"无法加载指定字体 {name}") from exc
            if name == BUNDLED_FONT and os.path.isfile(name):
                raise OSError("无法加载默认 WOFF2 字体；请运行 run.cmd env 检查环境，或用 --font=路径指定字体。") from exc
            continue
    return ImageFont.load_default()


def main(argv=None):
    src, dst, opt = parse_args(sys.argv[1:] if argv is None else argv)
    global Image, ImageDraw, ImageFont
    from PIL import Image, ImageDraw, ImageFont
    font.cache_clear()
    FONT_FILE[0] = os.path.normpath(opt["font"]) if opt["font"] else None
    if FONT_FILE[0]:
        font(12)
    with open(src, encoding="utf-8-sig") as handle:
        data = json.load(handle)
    W, H = data.get("canvas") or opt["canvas"] or (1600, 900)
    if opt["canvas"]:
        W, H = opt["canvas"]
    z, S = opt["zoom"], opt["scale"]
    w, h = max(1, int(W * z)), max(1, int(H * z))

    bg = BG.get(opt["bg"], None)
    if bg is None:
        bg = tuple(int(opt["bg"][i:i + 2], 16) for i in (1, 3, 5))
    img = Image.new("RGBA", (w * S, h * S), bg + (255,))

    def X(x):
        return x * z * S

    def Y(y):
        return (h - y * z) * S

    for n in data.get("nodes", []):
        if not n.get("vis"):
            continue
        x, y, ww, hh = n["x"], n["y"], n["w"], n["h"]
        cls = n.get("cls")
        col = color(n.get("color"))
        angle = n.get("rot", 0)
        rad = math.radians(angle)
        dx, dy = (0.5 - n.get("px", 0.5)) * ww, (0.5 - n.get("py", 0.5)) * hh
        cx = x + dx * math.cos(rad) - dy * math.sin(rad)
        cy = y + dx * math.sin(rad) + dy * math.cos(rad)
        if cls == "text":
            sy = abs(n.get("s", 1))
            sx = abs(n.get("sx", sy))
            if ww == 0 or hh == 0 or not sx or not sy:
                continue
            tile = Image.new("RGBA", (max(1, math.ceil(abs(ww)*z*S)), max(1, math.ceil(abs(hh)*z*S))),
                             color(n.get("bgColor"), (0, 0, 0, 0)))
            txt = n.get("text") or ""
            if txt:
                fs = max(6, n.get("fontSize", 24) * sy * z) * S
                f = font(fs)
                stroke = max(S, int(fs * .055)) if n.get("outline") else 0
                align = {"Left": "left", "Right": "right"}.get(n.get("hAlign"), "center")
                layout = dict(font=f, spacing=4*S, align=align, stroke_width=stroke)
                left, top, right, bottom = ImageDraw.Draw(tile).multiline_textbbox((0, 0), txt, **layout)
                glyphs = Image.new("RGBA", (max(1, math.ceil(right-left)), max(1, math.ceil(bottom-top))))
                ImageDraw.Draw(glyphs).multiline_text((-left, -top), txt, fill=col, **layout,
                    stroke_fill=color(n.get("outlineColor"), (0, 0, 0, 255)))
                if sx != sy:
                    glyphs = glyphs.resize((max(1, round(glyphs.width*sx/sy)), glyphs.height), Image.Resampling.LANCZOS)
                spare_x, spare_y = tile.width - glyphs.width, tile.height - glyphs.height
                xoff = {"left": 0, "right": spare_x}.get(align, spare_x//2)
                yoff = {"Top": 0, "Bottom": spare_y}.get(n.get("vAlign"), spare_y//2)
                tile.alpha_composite(glyphs, (xoff, yoff))
        elif cls == "image" or opt["label"]:
            if ww == 0 or hh == 0:
                continue
            tile = Image.new("RGBA", (max(1, math.ceil(abs(ww)*z*S)), max(1, math.ceil(abs(hh)*z*S))))
            draw = ImageDraw.Draw(tile)
            box = [0, 0, tile.width-1, tile.height-1]
            asset = n.get("asset", 0)
            rad = n.get("radius") or 0
            if cls != "image":
                draw.rectangle(box, outline=(120, 130, 150, 90), width=S)
            elif rad > 0:
                # 本地约定的圆角标注（真机模板自带圆角，这里只是为了让预览别全是直角）
                draw.rounded_rectangle(box, radius=max(S, rad * z * S), fill=col)
            elif asset == 100002:
                draw.ellipse(box, fill=col)
            elif asset == 100003:
                draw.polygon([((tile.width-1)/2, 0), (0, tile.height-1),
                              (tile.width-1, tile.height-1)], fill=col)
            else:
                draw.rectangle(box, fill=col)
        else:
            continue

        if ww < 0:
            tile = tile.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if hh < 0:
            tile = tile.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
        if angle % 360:
            tile = tile.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True)
        # 在局部透明图层绘制后合成，不能直接覆盖 RGBA 再丢掉 alpha。
        img.alpha_composite(tile, (round(X(cx)-tile.width/2), round(Y(cy)-tile.height/2)))

    img = img.convert("RGB")
    if S > 1:
        img = img.resize((w, h), Image.Resampling.LANCZOS)
    img.save(dst)
    total = len(data.get("nodes", []))
    print(f"已渲染 {dst}：{W}x{H} → {w}x{h}，节点 {total} 个")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        print(f"render-preview: {exc}", file=sys.stderr)
        sys.exit(2)
