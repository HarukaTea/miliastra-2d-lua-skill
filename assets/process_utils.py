"""命令行工具共用的路径检查和限时外部调用。"""
import argparse
import math
import os
import re
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile


def validate_output_paths(inputs, outputs):
    """写入前检查输出与输入、其他输出是否指向同一文件。"""
    previous = [(name, Path(path).resolve()) for name, path in inputs.items() if path]
    for name, path in outputs.items():
        if not path:
            continue
        target = Path(path).resolve()
        for other_name, other in previous:
            if target == other or (target.exists() and other.exists() and target.samefile(other)):
                raise ValueError(f"路径冲突：{name}（{target}）与{other_name}（{other}）指向同一文件")
        previous.append((name, target))


def positive_seconds(value):
    try:
        seconds = float(value)
        if not math.isfinite(seconds) or seconds <= 0:
            raise ValueError()
        return seconds
    except ValueError:
        raise argparse.ArgumentTypeError('超时秒数必须是有限正数') from None


def run_text(cmd, timeout=10):
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        try:
            result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise TimeoutError(f'{Path(cmd[0]).name} 超过 {timeout:g} 秒，已终止；请检查输入，支持 --timeout 的工具可调大时限') from exc
        out.seek(0)
        err.seek(0)
        return result.returncode, out.read().decode('utf-8', 'replace'), err.read().decode('utf-8', 'replace')


def find_lua():
    """Return a tested argv prefix, its display name and version banner."""
    here = Path(__file__).resolve().parent
    override = (os.environ.get("LUA") or "").strip()
    if override:
        candidates = [([override], "LUA=" + override)]
    else:
        candidates = []
        if os.name == "nt":
            bundled = str(here / "bin" / "lua.exe")
            candidates.extend([
                ([bundled], bundled),
                ([sys.executable, "-E", "-B", "-X", "utf8", str(here / "lua_runner.py")], "lua53.dll (ctypes)"),
            ])
        names = ["lua", "lua5.3", "lua53", "lua5.4"]
        if os.name == "nt":
            names.append(r"C:\HarukaEXE\lua\lua")
        for name in names:
            path = shutil.which(name)
            if path:
                candidates.append(([path], path))
    errors = []
    for cmd, label in candidates:
        try:
            # A version banner alone does not exercise Lua's protected calls.
            probe = 'assert(not pcall(error, "probe")); assert(not load("local =")); print(_VERSION)'
            rc, out, err = run_text([*cmd, "-e", probe])
            version = (out + err).strip()
            if rc == 0 and re.fullmatch(r"Lua 5\.[34]", version):
                return cmd, label, version
            errors.append(f"{label}: {version or f'exit {rc}'}")
        except OSError as exc:
            errors.append(f"{label}: {exc}")
    raise RuntimeError("Lua 5.3/5.4 探测失败，请检查 LUA 解释器路径。\n" + "\n".join(errors))
