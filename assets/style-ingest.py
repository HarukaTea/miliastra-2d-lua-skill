#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把参考视频（别人的千星奇域作品录像）变成可检索的风格卡片。

视频本身不进 Skill：体积大、版权不清、AI 也读不了。留下的是三样小东西——
一张关键帧拼图、一份数字化描述（色板 / 明暗 / 饱和 / 对比 / 画面密度）、一张人写的卡片。

用法：
    # 从视频抽 5 帧
    python assets/style-ingest.py 录像.mp4 --slug neon-sweeper --title "霓虹扫雷" --tags 暗色,霓虹,网格 --out 风格库

    # 已经有截图时（不装 ffmpeg 也能用）
    python assets/style-ingest.py --frames 截图目录 --slug paper-cut --title "剪纸风" --out 风格库

    # 只抽帧不写卡片（先看看取哪几帧合适）
    python assets/style-ingest.py 录像.mp4 --slug test --dry-run --out 风格库

--out 指定的目录中生成：
    style-cards/<slug>.md              人读的卡片（自动采集区以外保留维护者的分析）
    style-cards/<slug>.json            机器读的字段
    style-cards/<slug>-frames.png      关键帧拼图（每帧 480 宽，不覆盖 Lua 预览）
    style-digest.tsv                   一行一条，供 query-style.py 过滤

