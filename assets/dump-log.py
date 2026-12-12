#!/usr/bin/env python3
"""读取千星奇域导出的客户端脚本日志（.gia）。

    python assets/dump-log.py 日志.gia
    python assets/dump-log.py 日志.gia --grep 生命周期 --dedupe
    python assets/dump-log.py 日志.gia --errors --all
    python assets/dump-log.py 日志.gia --json out.json

日志文件与资产 .gia 不是同一种容器：8 字节头（[总长][负载长]，均大端），
之后是一个 protobuf 消息，其重复字段 1 就是一条日志记录。
本脚本只读，不改文件。
"""

import argparse
import io
import json
import sys

from process_utils import validate_output_paths


def read_varint(buf, i):
    val = shift = 0
    while True:
        if i >= len(buf):
            raise ValueError("varint 越界")
        b = buf[i]
        if shift == 63 and b > 1:
            raise ValueError("varint 超过 64 位")
        i += 1
        val |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return val, i
        if shift > 63:
            raise ValueError("varint 超过 10 字节")


def fields(buf):
    i = 0
    while i < len(buf):
        key, i = read_varint(buf, i)
        num, wire = key >> 3, key & 7
        if not 1 <= num <= 0x1FFFFFFF:
            raise ValueError("非法 protobuf 字段号 %d" % num)
        if wire == 0:
            val, i = read_varint(buf, i)
        elif wire == 1:
            if i + 8 > len(buf):
                raise ValueError("64bit 越界")
            val, i = buf[i:i + 8], i + 8
        elif wire == 2:
            size, i = read_varint(buf, i)
            if i + size > len(buf):
                raise ValueError("length-delimited 越界")
            val, i = buf[i:i + size], i + size
        elif wire == 5:
            if i + 4 > len(buf):
                raise ValueError("32bit 越界")
            val, i = buf[i:i + 4], i + 4
        else:
            raise ValueError("不认识的 protobuf wire type %d" % wire)
        yield num, val


def as_text(buf):
    if not isinstance(buf, bytes):
        raise ValueError("文本字段的 wire type 不匹配")
    try:
        text = buf.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text:
        return None
    for ch in text:
        if ch in "\n\t\r":
            continue
        if ch < " ":
            return None
    return text


def parse(blob, path):
    if len(blob) < 9:
        raise ValueError("文件太短，不是日志 .gia")
    declared, payload = int.from_bytes(blob[:4], "big"), int.from_bytes(blob[4:8], "big")
    body = blob[8:]
    if declared != len(blob) - 4 or payload != len(body):
        raise ValueError(
            "日志长度不符：总长声明 %d，实测 %d；负载声明 %d，实测 %d（资产 .gia 请用 dump-gia.py）"
            % (declared, len(blob) - 4, payload, len(body))
        )
    records = []
    for num, val in fields(body):
        if num != 1 or not isinstance(val, bytes):
            continue
        rec = {"seq": None, "time": None, "guid": None, "uid": None, "player": None,
               "level_name": None, "level": None, "text": None, "entities": 0}
        for f, v in fields(val):
            if f == 1:
                rec["seq"] = v
            elif f == 2:
                rec["guid"] = as_text(v)
            elif f == 4:
                rec["time"] = as_text(v)
            elif f == 5:
                rec["uid"] = v
            elif f == 6:
                rec["player"] = as_text(v)
            elif f == 11:
                rec["level_name"] = as_text(v)
            elif f == 21:
                rec["entities"] += 1
            elif f == 23:
                if not isinstance(v, bytes):
                    raise ValueError("日志消息的 wire type 不匹配")
                for f2, v2 in fields(v):
                    if f2 == 1:
                        rec["level"] = v2
                    elif f2 == 2:
                        rec["text"] = as_text(v2)
        records.append(rec)
    return {"file": path, "declared": declared, "payload": payload, "records": records}


def main(argv=None):
    ap = argparse.ArgumentParser(description="读取千星奇域客户端脚本日志（.gia）")
    ap.add_argument("file")
    ap.add_argument("--grep", help="只保留消息里含该关键词的行")
    ap.add_argument("--errors", action="store_true", help="只保留带级别号的行（引擎报错）")
    ap.add_argument("--dedupe", action="store_true", help="合并同来源的相邻重复消息，忽略时间戳，显示 ×次数")
    ap.add_argument("--all", action="store_true", help="不截断（默认最多 60 行）")
    ap.add_argument("--limit", type=int, default=60, help="最多打印多少行，默认 60")
    ap.add_argument("--json", metavar="OUT", help="把解析结果写成 JSON")
    args = ap.parse_args(argv)
    if args.limit < 0:
        ap.error("--limit 必须大于或等于 0")
    try:
        validate_output_paths({"输入日志": args.file}, {"JSON 输出": args.json})
    except ValueError as exc:
        ap.error(str(exc))
    try:
        with io.open(args.file, "rb") as fh:
            blob = fh.read()
        doc = parse(blob, args.file)
    except (OSError, ValueError) as exc:
        print("读不了 %s: %s" % (args.file, exc), file=sys.stderr)
        return 2

    if args.json:
        with io.open(args.json, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=1)
        print("JSON 已写到 %s" % args.json)

    recs = doc["records"]
    with_text = [r for r in recs if r["text"]]
    print("文件 %s（%.1f KB）" % (args.file.rsplit("\\", 1)[-1].rsplit("/", 1)[-1], len(blob) / 1024.0))
    print("记录 %d 条，带文本 %d 条，纯状态快照 %d 条" % (len(recs), len(with_text), len(recs) - len(with_text)))
    if not with_text:
        print("这个文件里没有脚本日志文本，只有关卡实体状态快照；换同目录下有文本的那份。")
        return 0

    shown = with_text
    if args.grep:
        key = args.grep.lower()
        shown = [r for r in shown if key in (r["text"] or "").lower()]
    if args.errors:
        shown = [r for r in shown if r["level"] is not None]

    lines = [
        "%s %s %s"
        % (
            r["time"],
            ("[级别 %d]" % r["level"]) if r["level"] is not None else "[打印]",
            r["text"],
        )
        for r in shown
    ]
    out = []
    if args.dedupe:
        last, last_key, same = None, None, 0
        for rec, line in zip(shown, lines):
            key = tuple(rec[k] for k in ("guid", "uid", "player", "level", "text"))
            if key == last_key:
                same += 1
                continue
            if last is not None:
                out.append(last + ("    ×%d" % (same + 1) if same else ""))
            last, last_key, same = line, key, 0
        if last is not None:
            out.append(last + ("    ×%d" % (same + 1) if same else ""))
    else:
        out = lines
    total_lines = len(out)
    limit = total_lines if args.all or args.limit == 0 else args.limit
    for line in out[:limit]:
        print(line)
    if total_lines > limit:
        print("……共 %d 行匹配，只打印前 %d 行（--all 看全部）" % (total_lines, limit))

    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    sys.exit(main())
