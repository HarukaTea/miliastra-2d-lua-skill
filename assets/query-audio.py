#!/usr/bin/env python3
"""查询千星奇域音效索引（1997 条）。

用法（在本目录执行，或给出脚本绝对路径）：

    python query-audio.py --stats
    python query-audio.py --category 界面音效 --dur-max 1
    python query-audio.py --grep 按钮点击 --limit 10
    python query-audio.py --deep 水泡 --limit 10
    python query-audio.py --id 50882,50916 --full

默认只查精简表 audio-digest.tsv.gz（每行一条：id、类别、时长、名称、短描述）。
--deep 搜详细描述，--full 打印完整 JSON，两者都要读 audio-index.jsonl.gz。

不要用编辑器整读这两个压缩索引文件，用本脚本过滤。
音频文件本身不随本 Skill 分发，见 references/audio-index.md。
"""
import argparse
import gzip
import json
import os
import sys
from collections import Counter
from catalog_details import load_details

HERE = os.path.dirname(os.path.abspath(__file__))
DIGEST = os.path.join(HERE, "audio-digest.tsv.gz")
FULL = os.path.join(HERE, "audio-index.jsonl.gz")

COLUMNS = ["id", "category", "dur", "name", "short"]


def load_digest():
    path = DIGEST if os.path.exists(DIGEST) else os.path.join(HERE, "audio-digest.tsv")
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
        if row["id"] not in wanted:
            return False
    if args.category and args.category not in row.get("category", ""):
        return False
    try:
        dur = float(row.get("dur") or 0)
    except ValueError:
        dur = 0.0
    if args.dur_max is not None and dur > args.dur_max:
        return False
    if args.dur_min is not None and dur < args.dur_min:
        return False
    if args.grep:
        hay = (row.get("name", "") + "\t" + row.get("short", "")).lower()
        if args.grep.lower() not in hay:
            return False
    return True


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except AttributeError:
            pass
    p = argparse.ArgumentParser(description="查询千星奇域音效索引")
    p.add_argument("--id", help="按音效 ID 查询，逗号或空格分隔")
    p.add_argument("--grep", help="在名称和短描述里做子串匹配")
    p.add_argument("--deep", help="连详细描述一起搜（需要读压缩表，稍慢）")
    p.add_argument("--category", help="类别，如 界面音效 / 环境 / 战斗 / 物件")
    p.add_argument("--dur-max", type=float, dest="dur_max", help="最长时长（秒）")
    p.add_argument("--dur-min", type=float, dest="dur_min", help="最短时长（秒）")
    p.add_argument("--full", action="store_true", help="打印完整 JSON（需配合 --id）")
    p.add_argument("--json", action="store_true", help="按 JSON Lines 输出精简结果")
    p.add_argument("--stats", action="store_true", help="打印类别、时长分布")
    p.add_argument("--limit", type=int, default=25)
    args = p.parse_args()
    if args.limit < 0:
        p.error("--limit 必须大于或等于 0")
    if args.full and not args.id:
        p.error("--full 需要配合 --id 使用，避免一次打印过多内容")

    rows = list(load_digest())

    if args.stats:
        print("总数:", len(rows))
        c = Counter(r["category"] for r in rows)
        print("\n类别:")
        for k, v in c.most_common():
            print(f"  {v:>5}  {k}")
        durs = sorted(float(r["dur"]) for r in rows if r.get("dur"))
        print("\n时长（秒）: 最短 %.2f  中位 %.2f  最长 %.2f"
              % (durs[0], durs[len(durs) // 2], durs[-1]))
        for lo, hi in ((0, 0.5), (0.5, 2), (2, 10), (10, 1e9)):
            n = sum(1 for d in durs if lo <= d < hi)
            print("  %-10s %5d" % (f"{lo:g}-{hi:g}s" if hi < 1e9 else f">={lo:g}s", n))
        return

    hits = [r for r in rows if match(r, args)]
    if args.deep:
        full = load_details(FULL, "id", (r["id"] for r in hits))
        term = args.deep.lower()
        hits = [r for r in hits if term in " ".join((
            r["name"], r["short"], full.get(r["id"], {}).get("detailed_description", "")
        )).lower()]

    shown = hits[:args.limit or None]
    if args.full:
        if not args.deep:
            full = load_details(FULL, "id", (r["id"] for r in shown))
        printed = 0
        for r in shown:
            item = full.get(r["id"])
            if item:
                print(json.dumps(item, ensure_ascii=False, indent=2))
                printed += 1
        print(f"\n共 {len(hits)} 条匹配，打印 {printed} 条完整 JSON",
              file=sys.stderr)
        return

    if args.json:
        for r in shown:
            print(json.dumps(r, ensure_ascii=False))
    else:
        print("\t".join(COLUMNS))
        for r in shown:
            print("\t".join(r.get(c, "") for c in COLUMNS))
    print(f"\n共 {len(hits)} 条匹配，打印 {len(shown)} 条", file=sys.stderr)
    if len(hits) > len(shown):
        print("缩小条件或用 --limit 放宽", file=sys.stderr)


if __name__ == "__main__":
    main()
