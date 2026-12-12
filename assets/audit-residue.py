#!/usr/bin/env python3
"""只读扫描 Lua 脚本中的调试占位名、隐藏分配、监听/音效与单次局部函数线索（仅作人工复核提示，绝不自动删代码）。"""
import argparse
import collections
import hashlib
import json
import re
from pathlib import Path

from check_lua import noncode_spans, tokenize

PATTERNS = {
    'debug_or_placeholder_name': r'(?i)\b(?!debug\s*\.\s*traceback\b)(?:debug|diagnostic|placeholder|test_only|mock|legacy|obsolete)\w*',
    'hidden_allocation_review': r'\bSet(?:Visible|Active)\s*\(\s*false\s*\)',
    'event_registration_review': r'\b(?:Register\w*Handler|Add\w*Listener|Register\w*Event)\s*\(',
    'loop_or_timer_review': r'\b(?:StartTimer|SetInterval|PlayAudio\w*|SetLoops|PlayAnimation)\s*\(|\bEnableUpdate\s*\(\s*true\s*\)|\bloop\s*=\s*true',
    'native_creation_review': r'InstantiateClientUIControl\s*\(',
}


def mask_source(text):
    """Keep line numbers in both views and retain literal values for duplicate keys."""
    code, with_strings = [], []
    end = 0
    for start, stop, comment in noncode_spans(text):
        literal = text[start:stop]
        blank = re.sub(r"[^\n]+", " ", literal)
        code.extend((text[end:start], blank))
        with_strings.extend((text[end:start], blank if comment else literal))
        end = stop
    code.append(text[end:])
    with_strings.append(text[end:])
    return "".join(code), "".join(with_strings)


def repeated_call_hints(text, path):
    tokens = tokenize(text)
    calls = collections.defaultdict(list)
    opens = []
    for i, (_, value, _) in enumerate(tokens):
        if value == '(':
            opens.append(i)
        elif value == ')' and opens:
            method = opens.pop() - 1
            if method < 0 or not re.fullmatch(r'Register\w*(?:Handler|Event)|Add\w*Listener|PlayAudio\w*', tokens[method][1]):
                continue
            start = method
            while start >= 2 and tokens[start-1][1] in ('.', ':') and tokens[start-2][0] == 'name':
                start -= 2
            key = tuple(t[1] for t in tokens[start:i+1])
            calls[key].append(tokens[start][2])
    return [{'file': str(path), 'lines': lines, 'kind': 'repeated_textual_registration_or_audio'}
            for lines in calls.values() if len(lines) > 1]


def inspect(paths, max_bytes=8_000_000):
    files, hints, duplicates = [], [], []
    hashes = collections.defaultdict(list)
    for path in paths:
        if path.is_symlink():
            raise ValueError('symlink source requires explicit review')
        if path.stat().st_size > max_bytes:
            raise ValueError('source too large; raise explicit --max-bytes if intended')
        data = path.read_bytes()
        text = data.decode('utf-8-sig').replace('\r\n', '\n').replace('\r', '\n')
        digest = hashlib.sha256(data).hexdigest()
        hashes[digest].append(str(path))
        files.append({'path': str(path), 'sha256': digest, 'bytes': len(data)})
        code_text, with_strings = mask_source(text)
        duplicates.extend(repeated_call_hints(with_strings, path))
        for line_no, code in enumerate(code_text.split('\n'), 1):
            for kind, pattern in PATTERNS.items():
                if re.search(pattern, code):
                    hints.append({'file': str(path), 'line': line_no, 'kind': kind})
        # Single textual mention is a review hint, not a safe deletion decision.
        mentions = collections.Counter(re.findall(r'\b[A-Za-z_]\w*\b', code_text))
        offset, line = 0, 1
        for match in re.finditer(r'\blocal\s+function\s+([A-Za-z_]\w*)', code_text):
            line += code_text.count('\n', offset, match.start())
            offset = match.start()
            if mentions[match[1]] == 1:
                hints.append({'file': str(path), 'line': line,
                              'kind': 'single_mention_local_function'})
    return {'evidence_scope': 'textual_candidates_only_not_Lua_AST_or_runtime', 'writes_performed': False,
            'files': files, 'hints': hints, 'repeated_call_hints': duplicates,
            'identical_source_files': [v for v in hashes.values() if len(v) > 1],
            'required_followup': 'Trace actual entry, allocations, references and lifecycle; confirm runtime before deleting. Hidden collision/guard/optional UI may be necessary.'}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('sources', type=Path, nargs='+', help='要检查的 .lua 文件路径（显式传入，不做全盘递归）')
    p.add_argument('--max-bytes', type=int, default=8_000_000, help='单文件最大字节上限（默认 8MB）')
    a = p.parse_args()
    try:
        if a.max_bytes <= 0 or any(x.suffix.lower() != '.lua' or x.is_symlink() for x in a.sources):
            raise ValueError('positive byte limit and explicit .lua files required')
        result = inspect(list(dict.fromkeys(x.resolve() for x in a.sources)), a.max_bytes)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError) as e:
        print(json.dumps({'error': str(e), 'writes_performed': False}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
