#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一条命令验完：语法 → 静态必错项 → 本地模拟 → 预览图，最后给三档结论。

对应 references/coding-guide.md 要求的「静态检查 / 本地模拟 / 实机验证」三档：
本脚本只能给出前两档，实机一档永远写「未验证」，除非人真的在编辑器里跑过。

用法：
    python assets/verify.py 你的脚本.lua
    python assets/verify.py 你的脚本.lua --signal 开始信号:参数 --seconds 1
    python assets/verify.py 像素图脚本.lua --prefab 1073741852:image --no-render

退出码：0 静态与模拟通过，渲染成功或按约定跳过；1 检查/模拟/渲染失败；
        2 语法或模拟因环境受限没跑全（静态规则仍会检查）。
"""

import argparse
import importlib.util
import io
import json
import math
import os
import re
import sys
import tempfile

from process_utils import find_lua, run_text, validate_output_paths

HERE = os.path.dirname(os.path.abspath(__file__))
MOCK = os.path.join(HERE, "lua-mock", "mock.lua")
RENDER = os.path.join(HERE, "lua-mock", "render_preview.py")
CHECK = os.path.join(HERE, "check_lua.py")

def run_lua(cmd):
    try:
        rc, out, err = run_text(cmd, timeout=180)
    except TimeoutError as exc:
        return False, str(exc)
    except OSError as exc:
        return None, f"无法运行 Lua：{exc}"
    return rc == 0, (out + err).strip()


def shell_command(cmd):
    if os.name == "nt":
        return "& " + " ".join("'" + a.replace("'", "''") + "'" for a in cmd)
    import shlex
    return shlex.join(cmd)


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def step_syntax(lua, path):
    # 把路径放进 Lua 长字符串，不作为入口参数传给解释器，避免执行被测脚本。
    sep = ""
    while "]" + sep + "]" in path:
        sep += "="
    literal = "[" + sep + "[" + path + "]" + sep + "]"
    code = ("local f, e = loadfile(%s); if not f then io.stderr:write(tostring(e)); "
            "os.exit(1) end" % literal)
    cmd = [*lua, "-e", code]
    ok, out = run_lua(cmd)
    if ok is None:
        return None, out + "\n可在 shell 中重试：\n   " + shell_command(cmd)
    return ok, ("语法通过" if ok else (out or "语法检查失败"))


def step_static(path):
    checker = load_module("check_lua", CHECK)
    try:
        issues = checker.check_file(path)
    except Exception as exc:
        return False, [{"line": 0, "level": "error", "code": "read-failed", "message": str(exc)}]
    return not any(i["level"] == "error" for i in issues), issues


def mock_command(lua, path, o):
    cmd = [*lua, MOCK, path, str(o["seconds"]), o["json_preview"]]
    if o["signal"]:
        cmd.append("--signal=" + o["signal"])
    if o["nosignal"]:
        cmd.append("--nosignal")
    for prefab in o["prefab"]:
        cmd.append("--prefab=" + prefab)
    if o.get("host"):
        cmd.append("--host=" + o["host"])
    if o["canvas"]:
        cmd.append("--canvas=" + o["canvas"])
    host_size = o.get("host_size") or o["canvas"]
    if host_size:
        cmd.append("--host-size=" + host_size)
    return cmd


def step_mock(lua, path, o):
    if not lua:
        return None, "没有 lua，跳过本地模拟"
    if not os.path.isfile(MOCK):
        return None, "缺少 assets/lua-mock/mock.lua"
    preview = o["json_preview"]
    with tempfile.TemporaryDirectory(dir=os.path.dirname(preview)) as stage:
        fresh = os.path.join(stage, os.path.basename(preview))
        ok, out = run_lua(mock_command(lua, path, dict(o, json_preview=fresh)))
        if ok is None:
            return None, out + "\n可在 shell 中重试：\n   " + shell_command(mock_command(lua, path, o))
        if not ok:
            return False, out
        if not os.path.isfile(fresh):
            return False, out + "\n本次模拟未导出控件树"
        found = True
        if o["expect_text"] is not None:
            try:
                with open(fresh, encoding="utf-8") as handle:
                    nodes = json.load(handle)["nodes"]
                found = any(node["cls"] == "text" and node["vis"] and node["text"] == o["expect_text"]
                            for node in nodes)
            except (ValueError, KeyError, TypeError) as exc:
                return False, out + "\n本次控件树无效：" + str(exc)
            detail = ("已找到可见文本：" if found else "缺少预期的可见文本：") + o["expect_text"]
            out += "\n" + detail
        os.replace(fresh, preview)
        return found, out.replace(fresh, preview)


def step_render(png, json_path):
    if not os.path.isfile(RENDER):
        return None, "缺少 assets/lua-mock/render_preview.py"
    if not os.path.isfile(json_path):
        return None, "没有预览 JSON，跳过渲染"
    try:  # 优先在本进程内渲染：不依赖子进程，也不受沙箱限制
        mod = load_module("render_preview", RENDER)
        mod.main([json_path, png, "--scale=1"])
        return os.path.isfile(png), ("已生成 %s" % png if os.path.isfile(png) else "渲染没产出文件")
    except SystemExit as exc:
        return False, "渲染退出码 %s" % exc.code
    except ModuleNotFoundError as exc:
        # 预览图只是给人看的，缺 Pillow 不该把整条验收判失败
        return None, "跳过渲染（缺依赖 %s：python -m pip install pillow）" % exc.name
    except Exception as exc:
        return False, "渲染失败：%s" % exc


def dimensions(value):
    match = re.fullmatch(r"([0-9]+)[xX]([0-9]+)", value)
    if not match or min(map(int, match.groups())) < 1:
        raise argparse.ArgumentTypeError("尺寸需要两个正整数，如 640x360")
    return value.lower()


def main(argv=None):
    ap = argparse.ArgumentParser(description="一条命令验完一个千星 Lua 脚本：语法 / 静态 / 本地模拟 / 预览图")
    ap.add_argument("lua_file", help="要验证的 .lua 文件")
    ap.add_argument("--seconds", type=float, default=0.5, help="模拟推进秒数（默认 0.5）")
    signals = ap.add_mutually_exclusive_group()
    signals.add_argument("--signal", help="要触发的服务器信号，可写 名字:参数")
    signals.add_argument("--nosignal", action="store_true", help="不触发任何信号")
    ap.add_argument("--prefab", action="append", default=[], help="模板声明 ID:image 或 ID:widget，可重复")
    ap.add_argument("--expect-text", help="检查最终控件树中是否有完整匹配的可见文本")
    ap.add_argument("--canvas", type=dimensions, help="脚本画布和默认预览宿主尺寸，如 1600x900")
    ap.add_argument("--host", help="预览宿主控件名（默认 GameRoot）")
    ap.add_argument("--host-size", type=dimensions, help="单独指定宿主尺寸，用于宿主与画布不同的布局")
    ap.add_argument("--out", default="", help="输出目录（默认与被测脚本同目录）")
    ap.add_argument("--no-render", action="store_true", help="只跑模拟，不出图")
    ap.add_argument("--json", dest="json_out", default="", help="把结论写成 JSON")
    ap.add_argument("--strict", action="store_true", help="警告也算失败")
    args = ap.parse_args(argv)
    if not math.isfinite(args.seconds) or args.seconds < 0:
        ap.error("--seconds 必须为有限非负数")
    if args.expect_text == "":
        ap.error("--expect-text 需要非空文本")

    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

    path = args.lua_file
    if not os.path.isfile(path):
        print("找不到文件：%s" % path)
        return 2
    outdir = args.out or os.path.dirname(os.path.abspath(path))
    stem = os.path.splitext(os.path.basename(path))[0]
    json_preview = os.path.join(outdir, stem + "-preview.json")
    png = os.path.join(outdir, stem + "-preview.png")
    try:
        validate_output_paths({"Lua 输入": path},
                              {"控件树 JSON": json_preview, "预览 PNG": png, "验证报告": args.json_out})
    except ValueError as exc:
        ap.error(str(exc))
    os.makedirs(outdir, exist_ok=True)
    opts = {"seconds": args.seconds, "signal": args.signal, "nosignal": args.nosignal,
            "prefab": args.prefab, "canvas": args.canvas, "host": args.host, "host_size": args.host_size, "json_preview": json_preview,
            "expect_text": args.expect_text}

    try:
        lua, label, _ = find_lua()
        lua_error = ""
    except RuntimeError as exc:
        lua, label, lua_error = [], "", str(exc)
    result = {"file": path, "lua": label, "levels": {}}

    print("== 验证 %s" % path)
    print("   lua：%s" % (label or lua_error))

    # 1. 语法
    ok, detail = step_syntax(lua, path) if lua else (None, lua_error)
    print("\n[1/4] 语法：%s" % ("跳过" if ok is None else ("通过" if ok else "失败")))
    if detail and (ok is not True):
        print("   " + detail)
    result["levels"]["syntax"] = {"ok": ok, "detail": detail}

    # 2. 静态必错项
    ok2, issues = step_static(path)
    errs = [i for i in issues if i["level"] == "error"]
    warns = [i for i in issues if i["level"] == "warning"]
    strict_warnings = args.strict and bool(warns)
    if strict_warnings:
        ok2 = False
    static_detail = f"{len(errs)} 个错误，{len(warns)} 个警告" if not ok2 else "通过"
    print("\n[2/4] 静态必错项：" + static_detail)
    for it in (errs + warns)[:20]:
        print("   第 %d 行 %s（%s）" % (it["line"], "错误" if it["level"] == "error" else "警告", it["code"]))
        print("     " + it["message"])
    result["levels"]["static"] = {"ok": ok2, "issues": issues}

    # 3. 本地模拟
    ok3, mock_out = step_mock(lua, path, opts)
    print("\n[3/4] 本地模拟：%s" % ("跳过" if ok3 is None else ("通过" if ok3 else "失败")))
    if mock_out:
        for line in mock_out.strip().splitlines()[-12:]:
            print("   " + line)
    result["levels"]["mock"] = {"ok": ok3, "output": mock_out}
    if args.expect_text is not None:
        result["levels"]["mock"]["expected_visible_text"] = args.expect_text

    # 4. 预览图
    if args.no_render:
        ok4, render_out = None, "按 --no-render 跳过"
    elif ok3 is not True:
        ok4, render_out = None, "本次模拟未通过，不使用之前留下的预览 JSON"
    else:
        ok4, render_out = step_render(png, json_preview)
    print("\n[4/4] 预览图：%s" % ("已生成 %s" % png if ok4 else ("跳过" if ok4 is None else "失败")))
    if render_out and ok4 is not True:
        print("   " + render_out)
    result["levels"]["render"] = {"ok": ok4, "detail": render_out, "png": png if ok4 else ""}

    # 三档结论
    s = "通过" if ok else ("跳过" if ok is None else "失败")
    st = "失败" if ok is False or not ok2 else ("未跑全" if ok is None else "通过")
    m = "通过" if ok3 else ("跳过" if ok3 is None else "失败")
    print("\n三档结论（交付说明请照抄这张表，不要只写「已验证」）：")
    print("  静态检查：%s（语法 %s；必错项 %d 错 %d 警）" % (st, s, len(errs), len(warns)))
    scope = "检查指定的可见文本" if args.expect_text is not None else "未指定界面状态断言"
    print("  本地模拟：%s（模拟 %s 秒%s，%s）" % (m, args.seconds, "，请求信号 " + args.signal if args.signal else "", scope))
    print("  实机验证：**未验证**（本脚本无法替代编辑器内的上传与试玩）")

    reasons = []
    if ok is False:
        reasons.append("Lua 语法检查失败")
    if errs:
        reasons.append(f"静态检查发现 {len(errs)} 个错误")
    if strict_warnings:
        reasons.append(f"--strict 将 {len(warns)} 个警告计为失败")
    if ok3 is False:
        reasons.append("本地模拟失败")
    if ok4 is False:
        reasons.append("预览渲染失败")
    if reasons:
        exit_code, overall = 1, "失败"
    elif ok is None or ok3 is None or (not args.no_render and ok4 is None):
        exit_code, overall = 2, "未跑全"
        if ok is None:
            reasons.append("Lua 语法检查未运行")
        if ok3 is None:
            reasons.append("本地模拟未运行")
        elif not args.no_render and ok4 is None:
            reasons.append("预览渲染未运行")
    else:
        exit_code, overall = 0, "通过"
    result["verdict"] = {"overall": overall, "exit_code": exit_code, "reasons": reasons,
                         "static": st, "local": m, "device": "未验证"}
    if args.json_out:
        with io.open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print("\n已写出 %s" % args.json_out)
    print("\n结论：" + overall + ("（" + "，".join(reasons) + "）" if reasons else "，仍需实机确认"))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
