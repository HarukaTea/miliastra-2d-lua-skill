"""生成离线风格总览 PNG 和原图 / Lua 预览对照 Markdown。"""
import argparse
import json
import math
import os
import io
import sys
from pathlib import Path
from urllib.parse import quote

from style_common import library_lock, load_library, publish_files

ROOT = Path(__file__).resolve().parent.parent
FONT = ROOT / 'assets/fonts/zh-cn.woff2'


def link(path, output):
    try:
        relative = os.path.relpath(path, output)
    except ValueError:  # Windows drives and UNC shares can have different roots.
        return path.as_uri()
    return quote(Path(relative).as_posix(), safe='/.-_')


def load_entries(db, base):
    from PIL import Image, ImageOps
    rows, errors = load_library(db)
    entries = []
    thumbnails = {}
    for row, data in rows:
        design = data.get('design', {})
        views = design.get('views', [])
        if not views and data.get('sheet'):
            views = [{'title': '参考帧拼图', 'reference': 'style-cards/' + data['sheet']}]
        try:
            for v in views:
                for field in ('reference', 'preview'):
                    if v.get(field):
                        path = base / v[field]
                        with Image.open(path) as im:
                            thumb = ImageOps.contain(im.convert('RGBA'), (700, 260), Image.Resampling.LANCZOS)
                        thumbnails[v[field]] = thumb
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            errors.append(f'{path}: 图片无法读取：{exc}')
            continue
        entries.append((row, design, views))
    return entries, thumbnails, errors


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--db', required=True, help='项目风格库的 style-digest.tsv 路径')
    ap.add_argument('--out', help='输出目录，默认索引所在目录')
    args = ap.parse_args(argv)
    if not os.path.isfile(args.db):
        ap.error("找不到索引：" + args.db)
    from PIL import Image, ImageDraw, ImageFont
    base = Path(args.db).resolve().parent
    output = Path(args.out).resolve() if args.out else base
    try:
        with library_lock(base, read_only=True):
            entries, thumbnails, errors = load_entries(args.db, base)
    except (OSError, ValueError) as exc:
        print(f"无法读取风格库：{exc}", file=sys.stderr)
        return 2
    for error in errors:
        print('已跳过坏卡：' + error, file=sys.stderr)
    if not entries:
        ap.error('没有可用风格卡；未覆盖已有总览')

    font_title = ImageFont.truetype(str(FONT), 36)
    font_card = ImageFont.truetype(str(FONT), 27)
    font_small = ImageFont.truetype(str(FONT), 21)
    sheet = Image.new('RGB', (1600, 150 + math.ceil(len(entries) / 2) * 430), '#F4F1EB')
    draw = ImageDraw.Draw(sheet)
    draw.text((44, 28), '主题参考 / 风格总览', font=font_title, fill='#242C3A')
    note = ('部分总览：已跳过 %d 条错误；详情见 gallery.md。' % len(errors) if errors else
            '按用途查看各页设计参数；收录图片时才显示预览。静态预览不代表实机或玩法已验证。')
    draw.text((44, 86), note, font=font_small, fill='#596273')
    md = ['# 风格总览', '', '![风格总览](gallery.png)', '',
          '总览列出各套风格，下方逐页列出设计参数；仅在收录对应文件时显示参考图或 Lua 预览。', '',
          '历史验证记录不代表当前包附带示例，也不代表实机已验证；统一参数中的 null 表示未记录、未验证或未附文件。', '']
    if errors:
        md += ['> 部分总览：以下卡片或记录已跳过，请修复后重新生成。', '']
        md += ['- ' + error for error in errors] + ['']
    for i, (row, design, views) in enumerate(entries):
        x, y = 40 + (i % 2) * 780, 140 + (i // 2) * 430
        draw.rounded_rectangle((x, y, x + 740, y + 406), radius=16, fill='white')
        draw.text((x + 20, y + 16), f"{i + 1:02d}  {row['title']}", font=font_card, fill='#242C3A')
        representative = next((v for v in views if v.get('preview') or v.get('reference')), views[0] if views else {})
        source = representative.get('preview') or representative.get('reference')
        image_label = ('Lua 本地预览' if representative.get('preview') else
                       '原始参考 / 采集拼图' if source else '参数参考')
        if source:
            thumb = thumbnails[source]
            sheet.paste(thumb, (x + 20 + (700 - thumb.width) // 2, y + 60 + (260 - thumb.height) // 2), thumb)
        else:
            draw.text((x + 20, y + 160), '未附预览图；请查看此卡的配色与布局参数', font=font_small, fill='#596273')
        uses = '、'.join(design.get('uses', [])) or '用途待整理'
        draw.text((x + 20, y + 330), '用途：' + uses, font=font_small, fill='#39465B')
        draw.text((x + 20, y + 367), representative.get('title', '') + ' · ' + image_label, font=font_small, fill='#6D7180')
        card_rel = row['card'].replace('\\', '/')
        card = base / card_rel if '/' in card_rel else base / 'style-cards' / card_rel
        metadata = base / 'style-cards' / (row['slug'] + '.json')
        md += ['## ' + row['title'], '', design.get('summary') or '可复用结论尚待整理。', '',
               '**用途：**' + uses + '　**题材：**' + '、'.join(design.get('themes', [])) + '　**氛围：**' + '、'.join(design.get('moods', [])), '',
               f'[完整风格卡]({link(card, output)}) · [统一参数 JSON]({link(metadata, output)})', '']
        for v in views:
            reference_label = '参考图（JPEG 压缩副本）' if v.get('reference_note') else '原始参考'
            ref = f"![{reference_label}]({link(base / v['reference'], output)})" if v.get('reference') else '原始截图未随包保存'
            preview = f"![Lua 本地预览]({link(base / v['preview'], output)})" if v.get('preview') else '未附 Lua 预览'
            md += ['### ' + v['title'], '', '| 参考图 / 采集拼图 | Lua 本地预览 |', '|---|---|', f'| {ref} | {preview} |', '']
            if v.get('reference_note'):
                md += [v['reference_note'], '']
            if 'canvas' in v:
                state = v.get('validation', {})
                canvas = '×'.join(map(str, v['canvas'])) if v['canvas'] else '未记录'
                example = f"[Lua 示例]({link(base / v['example'], output)})" if v.get('example') else '未附 Lua 示例'
                md += [f"{example} · 设计画布 {canvas} · 历史记录：{state.get('controls', '未知')} 控件 / {state.get('kind', '未验证')} · 实机未验证", '']
            if v.get('evidence'):
                md += [v['evidence'], '']
            if v.get('tokens'):
                md += ['<details><summary>查看此页统一参数</summary>', '', '```json', json.dumps(v['tokens'], ensure_ascii=False, indent=2), '```', '', '</details>', '']
    output.mkdir(parents=True, exist_ok=True)
    buffer = io.BytesIO()
    sheet.save(buffer, format='PNG', optimize=True)
    publish_files(output, {output / 'gallery.png': buffer.getvalue(),
                           output / 'gallery.md': ('\n'.join(md) + '\n').encode('utf-8')})
    print('已生成 %d 套风格的总览和 %d 个页面对照：' % (len(entries), sum(len(v) for _, _, v in entries)))
    print(output / 'gallery.png')
    print(output / 'gallery.md')
    return 2 if errors else 0


if __name__ == '__main__':
    raise SystemExit(main())
