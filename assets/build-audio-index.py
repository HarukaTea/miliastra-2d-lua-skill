#!/usr/bin/env python3
"""从千星奇域音效库（qianxing-audio-library）的 音效目录.jsonl 生成本 Skill 的音频索引。

只在维护索引时运行一次，交付后不需要。

    python build-audio-index.py 音效目录.jsonl

产出：
    audio-digest.tsv.gz   精简表（id / category / dur / name / short）
    audio-index.jsonl.gz  完整表（含 detailed_description 与 audio_file）

输入：原始 音效目录.jsonl（每行一条音效记录）
"""
import argparse
from contextlib import ExitStack
import gzip
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

from process_utils import validate_output_paths

HERE = os.path.dirname(os.path.abspath(__file__))
DIGEST = os.path.join(HERE, "audio-digest.tsv.gz")
FULL = os.path.join(HERE, "audio-index.jsonl.gz")

KEEP = ("id", "name", "category", "audio_file",
        "duration_seconds", "short_description", "detailed_description")


def unwrap(text):
    """原始数据里有 1 条描述被模型返回成 {"answer": "..."}，剥掉外壳。"""
    text = (text or "").strip()
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                for key in ("answer", "text", "description", "content"):
                    if isinstance(obj.get(key), str):
                        return obj[key].strip()
        except ValueError:
            pass
    return " ".join(text.split())


def main(src, digest=DIGEST, full=FULL):
    digest, full = Path(digest), Path(full)
    validate_output_paths({"src": src}, {"--digest": digest, "--full": full})
    rows = []
    with open(src, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            raw = json.loads(line)
            rows.append({
                "id": int(raw["id"]),
                "name": unwrap(raw["name"]),
                "category": unwrap(raw["category"]),
                "audio_file": raw.get("audio_file", ""),
                "duration_seconds": round(float(raw.get("duration_seconds") or 0), 2),
                "short_description": unwrap(raw.get("short_description")),
                "detailed_description": unwrap(raw.get("detailed_description")),
            })
    rows.sort(key=lambda r: r["id"])

    digest.parent.mkdir(parents=True, exist_ok=True)
    full.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as cleanup:
        def temporary(target, **options):
            handle = tempfile.NamedTemporaryFile(dir=target.parent, delete=False, **options)
            cleanup.callback(Path(handle.name).unlink, missing_ok=True)
            return handle

        tsv_payload = "".join(
            ["id\tcategory\tdur\tname\tshort\n"]
            + [
                "%d\t%s\t%.2f\t%s\t%s\n" % (
                    r["id"], r["category"], r["duration_seconds"],
                    r["name"], r["short_description"],
                )
                for r in rows
            ]
        ).encode("utf-8")
        with temporary(digest) as f:
            if digest.suffix == ".gz":
                with gzip.GzipFile(filename=digest.stem, fileobj=f, mode="wb", mtime=0) as gz_digest:
                    gz_digest.write(tsv_payload)
            else:
                f.write(tsv_payload)

        # Keep the gzip header independent of the temporary filename.
        with temporary(full) as raw_out, gzip.GzipFile(
                filename=full.name, fileobj=raw_out, mode="wb", mtime=0) as gz:
            for r in rows:
                gz.write((json.dumps(
                    {k: r[k] for k in KEEP}, ensure_ascii=False, sort_keys=True)
                    + "\n").encode("utf-8"))

        backup = None
        if digest.exists():
            with temporary(digest) as old:
                backup = old.name
            shutil.copy2(digest, backup)
        os.replace(f.name, digest)
        try:
            os.replace(raw_out.name, full)
        except OSError:
            if backup is None:
                digest.unlink()
            else:
                os.replace(backup, digest)
            raise

    print("条目:", len(rows))
    print("digest:", digest.stat().st_size, "bytes")
    print("full gz:", full.stat().st_size, "bytes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("src", help="原始音效目录 JSONL")
    parser.add_argument("--digest", default=DIGEST, help="精简 TSV 输出路径")
    parser.add_argument("--full", default=FULL, help="完整 JSONL.GZ 输出路径")
    args = parser.parse_args()
    try:
        main(args.src, args.digest, args.full)
    except (OSError, ValueError, KeyError) as exc:
        print(f"build-audio-index: {exc}", file=sys.stderr)
        sys.exit(2)
