#!/usr/bin/env python3
"""查询千星奇域图片资产清单。

用法（在本目录执行，或给出脚本绝对路径）：

    python query-assets.py --stats
    python query-assets.py --grep 按钮 --limit 20
    python query-assets.py --category item --tint allow
    python query-assets.py --id 100001,106025 --full
    python query-assets.py --usage container --limit 10

默认只查精简表 asset-digest.tsv.gz（每行一个资产，字段少、体积小）。
加 --full 时从 asset-index.jsonl.gz 取完整 JSON 打印。

不要用编辑器或阅读工具整读 asset-digest.tsv.gz 和
asset-index.jsonl.gz，用本脚本过滤。
"""
import argparse
import gzip
import json
import os
import sys
from collections import Counter
from catalog_details import load_details

HERE = os.path.dirname(os.path.abspath(__file__))
DIGEST = os.path.join(HERE, "asset-digest.tsv.gz")
FULL = os.path.join(HERE, "asset-index.jsonl.gz")

COLUMNS = ["assetID", "category", "ui_role", "usage_mode", "tint", "crop", "aspect", "layer", "desc"]


def load_digest():
    path = DIGEST if os.path.exists(DIGEST) else os.path.join(HERE, "asset-digest.tsv")
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8-sig") as f:
        header = f.readline().rstrip("\n").split("\t")
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < len(header):
                parts += [""] * (len(header) - len(parts))
            yield dict(zip(header, parts))


def match(row, args):
    if args.id:
        wanted = {x.strip() for x in args.id.replace(",", " ").split() if x.strip()}
        if row["assetID"] not in wanted:
            return False
    for key in ("category", "ui_role", "usage_mode", "tint", "crop", "aspect", "layer"):
        want = getattr(args, key)
        if want and want.lower() not in row.get(key, "").lower():
            return False
    if args.grep:
        hay = "\t".join(row.values()).lower()
        if args.grep.lower() not in hay:
            return False
    return True


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(description="查询千星奇域图片资产清单")
    p.add_argument("--id", help="按 assetID 查询，逗号或空格分隔")
    p.add_argument("--grep", help="在精简字段里做不区分大小写的子串匹配")
    p.add_argument("--category")
    p.add_argument("--ui-role", dest="ui_role")
    p.add_argument("--usage", dest="usage_mode")
    p.add_argument("--tint")
    p.add_argument("--crop")
    p.add_argument("--aspect")
    p.add_argument("--layer")
    p.add_argument("--full", action="store_true", help="打印完整 JSON（需要 --id 精确定位）")
    p.add_argument("--stats", action="store_true", help="只打印各字段的分布计数")
    p.add_argument("--limit", type=int, default=25)
    args = p.parse_args()
    if args.limit < 0:
        p.error("--limit 必须大于或等于 0")
    if args.full and not args.id:
        p.error("--full 需要配合 --id 使用，避免一次打印过多内容")

    rows = list(load_digest())

    if args.stats:
        print("总数:", len(rows))
        for key in ("category", "ui_role", "usage_mode", "tint", "crop", "aspect", "layer"):
            c = Counter(r.get(key, "") or "(空)" for r in rows)
            print(f"\n{key}:")
            for k, v in c.most_common():
                print(f"  {v:>5}  {k}")
        return

    hits = [r for r in rows if match(r, args)]
    shown = hits[:args.limit or None]
    if args.full:
        full = load_details(FULL, "assetID", (row["assetID"] for row in shown))
        for r in shown:
            item = full.get(r["assetID"])
            if item:
                print(json.dumps(item, ensure_ascii=False, indent=2))
        print(f"\n共 {len(hits)} 条匹配，打印 {len(full)} 条完整 JSON",
              file=sys.stderr)
        return

    print("\t".join(COLUMNS))
    for r in shown:
        print("\t".join(r.get(c, "") for c in COLUMNS))
    print(f"\n共 {len(hits)} 条匹配，打印 {len(shown)} 条", file=sys.stderr)
    if len(hits) > len(shown):
        print("缩小条件或用 --limit 放宽", file=sys.stderr)


if __name__ == "__main__":
    main()
