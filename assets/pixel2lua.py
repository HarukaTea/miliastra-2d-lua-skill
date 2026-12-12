"""pixel2lua.py —— 把一张像素图（或任何小图）直接转成可用的千星客户端 Lua 脚本。

输出是**一份完整脚本**：自带调色板、矩形表、建控件逻辑和生命周期写法，
可以直接存进编辑器的脚本文件里挂到 GameRoot 上，不依赖 require。

用法：
    python assets/pixel2lua.py 图片.png 输出.lua
        [--grid 16]          像素网格边长（像素画一般 8 / 16 / 24 / 32；不给就自动检测，检测不可靠会报错）
        [--colors 16]        调色板上限，超过则量化（默认 16）
        [--scale 6]          每个像素画成多少屏幕单位（默认 6）
        [--canvas 1600x900]  画布尺寸，用来居中和自动缩放
        [--bg auto|none|#RRGGBB]  背景色处理
        [--anchor center|topleft]
        [--verify]           比对矩形重建结果与去背景、量化后的点阵
        [--preview out.png]  顺便渲染一张预览图

它做的事：
    1. 按网格采样，每格取中心像素
    2. 颜色去重；超过上限时用中位切分量化，并把每格映射到最近的调色板色
    3. 同行同色合并 → 上下同宽同色合并，得到矩形表
    4. 生成 Lua：矩形表 + 建控件 + OnInit / OnUpdate / OnDestroy 的合规写法
    5. 可选自检：用矩形表重建位图，逐格比对，报告不一致数量和误差

它保证什么：矩形表重建的像素与原图（量化后）逐格一致，`--verify` 会打印证据。
它不保证什么：字体、贴图、真机渲染顺序；控件数取决于图的内容，16×16 像素画通常 40–120 个。
"""

import argparse
import math
import re
import sys
from collections import Counter

from process_utils import validate_output_paths

FONT_FREE = True  # 生成脚本不需要字体


def parse_args(argv):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('src')
    ap.add_argument('dst')
    ap.add_argument('--grid', type=int)
    ap.add_argument('--colors', type=int, default=16)
    ap.add_argument('--scale', type=float, default=6)
    ap.add_argument('--canvas', metavar='WxH')
    ap.add_argument('--anchor', choices=('center', 'topleft'), default='center')
    ap.add_argument('--verify', action='store_true')
    ap.add_argument('--preview')
    ap.add_argument('--bg', default='auto')
    opt = vars(ap.parse_args(argv))
    if opt['grid'] is not None and opt['grid'] < 1:
        ap.error('--grid 必须为正整数；逐像素转换使用 1')
    if not 1 <= opt['colors'] <= 256:
        ap.error('--colors 必须在 1–256 之间')
    if not math.isfinite(opt['scale']) or opt['scale'] <= 0:
        ap.error('--scale 必须为有限正数')
    if opt['canvas']:
        try:
            w, h = map(int, opt['canvas'].lower().split('x'))
            if min(w, h) <= 0:
                raise ValueError()
            opt['canvas'] = (w, h)
        except ValueError:
            ap.error('--canvas 使用正整数尺寸，如 1600x900')
    if opt['bg'] not in ('auto', 'none') and not re.fullmatch(r'#?[0-9a-fA-F]{6}', opt['bg']):
        ap.error('--bg 使用 auto、none 或 #RRGGBB')
    try:
        validate_output_paths({'src': opt['src']}, {'dst': opt['dst'], 'preview': opt['preview']})
    except ValueError as exc:
        ap.error(str(exc))
    return opt.pop('src'), opt.pop('dst'), opt


