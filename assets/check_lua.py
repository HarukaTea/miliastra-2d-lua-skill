#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""静态检查一段（或多段）千星奇域客户端 Lua，抓「跑起来才发现」的必错项。

不替代 luac 语法检查，也不替代本地模拟：它只查那些「语法正确、实机静默失败」的写法。
规则依据见 references/coding-guide.md 的接入约定及 references/casebook.md 的实机案例。
"""

import argparse
import io
import json
import os
import re
import sys

# 已识别的控件接收者调用这些方法时，应传 self；同名普通 Lua 函数不适用。
INSTANCE_METHODS = {
    "GetChildren", "GetChild", "FindChild", "SetActive", "SetVisible", "GetSiblingIndex",
    "SetSiblingIndex", "SetAsFirstSibling", "SetAsLastSibling", "GetAnchoredPosition",
    "SetAnchoredPosition", "GetSizeDelta", "SetSizeDelta", "GetAnchorMin", "SetAnchorMin",
    "GetAnchorMax", "SetAnchorMax", "GetPivot", "SetPivot", "GetLocalScale",
    "SetLocalScale", "GetLocalRotation", "SetLocalRotation", "GetScriptByPath",
    "GetScript", "GetScripts", "AddKeyEventListener", "RemoveKeyEventListener",
    "RemoveKeyEventListeners", "RemoveAllKeyEventListeners", "AddNavigationEventListener",
    "RemoveNavigationEventListener", "RemoveNavigationEventListeners",
    "RemoveAllNavigationEventListeners", "SetControllerNavigation",
    "GetControllerNavigation", "SetImage", "SetSoftEdgeWidth", "SetFillUnused",
    "SetFillHorizontal", "SetFillVertical", "SetFillRadial90", "SetFillRadial180",
    "SetFillRadial360", "AddCursorEventListener", "RemoveCursorEventListener",
    "RemoveCursorEventListeners", "RemoveAllCursorEventListeners", "SimulateCursorClick",
    "RefreshItems", "GetItemIndex", "GetItemSize", "GetItemSpacing", "GetPadding",
    "ScrollToItemAt", "GetContentLength", "PlayAnimation", "StopAnimation",
    "SetPreviewRadius",
}

READONLY_FIELDS = {
    "alive", "id", "prefabIndex", "active", "activeInHierarchy", "visible", "imageSource",
    "imageId", "itemCount", "scrollDirection", "layoutConstraint",
    "layoutConstraintFixedCount", "referencedPrefabIndex",
}

SCRIPT_METHODS = {
    "EnableUpdate", "GetParam", "Invoke", "RegisterServerSignalHandler",
    "UnregisterServerSignalHandler", "RegisterCustomVariableChangedHandler",
    "UnregisterCustomVariableChangedHandler",
}

KEYWORDS = {
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function", "goto",
    "if", "in", "local", "nil", "not", "or", "repeat", "return", "then", "true",
    "until", "while",
}

GLOBALS = {
    "game", "script", "Color", "Enum", "print", "printerr", "pairs", "ipairs", "next",
    "select", "type", "tostring", "tonumber", "pcall", "xpcall", "error", "assert",
    "setmetatable", "getmetatable", "rawget", "rawset", "rawequal", "rawlen", "unpack",
    "require", "math", "string", "table", "os", "io", "utf8", "coroutine", "arg", "_G",
    "Vector2", "Vector3", "Quaternion", "Time",
}

LIFECYCLE_METHODS = {"OnInit": "初始化", "OnDestroy": "销毁"}
LIFECYCLE_RECEIVERS = {
    "InstantiateClientUIControl": ("game",),
    "DestroyClientUIControl": ("game",),
    "Instantiate": ("CS", "UnityEngine", "Object"),
    "Destroy": ("CS", "UnityEngine", "Object"),
}



# Mask Lua literals once for both the token-based checker and line-based audit.
_LONG_OPEN = re.compile(r"\[(=*)\[")
_NUMERAL = re.compile(r"0[xX](?:[0-9a-fA-F]+(?:\.[0-9a-fA-F]*)?|\.[0-9a-fA-F]+)(?:[pP][+-]?\d+)?"
                      r"|\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?")
_NONCODE_START = re.compile(r"""--|["']|\[=*\[""")


