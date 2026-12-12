#!/usr/bin/env python3
"""把千星 .gia / .gil 泛化成 JSON，用于查看字段结构。

不做「字段名猜测」：只按 protobuf wire type 展开，字段号即键名；dtype 表
(assets/dtype/*.csv，来自第三方 Genshin-Impact-UGC-File-Converter) 只用来
标注「这个路径在别人实测里是什么类型、是否重复」，并辅助区分 object/data；
提示不能绕过 wire 校验或递归深度限制，不据此猜字段语义。

用法（在 Skill 目录下）：
    python assets/dump-gia.py 按钮1.gia                     # 结构树（默认 60 行）
    python assets/dump-gia.py 按钮1.gia --limit 0           # 不截断
    python assets/dump-gia.py 按钮1.gia --json out.json     # 完整嵌套 JSON
    python assets/dump-gia.py 按钮1.gia --stats             # 路径统计 + dtype 覆盖率
    python assets/dump-gia.py 按钮1.gia --suggest           # 数据里有、dtype 表里没有的路径
    python assets/dump-gia.py x.gia --dtype 自备表.csv      # 换一张自备的 dtype 表

退出码：0 正常；2 文件读不了、容器无有效数据或 protobuf 段解码失败。
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import struct
import sys
from collections import Counter

from process_utils import validate_output_paths

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

MAGIC = 806          # 头部第 3 个 4 字节常量，实测固定
MAX_DEPTH = 24
PRINTABLE = set(range(0x20, 0x7F)) | {0x09, 0x0A, 0x0D}


# ---------------------------------------------------------------- 容器

def parse_container(blob: bytes) -> tuple[dict, list[bytes], bytes]:
    """返回 (头部信息, 段数据列表, 尾部残余字节)。"""
    if len(blob) < 16:
        raise ValueError("文件太短，不足 16 字节容器头")
    total, version, magic, segcount = struct.unpack(">4I", blob[:16])
    if magic != MAGIC:
        raise ValueError(f"容器头不匹配：第 3 字段是 {magic}，实测应为 {MAGIC}")
    if total > len(blob):
        raise ValueError(f"文件被截断：声明长度 {total}，实际只有 {len(blob)} 字节")
    head = {"declared_total": total, "version": version, "magic": magic, "segcount": segcount}
    off, segments = 16, []
    while off + 4 <= len(blob) and len(segments) < max(segcount, 1):
        n = struct.unpack(">I", blob[off:off + 4])[0]
        if off + 4 + n > len(blob) or n == 0:
            break
        segments.append(blob[off + 4:off + 4 + n])
        off += 4 + n
    if not segments:
        raise ValueError("容器中没有完整的数据段")
    return head, segments, blob[off:]


# ---------------------------------------------------------------- protobuf

def read_varint(buf: bytes, i: int) -> tuple[int, int]:
    shift, val = 0, 0
    while True:
        if i >= len(buf):
            raise ValueError("varint 越界")
        b = buf[i]
        if shift == 63 and b > 1:
            raise ValueError("varint 超过 64 位")
        val |= (b & 0x7F) << shift
        i += 1
        if not b & 0x80:
            return val, i
        shift += 7
        if shift > 63:
            raise ValueError("varint 超过 10 字节")


def iter_fields(buf: bytes):
    """逐个产出 (字段号, wire type, 值)。值：int / bytes。"""
    i = 0
    while i < len(buf):
        key, i = read_varint(buf, i)
        field, wt = key >> 3, key & 7
        if not 1 <= field <= 0x1FFFFFFF:
            raise ValueError(f"非法字段号 {field}")
        if wt == 0:
            v, i = read_varint(buf, i)
            yield field, wt, v
        elif wt == 1:
            if i + 8 > len(buf):
                raise ValueError("64bit 越界")
            yield field, wt, buf[i:i + 8]
            i += 8
        elif wt == 2:
            n, i = read_varint(buf, i)
            if i + n > len(buf):
                raise ValueError("length-delimited 越界")
            yield field, wt, buf[i:i + n]
            i += n
        elif wt == 5:
            if i + 4 > len(buf):
                raise ValueError("32bit 越界")
            yield field, wt, buf[i:i + 4]
            i += 4
        else:
            raise ValueError(f"不支持的 wire type {wt}")


def as_text(payload: bytes) -> str | None:
    if not payload:
        return None
    try:
        s = payload.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if all(ord(ch) in PRINTABLE or ord(ch) > 0x7F for ch in s):
        return s
    return None


def looks_like_message(payload: bytes) -> bool:
    if not payload:
        return False
    try:
        for _ in iter_fields(payload):
            pass
        return True
    except (ValueError, IndexError):
        return False


def decode(buf: bytes, dtype: dict, path: str = "", depth: int = 0, *, observed=None):
    """递归解码，可同时收集从 wire 字段号得到的路径。"""
    out, seen = {}, []
    counts = Counter()
    try:
        fields = list(iter_fields(buf))
    except (ValueError, IndexError) as exc:
        return {"hex": buf.hex(), "len": len(buf)}, [("<decode-error>", str(exc))], counts
    for field, wt, val in fields:
        counts[field] += 1
        child = f"{path}/{field}" if path else str(field)
        if observed is not None:
            observed.add(child)
        info = dtype.get(child, {})
        if wt == 0:
            v = val
        elif wt == 1:
            v = {"fixed64": val.hex()}
        elif wt == 5:
            f32 = struct.unpack("<f", val)[0]
            u32 = struct.unpack("<I", val)[0]
            v = f32 if math.isfinite(f32) else {"u32": u32}
        else:  # wt == 2
            text = as_text(val)
            if (depth < MAX_DEPTH and info.get("type") != "data" and looks_like_message(val)
                    and (info.get("type") == "object" or text is None)):
                v, sub, sub_counts = decode(val, dtype, child, depth + 1, observed=observed)
                seen.extend(sub)
            elif text is not None:
                v = text
            elif info.get("type") == "data" or (depth >= MAX_DEPTH and text is None):
                v = {"hex": val.hex(), "len": len(val)}
            else:
                v = {"hex": val.hex(), "len": len(val)}
        if counts[field] > 1:
            if not isinstance(out.get(field), list):
                out[field] = [out.get(field)] if field in out else []
            out[field].append(v)
        else:
            out[field] = v
        if info:
            seen.append((child, info.get("type", "?")))
    return out, seen, counts


# ---------------------------------------------------------------- dtype

def load_dtype(path: str) -> dict:
    table = {}
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            parts = line.split(",")
            if len(parts) < 3:
                continue
            table[parts[0]] = {"multiple": parts[1] == "*", "type": parts[2],
                               "detail": parts[3] if len(parts) > 3 else ""}
    return table


def default_dtype(blob_path: str) -> str | None:
    here = os.path.dirname(os.path.abspath(__file__))
    d = os.path.join(here, "dtype")
    ext = os.path.splitext(blob_path)[1].lower()
    name = {".gia": "gia.csv", ".gil": "gil.csv"}.get(ext)
    if not name:
        return None  # 不认识的扩展名：需要 --dtype 显式指定表
    for candidate in (os.path.join(d, name), os.path.join(d, name + ".gz")):
        if os.path.exists(candidate):
            return candidate
    return None


# ---------------------------------------------------------------- 输出

def walk(value, path="", depth=0):
    if isinstance(value, dict):
        if "hex" in value:
            yield path, "bytes", value
            return
        if "fixed64" in value or "u32" in value:
            yield path, "leaf", value
            return
        for k, v in value.items():
            if isinstance(v, (dict, list)):
                yield from walk(v, f"{path}/{k}" if path else str(k), depth + 1)
            else:
                yield f"{path}/{k}" if path else str(k), "leaf", v
    elif isinstance(value, list):
        for v in value:
            yield from walk(v, path, depth)
    else:
        yield path, "leaf", value


def infer_type(val) -> str:
    """按观测值反推 dtype 类型名；前缀 ~ 表示这是猜的。"""
    if isinstance(val, dict):
        return "data"
    if isinstance(val, bool):
        return "int"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float32"
    if isinstance(val, str):
        return "string"
    return "unknown"


def draft_csv(values, out_path: str) -> int:
    """从实物反推 dtype；同一父消息内出现多次的字段标为 *。"""
    repeated = set()
    types = {}

    def collect(message, prefix):
        for field, value in message.items():
            if not isinstance(field, int):
                continue
            path = prefix + str(field)
            items = value if isinstance(value, list) else (value,)
            if len(items) > 1:
                repeated.add(path)
            for item in items:
                if isinstance(item, dict) and all(isinstance(key, int) for key in item):
                    types[path] = "object"
                    collect(item, path + "/")
                else:
                    types.setdefault(path, infer_type(item))

    for value in values:
        collect(value, "")
    with open(out_path, "w", encoding="utf-8", newline="") as fh:
        fh.write("# Path, Multiple keys, Type, Details\n")
        for path in sorted(types, key=lambda x: [int(t) if t.isdigit() else 0 for t in x.split("/")]):
            fh.write(f"{path},{'*' if path in repeated else ''},{types[path]}\n")
    return len(types)


def show_tree(seg_index: int, value, dtype: dict, limit: int, counter: list):
    for path, kind, val in walk(value):
        if limit and counter[0] >= limit:
            return
        info = dtype.get(path, {})
        type_name = info.get("type") or "~" + infer_type(val)
        mark = "[]" if info.get("multiple") else ""
        if kind == "bytes":
            counter[0] += 1
            print(f"  {path:<34} {type_name:<8} {mark:<3} bytes[{val.get('len', '?')}] {val['hex'][:32]}")
            continue
        counter[0] += 1
        shown = val if not isinstance(val, float) else round(val, 4)
        print(f"  {path:<34} {type_name:<8} {mark:<3} {shown}")


def main() -> int:
    ap = argparse.ArgumentParser(description="把 .gia/.gil 泛化成 JSON")
    ap.add_argument("file")
    ap.add_argument("--dtype", help="dtype csv 路径；默认按扩展名取 assets/dtype/gia.csv 或 gil.csv")
    ap.add_argument("--json", metavar="OUT", help="写出整份文件的嵌套 JSON（所有段）")
    ap.add_argument("--stats", action="store_true", help="打印路径统计与 dtype 覆盖率")
    ap.add_argument("--suggest", action="store_true", help="列出数据里有、dtype 表里没有的路径")
    ap.add_argument("--limit", type=int, default=60, help="结构树打印行数，0 = 不截断（默认 60）")
    ap.add_argument("--draft-csv", metavar="OUT", help="按实物反推一张 dtype 表草案（未知方言时先这么做）")
    args = ap.parse_args()
    if args.limit < 0:
        ap.error('--limit 必须大于或等于 0')

    dtype_path = args.dtype or default_dtype(args.file)
    try:
        validate_output_paths({"资产输入": args.file, "dtype 表": dtype_path},
                              {"JSON 输出": args.json, "dtype 草案": args.draft_csv})
    except ValueError as exc:
        ap.error(str(exc))
    try:
        with open(args.file, "rb") as fh:
            blob = fh.read()
    except OSError as exc:
        print(f"读不了 {args.file}: {exc}", file=sys.stderr)
        return 2
    try:
        head_bytes, segments, trailer = parse_container(blob)
    except ValueError as exc:
        print(f"无法解析 {args.file}: {exc}", file=sys.stderr)
        return 2

    try:
        dtype = load_dtype(dtype_path) if dtype_path else {}
    except OSError as exc:
        print(f"读不了 dtype 表 {dtype_path}: {exc}", file=sys.stderr)
        return 2
    declared = head_bytes["declared_total"]
    first = 16 + 4 + (len(segments[0]) if segments else 0)
    print(f"{args.file}  {len(blob)} 字节  已解析段数 {len(segments)}  头部标记 {head_bytes['segcount']}（不保证是段数）  版本 {head_bytes['version']}")
    print(f"  声明总长 {declared}（实测 16+4+首段 = {first}{'，一致' if first == declared else '，不一致'}）"
          f"  尾部 {len(trailer)} 字节 {trailer[:32].hex() if trailer else '-'}{'…' if len(trailer) > 32 else ''}")
    print(f"  dtype: {os.path.basename(dtype_path) if dtype_path else '未指定（用 --dtype 指定）'}，{len(dtype)} 条路径")

    dump = {"file": os.path.basename(args.file), "size": len(blob), "header": head_bytes,
            "trailer_hex": trailer.hex(), "segments": []}
    failed = False
    for idx, seg in enumerate(segments, 1):
        observed = set() if args.stats or args.suggest else None
        value, seen, counts = decode(seg, dtype, observed=observed)
        errors = [message for path, message in seen if path == "<decode-error>"]
        dump["segments"].append({"index": idx, "bytes": len(seg), "value": value, "errors": errors})
        if errors:
            failed = True
            print(f"  段 {idx} 解码失败：{'；'.join(errors)}", file=sys.stderr)
        if args.stats:
            hit = observed & dtype.keys()
            print()
            print(f"  段 {idx}（{len(seg)} 字节）：观测路径 {len(observed)}，dtype 命中 {len(hit)}"
                  f"（{100 * len(hit) / max(len(observed), 1):.0f}%）")
            print("  顶层字段出现次数：", dict(counts))
            if hit:
                print(f"  命中示例：{', '.join(sorted(hit)[:8])}")
        if args.suggest:
            missing = sorted(observed - dtype.keys())
            print()
            print(f"  段 {idx}：dtype 表缺 {len(missing)} 条路径")
            for p in missing[:40]:
                print(f"    {p}")
            if len(missing) > 40:
                print(f"    …还有 {len(missing) - 40} 条")
        if not args.stats and not args.suggest and not args.draft_csv:
            print()
            print(f"  段 {idx}（{len(seg)} 字节）结构：")
            show_tree(idx, value, dtype, args.limit, [0])
            total = sum(1 for _ in walk(value))
            print(f"  —— 共 {total} 个节点，打印上限 {args.limit or '不限'}")

    if args.draft_csv:
        n = draft_csv([seg["value"] for seg in dump["segments"]], args.draft_csv)
        print(f"\n  dtype 草案 → {args.draft_csv}（{n} 条路径，* 表示样本中同一父消息内重复）")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(dump, fh, ensure_ascii=False, indent=1)
        print()
        print(f"  JSON → {args.json}（{len(segments)} 段）")
    return 2 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