def detect_grid(im):
    """用行/列方向颜色变化的最小步长估计像素网格。"""
    from math import gcd

    w, h = im.size
    px = im.load()
    g = 0
    for y in range(0, h, max(1, h // 64)):
        last, run = px[0, y], 0
        for x in range(w):
            c = px[x, y]
            if c == last:
                run += 1
            else:
                g = gcd(g, run) if run else g
                last, run = c, 1
        g = gcd(g, run) if run else g
    for x in range(0, w, max(1, w // 64)):
        last, run = px[x, 0], 0
        for y in range(h):
            c = px[x, y]
            if c == last:
                run += 1
            else:
                g = gcd(g, run) if run else g
                last, run = c, 1
        g = gcd(g, run) if run else g
    return g if g > 1 else None


def sample_grid(im, grid):
    w, h = im.size
    cols, rows = w // grid, h // grid
    px = im.load()
    cells = []
    for r in range(rows):
        line = []
        for c in range(cols):
            x = c * grid + grid // 2
            y = r * grid + grid // 2
            line.append(px[x, y])
        cells.append(line)
    return cols, rows, cells


def quantize(cells, limit):
    colors = Counter()
    for row in cells:
        colors.update(c for c in row if c[3] >= 128)
    if len(colors) <= limit:
        palette = [c for c, _ in colors.most_common()]
    else:
        sample = [c for row in cells for c in row if c[3] >= 128]
        # alpha < 128 的格子已排除并保留透明掩码；MEDIANCUT 只接收 RGB。
        img = Image.new("RGB", (len(sample), 1))
        img.putdata([c[:3] for c in sample])
        q = img.quantize(colors=limit, method=Image.MEDIANCUT)
        pal = q.getpalette()
        used_indices = sorted(index for _, index in q.getcolors(len(sample) + 1))
        palette = [tuple(pal[i * 3:i * 3 + 3]) + (255,) for i in used_indices]

    def nearest(c):
        best, bi = None, 0
        for i, p in enumerate(palette):
            d = (c[0] - p[0]) ** 2 + (c[1] - p[1]) ** 2 + (c[2] - p[2]) ** 2
            if best is None or d < best:
                best, bi = d, i
        return bi

    ids = []
    for row in cells:
        line = []
        for c in row:
            line.append(nearest(c) if c[3] >= 128 else -1)
        ids.append(line)
    return palette, ids, 0


def apply_bg(cells, spec):
    """把背景色格子标成透明（-1），免得在游戏界面上糊一块白底。"""
    if spec == "none":
        return cells
    tol = 16
    if spec == "auto":
        corners = [cells[0][0], cells[0][-1], cells[-1][0], cells[-1][-1]]
        target = corners[0]
        if target[3] < 128 or any(c != target for c in corners):
            return cells
    else:
        h = spec.lstrip("#")
        target = (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 255)
    out = []
    for row in cells:
        line = []
        for c in row:
            if all(abs(c[i] - target[i]) <= tol for i in range(3)) and c[3] >= 128:
                line.append((target[0], target[1], target[2], 0))
            else:
                line.append(c)
        out.append(line)
    return out


def merge_rects(ids):
    """先横向合并同色，再纵向合并同宽同色，得到矩形表。"""
    rows = len(ids)
    cols = len(ids[0])
    rects = []
    open_runs = {}  # (x, w, color) -> rect index
    for y in range(rows):
        x = 0
        row_runs = []
        while x < cols:
            c = ids[y][x]
            w = 1
            while x + w < cols and ids[y][x + w] == c:
                w += 1
            if c >= 0:
                row_runs.append((x, w, c))
            x += w
        for (x, w, c) in row_runs:
            key = (x, w, c)
            if key in open_runs:
                r = rects[open_runs[key]]
                r[3] += 1
            else:
                rects.append([x, y, w, 1, c])
                open_runs[key] = len(rects) - 1
        still = {}
        for (x, w, c) in row_runs:
            still[(x, w, c)] = open_runs[(x, w, c)]
        open_runs = still
    return rects


def rebuild(ids, rects):
    rows = len(ids)
    cols = len(ids[0])
    out = [[-1] * cols for _ in range(rows)]
    for (x, y, w, h, c) in rects:
        for yy in range(y, y + h):
            for xx in range(x, x + w):
                out[yy][xx] = c
    return out


def emit_lua(path, palette, rects, cols, rows, opt):
    W, H = opt["canvas"] or (1600, 900)
    scale = opt["scale"]
    art_w, art_h = cols * scale, rows * scale
    if art_w > W * 0.9 or art_h > H * 0.9:
        scale = min(W * 0.9 / cols, H * 0.9 / rows)
    ox = (W - cols * scale) / 2 if opt["anchor"] == "center" else 0
    oy = (H + rows * scale) / 2 if opt["anchor"] == "center" else H

    pal = ", ".join("{ %d, %d, %d }" % (c[0], c[1], c[2]) for c in palette)
    lines = []
    for (x, y, w, h, c) in rects:
        lines.append("    { %d, %d, %d, %d, %d }," % (x, y, w, h, c))

    from string import Template

    tpl = Template('''--[[
  由 assets/pixel2lua.py 生成，请勿手改矩形表。
  原图 $cols×$rows 格，调色板 $npal 色，矩形 $nrect 个，每格 $scale 单位。

  用法：存进编辑器创建的脚本文件 → 挂到别名 GameRoot 的容器节点上 → 保存上传。
  贴图：矩形用图片控件画出，需要该模板的根索引（本文件底部 PREFAB 常量）。
]]
local PACKAGE = $name
local PREFAB = 1073741852      -- 图片模板根索引，改成你工程里的索引
local PALETTE = { $pal }
local RECTS = {
$lines
}

local PIXEL = $scale
local CW, CH = $cw, $ch        -- 画布尺寸：锚点相对宿主中心，所以要减掉一半
local OX, OY = $ox, $oy
local root, built = nil, false
local parts = {}

local function build()
    root = script.object
    if not root then
        printerr("[pixel] 未取到宿主控件：脚本要挂在别名为 GameRoot 的容器节点上")
        return
    end
    pcall(function() root.showCursor = false end)
    for i, r in ipairs(RECTS) do
        local x, y, w, h, ci = r[1], r[2], r[3], r[4], r[5]
        local c = game.InstantiateClientUIControl(PREFAB, root)
        c:SetActive(true)
        c:SetVisible(true)
        c.imageType = Enum.ImageType.Stretch
        c:SetImage(Enum.ImageSource.StaticReference, 100001)
        local col = PALETTE[ci + 1]
        c:SetAnchorMin(0.5, 0.5)
        c:SetAnchorMax(0.5, 0.5)
        c:SetPivot(0.5, 0.5)
        c:SetSizeDelta(w * PIXEL, h * PIXEL)
        c:SetAnchoredPosition(OX + (x + w / 2) * PIXEL - CW / 2, OY - (y + h / 2) * PIXEL - CH / 2)
        c.imageColor = Color(col[1], col[2], col[3], 255)
        parts[i] = c
    end
    print(string.format("[pixel] %s 就绪：矩形 %d 个，每格 %g", PACKAGE, #RECTS, PIXEL))
end

function OnInit()
    script:EnableUpdate(true)  -- 不开启时 OnUpdate 不会被调用
end

function OnUpdate(dt)
    if built then return end
    built = true
    local ok, err = pcall(build)
    if not ok then printerr("[pixel] build 失败: " .. tostring(err)) end
end

function OnDestroy()
    parts = {}
    root = nil
end
''')
    name = '"' + ''.join('\\%03d' % ord(c) if ord(c) < 32 else '\\' + c if c in '\\"' else c
                         for c in opt['name']) + '"'
    lua = tpl.substitute(cols=cols, rows=rows, npal=len(palette), nrect=len(rects),
                         scale=("%g" % scale), name=name, pal=pal,
                         lines=chr(10).join(lines), ox=("%g" % ox), oy=("%g" % oy),
                         cw=("%g" % W), ch=("%g" % H))
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(lua)


def main():
    src, dst, opt = parse_args(sys.argv[1:])
    global Image
    from PIL import Image
    with Image.open(src) as source:
        im = source.convert("RGBA")
    grid = opt["grid"] or detect_grid(im)
    if not grid:
        print("自动检测网格失败：这张图不是规则像素网格。用 --grid N 指定每格边长（像素画常见 8/16/24/32）。")
        sys.exit(2)
    if grid > min(im.size):
        print('网格边长不能超过图片的宽或高')
        sys.exit(2)
    right, bottom = im.width % grid, im.height % grid
    if right or bottom:
        print(f'图片 {im.width}×{im.height} 不能按 {grid}×{grid} 整格采样：右侧余 {right} 像素，底部余 {bottom} 像素。'
              '请调整 --grid，或先裁剪、补齐原图。', file=sys.stderr)
        sys.exit(2)
    cols, rows, cells = sample_grid(im, grid)
    cells = apply_bg(cells, opt["bg"])
    palette, ids, _ = quantize(cells, opt["colors"])
    rects = merge_rects(ids)
    opt["name"] = src.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].rsplit(".", 1)[0]

    if opt["verify"]:
        back = rebuild(ids, rects)
        diff = sum(1 for y in range(rows) for x in range(cols) if back[y][x] != ids[y][x])
        ok_cells = cols * rows - diff
        print(f"矩形重建与去背景、量化后的点阵比对：{cols}×{rows} 格，不一致 {diff} 格，一致率 {ok_cells / (cols * rows):.2%}")
        if diff:
            print("不一致：矩形合并算法有 bug，请把这张图与输出一起上报。")
            sys.exit(1)

    emit_lua(dst, palette, rects, cols, rows, opt)
    print(f"已生成 {dst}：{cols}×{rows} 格，调色板 {len(palette)} 色，矩形 {len(rects)} 个")

    if opt["preview"]:
        S = 8
        img = Image.new("RGBA", (cols * S, rows * S), (0, 0, 0, 0))
        px = img.load()
        for y in range(rows):
            for x in range(cols):
                ci = ids[y][x]
                if ci < 0:
                    continue
                c = palette[ci]
                for yy in range(S):
                    for xx in range(S):
                        px[x * S + xx, y * S + yy] = c
        img.save(opt["preview"])
        print(f"预览已保存 {opt['preview']}")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        main()
    except OSError as exc:
        print(f"pixel2lua: {exc}", file=sys.stderr)
        sys.exit(2)
