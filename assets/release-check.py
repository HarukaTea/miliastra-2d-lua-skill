"""固定发布检查：复用现有工具；只写临时目录，不安装依赖或下载资源。"""
import argparse
import csv
from collections import Counter
import gzip
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import unquote, urlsplit
from unittest.mock import patch
import zipfile

from process_utils import find_lua, run_text
from style_common import COLS, library_lock, load_library, publish_files, read_index

ROOT = Path(__file__).resolve().parent.parent


def check_markdown_links():
    # Inline links/images and reference definitions, including <paths with spaces>.
    destination = r'(?:<([^>\n]+)>|((?:\\.|[^()\s]|\([^()\n]*\))+))'
    inline = re.compile(r'\]\(\s*' + destination + r'(?:\s+["\x27].*?["\x27])?\s*\)')
    definition = re.compile(r'^\s{0,3}\[[^\]]+\]:\s*' + destination)
    problems = []
    total = 0
    for page in ROOT.rglob('*.md'):
        fence = ''
        for number, line in enumerate(page.read_text(encoding='utf-8-sig').splitlines(), 1):
            edge = re.match(r'^\s{0,3}(\x60{3,}|~{3,})(.*)$', line)
            if fence:
                if edge and edge[1].startswith(fence) and not edge[2].strip():
                    fence = ''
                continue
            if edge:
                fence = edge[1]
                continue
            line = re.sub(r'(\x60+).*?\1', 'CODE', line)
            for match in [*inline.finditer(line), definition.match(line)]:
                if not match:
                    continue
                target = match[1] or match[2]
                url = urlsplit(target)
                if url.scheme or url.netloc or not url.path or url.path.startswith('/'):
                    continue
                total += 1
                local = re.sub(r'\\([()])', r'\1', unquote(url.path))
                if not (page.parent / local).exists():
                    problems.append(f'{page.relative_to(ROOT)}:{number} → {target}')
    if problems:
        raise AssertionError('\n'.join(problems))
    print(f'  {total} 个相对文件链接')


