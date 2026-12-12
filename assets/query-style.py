#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按风格检索参考视频卡片（读 style-ingest.py 写出的 style-digest.tsv）。

用法：
    python assets/query-style.py --db 风格库/style-digest.tsv --tag 霓虹
    python assets/query-style.py --db 风格库/style-digest.tsv --palette-near "#FF3B5C"
    python assets/query-style.py --db 风格库/style-digest.tsv --slug neon --full

用 --params 查看单卡统一设计参数，包含各页面的颜色、尺寸和状态。
"""

import argparse
import json
import os
import re
import sys
from style_common import library_lock, load_library


def load(db, *, check_unindexed=False):
    entries, errors = load_library(db, check_unindexed=check_unindexed)
    for error in errors:
        print('已跳过坏卡：' + error, file=sys.stderr)
    return [{**row, 'design': data.get('design', {})} for row, data in entries], errors


def hex_rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def near(palette, target, limit=4):
    """该卡色板里离目标色最近的距离（越小越像）。"""
    try:
        t = hex_rgb(target)
    except Exception:
        return 999
    best = 999
    for c in (palette or "").split():
        try:
            r, g, b = hex_rgb(c)
        except Exception:
            continue
        d = ((r - t[0]) ** 2 + (g - t[1]) ** 2 + (b - t[2]) ** 2) ** 0.5
        best = min(best, d)
    return round(best, 1)


def main(argv=None):
    ap = argparse.ArgumentParser(description="按标签 / 明暗 / 密度 / 配色检索风格卡片")
    ap.add_argument("--db", required=True, help="项目风格库的 style-digest.tsv 路径")
    ap.add_argument("--grep", default="", help="在标题 / 标签 / slug 里找子串")
    ap.add_argument("--tag", default="", help="标签（逗号分隔，命中任一即可）")
    ap.add_argument("--slug", default="", help="精确命中某个 slug，配合 --full 打印卡片")
    ap.add_argument("--use", default="", help="用途，如 棋盘、菜单、奖励页；逗号分隔，任一命中")
    ap.add_argument("--theme", default="", help="题材，如 动物、海岸、管线")
    ap.add_argument("--mood", default="", help="氛围，如 轻松、清爽、安静")
    ap.add_argument("--search", default="", help="用空格或逗号分隔关键词，按命中项数排序并说明依据")
    ap.add_argument("--params", action="store_true", help="输出统一设计参数（含各页面的颜色、尺寸和状态）")
    ap.add_argument("--dark", action="store_true", help="只看偏暗的（亮度 < 80 或暗部 > 40%%）")
    ap.add_argument("--bright", action="store_true", help="只看偏亮的（亮度 > 170）")
    ap.add_argument("--density-min", type=float, default=None, help="画面密度下限（0–1）")
    ap.add_argument("--density-max", type=float, default=None, help="画面密度上限")
    ap.add_argument("--palette-near", help="找配色接近的颜色，如 #FF3B5C")
    ap.add_argument("--limit", type=int, default=20, help="最多显示几条（默认 20）")
    ap.add_argument("--full", action="store_true", help="打印命中卡片的 Markdown 正文")
    ap.add_argument("--json", default="", help="把结果写成 JSON")
    ap.add_argument('--check', action='store_true', help='只检查全部卡片与引用文件；有坏卡返回 2')
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    if args.limit < 0:
        ap.error('--limit 必须大于或等于 0')
    if args.palette_near is not None and not re.fullmatch(r'#?[0-9a-fA-F]{6}', args.palette_near):
        ap.error('--palette-near 使用六位 RGB 色值，如 #FF3B5C')
    db = os.path.realpath(args.db)
    if not os.path.isfile(db):
        ap.error("找不到索引：" + db + "。先用 style-ingest --out 目录 生成索引，或指定已有索引。")

    if not args.check and args.json and os.path.exists(args.json) and os.path.samefile(args.json, db):
        ap.error('JSON 输出不能覆盖风格库索引：' + db)
    try:
        with library_lock(os.path.dirname(db), read_only=True):
            return query(args, db)
    except (OSError, ValueError) as exc:
        print(f"无法查询风格库：{exc}", file=sys.stderr)
        return 2


def query(args, db):
    rows, errors = load(db, check_unindexed=args.check)
    if args.check:
        print('风格库检查：%d 张正常，%d 条错误' % (len(rows), len(errors)))
        return 2 if errors or not rows else 0
    tags = [t.strip() for t in args.tag.split(",") if t.strip()]
    keywords = [t.lower() for t in re.split(r'[\s,，]+', args.search) if t]
    out = []
    for r in rows:
        if args.slug and r["slug"] != args.slug:
            continue
        blob = (r["title"] + " " + r["tags"] + " " + r["slug"]).lower()
        if args.grep and args.grep.lower() not in blob:
            continue
        if tags and not any(t.lower() in r["tags"].lower() for t in tags):
            continue
        design = r['design']
        reasons = []
        excluded = False
        for field, value, label in [('uses', args.use, '用途'), ('themes', args.theme, '题材'), ('moods', args.mood, '氛围')]:
            terms = [t.strip().lower() for t in re.split('[,，]', value) if t.strip()]
            hits = [item for item in design.get(field, []) if any(t in item.lower() for t in terms)]
            if terms and not hits:
                excluded = True
                break
            if hits:
                reasons.append(label + '：' + '、'.join(hits))
        if excluded:
            continue
        search_text = ' '.join([blob, design.get('summary', ''), *design.get('uses', []), *design.get('themes', []), *design.get('moods', [])]).lower()
        hits = [t for t in keywords if t in search_text]
        if keywords and not hits:
            continue
        if hits:
            reasons.append('关键词：' + '、'.join(hits))
        r['_score'] = len(hits)
        r['_reasons'] = reasons
        bright = float(r["brightness"])
        dark_ratio = float(r["dark_ratio"])
        if args.dark and not (bright < 80 or dark_ratio > 0.4):
            continue
        if args.bright and bright <= 170:
            continue
        dens = float(r["density"])
        if args.density_min is not None and dens < args.density_min:
            continue
        if args.density_max is not None and dens > args.density_max:
            continue
        r["_near"] = near(r["palette"], args.palette_near) if args.palette_near else None
        out.append(r)

    if keywords or args.palette_near:
        out.sort(key=lambda r: (-r['_score'], r['_near'] or 0))
    if args.limit:
        shown = out[:args.limit]
    else:
        shown = out

    print("共 %d 条命中，打印 %d 条" % (len(out), len(shown)))
    if shown:
        print("%-20s %-16s %-18s %6s %6s %6s %6s  %s"
              % ("名称", "标识", "标签", "亮", "饱和", "对比", "密度", "主色"))
        for r in shown:
            extra = ("  距目标 %s" % r["_near"]) if r["_near"] is not None else ""
            print("%-20s %-16s %-18s %6.0f %6.2f %6.0f %6.3f  %s%s"
                  % (r["title"][:16], r["slug"][:16], r["tags"][:18],
                     float(r["brightness"]), float(r["saturation"]),
                     float(r["contrast"]), float(r["density"]),
                     " ".join(r["palette"].split()[:5]), extra))
            if r['_reasons']:
                print('  ' + r['title'] + ' → ' + '；'.join(r['_reasons']))
            if args.params:
                print(json.dumps(r['design'], ensure_ascii=False, indent=2))
        print("\n打开卡片时沿用 --db，再加 --slug <slug> --full；统一参数用 --params")
    else:
        print("没有符合条件的结果：放宽 --grep / --tag / --density-min，或去掉 --dark")

    if args.full and shown:
        base = os.path.dirname(db)
        for r in shown:
            # card 列可能是 style-cards/x.md（相对库根），也可能只是文件名
            rel = r["card"].replace("\\", "/")
            path = os.path.join(base, rel) if "/" in rel else os.path.join(base, "style-cards", rel)
            print("\n" + "=" * 60)
            if os.path.isfile(path):
                with open(path, encoding="utf-8") as f:
                    print(f.read())
            else:
                print("卡片文件不在：%s" % path)

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            records = [{k: v for k, v in row.items() if k not in ('_score', '_reasons', '_near')} for row in shown]
            json.dump(records, f, ensure_ascii=False, indent=2)
        print("\n已写出 %s" % args.json)
    return 0 if shown else 2 if errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