def noncode_spans(src):
    start = 0
    while match := _NONCODE_START.search(src, start):
        i = match.start()
        comment = match[0] == "--"
        opening = _LONG_OPEN.match(src, i + 2 if comment else i)
        if opening:
            closer = "]" + opening[1] + "]"
            end = src.find(closer, opening.end())
            start = len(src) if end < 0 else end + len(closer)
        elif comment:
            end = src.find("\n", i)
            start = len(src) if end < 0 else end
        else:
            quote = src[i]
            start = i + 1
            while start < len(src):
                char = src[start]
                start += 1
                if char == "\\":
                    start = min(start + 1, len(src))
                elif char == quote:
                    break
        yield i, start, comment


def tokenize(src):
    toks = []
    i, n, line = 0, len(src), 1
    spans = iter(noncode_spans(src))
    span = next(spans, None)
    while i < n:
        start_line = line
        c = src[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c in " \t\r":
            i += 1
            continue
        if span and i == span[0]:
            _, j, comment = span
            if not comment:
                toks.append(("str", src[i:j], start_line))
            line += src.count("\n", i, j)
            i = j
            span = next(spans, None)
            continue
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            m = _NUMERAL.match(src, i)
            s = m.group(0)
            toks.append(("num", s, start_line))
            i += len(s)
            continue
        if c.isalpha() or c == "_" or ord(c) > 127:
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_" or ord(src[j]) > 127):
                j += 1
            toks.append(("name", src[i:j], start_line))
            i = j
            continue
        for op in ("...", "..", "==", "~=", "<=", ">=", "::", "//", ">>", "<<"):
            if src.startswith(op, i):
                toks.append(("op", op, start_line))
                i += len(op)
                break
        else:
            toks.append(("op", c, start_line))
            i += 1
    return toks


def func_spans(toks):
    """返回 [(名称, function 位置, 函数体起点, end 位置)]。"""
    spans = []
    i = 0
    n = len(toks)
    # for/while 的块由 do 打开，不能把两个关键字各算一层。
    openers = {"function", "if", "do", "repeat"}
    closers = {"end", "until"}
    while i < n:
        kind, val, ln = toks[i]
        if kind == "name" and val == "function":
            # 找函数名与参数表
            j = i + 1
            parts = []
            while j < n and toks[j][0] == "name":
                parts.append(toks[j][1])
                j += 1
                if j < n and toks[j][1] in (".", ":"):
                    j += 1
                    continue
                break
            if j < n and toks[j][1] == "(":
                k = j
                pdepth = 0
                while k < n:
                    if toks[k][1] == "(":
                        pdepth += 1
                    elif toks[k][1] == ")":
                        pdepth -= 1
                        if pdepth == 0:
                            break
                    k += 1
                body_start = k + 1
                d = 1
                k = body_start
                while k < n and d > 0:
                    kk, vv, _ = toks[k]
                    if kk == "name" and vv in openers:
                        d += 1
                    elif kk == "name" and vv in closers:
                        d -= 1
                    k += 1
                spans.append((".".join(parts), i, body_start, k - 1))
                i = body_start
                continue
        i += 1
    return spans


def check_source(src, filename=""):
    toks = tokenize(src.removeprefix("\ufeff"))
    issues = []

    def add(line, level, code, msg):
        issues.append({"line": line, "level": level, "code": code, "message": msg})

    # 规则 1：初始化/销毁回调里实例化或销毁控件
    # 直接写在这里能抓到；写成 helper 再在回调里调用的，多走一层（只跟一层，避免误报）
    spans = func_spans(toks)
    functions = {start: (body, end) for _, start, body, end in spans}
    # Only file-level definitions bind these names. Table fields and nested
    # functions belong to a different owner, even when they use the same name.
    top_level = set()
    depth = 0
    for i, (_, value, _) in enumerate(toks):
        if depth == 0:
            top_level.add(i)
        if value in ("function", "if", "do", "repeat", "{"):
            depth += 1
        elif value in ("end", "until", "}"):
            depth -= 1
    helpers = {}
    callbacks = []
    for name, start, s, e in spans:
        if start not in top_level:
            continue
        if (not name and start >= 2 and toks[start - 1][1] == "=" and toks[start - 2][0] == "name"
                and (start < 3 or toks[start - 3][1] not in (".", ":", ","))):
            name = toks[start - 2][1]
        if name and "." not in name:
            helpers[name] = (s, e)
            if name in LIFECYCLE_METHODS:
                callbacks.append((name, s, e))

    def protected_call_arg(k):
        return k >= 2 and toks[k - 1][1] == "(" and toks[k - 2][1] in ("pcall", "xpcall")

    def receiver_start(k):
        while k >= 2 and toks[k - 1][1] in (".", ":") and toks[k - 2][0] == "name":
            k -= 2
        return k

    def is_call(k):
        if k + 1 < len(toks) and (toks[k + 1][1] in ("(", "{") or toks[k + 1][0] == "str"):
            return True
        # pcall(game.InstantiateClientUIControl, ...) 也会立即执行。
        return protected_call_arg(receiver_start(k))

    def executing_tokens(start, end):
        k = start
        while k < end:
            if k in functions:
                body, close = functions[k]
                # 函数定义仅创建闭包；pcall(function...) 和 (function...end)() 会立即执行。
                immediate = (k > 0 and toks[k - 1][1] == "("
                             and [t[1] for t in toks[close + 1:close + 3]] == [")", "("])
                k = body if protected_call_arg(k) or immediate else close + 1
                continue
            yield k
            k += 1

    def body_hits(s, e):
        hits = []
        for k in executing_tokens(s, e):
            kind, val, line = toks[k]
            if kind != "name" or val not in LIFECYCLE_RECEIVERS or not is_call(k):
                continue
            start = receiver_start(k)
            if start and toks[start - 1][1] in (".", ":"):
                continue  # 动态表达式的成员，例如 factory().game
            path = tuple(t[1] for t in toks[start:k:2])
            if path != LIFECYCLE_RECEIVERS[val] and not (val in ("Destroy", "Instantiate") and path == ("Object",)):
                continue
            if val in ("InstantiateClientUIControl", "Instantiate"):
                hits.append((line, "lifecycle-instantiate", val))
            else:
                hits.append((line, "lifecycle-destroy", val))
        return hits

    for name, s, e in callbacks:
        for line, code, val in body_hits(s, e):
            if code == "lifecycle-instantiate":
                add(line, "error", code,
                    "在 %s（%s回调）里实例化控件：引擎会拒绝并在客户端脚本日志里打印 "
                    "「客户端控件生命周期处于创建或销毁时，无法调用 InstantiateClientUIControl(parent), "
                    "ID:<宿主名>;」，该错误不抛 Lua 异常，界面会一直空白。"
                    "应只登记标志、注册信号、打开逐帧更新，把建树推迟到首个 OnUpdate。"
                    % (name, LIFECYCLE_METHODS[name]))
            else:
                add(line, "error", code,
                    f"在 {name} 中销毁控件，创建或销毁回调期间不能执行引擎侧销毁。")
        # 一层间接：回调里调了本文件的 helper，helper 里又建/销毁控件
        seen = set()
        for k in executing_tokens(s, e):
            kind, val, line = toks[k]
            if kind != "name" or val not in helpers:
                continue
            if k and toks[k - 1][1] in (".", ":"):
                continue  # 表方法与同名的本地 helper 是两个调用目标。
            if not is_call(k):
                continue
            if (line, val) in seen:
                continue
            seen.add((line, val))
            hs, he = helpers[val]
            for hline, hcode, _v in body_hits(hs, he)[:1]:
                if hcode == "lifecycle-instantiate":
                    add(line, "error", "lifecycle-instantiate-indirect",
                        "在 %s（%s回调）里经 %s() 间接实例化控件（实际调用在第 %d 行）："
                        "效果与直接调用相同——引擎拒绝、日志刷「客户端控件生命周期」、界面空白。"
                        "把 %s() 的调用挪到首个 OnUpdate。"
                        % (name, LIFECYCLE_METHODS[name], val, hline, val))
                else:
                    add(line, "error", "lifecycle-destroy-indirect",
                        f"在 {name} 中经 {val}() 间接销毁控件（实际调用在第 {hline} 行）。")

    # Track simple control bindings in lexical scope. Parameters and local Lua
    # tables may use the same names as an outer control or an engine global.
    scopes = [{"game": "game", "script": "script"}]
    parameters = {}
    for _, start, body, _ in spans:
        declaration = [t[1] for t in toks[start:body]]
        parameters[start] = dict.fromkeys(declaration[declaration.index("(") + 1:-1:2])

    words = [t[1] for t in toks] + [""] * 4
    n = len(toks)
    closes, stack = {}, []
    for i, value in enumerate(words[:n]):
        if value in ("(", "[", "{"):
            stack.append(i)
        elif value in (")", "]", "}") and stack:
            closes[stack.pop()] = i

    def owner(root):
        return next((scope for scope in reversed(scopes) if root in scope), scopes[0])

    def paths_at(pos):
        """Simple dotted destinations in a declaration or assignment list."""
        paths = []
        while pos < n and toks[pos][0] == "name" and words[pos] not in KEYWORDS:
            start = pos
            pos += 1
            while words[pos] == "." and pos + 1 < n and toks[pos+1][0] == "name":
                pos += 2
            paths.append(("".join(words[start:pos]), pos - 1))
            if words[pos] != ",":
                break
            pos += 1
        return paths, pos

    binary = set("+ - * / // % ^ .. and or == ~= < > <= >= & | ~ << >>".split())

    def expression_end(pos):
        # Skip one expression when pairing RHS values with simultaneous LHSs.
        # Paired delimiters and function bodies can themselves contain commas.
        while pos < n:
            while words[pos] in ("not", "-", "~", "#"):
                pos += 1
            if pos in functions:
                pos = functions[pos][1] + 1
            else:
                pos = closes.get(pos, pos) + 1
            while pos < n:
                if words[pos] in (".", ":"):
                    pos += 2
                elif pos in closes:
                    pos = closes[pos] + 1
                elif toks[pos][0] == "str":
                    pos += 1
                else:
                    break
            if words[pos] not in binary:
                break
            pos += 1
        return pos

    factories = {"InstantiateClientUIControl", "GetClientUIControl", "FindClientUIRoot", "GetControllerFocus"}
    script_readonly = {"alive", "scriptMappingId", "object", "path"}
    writes = set()

    def receiver_chain(start, diagnose=False):
        root = words[start]
        scope = owner(root)
        role, path = scope.get(root), root
        pos = start + 1
        while words[pos] in (".", ":") and pos + 2 <= n:
            separator, member, opening = words[pos:pos+3]
            call = opening in ("(", "{") or (pos + 2 < n and toks[pos+2][0] == "str")
            if diagnose and role:
                name = "".join(words[start:pos])
                line = toks[pos+1][2]
                if separator == "." and (pos+1 in writes or opening == "="):
                    if (role == "script" and member in script_readonly or
                            role == "control" and member in READONLY_FIELDS):
                        add(line, "warning", "readonly-write", f"{name}.{member} 是引擎维护的只读属性。")
                if call and role == "game" and separator == ":":
                    add(line, "error", "colon-on-game", f"{name}:{member}(...) 多传了 self，应使用点号。")
                elif call and separator == "." and (opening != "(" or not explicit_self(pos+3, words[start:pos])):
                    if role == "script" and member in SCRIPT_METHODS:
                        add(line, "error", "dot-on-script", f"{name}.{member}(...) 缺少 self，应使用冒号。")
                    elif role == "control" and member in INSTANCE_METHODS:
                        add(line, "error", "dot-call", f"{name}.{member}(...) 缺少 self，应使用冒号。")
            if call:
                returns_control = (role == "game" and member in factories or
                                   role == "control" and member in ("GetChild", "FindChild"))
                role = "control" if returns_control else None
                pos = closes.get(pos+2, pos+2) + 1
                path = None
            else:
                path = path + "." + member if path and separator == "." else None
                role = "control" if role == "script" and member == "object" else scope.get(path)
                pos += 2
        return role, pos

    def explicit_self(pos, receiver):
        parens = 0
        while words[pos] == "(":
            parens += 1
            pos += 1
        end = pos + len(receiver)
        return (words[pos:end] == receiver and words[end:end+parens] == [")"] * parens
                and words[end+parens] in (",", ")"))

    pending = {}
    loop_names = {}
    brace_depth = 0
    function_braces = []
    repeat_ends = set()
    for k, (kind, word, _) in enumerate(toks):
        # Lua introduces locals and assigns multiple destinations together,
        # after the whole RHS has been evaluated in the previous scope.
        for scope, path, role in pending.pop(k, ()):
            for field in list(scope):
                if field.startswith(path + "."):
                    del scope[field]
            scope[path] = role

        if k in repeat_ends and len(scopes) > 1:
            scopes.pop()
        if word == "{":
            brace_depth += 1
        elif word == "}":
            brace_depth -= 1
        if function_braces and k == function_braces[-1][0]:
            _, brace_depth = function_braces.pop()
        if kind != "name":
            continue
        if word == "until":
            repeat_ends.add(expression_end(k + 1))
        if word in ("else", "elseif", "end") and len(scopes) > 1:
            scopes.pop()
        if word in ("function", "then", "else", "do", "repeat"):
            scopes.append(parameters.get(k, {}).copy())
            if k in functions:
                function_braces.append((functions[k][1], brace_depth))
                brace_depth = 0
            if word == "do":
                scopes[-1].update(loop_names)
                loop_names = {}
        if word == "for":
            names, _ = paths_at(k + 1)
            loop_names = dict.fromkeys(name for name, _ in names)
        local = word == "local"
        if local and words[k+1] == "function":
            scopes[-1][words[k+2]] = None
            continue
        previous = words[k-1] if k else ""
        if not local and (word in KEYWORDS or previous in (".", ":", "function")):
            continue
        destinations, end = paths_at(k + 1 if local else k)
        assignment = words[end] == "=" and not brace_depth
        if assignment:
            writes.update(index for _, index in destinations)
        if not local:
            receiver_chain(k, diagnose=True)
            if not assignment or previous in ("local", ",", "for"):
                continue
        if not destinations or brace_depth:
            continue
        rhs = end + 1 if assignment else None
        bindings = []
        for path, _ in destinations:
            role = None
            if rhs is not None:
                role, stop = receiver_chain(rhs)
                end = expression_end(rhs)
                if stop != end:
                    role = None
                rhs = end + 1 if words[end] == "," else None
            scope = scopes[-1] if local else owner(path.split(".")[0])
            bindings.append((scope, path, role))
        while rhs is not None:
            end = expression_end(rhs)
            rhs = end + 1 if words[end] == "," else None
        pending.setdefault(end, []).extend(bindings)

    # 规则 4：未声明全局（默认关闭，误报率高）
    return issues


def check_file(path):
    with io.open(path, encoding="utf-8-sig") as f:
        src = f.read()
    return check_source(src, path)


def collect(paths):
    files = []
    for p in paths:
        if os.path.isdir(p):
            for dp, dn, fn in os.walk(p):
                for f in fn:
                    if f.endswith(".lua"):
                        files.append(os.path.join(dp, f))
        elif os.path.isfile(p):
            files.append(p)
    return sorted(files)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="静态检查千星奇域客户端 Lua：抓「语法正确但实机静默失败」的写法。")
    ap.add_argument("paths", nargs="+", help="一个或多个 .lua 文件，或目录（递归找 .lua）")
    ap.add_argument("--json", dest="json_out", default="", help="把结果写成 JSON")
    ap.add_argument("--max", dest="max", type=int, default=50, help="每个文件最多打印几条（默认 50）")
    args = ap.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

    files = collect(args.paths)
    if not files:
        print("没有找到 .lua 文件")
        return 2

    report = []
    errors = warnings = 0
    for path in files:
        try:
            issues = check_file(path)
        except Exception as exc:  # 读不了就报出来，不静默跳过
            issues = [{"line": 0, "level": "error", "code": "read-failed",
                       "message": "读不了文件：%s" % exc}]
        report.append({"file": path, "issues": issues})
        e = sum(1 for x in issues if x["level"] == "error")
        w = len(issues) - e
        errors += e
        warnings += w
        if not issues:
            print("[通过] %s" % path)
            continue
        print("[%d 个问题] %s" % (len(issues), path))
        for it in issues[:args.max]:
            tag = "错误" if it["level"] == "error" else "警告"
            print("  第 %d 行 %s（%s）" % (it["line"], tag, it["code"]))
            print("    " + it["message"])
        if len(issues) > args.max:
            print("  ……另有 %d 条，用 --max 调大" % (len(issues) - args.max))

    print("")
    print("合计：%d 个文件，%d 个错误，%d 个警告" % (len(files), errors, warnings))
    if errors:
        print("注意：这里只查静态必错项，语法错误请再跑 luac -p；运行期行为请用 assets/verify.py。")

    if args.json_out:
        if os.path.exists(args.json_out) and any(os.path.samefile(args.json_out, path) for path in files):
            ap.error("JSON 报告不能覆盖输入脚本")
        with io.open(args.json_out, "w", encoding="utf-8") as f:
            json.dump({"files": report, "errors": errors, "warnings": warnings},
                      f, ensure_ascii=False, indent=2)
        print("已写出 %s" % args.json_out)

    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