依赖：Pillow；从视频抽帧还需要 ffmpeg/ffprobe（PATH 里或设 FFMPEG/FFPROBE）。
"""

import argparse
import csv
import hashlib
import io
import json
import math
import os
import shutil
import statistics
import sys
import tempfile
from pathlib import Path

from process_utils import positive_seconds, run_text
from style_common import COLS, library_lock, load_card, publish_files, read_index, validate_card

THUMB_W = 480
SHEET_BG = (18, 18, 18)
PALETTE_N = 8
EDGE_THRESHOLD = 12   # 边缘像素判定阈值（亮度梯度），实测能分开"满屏网格"与"大块留白"


def ffmpeg_bin(name):
    """按顺序找：环境变量 → 系统 PATH → Skill 自带的 assets/bin/ffmpeg/。"""
    env = os.environ.get(name.upper(), "")
    if env and os.path.isfile(env):
        return env
    found = shutil.which(name)
    if found:
        return found
    here = os.path.dirname(os.path.abspath(__file__))
    local = os.path.join(here, "bin", "ffmpeg", name + ".exe")
    if os.path.isfile(local):
        return local
    raise SystemExit(
        "找不到 %s。三条路，任选一条：\n"
        "  1) 一条命令装便携版：python assets/get-ffmpeg.py\n"
        "  2) 自己装：winget install --id Gyan.FFmpeg（或把 ffmpeg.exe/ffprobe.exe 放进 %s）\n"
        "  3) 不装：自己从录像里截图，改用 --frames 截图目录"
        % (name, os.path.join(here, "bin", "ffmpeg")))


def probe(video, timeout=60):
    """返回 (时长秒, 宽, 高, 帧率)。ffprobe 不在就退回 ffmpeg -i 的文本解析。"""
    try:
        exe = ffmpeg_bin("ffprobe")
        rc, out, _ = run_text(
            [exe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height,r_frame_rate:format=duration",
             "-of", "json", video], timeout=timeout)
        data = json.loads(out)
        st = data["streams"][0]
        dur = float(data.get("format", {}).get("duration") or 0)
        num, _, den = st.get("r_frame_rate", "30/1").partition("/")
        fps = float(num) / float(den or 1)
        return dur, int(st["width"]), int(st["height"]), fps
    except TimeoutError:
        raise
    except (Exception, SystemExit):
        exe = ffmpeg_bin("ffmpeg")
        _rc, _out, txt = run_text([exe, "-i", video], timeout=timeout)
        dur = 0.0
        for line in txt.splitlines():
            if "Duration:" in line:
                hms = line.split("Duration:")[1].split(",")[0].strip()
                h, m, s = hms.split(":")
                dur = int(h) * 3600 + int(m) * 60 + float(s)
        return dur, 0, 0, 0.0


def grab(video, times, workdir, timeout=60):
    """按时间点抽帧，返回 ([(时刻, 路径)], [错误])。用 -ss 前置（快），失败再退到 -ss 后置（准）。"""
    exe = ffmpeg_bin("ffmpeg")
    frames, errs = [], []
    for i, t in enumerate(times):
        dst = os.path.join(workdir, "f%02d.png" % i)
        base = [exe, "-v", "error", "-y"]
        rc, _out, err = run_text(base + ["-ss", "%.3f" % t, "-i", video, "-frames:v", "1", dst], timeout=timeout)
        if rc != 0 or not os.path.isfile(dst) or os.path.getsize(dst) == 0:
            rc, _out, err = run_text(base + ["-i", video, "-ss", "%.3f" % t,
                                             "-frames:v", "1", dst], timeout=timeout)
            if rc != 0 or not os.path.isfile(dst) or os.path.getsize(dst) == 0:
                errs.append('%.3fs: %s' % (t, err.strip() or ("ffmpeg 返回 %d" % rc)))
                continue
        frames.append((t, dst))
    return frames, errs


def evenly(n, dur, fps):
    if fps and dur:
        head, tail = dur * 0.05, dur * 0.95
    else:
        head, tail = 0.0, max(dur - 0.1, 0.0)
    if n <= 1:
        return [(head + tail) / 2]
    step = (tail - head) / (n - 1) if tail > head else 0
    return [head + step * i for i in range(n)]


def parse_times(value):
    """秒数或 MM:SS / HH:MM:SS，精确到毫秒，保留输入顺序。"""
    result = []
    try:
        for item in value.split(','):
            parts = [float(p) for p in item.strip().split(':')]
            if not 1 <= len(parts) <= 3 or any(not math.isfinite(p) or p < 0 for p in parts):
                raise ValueError()
            if len(parts) > 1 and (any(p >= 60 for p in parts[1:]) or any(p != int(p) for p in parts[:-1])):
                raise ValueError()
            seconds = 0
            for p in parts:
                seconds = seconds * 60 + p
            if not math.isfinite(seconds):
                raise ValueError()
            result.append(round(seconds, 3))
    except ValueError:
        raise argparse.ArgumentTypeError('--times 使用非负秒数或 MM:SS / HH:MM:SS，以英文逗号分隔')
    return result


def parse_crop(value):
    try:
        rect = [int(p.strip()) for p in value.split(',')]
        if len(rect) != 4 or min(rect[:2]) < 0 or min(rect[2:]) <= 0:
            raise ValueError()
    except ValueError:
        raise argparse.ArgumentTypeError('--crop 使用 X,Y,宽,高；坐标非负，宽高必须为正整数')
    return rect


def frame_label(time, index):
    return '%gs' % time if time is not None else 'frame %02d' % (index + 1)


def prepare_frames(frames, crop, dedupe, work, video):
    """先裁剪，再去重；只在临时目录处理，保留选择依据供卡片追溯。"""
    kept, records, duplicates, signatures = [], [], [], []
    for index, (time, path) in enumerate(frames):
        with Image.open(path) as opened:
            im = ImageOps.exif_transpose(opened)
            if im.mode != 'RGB' or 'transparency' in im.info:
                im = im.convert('RGBA')
        original_size = list(im.size)
        if crop:
            x, y, width, height = crop
            if x + width > im.width or y + height > im.height:
                raise ValueError('裁剪区域超出 %s 的 %dx%d 图像；未更新正式卡片' % (path, im.width, im.height))
            im = im.crop((x, y, x + width, y + height))
        if im.mode == 'RGBA':
            alpha = im.getchannel('A')
            if alpha.getextrema()[0] == 255:
                im = im.convert('RGB')
            else:
                im.paste((0, 0, 0, 0), mask=alpha.point(lambda a: 255 if a == 0 else 0))
        record = {'time_seconds': time, 'source': str(Path(video or path).resolve()),
                  'source_size': original_size, 'sample_size': list(im.size)}
        match = None
        if dedupe is not None:
            if dedupe == 0:
                signature = hashlib.sha256(im.tobytes()).digest()
            else:
                signature = im.convert('RGBA').convert('RGBa').resize((64, 64), Image.Resampling.BOX)
            for j, (size, prior) in enumerate(signatures):
                if size != im.size:
                    continue
                if dedupe == 0:
                    same = signature == prior
                else:
                    delta = ImageStat.Stat(ImageChops.difference(signature, prior)).mean
                    same = max(sum(delta[:3]) / 3, delta[3]) <= dedupe
                if same:
                    match = j
                    break
        if match is not None:
            duplicates.append({**record, 'matched_kept_index': match})
            continue
        dst = os.path.join(work, 'sample-%04d.png' % index)
        im.save(dst)
        kept.append((time, dst))
        records.append(record)
        if dedupe is not None:
            signatures.append((im.size, signature))
    return kept, records, duplicates


def palette_sample(img, width):
    size = (width, max(1, int(width * img.height / img.width)))
    if img.mode == 'RGB':
        return img.resize(size)
    # 先统计原色，细小的不透明图案也能在大块透明留白中保留下来。
    sample_count = 32768
    colors = img.getcolors(sample_count)
    if colors is None:
        small = img.resize(size, Image.Resampling.BOX) if img.width > width else img
        colors = small.getcolors(small.width * small.height)
    weights = {}
    for count, (r, g, b, alpha) in colors:
        if alpha:
            color = (r, g, b)
            weights[color] = weights.get(color, 0) + count * alpha
    total = sum(weights.values())
    if not total:
        return None
    # Pillow 的中位切分按像素个数统计，将可见面积等比例分配给固定数量的样本。
    pixels = bytearray()
    cumulative = assigned = 0
    for color, weight in weights.items():
        cumulative += weight
        end = (cumulative * sample_count + total // 2) // total
        pixels.extend(bytes(color) * (end - assigned))
        assigned = end
    return Image.frombytes('RGB', (sample_count, 1), bytes(pixels))


def palette_of(img, n=PALETTE_N):
    """返回 [(#RRGGBB, 占比)]，按面积降序。"""
    small = palette_sample(img, 160)
    if small is None:
        return []
    q = small.quantize(colors=n, method=Image.MEDIANCUT)
    pal = q.getpalette() or []
    counts = q.getcolors() or []
    total = sum(c for c, _ in counts) or 1
    out = []
    for cnt, idx in sorted(counts, reverse=True)[:n]:
        r, g, b = pal[idx * 3:idx * 3 + 3]
        out.append(("#%02X%02X%02X" % (r, g, b), cnt / total))
    return out


def _rgb(hexv):
    h = hexv.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def accent_score(item):
    """强调色打分：饱和度优先，面积为辅。返回负数以便升序取前几名。"""
    hexv, share = item
    r, g, b = _rgb(hexv)
    sat = (max(r, g, b) - min(r, g, b)) / 255.0
    return -(sat * 0.8 + min(share * 4, 0.2))


def vivid_palette(img):
    """只统计高饱和像素（强调色往往只占 1–2% 面积，全局量化会把它吃掉）。"""
    small = palette_sample(img, 200)
    if small is None:
        return []
    hsv = small.convert("HSV")
    rgb = small.load()
    hsvp = hsv.load()
    buckets = {}
    w, h = small.size
    hit = 0
    for y in range(h):
        for x in range(w):
            hv, sv, vv = hsvp[x, y]
            if sv < 60 or vv < 40:
                continue
            hit += 1
            r, g, b = rgb[x, y]
            key = (r // 24, g // 24, b // 24)
            rec = buckets.setdefault(key, [0, 0, 0, 0])
            rec[0] += 1
            rec[1] += r
            rec[2] += g
            rec[3] += b
    if hit < 20:
        return []
    out = []
    for cnt, sr, sg, sb in buckets.values():
        out.append(("#%02X%02X%02X" % (sr // cnt, sg // cnt, sb // cnt), cnt / (w * h)))
    return out


def on_sheet_background(img):
    if img.mode == 'RGB':
        return img
    rgb = Image.new('RGB', img.size, SHEET_BG)
    rgb.paste(img, mask=img.getchannel('A'))
    return rgb


def metrics_of(img):
    """亮度（0–255 均值）、饱和（0–1 均值）、对比（亮度标准差）、边缘占比（线条/描边覆盖比）、暗部占比。"""
    rgb = on_sheet_background(img)
    l = rgb.convert("L")
    st = ImageStat.Stat(l)
    bright = st.mean[0]
    contrast = st.stddev[0]
    hsv = rgb.convert("HSV")
    sat = ImageStat.Stat(hsv).mean[1] / 255.0
    # FIND_EDGES 会原样保留最外圈。延伸边缘像素，让原图四边也参与卷积。
    w, h = l.size
    padded = Image.new("L", (w + 2, h + 2))
    padded.paste(l, (1, 1))
    padded.paste(l.crop((0, 0, 1, h)), (0, 1))
    padded.paste(l.crop((w - 1, 0, w, h)), (w + 1, 1))
    padded.paste(padded.crop((0, 1, w + 2, 2)), (0, 0))
    padded.paste(padded.crop((0, h, w + 2, h + 1)), (0, h + 1))
    hist = padded.filter(ImageFilter.FIND_EDGES).crop((1, 1, w + 1, h + 1)).histogram()
    density = sum(hist[EDGE_THRESHOLD:]) / float(sum(hist) or 1)
    hist_l = l.histogram()
    dark = sum(hist_l[:60]) / float(sum(hist_l) or 1)
    return {"brightness": round(bright, 1), "saturation": round(sat, 3),
            "contrast": round(contrast, 1), "density": round(density, 4),
            "dark_ratio": round(dark, 3)}


def thumbs(frames, out_png, cols=3):
    """把抽到的帧拼成一张图，每帧缩到 THUMB_W 宽，带时刻标签。"""
    imgs = []
    for index, (t, p) in enumerate(frames):
        try:
            with Image.open(p) as source:
                im = on_sheet_background(source).resize(
                    (THUMB_W, max(1, int(THUMB_W * source.height / source.width))), Image.LANCZOS)
        except Exception:
            continue
        d = ImageDraw.Draw(im)
        label = frame_label(t, index)
        d.rectangle([0, 0, d.textbbox((0, 0), label)[2] + 8, 18], fill=(0, 0, 0))
        d.text((4, 3), label, fill=(255, 255, 255))
        imgs.append(im)
    if not imgs:
        return False
    cols = max(1, min(cols, len(imgs)))
    rows = (len(imgs) + cols - 1) // cols
    cell_h = max(i.height for i in imgs)
    sheet = Image.new("RGB", (cols * THUMB_W, rows * cell_h), SHEET_BG)
    for i, im in enumerate(imgs):
        sheet.paste(im, ((i % cols) * THUMB_W, (i // cols) * cell_h))
    sheet.save(out_png, optimize=True)
    return True


CARD = """# 风格卡：{title}

<!-- style:auto:start -->
- slug：`{slug}`
- 标签：{tags}
- 来源：`{source}`
- 时长 / 采样分辨率（首帧） / 帧率：{dur}s / {w}×{h} / {fps}
- 采样帧：{times}
- 采集范围与去重：{selection_note}
- 拼图：`{sheet}`

## 自动测出来的数字

| 指标 | 值 | 怎么读 |
|---|---|---|
| 亮度 | {brightness:.1f} | 0–255；<60 偏暗，>180 偏亮 |
| 饱和 | {saturation} | 0–1；<0.2 近灰阶，>0.6 高饱和 |
| 对比 | {contrast} | 亮度标准差；<30 平，>70 硬 |
| 画面密度 | {density} | 线条/描边覆盖比例；<0.02 干净，>0.05 线条很密 |
| 暗部占比 | {dark_ratio} | 亮度 <60 的像素比例 |

## 色板（按面积）

{palette_table}

逐帧色板变化（看配色是否稳定）：

{per_frame}
<!-- style:auto:end -->

## 可复用结论（根据实际参考图整理，不由统计数字推断）

1. **能学的**：这套画面里，哪些是参数级的做法？（例：底色 #101820 + 两种高饱和强调色、圆角 0、描边 3px、控件间距 8px 的 8 倍网格）
2. **不能学的**：哪些依赖美术资源或版权？（例：具体角色立绘、字体文件、贴图）
3. **怎么落地**：说明背景、正文和操作状态的色值，以及布局与控件尺寸。像素风可参考 `references/style-pixel.md`，素材 ID 用 `query-assets` 核对。

## 使用纪律

- 这是**风格参考**，不是素材来源：不要从视频里抠图当资产。
- 结论可由人工或看过参考图的 AI 整理；标清采样、估算和验证依据，不确定的留空。
- 同一作者/同一作品建议合并成一张卡，别一帧一卡。
"""


def updated_card(existing, generated):
    """只更新有明确边界的采集区；旧卡全文保留，末尾追加该区。"""
    start, end = '<!-- style:auto:start -->', '<!-- style:auto:end -->'
    block = generated[generated.index(start):generated.index(end) + len(end)]
    if not existing:
        return generated
    if start not in existing and end not in existing:
        return existing.rstrip() + '\n\n## 自动采集更新\n\n' + block + '\n'
    if existing.count(start) != 1 or existing.count(end) != 1 or existing.index(start) > existing.index(end):
        raise ValueError('自动采集区标记损坏；未覆盖原卡片，请先修复标记')
    return existing[:existing.index(start)] + block + existing[existing.index(end) + len(end):]


def read_existing_card(root, json_path, md_path, tsv):
    previous = load_card(json_path, root, check_files=False) if os.path.isfile(json_path) else {}
    existing = Path(md_path).read_text(encoding='utf-8') if os.path.isfile(md_path) else ''
    updated_card(existing, CARD)
    rows = read_index(tsv) if os.path.isfile(tsv) else []
    if any(None in row or any(v is None for v in row.values()) for row in rows):
        raise ValueError('索引列数不一致；未更新正式文件')
    return previous, existing, rows


def main(argv=None):
    ap = argparse.ArgumentParser(description="参考视频 → 风格卡片（色板 / 明暗 / 密度 + 关键帧拼图）")
    ap.add_argument("video", nargs="?", help="视频文件")
    ap.add_argument("--frames", default="", help="已有帧图目录（不装 ffmpeg 时用）")
    ap.add_argument("--slug", default="", help="短名，用作文件名；默认取截图目录名或输入文件的主名")
    ap.add_argument("--title", default="", help="作品名")
    ap.add_argument("--tags", default=None, help="逗号分隔的标签；省略时保留旧标签")
    ap.add_argument("--n", type=int, default=5, help="抽几帧（默认 5）")
    ap.add_argument('--times', type=parse_times, help='指定视频时刻，如 1,2.5,00:10；优先于 --n')
    ap.add_argument('--crop', type=parse_crop, help='只分析指定区域：X,Y,宽,高（原图显示方向下的像素）')
    ap.add_argument('--dedupe', nargs='?', type=float, const=0.0, default=None,
                    help='去掉裁剪后重复帧；默认比较可见颜色和透明度，可指定 0–255 的近似色差容差')
    ap.add_argument("--out", required=True, help="要写入的项目风格库目录")
    ap.add_argument("--dry-run", action="store_true", help="只抽帧看拼图，不写卡片与索引")
    ap.add_argument('--timeout', type=positive_seconds, default=60, help='每次视频探测 / 抽帧的最长秒数（默认 60）；超时停止')
    args = ap.parse_args(argv)
    global Image, ImageChops, ImageDraw, ImageFilter, ImageOps, ImageStat
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps, ImageStat
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    if bool(args.video) == bool(args.frames):
        ap.error("给一个视频文件，或用 --frames 指定截图目录，两者选一")
    if args.times is not None and not args.video:
        ap.error('--times 仅用于视频；截图按文件名选择')
    if args.dedupe is not None and (not math.isfinite(args.dedupe) or not 0 <= args.dedupe <= 255):
        ap.error('--dedupe 容差必须在 0–255 之间')
    if args.n < 1:
        ap.error('--n 必须至少为 1')
    source_path = Path(os.path.abspath(args.video or args.frames))
    slug = args.slug or (source_path.name if source_path.is_dir() else source_path.stem)
    slug = "".join(c if (c.isalnum() or c in "-_") else "-" for c in slug).strip("-") or "style"
    cards = os.path.join(args.out, "style-cards")
    os.makedirs(cards, exist_ok=True)
    # 采集拼图不与人工维护的 Lua 预览共用文件名；dry-run 也不动正式拼图。
    sheet = os.path.join(cards, slug + ('-draft.png' if args.dry_run else '-frames.png'))
    md_path = os.path.join(cards, slug + '.md')
    json_path = os.path.join(cards, slug + '.json')
    tsv = os.path.join(args.out, 'style-digest.tsv')
    if args.dry_run:
        read_existing_card(args.out, json_path, md_path, tsv)
    work = tempfile.mkdtemp(prefix='.ingest-', dir=os.path.abspath(args.out))
    try:
        errs = []
        if args.video:
            dur, w, h, fps = probe(args.video, args.timeout)
            times = args.times if args.times is not None else evenly(args.n, dur, fps)
            if args.times is not None and dur > 0 and any(t >= dur for t in times):
                ap.error('--times 中存在超出视频时长 %.3fs 的时刻' % dur)
            frames, errs = grab(args.video, times, work, args.timeout)
            if args.times is not None and errs:
                ap.error('指定时刻未能全部取帧：' + '; '.join(errs))
            source = args.video
        else:
            if os.path.isfile(args.frames):
                files = [os.path.basename(args.frames)]
                args.frames = os.path.dirname(os.path.abspath(args.frames)) or "."
            else:
                files = sorted(f for f in os.listdir(args.frames)
                               if f.lower().endswith((".png", ".jpg", ".jpeg", ".bmp", ".webp")))
            if not files:
                raise SystemExit("目录里没有图片：%s" % args.frames)
            pick = [files[len(files) // 2]] if args.n == 1 else files if len(files) <= args.n else \
                [files[round(i * (len(files) - 1) / (args.n - 1))] for i in range(args.n)]
            times = []
            frames = [(None, os.path.join(args.frames, f)) for f in pick]
            dur, w, h, fps = 0.0, 0, 0, 0.0
            source = args.frames
        if not frames:
            detail = ("；ffmpeg 最后一条错误：" + errs[-1][:300]) if errs else ""
            raise SystemExit("一帧都没取到：检查视频是否可解码，或改用 --frames%s" % detail)

        candidate_count = len(frames)
        try:
            frames, selected, duplicates = prepare_frames(frames, args.crop, args.dedupe, work, args.video)
        except (ValueError, OSError) as exc:
            ap.error(str(exc))
        times = [t for t, _ in frames if t is not None]
        w, h = selected[0]['sample_size']
        selection = {'crop': args.crop, 'requested_times': args.times, 'candidate_count': candidate_count,
                     'dedupe_threshold': args.dedupe, 'kept': selected, 'duplicates': duplicates, 'errors': errs}
        selection_note = ('裁剪 ' + ','.join(map(str, args.crop)) if args.crop else '整帧') + \
            '；候选 %d，保留 %d，过滤重复 %d；去重容差 %s' % (candidate_count, len(frames), len(duplicates),
                                                         args.dedupe if args.dedupe is not None else '未启用')
        print(selection_note)
        for message in errs:
            print('取帧警告：' + message)
        if args.dry_run:
            ok = thumbs(frames, sheet)
            print("抽到 %d 帧，拼图：%s" % (len(frames), sheet if ok else "（失败）"))
            for i, record in enumerate(selected):
                print('  %s  %s' % (frame_label(record['time_seconds'], i), record['source']))
            return 0 if ok else 1

        perframe, all_metrics = [], []
        vivid_weight = {}
        for t, p in frames:
            with Image.open(p) as im:
                for color, share in vivid_palette(im):
                    vivid_weight[color] = vivid_weight.get(color, 0) + share
                perframe.append((t, palette_of(im), metrics_of(im)))
            all_metrics.append(perframe[-1][2])
        agg = {k: round(statistics.fmean(m[k] for m in all_metrics), 3) for k in all_metrics[0]}

        # 聚合色板：把各帧色板按面积加权后排序。大面积色往往是底色，强调色面积小但饱和，必须分开看。
        weight = {}
        visible_frames = sum(bool(pal) for _, pal, _ in perframe) or 1
        for _, pal, _m in perframe:
            for hexv, share in pal:
                weight[hexv] = weight.get(hexv, 0) + share / visible_frames
        ordered = sorted(weight.items(), key=lambda kv: -kv[1])[:16]
        dominant = ordered[:3]
        rest = [(c, s) for c, s in ordered[3:] if s >= 0.0005]
        accents = sorted(rest, key=accent_score)[:3]
        # 主色已进入合并色板，从其余高饱和色中按跨帧平均面积选取强调色。
        for color, _ in dominant:
            vivid_weight.pop(color, None)
        vivid = [(color, share / visible_frames)
                 for color, share in sorted(vivid_weight.items(), key=lambda kv: -kv[1])[:3]]
        accents = vivid or accents
        agg_pal = dominant + accents

        def table(pairs):
            if not pairs:
                return "（没取到）"
            return "\n".join("| `%s` | %.0f%% |" % (h_, s * 100) for h_, s in pairs)

        palette_table = ("**主色（面积前 3）**\n\n| 颜色 | 面积占比 |\n|---|---|\n%s\n\n"
                         "**强调色（饱和度高、面积小）**\n\n| 颜色 | 面积占比 |\n|---|---|\n%s"
                         % (table(dominant), table(accents)))
        per_frame = "\n".join(
            "- %s：%s" % (frame_label(t, i), " ".join("`%s`" % c for c, _ in pal))
            for i, (t, pal, _m) in enumerate(perframe))

        staged_sheet = Path(work) / 'frames.png'
        ok = thumbs(frames, staged_sheet)
        if not ok:
            raise ValueError('未生成有效拼图，未更新卡片与索引')

        with library_lock(args.out):
            previous, existing, index_rows = read_existing_card(args.out, json_path, md_path, tsv)
            indexed = next((r for r in index_rows if r['slug'] == slug), {})
            title = args.title or previous.get('title') or indexed.get('title') or slug
            tags = ([t.strip() for t in args.tags.split(',') if t.strip()] if args.tags is not None
                    else previous.get('tags', [t.strip() for t in indexed.get('tags', '').split(',') if t.strip()]))
            md = CARD.format(
                title=title, slug=slug, tags="、".join(tags) or "（未填）", source=source,
                dur=("%.1f" % dur), w=w, h=h, fps=("%.2f" % fps if fps else "?"),
                times="、".join(frame_label(r['time_seconds'], i) + (' ' + Path(r['source']).name if not args.video else '')
                               for i, r in enumerate(selected)), sheet=os.path.basename(sheet), selection_note=selection_note,
                brightness=agg["brightness"], saturation=agg["saturation"],
                contrast=agg["contrast"], density=agg["density"], dark_ratio=agg["dark_ratio"],
                palette_table=palette_table, per_frame=per_frame)
            md = updated_card(existing, md)

            rec = {**previous, "slug": slug, "title": title, "tags": tags, "source": source,
                   "seconds": round(dur, 1), "width": w, "height": h,
                   "frames": times, "selection": selection, "metrics": agg,
                   "palette": [[c, round(s, 3)] for c, s in agg_pal],
                   "card": os.path.basename(md_path), "sheet": os.path.basename(sheet)}
            rec.setdefault('design', {'uses': [], 'themes': [], 'moods': [], 'summary': '', 'views': []})
            validate_card(rec, json_path, args.out, pending_files=(sheet, md_path))

            header = COLS
            rows = [r for r in index_rows if r['slug'] != slug]
            rows.append(dict(zip(header, [
                slug, title, ",".join(tags), "%.1f" % dur, "%.1f" % agg["brightness"],
                "%.3f" % agg["saturation"], "%.1f" % agg["contrast"], "%.3f" % agg["density"],
                "%.3f" % agg["dark_ratio"], " ".join(c for c, _ in agg_pal), os.path.basename(md_path)])))
            buffer = io.StringIO(newline='')
            writer = csv.DictWriter(buffer, fieldnames=header, delimiter="\t", lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
            publish_files(args.out, {
                sheet: staged_sheet.read_bytes(), md_path: md.encode('utf-8'),
                json_path: json.dumps(rec, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8'),
                tsv: buffer.getvalue().encode('utf-8'),
            })

        print("已生成 %s" % md_path)
        print("  拼图：%s" % (sheet if ok else "（失败）"))
        print("  索引：%s（现有 %d 条）" % (tsv, len(rows)))
        print("  指标：亮度 %.0f / 饱和 %.2f / 对比 %.0f / 密度 %.3f / 暗部 %.0f%%"
              % (agg["brightness"], agg["saturation"], agg["contrast"], agg["density"], agg["dark_ratio"] * 100))
        print("  主色：%s" % " ".join(c for c, _ in agg_pal[:4]))
        return 0
    finally:
        if Path(work).resolve().parent != Path(args.out).resolve():
            raise RuntimeError('临时目录不在输出目录内，停止清理')
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError) as exc:
        print('采集停止：' + str(exc), file=sys.stderr)
        raise SystemExit(2)
