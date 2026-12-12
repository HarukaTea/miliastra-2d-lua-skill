"""按素材 ID 从随包压缩索引中读取详情。"""
import gzip
import json


def load_details(path, id_field, ids):
    pending = set(ids)
    found = {}
    if not pending:
        return found
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            item = json.loads(line)
            key = str(item[id_field])
            if key in pending:
                found[key] = item
                pending.remove(key)
                if not pending:
                    break
    return found
