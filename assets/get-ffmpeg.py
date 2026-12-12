#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一条命令装好 ffmpeg（便携版，放进 assets/bin/ffmpeg/，不污染系统 PATH）。

为什么需要它：`style-ingest.py` 要从录像抽帧，而多数人的 Windows 上没有 ffmpeg。
Skill 本体不带这 200 MB，所以按需下载。

用法：
    python assets/get-ffmpeg.py                    # 默认用户自建镜像（7z，约 53 MB，含 ffmpeg + ffprobe）
    python assets/get-ffmpeg.py --source gyan      # 备选：gyan.dev 官方 zip
    python assets/get-ffmpeg.py --source btbn      # 备选：BtbN GitHub 版
    python assets/get-ffmpeg.py --check            # 只看现在能不能用
    python assets/get-ffmpeg.py --target D:/tools/ffmpeg   # 装到别处

解压用系统自带工具：.7z 走 Windows 的 bsdtar（Win10 1803+ 自带）或 7-Zip；.zip 走标准库。
装完 style-ingest.py 会自动在 assets/bin/ffmpeg/ 里找到它。
不想装也行：自己截图，然后 `python assets/style-ingest.py --frames 截图目录 --slug 示例 --out 风格库`。
"""

import argparse
import os
import shutil
import sys
import tempfile
import urllib.request
import uuid
import zipfile
from process_utils import positive_seconds, run_text

HERE = os.path.dirname(os.path.abspath(__file__))
TARGET = os.path.join(HERE, "bin", "ffmpeg")

SOURCES = {
    "haruka": ("https://haruka.cn-nb1.rains3.com/Tools/ffmpeg%2Bffprobe.7z",
               "用户自建镜像，7z，含 ffmpeg + ffprobe"),
    "gyan": ("https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
             "gyan.dev 官方 essentials zip"),
    "btbn": ("https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
             "ffmpeg-master-latest-win64-gpl.zip",
             "BtbN 的 master win64 gpl zip（GitHub）"),
}
WANTED = ("ffmpeg.exe", "ffprobe.exe")


def say(msg):
    print(msg)
    sys.stdout.flush()


def probe_exe(path):
    """跑 -version 确认这个 exe 真能用。"""
    if not path or not os.path.isfile(path):
        return ""
    try:
        rc, out, err = run_text([path, "-version"])
    except TimeoutError:
        raise
    except OSError:
        return ""
    if rc != 0:
        return ""
    text = (out or err)
    return text.splitlines()[0].strip() if text else ""


def find_local(target):
    local_ff = os.path.join(target, "ffmpeg.exe")
    local_fp = os.path.join(target, "ffprobe.exe")
    if probe_exe(local_ff):
        return local_ff, local_fp if probe_exe(local_fp) else "", "本地目录 %s" % target
    return "", "", ""


def find_installed(target=None):
    """返回 (ffmpeg, ffprobe, 来源说明)。顺序：环境变量 → PATH → 自带目录。"""
    target = target or TARGET
    ff = os.environ.get("FFMPEG", "")
    fp = os.environ.get("FFPROBE", "")
    if probe_exe(ff):
        return ff, fp if probe_exe(fp) else "", "环境变量 FFMPEG"
    w_ff = shutil.which("ffmpeg")
    w_fp = shutil.which("ffprobe")
    if probe_exe(w_ff):
        return w_ff, w_fp if probe_exe(w_fp) else "", "系统 PATH"
    return find_local(target)


def make_workdir(target):
    """建一个可写的临时解压目录。

    不用 tempfile.mkdtemp：它在 Windows 上建 0700 权限的目录，被 AppContainer 之类的
    受限令牌访问时会直接拒绝写入（WinError 5）。os.makedirs 走默认继承权限，更稳。
    """
    cand = os.path.join(target, ".ffmpeg-dl-%d" % os.getpid())
    try:
        os.makedirs(cand, exist_ok=True)
        with open(os.path.join(cand, ".probe"), "wb") as f:
            f.write(b"ok")
        os.remove(os.path.join(cand, ".probe"))
        return cand
    except OSError:
        shutil.rmtree(cand, ignore_errors=True)
    cand = os.path.join(tempfile.gettempdir(), "ffmpeg-dl-%d" % os.getpid())
    os.makedirs(cand, exist_ok=True)
    return cand


def download(url, dst):
    req = urllib.request.Request(url, headers={"User-Agent": "dsh-miliastra-2d-lua/1.0"})
    with urllib.request.urlopen(req, timeout=120) as r, open(dst, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got, last = 0, -10
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if total:
                pct = int(got * 100 / total)
                if pct >= last + 10:
                    last = pct
                    say("  下载 %d%%（%.1f / %.1f MB）" % (pct, got / 1e6, total / 1e6))
    return got


def _extractors():
    """按可用性给出解压 .7z 的候选命令（返回 (名字, 命令前缀) 列表）。"""
    out = []
    sys32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "tar.exe")
    if os.path.isfile(sys32):
        out.append(("Windows 自带 tar（bsdtar）", [sys32]))
    w = shutil.which("tar")
    if w:
        out.append(("PATH 里的 tar", [w]))
    for name in ("7z", "7za", "7zz"):
        w = shutil.which(name)
        if w:
            out.append((name, [w]))
    for base in (r"C:\Program Files\7-Zip", r"C:\Program Files (x86)\7-Zip"):
        for name in ("7z.exe", "7za.exe"):
            p = os.path.join(base, name)
            if os.path.isfile(p):
                out.append((name, [p]))
    return out


def extract(archive, workdir, timeout=120):
    """解压到 workdir。返回 (ffmpeg.exe 路径, ffprobe.exe 路径, 用了哪个工具)。"""
    lower = archive.lower()
    if lower.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(workdir)
        where = "Python zipfile"
    elif lower.endswith(".7z"):
        where = ""
        last = ""
        for label, cmd in _extractors():
            if os.path.basename(cmd[0]).lower().startswith("7z"):
                command = cmd + ["x", "-y", archive, "-o" + workdir]
            else:
                command = cmd + ["-xf", archive, "-C", workdir]
            rc, out, err = run_text(command, timeout=timeout)
            if rc == 0:
                where = label
                break
            last = (err or out).strip().splitlines()[-1] if (err or out).strip() else "返回 %d" % rc
        if not where:
            raise RuntimeError("没有可用的 7z 解压工具（试过 Windows 自带 tar / PATH 的 tar / 7-Zip）。%s" % last)
    else:
        raise RuntimeError("不认识的压缩格式：%s（支持 .7z 与 .zip）" % archive)

    found = {}
    for dp, _dn, fn in os.walk(workdir):
        for f in fn:
            if f.lower() in WANTED and f.lower() not in found:
                found[f.lower()] = os.path.join(dp, f)
    if len(found) < len(WANTED):
        raise RuntimeError("压缩包里没有 ffmpeg.exe / ffprobe.exe，实际找到：%s" % (list(found) or "空"))
    return found["ffmpeg.exe"], found["ffprobe.exe"], where


def install(source, target, timeout=120):
    url, label = SOURCES[source]
    say("下载源：%s" % label)
    say("  %s" % url)
    os.makedirs(target, exist_ok=True)
    ext = ".7z" if ".7z" in url.lower() else ".zip"
    tmp_dir = make_workdir(target)
    archive = os.path.join(tmp_dir, "ffmpeg" + ext)
    try:
        try:
            size = download(url, archive)
        except Exception as e:
            say("下载失败：%s" % e)
            say("")
            say("换一条路：")
            say("  1) python assets/get-ffmpeg.py --source gyan")
            say("  2) python assets/get-ffmpeg.py --source btbn")
            say("  3) winget install --id Gyan.FFmpeg")
            say("  4) 手动下载解压，把 ffmpeg.exe / ffprobe.exe 放进 %s" % target)
            say("  5) 不装也行：自己截图，用 style-ingest --frames 截图目录 --slug 示例 --out 风格库")
            return 2
        say("  下载完成：%.1f MB" % (size / 1e6))

        work = os.path.join(tmp_dir, "x")
        os.makedirs(work, exist_ok=True)
        try:
            ff_src, fp_src, where = extract(archive, work, timeout)
        except TimeoutError as exc:
            say('解压停止：' + str(exc))
            return 2
        except Exception as e:
            say("解压失败：%s" % e)
            say("")
            say("装个 7-Zip 再跑一次（winget install --id 7zip.7zip），或改用 zip 源：")
            say("  python assets/get-ffmpeg.py --source gyan")
            return 2
        say("  解压完成（用 %s）" % where)
        try:
            for src in (ff_src, fp_src):
                dst = os.path.join(target, os.path.basename(src))
                shutil.copy2(src, dst)
        except OSError as e:
            keep = os.path.join(tempfile.gettempdir(), "ffmpeg-extracted-" + uuid.uuid4().hex)
            os.makedirs(keep)
            shutil.copytree(os.path.dirname(ff_src), keep, dirs_exist_ok=True)
            say("写入 %s 失败：%s" % (target, e))
            say("已解压到：%s" % keep)
            say("请把里面的 ffmpeg.exe / ffprobe.exe 手动复制到 %s" % target)
            return 2
        return 0
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description="下载便携版 ffmpeg 到 assets/bin/ffmpeg/")
    ap.add_argument("--source", default="haruka", choices=sorted(SOURCES), help="下载源（默认 haruka）")
    ap.add_argument("--target", default=TARGET, help="安装目录（默认 assets/bin/ffmpeg/）")
    ap.add_argument("--force", action="store_true", help="已装也重装")
    ap.add_argument("--check", action="store_true", help="只检查，不下载")
    ap.add_argument('--timeout', type=positive_seconds, default=120, help='每次外部解压的最长秒数（默认 120）；版本探测固定 10 秒')
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    target = os.path.abspath(args.target)
    default_target = os.path.normcase(os.path.realpath(target)) == os.path.normcase(os.path.realpath(TARGET))
    ff, fp, how = find_installed(target) if args.check or default_target else find_local(target)
    if ff and (not args.force or args.check):
        say("已经能用：%s" % probe_exe(ff))
        say("  来源：%s" % how)
        say("  ffmpeg：%s" % ff)
        say("  ffprobe：%s" % (fp or "（缺，抽帧不受影响）"))
        return 0
    if args.check:
        say("没找到可用的 ffmpeg。跑 `python assets/get-ffmpeg.py` 装一个，或截图走 --frames。")
        return 1

    rc = install(args.source, target, args.timeout)
    if rc:
        return rc
    ff = os.path.join(target, "ffmpeg.exe")
    fp = os.path.join(target, "ffprobe.exe")
    version = probe_exe(ff)
    if version and probe_exe(fp):
        say("装好了：%s" % version)
        say("  位置：%s" % target)
        if default_target:
            say("  style-ingest.py 会自动用它，不用改 PATH。")
        else:
            say("  请将环境变量 FFMPEG 设为 %s，或将 %s 加入 PATH。" % (ff, target))
        return 0
    say("文件放进去了但跑不起来，检查 %s" % target)
    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except TimeoutError as exc:
        print('执行停止：' + str(exc), file=sys.stderr)
        raise SystemExit(2)