def main(argv=None):
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    failures = []
    total = 0

    def check(label, action):
        nonlocal total
        total += 1
        try:
            action()
            print('[通过] ' + label, flush=True)
        except (ImportError, OSError, RuntimeError, ValueError, AssertionError) as exc:
            failures.append(label)
            print('[失败] ' + label + '：' + str(exc), file=sys.stderr, flush=True)

    def run_cli(*args, timeout=240):
        return run_text([sys.executable, '-E', '-B', '-X', 'utf8',
                         str(ROOT / 'assets/run.py'), *map(str, args)], timeout=timeout)

    def command(*args, expected=0, timeout=240):
        rc, out, err = run_cli(*args, timeout=timeout)
        if rc != expected:
            raise RuntimeError(f'退出码 {rc}，预期 {expected}\n' + out + err)
        return out + err if expected else out

    def expect_error(*args, diagnostic, code=2):
        rc, out, err = run_cli(*args)
        if rc != code or diagnostic not in err or 'Traceback' in err or out.strip():
            raise AssertionError(f'{args[0]}: expected {code} and {diagnostic!r} on stderr, got {rc}\n{out}{err}')

    with tempfile.TemporaryDirectory(prefix='miliastra-release-') as folder:
        work = Path(folder)
        check('环境、图片格式与 WOFF2 字体', lambda: command('env'))
        host = [sys.executable, '-E', '-B', '-X', 'utf8', str(ROOT / 'assets/lua_runner.py')]

        def lua_resolution():
            missing = str(work / 'missing lua.exe')
            with patch.dict(os.environ, LUA='  ' + missing + '  '):
                for args in [('env',), ('mock',), ('verify', ROOT / 'references/ProjectTimeTwo/FlipGame.lua',
                                                    '--out', work, '--no-render')]:
                    if 'LUA=' + missing not in command(*args, expected=2):
                        raise AssertionError(f'{args[0]} 丢失了显式 LUA 诊断')

            if os.name != 'nt' or sys.maxsize <= 2**32:
                return
            script = work / 'host args.lua'
            script.write_text('local a,b=...; assert(arg[-3] and arg[-2]=="-e" and arg[-1]=="x=3")\n'
                              'assert(x==3 and arg[0] and a==arg[1] and b==arg[2] and a=="two words")\n'
                              'io.write("out"); io.stderr:write("err"); os.exit(7)\n', encoding='utf-8')
            rc, out, err = run_text([*host, '-e', 'x=3', str(script), 'two words', '中文'])
            if (rc, out, err) != (7, 'out', 'err'):
                raise AssertionError((rc, out, err))
            rc, _, err = run_text([*host, '-e', 'local function test() error("DLL trace") end; test()'])
            if rc != 1 or 'DLL trace' not in err or 'stack traceback' not in err:
                raise AssertionError(f'DLL 宿主运行错误未返回 Lua 调用栈：{rc} {err}')

            unicode_script = work / '游戏_测试_😀.lua'
            unicode_chunk = work / '子脚本_日本語_😀.lua'
            output = work / '输出_日本語_😀.txt'
            unicode_chunk.write_text('return "千星"', encoding='utf-8-sig')
            unicode_script.write_text('local value = assert(loadfile(arg[1]))()\n'
                                      'local f = assert(io.open(arg[2], "wb"))\n'
                                      'assert(f:write(value)); assert(f:close())\n', encoding='utf-8')
            rc, _, err = run_text([*host, str(unicode_script), str(unicode_chunk), str(output)])
            if rc or output.read_text(encoding='utf-8') != '千星':
                raise AssertionError(f'DLL 宿主 Unicode 文件读写失败：{rc} {err}')

        check('Lua 显式覆盖、DLL 参数、错误栈、缓冲输出与 Unicode 文件', lua_resolution)

        if os.name == 'nt' and sys.maxsize > 2**32:
            def dll_error_paths():
                rc, _, err = run_text([*host, '-e', 'local ='])
                protected, _, detail = run_text([
                    *host, '-e', 'assert(not pcall(error, "boom")); assert(not load("local ="))'
                ])
                if rc != 1 or '(command line)' not in err or protected != 0:
                    raise AssertionError(f'语法错误退出码 {rc}（应为 1）：{err}；'
                                         f'受保护调用退出码 {protected}（应为 0）：{detail}')

            def dll_only():
                def without_native(cmd):
                    if cmd[:len(host)] != host:
                        raise OSError(623, '模拟原生 Lua 无法启动')
                    return run_text(cmd)

                with patch.dict(os.environ, LUA=' '), patch('process_utils.run_text', side_effect=without_native):
                    selected, label, _ = find_lua()
                if selected != host or label != 'lua53.dll (ctypes)':
                    raise AssertionError(f'未选择随包 DLL：{label}')

            def dll_file_modes():
                source, included = work / 'bom.lua', work / '模块.lua'
                included.write_text('#!/usr/bin/lua\nreturn 4, 2\n', encoding='utf-8-sig')
                source.write_text("""#!/usr/bin/lua
local x,y = dofile(arg[1]); assert(x==4 and y==2)
for i=2,3 do
    local path = arg[i]
    for _, mode in ipairs({"wb+", "ab+", "rb+", "r+b"}) do
        local f = assert(io.open(path, mode))
        assert(f:write("Z")); assert(f:seek("set",0)); assert(f:read(1)=="Z"); assert(f:close())
    end
end
""", encoding='utf-8-sig')
                rc, _, err = run_text([*host, str(source), str(included), str(work/'modes.bin'), str(work/'数据.bin')])
                if rc:
                    raise AssertionError(err)

            check('DLL 宿主 BOM、脚本首行、dofile 与二进制读写模式', dll_file_modes)
            check('DLL 语法错误与受保护调用', dll_error_paths)
            check('所有原生 Lua 均无法启动时选择随包 DLL', dll_only)

        def lua_rules():
            script = work / 'methods.lua'
            script.write_text('game:PlayAudio2D(50049)\nscript.EnableUpdate(true)\n'
                              'local host = script.object\nhost.SetAsLastSibling()\n'
                              'host.AddCursorEventListener(1, cb)\nhost.imageId = 1\n', encoding='utf-8')
            report = work / 'methods.json'
            command('check-lua', script, '--json', report, expected=1)
            issues = json.loads(report.read_text(encoding='utf-8'))['files'][0]['issues']
            if [(i['line'], i['code'], i['level']) for i in issues] != [
                (1, 'colon-on-game', 'error'), (2, 'dot-on-script', 'error'),
                (4, 'dot-call', 'error'), (5, 'dot-call', 'error'), (6, 'readonly-write', 'warning')
            ]:
                raise AssertionError(issues)
            script.write_text('local host = script.object\nhost.name = "menu"\n'
                              'host:SetAsLastSibling()\nscript:EnableUpdate(true)\n'
                              'script.EnableUpdate(script, true)\ngame.PlayAudio2D(50049)\n', encoding='utf-8')
            command('check-lua', script, '--json', report)
            if json.loads(report.read_text(encoding='utf-8'))['files'][0]['issues']:
                raise AssertionError('合法的实例调用或可写字段触发了诊断')

        check('Lua 接收者、显式 self 与可写字段', lua_rules)
        check('Markdown 相对文件链接', check_markdown_links)

        def mock_runtime():
            source, tree = work / 'runtime.lua', work / 'runtime.json'
            source.write_text("""local phase, total, level, deferred = 0, 0, 0, false
function OnEnable() phase = 1 end
function OnStart()
    assert(phase == 1)
    local host = script.object
    assert(host.name == "Platform" and game.FindClientUIRoot("Platform") == host)
    assert(game.GetClientUIRoots()[1] == host and game.GetClientUIControl(host.id) == host)
    local r,g,b,a = Color.ToRGBA(Color.FromRGB(1,2,3))
    assert(r==1 and g==2 and b==3 and a==255 and Color.FromRGBA(1,2,3,4).a==4)
    assert(math.isnan(0/0) and math.isinf(-1/0))
    printerr(nil, false, {}, function() end, nil)
    local e = Enum.ImageType.Basic
    assert(e == Enum.ImageType.Basic and e.Name=="Basic" and e.EnumType=="ImageType")
    assert(typeof(e)=="EnumItem" and tostring(e)==e.FullName and e.FullName=="ImageType.Basic")
    local s = game.ServerSignal("settle")
    for name in pairs(Enum.ParamType) do assert(type(s["Add"..name])=="function") end
    s:AddString("Success"); s:AddParam(Enum.ParamType.Bool, false); s:AddIntList({1,2}); s:SendSignal()
    local parent = game.InstantiateClientUIControl(11,host)
    local child = game.InstantiateClientUIControl(12,host)
    child.name="icon"; parent.name="panel"
    child.parent=parent
    assert(parent.prefabIndex==11 and child.prefabIndex==12)
    assert(host:FindChild("panel/icon")==child and host:FindChild("icon")==child)
    assert(not pcall(function() parent.parent=child end) and not pcall(function() child.parent=child end))
    assert(child:SetAsFirstSibling() and child:GetSiblingIndex()==0 and child:SetAsLastSibling())
    parent:SetActive(false); assert(not child.activeInHierarchy); parent:SetActive(true)
    assert(child.activeInHierarchy)
    for _,k in ipairs({"alive","id","prefabIndex","active","activeInHierarchy","visible","imageSource","imageId"}) do
        assert(not pcall(function() child[k]=nil end),k)
    end
    for _,k in ipairs({"alive","scriptMappingId","object","path"}) do
        assert(not pcall(function() script[k]=nil end),k)
    end
    local area=parent:GetChild("光标检测区域")
    local events={}
    local function click(ev) assert(ev:GetUIPos()==0); events[#events+1]="click" end
    for _,n in ipairs({"CursorDown","CursorUp"}) do
        area:AddCursorEventListener(Enum.CursorEventType[n],function() events[#events+1]=n end)
    end
    area:AddCursorEventListener(Enum.CursorEventType.CursorClick,click)
    area:SimulateCursorClick()
    assert(table.concat(events,",")=="CursorDown,CursorUp,click")
    area:RemoveCursorEventListener(Enum.CursorEventType.CursorClick,click)
    area:RemoveCursorEventListeners(Enum.CursorEventType.CursorDown)
    area:SimulateCursorClick(); assert(#events==4 and events[4]=="CursorUp")
    area:RemoveAllCursorEventListeners()
    for _,kind in ipairs({"Key","Navigation"}) do
        area["Add"..kind.."EventListener"](area,e,click)
        area["Remove"..kind.."EventListener"](area,e,click)
        area["Remove"..kind.."EventListeners"](area,e)
        area["RemoveAll"..kind.."EventListeners"](area)
    end
    child:SetControllerNavigation(Enum.NavigationDirection.Left,Enum.NavigationRule.Specified,host)
    local mode,target=child:GetControllerNavigation(Enum.NavigationDirection.Left)
    assert(mode==Enum.NavigationRule.Specified and target==host)
    game.SetControllerFocus(child); assert(game.GetControllerFocus()==child)
    child:SetSoftEdgeWidth(2,3); child:SetFillHorizontal(Enum.ImageFillHorizontalType.Left,.5)
    assert(child.fillAmount==.5 and child.softEdgeWidthY==3)
    child:PlayAnimation(); child:StopAnimation()
    local tw=game.Tween(child,{localRotationZ=90},1):SetEase(Enum.EaseType.Linear):SetLoops(1)
    game.TweenSequence():Append(tw):Play():Complete(); assert(child.localRotationZ==90)
    child.parent=host
    game.DestroyClientUIControl(parent)
    assert(game.GetClientUIControl(parent.id)==nil and not area.alive and child.alive)
    assert(not pcall(function() child.parent=parent end) and #host:GetChildren()==1)
    host:SetAnchorMin(.25,.5); host:SetAnchorMax(.25,.5); host:SetPivot(0,0)
    host:SetAnchoredPosition(5,-5); host:SetLocalScale(2,1,1); host:SetLocalRotation(0,0,90)
    child:SetAnchorMin(0,0); child:SetAnchorMax(1,1); child:SetSizeDelta(4,6)
    child:SetLocalRotation(0,0,0); child:SetImage(Enum.ImageSource.Equipment,0/0)
    script:RegisterServerSignalHandler("Stage:Start",function(_,p)
        assert(p[1]==true and p[2]==false and p[3]==2.5 and p[4]=="word")
    end)
    script:RegisterServerSignalHandler("pause",function() game.PauseLevelTime(true) end)
    script:RegisterServerSignalHandler("end",function() deferred=true end)
    script:EnableUpdate(true)
end
function OnUpdate(dt) total=total+dt; if deferred then assert(dt==0); deferred=false end end
function OnLevelUpdate(dt) level=level+dt end
function OnDestroy()
    assert(math.abs(total-1)<1e-9 and math.abs(level-.5)<1e-9 and not deferred and game.IsLevelTimePaused())
end
""", encoding='utf-8')
            log = command('mock', source, 1, tree, '--canvas=400X300', '--host-size=100x60', '--host=Platform',
                          '--prefab=11:widget', '--prefab=12:image', '--signal=Stage:Start',
                          '--param=true,false,2.5,word', '--signalat=.5:pause', '--signalat=1:end')
            data = json.loads(tree.read_text(encoding='utf-8'))
            node, = data['nodes']
            if (data['canvas'] != [400, 300] or [node[k] for k in ('x','y','w','h','rot','asset')]
                    != [75,245,208,66,90,0] or 'ParamType.IntList=[1,2]' not in log
                    or 'ParamType.String=Success' not in log or 'ParamType.Bool=false' not in log):
                raise AssertionError((data, log))

            for stage in ('OnInit', 'OnDestroy'):
                source.write_text(f'function {stage}() pcall(game.InstantiateClientUIControl, 11, script.object) end',
                                  encoding='utf-8')
                if 'InstantiateClientUIControl' not in command('mock', source, 0, tree, expected=1):
                    raise AssertionError(stage)
            for args in [('--typo',), ('--canvas=0x10',), ('--host-size=1x',), ('-1',), ('NaN',), ('1e999',),
                         (source,), (0, tree, 'stray')]:
                command('mock', source, *args, expected=2)

        check('模拟器 API、控件层级、布局、生命周期与时间边界', mock_runtime)

        def analyzer_bindings():
            from check_lua import tokenize
            if [t[:2] for t in tokenize("0x1.8p-2 0x1p10")] != [('num','0x1.8p-2'), ('num','0x1p10')]:
                raise AssertionError('十六进制浮点数字被拆分')
            source = work / 'scope.lua'
            source.write_text("""local game = game
local script = script
local a, host = 1, script.object
local host = host
local S = { a=1; host=2 }
host.visible, host.active = false, false
script.path = "x"
S.view = game.InstantiateClientUIControl(1, host)
S.view.SetActive(false)
S.view.visible = false
local c = script.object:GetChild("x"):FindChild("y")
c:GetChild("area").AddCursorEventListener(1, cb)
game.InstantiateClientUIControl(1,host).SetActive(false)
a, c = 1, host:GetChild("x")
c.SetVisible(false)
local function init() game.DestroyClientUIControl(host) end
local T = {init=function() end}
T.init = function() end
function OnInit() init(); Object.Destroy(host) end
function OnStart() game.InstantiateClientUIControl(1,host) end
function SubPanel:OnInit() game.DestroyClientUIControl(host) end
game:PlayAudio2D(1)
game:PlayAudio2D "x"
game:ServerSignal "sig"
script.EnableUpdate {true}
host.FindChild "btn"
local child = host:FindChild "path"
child.SetActive(false)
repeat
    local host = {}
until host.SetActive(true)
host.SetActive(true)
repeat
    local inner = script.object
until not inner.SetActive(true) or inner.FindChild "x"
inner.SetActive(true)
""", encoding='utf-8-sig')
            report = work/'scope.json'
            command('check-lua', source, '--json', report, expected=1)
            got = sorted((i['line'],i['code']) for i in json.loads(report.read_text(encoding='utf-8'))['files'][0]['issues'])
            expected = [(6,'readonly-write'),(6,'readonly-write'),(7,'readonly-write'),(9,'dot-call'),
                        (10,'readonly-write'),(12,'dot-call'),(13,'dot-call'),(15,'dot-call'),
                        (19,'lifecycle-destroy'),(19,'lifecycle-destroy-indirect'),(22,'colon-on-game'),
                        (23,'colon-on-game'),(24,'colon-on-game'),(25,'dot-on-script'),(26,'dot-call'),
                        (28,'dot-call'),(32,'dot-call'),(35,'dot-call'),(35,'dot-call')]
            if got != expected:
                raise AssertionError(got)

        check('Lua BOM、词法作用域、链式接收者与生命周期规则', analyzer_bindings)

        def preview_flow():
            from PIL import Image
            source, script = work / 'check.png', work / 'check.lua'
            image = Image.new('RGBA', (3, 3), (0, 0, 0, 0))
            image.putpixel((1, 1), (0, 0, 0, 255))
            image.save(source)
            command('pixel2lua', source, script, '--grid', '1', '--verify')
            command('verify', script, '--canvas', '640x360', '--out', work / 'preview')
            for name in ('check-preview.json', 'check-preview.png'):
                artifact = work / 'preview' / name
                before = artifact.read_bytes()
                command('verify', script, '--out', artifact.parent, '--json', artifact, expected=2)
                if artifact.read_bytes() != before:
                    raise AssertionError(f'报告路径冲突后改写了 {name}')
            command('verify', script, '--signal', 'start', '--nosignal', expected=2)
            tree = json.loads((work / 'preview/check-preview.json').read_text(encoding='utf-8'))
            with Image.open(work / 'preview/check-preview.png') as png:
                if tree['canvas'] != [640, 360] or png.size != (640, 360):
                    raise AssertionError('控件树与 PNG 应使用指定尺寸 640×360')
            command('render-preview', work / 'preview/check-preview.json', work / 'half.png', '--zoom=.5')
            with Image.open(work / 'half.png') as png:
                if png.size != (320, 180):
                    raise AssertionError('超采样应保留半倍缩放的输出尺寸')
            if [n['color'] for n in tree['nodes'] if n['cls'] == 'image' and n['vis']] != [[0, 0, 0, 255]]:
                raise AssertionError('透明图上的黑点应生成一个可见的黑色图片控件')
            command('mock', script, '0', work / 'unused.json', '--nosignal', '--prefab=1073741852:text', expected=2)

            flip = ROOT / 'references/ProjectTimeTwo/FlipGame.lua'
            board = ('--signal=[Lua]EnterFlipGame', '--expect-text', '鼠标移到格子上，预览翻转范围。',
                     '--out', work / 'board', '--no-render')
            command('verify', flip, *board, '--prefab=1073742200:widget', '--prefab=1073742204:image')
            # 脚本自己捕获了缺模板错误，同目录的旧棋盘也不能让本轮通过。
            command('verify', flip, *board, '--prefab=1073742204:image', expected=1)

            close = work/'close-flip.lua'
            close.write_text(flip.read_text(encoding='utf-8-sig') + """
local update = OnUpdate
function OnUpdate(dt)
    update(dt)
    if S.ready and S.open then
        local text = S.ui.exit.text
        text.horizontalAlignment=Enum.TextHorizontalAlignment.Right
        text.verticalAlignment=Enum.TextVerticalAlignment.Bottom
        text.bgColor=Color(1,2,3,4)
        text:SetLocalScale(2,1,1)
        S.ui.exit.area:SimulateCursorClick()
    end
end
""", encoding='utf-8')
            close_tree = work/'close-flip.json'
            log = command('mock',close,0,close_tree,'--signal=[Lua]EnterFlipGame',
                          '--prefab=1073742200:widget','--prefab=1073742204:image')
            nodes = json.loads(close_tree.read_text(encoding='utf-8'))['nodes']
            if ('send [Lua]FlipGameCallback ParamType.String=Failed' not in log or not any(
                    n.get('hAlign')=='Right' and n.get('vAlign')=='Bottom' and n['bgColor']==[1,2,3,4]
                    and n['sx']==2*n['s'] for n in nodes)):
                raise AssertionError(log)

            timed = work / 'timed.lua'
            timed.write_text("""local starts, finishes = 0, 0
function OnInit()
    script:RegisterServerSignalHandler("start", function()
        game.InstantiateClientUIControl(1073741852, script.object)
        starts = starts + 1
    end)
    script:RegisterServerSignalHandler("finish", function() finishes = finishes + 1 end)
end
function OnDestroy() assert(starts == 1 and finishes == 1) end
""", encoding='utf-8')
            command('check-lua', timed)
            pool = work / 'pool.lua'
            pool.write_text('local pool = {Instantiate = function() return {} end}\n'
                            'function OnInit() pool:Instantiate() end\n', encoding='utf-8')
            command('verify', pool, '--no-render')
            pool.write_text('function OnInit() game.InstantiateClientUIControl(1, script.object) end\n', encoding='utf-8')
            command('check-lua', pool, expected=1)
            command('check-lua', timed, '--json', timed, expected=2)
            command('mock', timed, '2', work / 'timed.json', '--signalat=0.5:start', '--signalat=2:finish')

        check('图像转 Lua 与预览、翻色棋开局及缺模板判定', preview_flow)

        def pixel_rectangles():
            from PIL import Image
            source, script = work/'alpha-shades.png', work/'alpha-shades.lua'
            im = Image.new('RGBA', (4, 1))
            im.putdata([(210, 30, 60, a) for a in (150, 175, 200, 225)])
            im.save(source)
            for bg in ('#fff', '#12345', 'white'):
                expect_error('pixel2lua', source, script, '--bg', bg, diagnostic='--bg')
            shared = work/'same.png'
            shared.write_bytes(b'keep')
            expect_error('pixel2lua', source, shared, '--preview', shared, diagnostic='路径冲突')
            if shared.read_bytes() != b'keep' or script.exists():
                raise AssertionError('像素参数校验失败时改写了输出')
            expect_error('pixel2lua', work/'absent.png', script, diagnostic='absent.png')
            log = command('pixel2lua', source, script, '--grid', '1', '--colors', '2', '--bg', '001122', '--verify')
            lua = script.read_text(encoding='utf-8')
            if '调色板 1 色' not in log:
                raise AssertionError('量化后的调色板应只含被采样的 RGB 色')
            # Model an inactive template and exercise the actual generated build().
            script.write_text("""local instantiate = game.InstantiateClientUIControl
game.InstantiateClientUIControl = function(...)
    local c = instantiate(...)
    c:SetVisible(false)
    c:SetActive(false)
    c.imageType = Enum.ImageType.Basic
    return c
end
""" + lua + """
local buildFrame = OnUpdate
function OnUpdate(dt)
    buildFrame(dt)
    local c = script.object:GetChildren()[1]
    assert(c.active and c.visible and c.imageType == Enum.ImageType.Stretch)
    assert(c.imageSource == Enum.ImageSource.StaticReference and c.imageId == 100001)
end
""", encoding='utf-8')
            tree = work/'alpha-shades.json'
            command('mock', script, 0, tree)
            nodes = json.loads(tree.read_text(encoding='utf-8'))['nodes']
            if (len(nodes) != 1 or not nodes[0]['vis'] or nodes[0]['asset'] != 100001
                    or nodes[0]['color'] != [210, 30, 60, 255]):
                raise AssertionError(nodes)

        check('像素背景色、路径冲突、量化调色板与非激活模板', pixel_rectangles)

        def splat_example():
            page = (ROOT/'references/mw-splat.md').read_text(encoding='utf-8')
            blocks = [s for s in re.findall(r'^`{3}lua\n(.*?)^`{3}$', page, re.M | re.S)
                      if 'local function makeSplatDrawer(' in s]
            if len(blocks) != 1:
                raise AssertionError('需要一段完整的 makeSplatDrawer 示例')
            source, tree = work/'drawer.lua', work/'drawer.json'
            source.write_text(blocks[0] + """
function OnStart()
    local d = makeSplatDrawer(script.object, game.GetUICanvasSize())
    local c = d.rect(80, 60, 20, 10, "#12345680", 30, 106057, 2, 3)
    assert(c.imageSource == Enum.ImageSource.StaticReference and c.imageType == Enum.ImageType.Stretch)
end
""", encoding='utf-8')
            command('check-lua', source)
            command('mock', source, 0, tree, '--canvas=320x200', '--host-size=320x200')
            nodes = json.loads(tree.read_text(encoding='utf-8'))['nodes']
            fields = ('cls', 'asset', 'x', 'y', 'w', 'h', 'rot', 'color')
            if len(nodes) != 1 or [nodes[0][k] for k in fields] != [
                    'image', 106057, 80, 140, 40, 30, 30, [18, 52, 86, 128]]:
                raise AssertionError(nodes)

        check('mw-splat 文档绘制器静态检查与模拟绘制', splat_example)

        def verify_render_contract():
            from PIL import Image
            source = work/'pillow.lua'
            source.write_text('function OnStart() assert(script.object.name=="TestHost") end', encoding='utf-8')
            report = work/'pillow-report.json'
            # -S runs the real entrypoint with standard-library imports only.
            rc, out, err = run_text([sys.executable, '-E', '-B', '-S', '-X', 'utf8', str(ROOT/'assets/run.py'),
                                     'verify', str(source), '--host', 'TestHost', '--seconds', '0',
                                     '--json', str(report)], timeout=30)
            if rc != 2 or not report.is_file():
                raise AssertionError(out + err)
            result = json.loads(report.read_text(encoding='utf-8'))
            if (result['verdict']['reasons'] != ['预览渲染未运行'] or result['verdict']['overall'] != '未跑全'
                    or not all(result['levels'][k]['ok'] for k in ('syntax','static','mock'))):
                raise AssertionError(result)
            for seconds in ('-1', 'NaN', 'inf'):
                command('verify', source, '--seconds', seconds, expected=2)

            tree, png = work/'align.json', work/'align.png'
            node = dict(cls='text', vis=True, x=40, y=24, w=64, h=32, s=1, sx=1, text='X',
                        fontSize=14, color=[255,255,255,255], bgColor=[0,0,180,255])
            for h, v in [('Left','Top'), ('Middle','Middle'), ('Right','Bottom')]:
                tree.write_text(json.dumps({'canvas':[80,48], 'nodes':[dict(node,hAlign=h,vAlign=v),
                    dict(node,text='',bgColor=[255,0,0,255],sx=0),dict(node,s=0),dict(node,w=0),dict(node,h=0)]}),
                    encoding='utf-8-sig')
                command('render-preview', tree, png, '--bg', '#000000', '--scale', '1')
                with Image.open(png) as im:
                    bounds = im.getchannel('R').getbbox()
                    if bounds is None or im.getpixel((8,39)) != (0,0,180):
                        raise AssertionError((bounds,im.getpixel((8,39))))
                    x0,y0,x1,y1 = bounds
                    if ((h=='Left' and not (x1<40 and y1<24)) or (h=='Right' and not (x0>40 and y0>24))
                            or (h=='Middle' and (abs(x0+x1-80)>3 or abs(y0+y1-48)>3))):
                        raise AssertionError((h,v,bounds))
            for bg in ('unknown','#FFF'):
                command('render-preview',tree,png,'--bg',bg,expected=2)
            before = tree.read_bytes()
            command('render-preview',tree,tree,expected=2)
            if tree.read_bytes()!=before:
                raise AssertionError('预览 JSON 被覆盖')
            command('render-preview',tree,png,'--font',work/'missing.ttf',expected=2)

        check('缺 Pillow 的验证结论、文本对齐、背景色与零缩放', verify_render_contract)

        def theme_flow():
            from PIL import Image
            frame = work / 'frame.png'
            Image.new('RGB', (32, 32), '#AABBCC').save(frame)
            library = work / 'library'
            db = library / 'style-digest.tsv'
            command('style-ingest', '--frames', frame, '--slug', 'sample', '--title', '发布检查', '--out', library)
            card_path = library / 'style-cards/sample.json'
            card = json.loads(card_path.read_text(encoding='utf-8'))
            if card['metrics']['density'] != 0 or card['palette'] != [['#AABBCC', 1]]:
                raise AssertionError('纯色参考图应得到零边缘密度和一个占满画面的色值')
            del card['tags']
            card_path.write_text(json.dumps(card), encoding='utf-8-sig')
            db.write_text(db.read_text(encoding='utf-8'), encoding='utf-8-sig')
            command('style-ingest', '--frames', frame, '--slug', 'sample', '--out', library)
            card = json.loads(card_path.read_text(encoding='utf-8'))
            if card.get('tags') != []:
                raise AssertionError(f"TSV 空标签重新采集后应为 []: {card.get('tags')}")
            card['design']['schema_version'] = 1
            card['design']['views'] = [{'id': 'layout', 'title': '布局', 'canvas': None, 'tokens': {}}, {
                'id': 'sample', 'title': '发布检查', 'canvas': [32, 32],
                'reference': 'style-cards/' + card['sheet'],
                'tokens': {'colors': {'background': '#AABBCC'}},
            }]
            card_path.write_text(json.dumps(card, ensure_ascii=False), encoding='utf-8-sig')
            db.write_text(db.read_text(encoding='utf-8-sig'), encoding='utf-8-sig')
            for value in ('#FFF', '#FF3B5', 'red'):
                expect_error('query-style', '--db', db, '--palette-near', value, diagnostic='--palette-near')
            expect_error('query-style', '--db', db, '--limit', '-1', diagnostic='--limit')
            listing = work/'style-query.json'
            command('query-style', '--db', db, '--palette-near', 'AABBCC', '--limit', '0', '--json', listing)
            selected = json.loads(listing.read_text(encoding='utf-8'))
            if len(selected) != 1 or selected[0].get('slug') != 'sample' or set(selected[0]) != {*COLS, 'design'}:
                raise AssertionError(selected)
            command('query-style', '--db', db, '--json', db, expected=2)
            command('query-style', '--db', db, '--check')
            command('style-gallery', '--db', db, '--out', work / 'gallery')
            with Image.open(work / 'gallery/gallery.png') as png:
                if png.getpixel((410, 270)) != (170, 187, 204):
                    raise AssertionError('无图页面后面的参考图应出现在总览封面')
            target = work / 'theme.lua'
            command('style-export', '--db', db, '--slug', 'sample', '--view', 'sample', '--out', target)
            if 'Color(170, 187, 204, 255)' not in target.read_text(encoding='utf-8'):
                raise AssertionError('导出的主题配色与测试卡不一致')

            frames = work / 'hud.light'
            frames.mkdir()
            for i, hidden in enumerate(((255, 0, 255, 0), (0, 255, 0, 0))):
                im = Image.new('RGBA', (8, 8), hidden)
                im.putpixel((4, 4), (0, 0, 255, 255))
                im.save(frames / f'{i}.png')
            command('style-ingest', '--frames', str(frames) + os.sep, '--dedupe', '--out', work / 'alpha')
            alpha = json.loads((work / 'alpha/style-cards/hud-light.json').read_text(encoding='utf-8'))
            if len(alpha['selection']['kept']) != 1 or alpha['palette'] != [['#0000FF', 1]]:
                raise AssertionError('全透明像素的 RGB 不应影响去重或色板')

        check('主题采集、查询、总览与配置导出', theme_flow)

        def style_library_paths():
            base = work/'card-paths'
            cards = base/'style-cards'
            cards.mkdir(parents=True)
            db = base/'style-digest.tsv'
            outside = work/'outside.md'
            outside.write_text('external fixture', encoding='utf-8')
            (cards/'sample.md').write_text('inside', encoding='utf-8')
            row = dict.fromkeys(COLS, '')
            row.update(slug='sample', title='卡片', seconds='0', brightness='0', saturation='0',
                       contrast='0', density='0', dark_ratio='0')
            meta = cards/'sample.json'
            for field in ('tsv', 'sheet', 'view'):
                row['card'] = '../outside.md' if field == 'tsv' else 'sample.md'
                with db.open('w', newline='', encoding='utf-8-sig') as f:
                    writer = csv.DictWriter(f, fieldnames=COLS, delimiter='\t')
                    writer.writeheader()
                    writer.writerow(row)
                data = {'slug': 'sample'}
                if field == 'sheet':
                    data['sheet'] = '../../outside.md'
                if field == 'view':
                    data['design'] = {'schema_version': 1, 'views': [
                        {'id': 'v', 'title': '参考', 'reference': '../outside.md', 'canvas': None, 'tokens': {}}]}
                meta.write_text(json.dumps(data), encoding='utf-8-sig')
                rows, errors = load_library(db)
                if rows or len(errors) != 1 or '超出风格库' not in errors[0]:
                    raise AssertionError((field, rows, errors))

            db.write_text('incorrect header', encoding='utf-8-sig')
            expect_error('query-style', '--db', db, diagnostic='索引表头')
            expect_error('style-gallery', '--db', db, diagnostic='索引表头')
            expect_error('style-gallery', '--db', base/'absent.tsv', diagnostic='absent.tsv')

        check('风格库路径边界、损坏表头与缺失索引', style_library_paths)

        def concurrent_locks():
            # A child must complete a read while the parent reads, then wait to write.
            marker = work / 'child-read'
            child = """from pathlib import Path
import sys
from style_common import library_lock
with library_lock(sys.argv[1], read_only=True):
    Path(sys.argv[2]).touch()
with library_lock(sys.argv[1]):
    pass
"""
            (work / '.style-ingest.lock').touch()
            with library_lock(work, read_only=True):
                proc = subprocess.Popen([sys.executable, '-E', '-B', '-c', child, work, marker],
                                        cwd=ROOT / 'assets')
                try:
                    deadline = time.monotonic() + 5
                    while not marker.exists() and proc.poll() is None and time.monotonic() < deadline:
                        time.sleep(.02)
                    if not marker.exists():
                        raise AssertionError('第二个进程未能同时取得读锁')
                    try:
                        proc.wait(timeout=.3)
                    except subprocess.TimeoutExpired:
                        pass
                    else:
                        raise AssertionError('另一个进程持有读锁时，写锁应等待')
                except BaseException:
                    proc.kill()
                    proc.wait()
                    raise
            try:
                if proc.wait(timeout=5):
                    raise AssertionError('读锁释放后未取得写锁')
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise AssertionError('释放读锁后写进程仍在等待') from None

        check('风格库跨进程共享读锁与独占写锁', concurrent_locks)

        def failures_are_contained():
            # 模拟第二份文件被占用；先前替换的文件必须恢复，新文件不得残留。
            old, new = work / 'old.txt', work / 'new.txt'
            old.write_bytes(b'original')
            replace = os.replace

            def locked(source, target):
                if Path(target) == new:
                    raise PermissionError('模拟目标文件被占用')
                return replace(source, target)

            with patch('style_common.os.replace', side_effect=locked):
                try:
                    publish_files(work, {old: b'changed', new: b'new'})
                except RuntimeError:
                    pass
                else:
                    raise AssertionError('应报告写入失败')
            if old.read_bytes() != b'original' or new.exists():
                raise AssertionError('写入失败后未完整恢复')
            # 同一个临时库混入坏卡，正常卡仍应保留且错误可定位。
            db = work / 'library/style-digest.tsv'
            records = read_index(db)
            bad = dict(records[0], slug='broken', card='broken.md')
            cards = db.parent / 'style-cards'
            (cards / 'broken.json').write_text(json.dumps({'slug': 'broken', 'design': {'uses': '错误类型'}}), encoding='utf-8')
            (cards / 'broken.md').write_text('broken', encoding='utf-8')
            with db.open('w', encoding='utf-8', newline='') as handle:
                writer = csv.DictWriter(handle, fieldnames=COLS, delimiter='\t')
                writer.writeheader()
                writer.writerows([*records, bad])
            rows, errors = load_library(db)
            if len(rows) != 1 or len(errors) != 1 or 'broken.json' not in errors[0] or 'design.uses' not in errors[0]:
                raise AssertionError('坏卡未被正确隔离')
            command('query-style', '--db', db, '--slug', 'sample')
            command('query-style', '--db', db, '--check', expected=2)
            command('style-gallery', '--db', db, '--out', work / 'partial-gallery', expected=2)
            if 'broken.json' not in (work / 'partial-gallery/gallery.md').read_text(encoding='utf-8'):
                raise AssertionError('部分总览没有说明跳过的卡片')
            try:
                run_text([sys.executable, '-E', '-B', '-c', 'import time; time.sleep(30)'], timeout=0.2)
            except TimeoutError:
                pass
            else:
                raise AssertionError('外部调用未按时停止')
            invalid = work / 'truncated.gil'
            invalid.write_bytes(b'\0' * 20)
            command('dump-gia', invalid, '--stats', expected=2)
            asset = work / 'fields.gil'
            asset.write_bytes(bytes.fromhex('00000021 00000001 00000326 00000001 0000000d'
                                            ' 0a020805 390100000000000000'))
            dtype = work / 'fields.csv'
            dtype.write_text('1,,object\n1/1,,int\n7,,fixed64\n', encoding='utf-8')
            stats = command('dump-gia', asset, '--dtype', dtype, '--stats', '--suggest')
            if 'dtype 命中 3（100%）' not in stats or 'dtype 表缺 0 条路径' not in stats:
                raise AssertionError('覆盖率应包含对象字段，并只统计实际字段号')
            expect_error('dump-gia', asset, '--dtype', work/'missing.csv', diagnostic='missing.csv')
            expect_error('dump-gia', asset, '--limit', '-1', diagnostic='--limit')
            original = dtype.read_bytes()
            command('dump-gia', asset, '--dtype', dtype, '--draft-csv', dtype, expected=2)
            shared = work / 'shared.out'
            command('dump-gia', asset, '--draft-csv', shared, '--json', shared, expected=2)
            if dtype.read_bytes() != original or shared.exists():
                raise AssertionError('冲突的导出路径应在写入前被拒绝')
            log = work / 'play.gia'
            body = bytes.fromhex('0a07ba010412026f6b')
            events = body + body + body[:-2] + b'go'
            blob = (len(events) + 4).to_bytes(4, 'big') + len(events).to_bytes(4, 'big') + events
            log.write_bytes(blob)
            unlimited = command('dump-log', log, '--dedupe', '--limit', '0')
            limited = command('dump-log', log, '--dedupe', '--limit', '1')
            if ('ok    ×2' not in unlimited or '[打印] go' not in unlimited or '只打印前' in unlimited
                    or '共 2 行匹配，只打印前 1 行' not in limited or '[打印] go' in limited):
                raise AssertionError(unlimited + limited)
            expect_error('dump-log', log, '--limit', '-1', diagnostic='--limit')
            expect_error('dump-log', log, '--json', log, diagnostic='路径冲突')
            if log.read_bytes() != blob:
                raise AssertionError('日志输入被覆盖')
            log.write_bytes(bytes.fromhex('0000000c 00000009') + body)
            expect_error('dump-log', log, diagnostic='日志长度不符')
            expect_error('dump-log', work/'missing-log.gia', diagnostic='missing-log.gia')

        check('写入回滚、坏卡隔离、超时与截断 GIL 拒绝', failures_are_contained)

        def index_queries():
            for tool, digest in [('query-assets', 'asset-digest.tsv.gz'), ('query-audio', 'audio-digest.tsv.gz')]:
                expect_error(tool, '--limit', '-1', diagnostic='--limit')
                expect_error(tool, '--full', diagnostic='--full 需要配合 --id 使用')
                with gzip.open(ROOT/'assets'/digest, 'rt', encoding='utf-8-sig', newline='') as f:
                    records = list(csv.DictReader(f, delimiter='\t'))
                id_field = 'assetID' if tool == 'query-assets' else 'id'
                ids = [row[id_field] for row in records]
                found = command(tool, '--limit', '0').splitlines()[1:]
                if [line.split('\t', 1)[0] for line in found] != ids:
                    raise AssertionError(f'{tool} --limit 0 应打印索引中的全部 {len(ids)} 条')
            with gzip.open(ROOT/'assets/asset-digest.tsv.gz', 'rt', encoding='utf-8-sig', newline='') as f:
                counts = {}
                for row in csv.DictReader(f, delimiter='\t'):
                    counts.setdefault(row['category'], Counter())[row['tint']] += 1
            page = (ROOT/'references/asset-index.md').read_text(encoding='utf-8')
            documented = {name: (int(n), int(a), int(m)) for name, n, a, m in re.findall(
                r'^\| `(\w+)` \| (\d+) \| [\d–]+ \| (\d+) \| (\d+) \|', page, re.M)}
            actual = {name: (sum(tints.values()), tints['allow'], tints['monochrome_only'])
                      for name, tints in counts.items()}
            if documented != actual:
                raise AssertionError('分类表与 asset-digest.tsv 计数不一致')
            raw = work/'audio-source.jsonl'
            raw.write_text(json.dumps({'id': 7, 'name': '铃声', 'category': '测试'}), encoding='utf-8-sig')
            digest, full = work/'new/digest/a.tsv', work/'new/full/b.jsonl.gz'
            command('build-audio-index', raw, '--digest', digest, '--full', full)
            with gzip.open(full, 'rt', encoding='utf-8') as f:
                item = json.load(f)
            if '7\t测试\t0.00\t铃声' not in digest.read_text(encoding='utf-8') or item['name'] != '铃声':
                raise AssertionError('新建输出目录内的摘要或完整记录不一致')

        check('素材查询上限、分类统计与音频索引输出目录', index_queries)

        def windows_entrypoints():
            script = ROOT / 'assets/mw-splat/Fit.ps1'
            if not script.read_bytes().startswith(b'\xef\xbb\xbf'):
                raise AssertionError('Fit.ps1 缺少 UTF-8 BOM')
            if os.name == 'nt':
                quoted = str(script).replace("'", "''")
                parse = ("$errors = $null; [void][System.Management.Automation.Language.Parser]::"
                         f"ParseFile('{quoted}', [ref]$null, [ref]$errors); "
                         "if ($errors.Count) { $errors | Out-String | Write-Error; exit 1 }")
                rc, out, err = run_text(['powershell.exe', '-NoProfile', '-Command', parse])
                if rc:
                    raise AssertionError(out + err)
                rc, help_text, err = run_text([str(ROOT / 'run.cmd'), 'build-audio-index', '--help'])
                if rc:
                    raise AssertionError(err)
            else:
                help_text = command('build-audio-index', '--help')
            if '--digest' not in help_text or '--full' not in help_text:
                raise AssertionError('缺少音频索引输出参数')

        check('Fit.ps1 编码与语法、音频索引命令行帮助', windows_entrypoints)

        def ugc_preview():
            cache = work / 'ugc'
            cache.mkdir()
            asset = {'resourceId': 'sound:50049', 'id': 50049, 'kind': 'sound'}
            (cache/'catalog.json').write_text(json.dumps({
                'schema': 1, 'release': 'fixture', 'media': {'effect': {}, 'bgm': {}},
                'catalog': {'indexVersion': 'fixture', 'assets': [asset]},
            }), encoding='utf-8')
            selection = work / 'cards.json'
            options = ['--offline', '--cache-dir', cache, '--input', selection]
            for bad_entry in (None, 'sound:50049'):
                selection.write_text(json.dumps({'assets': [bad_entry]}), encoding='utf-8')
                err = command('ugc-search', 'cards', *options, expected=1)
                if 'Each entry in assets must be an object with a string id' not in err:
                    raise AssertionError(err)
            selection.write_text(json.dumps({'assets': [{'id': 'sound:50049'}, {'id': 'sound:50050'}],
                                             'locale': 'en-US'}), encoding='utf-8')
            original = selection.read_bytes()
            for output in ('', '  ', selection):
                expect_error('ugc-search', 'preview', *options, '--out', output, diagnostic='--out', code=1)
            if selection.read_bytes() != original:
                raise AssertionError('HTML 导出改写了输入 JSON')
            html = work / 'asset preview.html'
            result = json.loads(command('ugc-search', 'preview', *options, '--out', html, timeout=10))
            if (result.get('file') != str(html.resolve()) or result.get('missingIds') != ['sound:50050']
                    or 'url' in result or 'sound:50049' not in html.read_text(encoding='utf-8')):
                raise AssertionError(result)
            served = json.loads(command('ugc-search', 'preview', *options, '--idle-seconds', '.1', timeout=10))
            if not served.get('url', '').startswith('http://127.0.0.1:'):
                raise AssertionError(served)

        from run import node_command
        try:
            node_command()
        except RuntimeError as exc:
            print('[跳过] 素材卡片和预览测试：' + str(exc))
        else:
            check('离线素材卡片校验、HTML 导出与 HTTP 空闲退出', ugc_preview)

        def project_tools_flow():
            if '-NoRequireCleanEdges' not in command('mw-splat', '--help'):
                raise AssertionError('缺少边缘检查开关')
            if '--input' not in command('ugc-search', '--help'):
                raise AssertionError('缺少素材搜索参数')
            with patch.dict(os.environ, PATH=''):
                if 'Node.js 22+' not in command('ugc-search', '--help'):
                    raise AssertionError('无 Node 时帮助应显示版本要求')
            sb3 = work / 'demo.sb3'
            with zipfile.ZipFile(sb3, 'w') as zf:
                zf.writestr('project.json', json.dumps({
                    'targets': [{
                        'isStage': True, 'name': 'Stage',
                        'costumes': [{'name': 'bg', 'md5ext': 'bg.png'}],
                        'sounds': [], 'blocks': {}, 'broadcasts': {'b1': 'gameover'}
                    }],
                }))
                zf.writestr('bg.png', b'png')
            inv = json.loads(command('inventory-sb3', sb3))
            if inv['target_count'] != 1 or inv['missing_files']:
                raise AssertionError('SB3 清点结果异常')
            residue_lua = work / 'sample.lua'
            residue_lua.write_text("""local function unused_helper() end -- unused_helper
--[=[ local function commented() end
unused_helper() ]=]
local msg = "--signal=unused_helper"; game.PlayAudio2D(50049)
local label = [==[local function fake() end
debug_trap SetVisible(false)]==]
-- local function skipped() end
""", encoding='utf-8')
            res = json.loads(command('audit-residue', residue_lua))
            hints = {(h['line'], h['kind']) for h in res['hints']}
            if hints != {(1, 'single_mention_local_function'), (4, 'loop_or_timer_review')}:
                raise AssertionError(hints)
            perf = work / 'perf.json'
            perf.write_text(json.dumps({
                'artifact_sha256': 'a' * 64, 'evidence': 'offline_mock',
                'device': 'pc', 'canvas': '1600x900', 'settings': 'default',
                'scenario': 'smoke', 'clock': 'dt', 'frame_metric': 'host_dt_ms',
                'milestones_ms': {'first_visible': 16.0},
                'frames_ms': [16.0, 17.0, 20.0],
                'resources': [
                    {'stage': 'menu', 'controls': 10, 'listeners': 2, 'audio_instances': 0},
                    {'stage': 'menu', 'controls': 10, 'listeners': 2, 'audio_instances': 0},
                ],
            }), encoding='utf-8')
            rep = json.loads(command('perf-report', perf))
            if not rep['resource_coverage_complete']:
                raise AssertionError('性能采样报告校验未通过')

        check('Scratch 清点、Lua 残留扫描、性能采样报告与拟合/搜索入口', project_tools_flow)

        def audit_and_compare():
            source = work/'calls.lua'
            source.write_text("""local trace = debug.traceback()
area:AddCursorEventListener(event,cb)
control:AddKeyEventListener(event,cb)
control:AddNavigationEventListener(event,cb)
script:RegisterServerSignalHandler(
    "first)", cb)
script:RegisterServerSignalHandler(
    "second", cb)
area:AddCursorEventListener(event,cb)
script:EnableUpdate(true)
control:SetActive(false)
fx:PlayAnimation()
t:SetLoops(2)
""", encoding='utf-8')
            audit = json.loads(command('audit-residue', source))
            hints = {h['line']:h['kind'] for h in audit['hints']}
            if (1 in hints or any(hints.get(i) != 'event_registration_review' for i in (2,3,4,5,7,9))
                    or hints.get(11) != 'hidden_allocation_review'
                    or any(hints.get(i) != 'loop_or_timer_review' for i in (10,12,13))
                    or [r['lines'] for r in audit['repeated_call_hints']] != [[2,9]]):
                raise AssertionError(audit)
            lua, _, _ = find_lua()
            probe = ROOT/'assets/lua-mock/performance_probe.lua'
            script = work/'stage.lua'
            script.write_text('local p=dofile(arg[1]).new(function() return 0 end,{})\n'
                              'assert(not pcall(p.snapshot,p,"",0,0,0))', encoding='utf-8')
            rc, _, err = run_text([*lua, str(script), str(probe)])
            if rc:
                raise AssertionError(err)
            meta = dict(artifact_sha256='a'*64, evidence='offline_mock', device='pc', canvas='80x48',
                        settings='default', scenario='menu', clock='dt', frame_metric='host_dt_ms')
            sample = dict(meta, milestones_ms=[], frames_ms=[10,20],
                          resources=[dict(stage='menu', controls=4),dict(stage='menu',controls=5)])
            before, after = work/'baseline.json', work/'after.json'
            before.write_text(json.dumps(sample), encoding='utf-8-sig')
            sample['frames_ms'] = [20,40]
            sample['resources'][1]['controls'] = 7
            after.write_text(json.dumps(sample), encoding='utf-8-sig')
            report = json.loads(command('perf-report',after,'--baseline',before))
            if (report['frame_stats_delta_ms'] != dict(mean_ms=15,p95_ms=20,max_ms=20)
                    or report['revisit_resource_delta_diff'] != {'menu':{'controls':2}}):
                raise AssertionError(report)
            sample['device'] = 'mobile'
            after.write_text(json.dumps(sample), encoding='utf-8')
            other = json.loads(command('perf-report',after,'--baseline',before,expected=1))
            if other['frame_stats_delta_ms'] or other['revisit_resource_delta_diff']:
                raise AssertionError(other)
            for key in ('milestones_ms','frames_ms','resources'):
                after.write_text(json.dumps({k:v for k,v in sample.items() if k!=key}), encoding='utf-8')
                if json.loads(command('perf-report',after,expected=2))['error'] != 'missing field: '+key:
                    raise AssertionError(key)
            for bad in (42, ' '):
                after.write_text(json.dumps(dict(sample,device=bad)),encoding='utf-8')
                command('perf-report',after,expected=2)

        check('真实监听与多行调用、性能采样来源和基线差值', audit_and_compare)
    print('发布检查：%d 项通过，%d 项失败' % (total - len(failures), len(failures)))
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
