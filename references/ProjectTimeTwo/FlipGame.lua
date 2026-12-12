-- Flip Game / 翻色：自身 + 上下左右翻转，全部点亮过关。
-- 挂载：GameScreen 内层容器 GameRoot；两个模板索引沿用当前工程。
-- 入口：服务器发送 [Lua]EnterFlipGame（无参数），每次打开开始一局。
-- 结果：三关全通回传 Success，中途关闭回传 Failed（[Lua]FlipGameCallback 参数 1）。
-- 资源依据（2026-11-08）：miliastra-2d-lua 资产 / 音效索引。
-- 图片 100001 纯白方块（可染色、自由拉伸）；100002 圆（等比）。
-- 音效 50882 按钮点击_轻_卡通_01；50916 确认按钮_轻，实机试听待确认。
-- 接口依据：包内客户端 Lua API（2026-10-20 快照）。
-- 配色参考「灰白纸 + 紫粉管线」；布局与玩法为本项目新实现。

local ENTER_SIGNAL = "[Lua]EnterFlipGame"
local CALLBACK_SIGNAL = "[Lua]FlipGameCallback"
local BOARD_SIZE = 3
local CELL_COUNT = BOARD_SIZE * BOARD_SIZE
-- 从全亮状态按 taps 翻转，重复这组操作即可还原。
local LEVELS = {
    {title="初次翻转", taps={5}},
    {title="两端呼应", taps={1,9}},
    {title="交错之间", taps={2,5,7}},
}

local CFG = {
    widget = 1073742200,
    image = 1073742204,
    width = 1600, height = 900,
    flipTime = 0.20,
    nextLevelHold = 0.45,
    clickAudio = 50882, winAudio = 50916,
}
local C = {
    paper = Color(235,235,237,255), surface = Color(255,254,250,255),
    text = Color(83,80,90,255), muted = Color(125,119,133,255),
    accent = Color(175,135,167,255), pink = Color(235,183,197,255),
    selected = Color(146,117,156,255), shadow = Color(226,223,229,255),
    line = Color(215,210,220,255), off = Color(243,240,245,255),
    offDot = Color(178,170,184,255), clear = Color(0,0,0,0),
}
local S = {
    open=false, attempted=false, ready=false, disabled=false, destroyed=false,
    board={}, remaining={}, history={},
    level=1, solved=false, nextLevelTime=0, hover=0, hint=0,
    cells={}, buttons={}, audio=nil,
    view=nil, ui={},
}

local function normalize(c, w, h, x, y)
    c:SetAnchorMin(0.5,0.5); c:SetAnchorMax(0.5,0.5); c:SetPivot(0.5,0.5)
    c:SetSizeDelta(w,h); c:SetAnchoredPosition(x or 0,y or 0)
    c.canControllerFocus = false
    c:SetActive(true); c:SetVisible(true)
end

local function templateParts(c)
    local text, hit
    for _, child in ipairs(c:GetChildren()) do
        local kind = typeof(child)
        if kind == "ClientUITextBoxControl" then text = child end
        if kind == "ClientUICursorEventAreaControl" then hit = child end
    end
    assert(text and hit, "WidgetBase 需有直接子级文本框与光标检测区域")
    return text, hit
end

local function holder(parent, name, w, h, x, y)
    local c = game.InstantiateClientUIControl(CFG.widget, parent)
    assert(c, name.." 创建失败，请核对 WidgetBase 模板根索引")
    normalize(c,w,h,x,y)
    local text, hit = templateParts(c)
    text:SetActive(false); hit:SetActive(false); hit.raycastTarget=false
    c.showCursor=true
    return c, text, hit
end

local function imageAt(parent, name, x, y, w, h, color, circle)
    local c = game.InstantiateClientUIControl(CFG.image,parent)
    assert(c, name.." 创建失败，请核对 ImageBase 模板根索引")
    normalize(c,w,h,x,y)
    c.imageType=Enum.ImageType.Basic
    c:SetImage(Enum.ImageSource.StaticReference,circle and 100002 or 100001)
    c.imageColor=color
    return c
end

-- 主画布使用左上角设计坐标；子组件使用父容器中心局部坐标。
local function rect(name,x,y,w,h,color,circle)
    return imageAt(S.view,name,x+w/2-CFG.width/2,
        CFG.height/2-y-h/2,w,h,color,circle)
end

local function label(name,x,y,w,h,value,size,color)
    local _,text = holder(S.view,name,w,h,
        x+w/2-CFG.width/2,CFG.height/2-y-h/2)
    normalize(text,w,h)
    text.text=value; text.fontSize=size; text.fontColor=color or C.text
    text.bgColor=C.clear; text.enableOutline=false; text.adaptiveFontSize=false
    text.horizontalAlignment=Enum.TextHorizontalAlignment.Middle
    text.verticalAlignment=Enum.TextVerticalAlignment.Middle
    return text
end

local function bind(area,event,callback)
    area:AddCursorEventListener(event,callback)
end

local function stopAudio()
    if S.audio then game.StopAudio(S.audio); S.audio=nil end
end

local function sound(id)
    stopAudio()
    S.audio=game.PlayAudio2D(id)
end

local function button(name,x,y,w,h,title,callback,primary)
    local root,text,area=holder(S.view,name,w,h,
        x+w/2-CFG.width/2,CFG.height/2-y-h/2)
    local b={area=area,enabled=true,primary=primary,down=false}
    b.shadow=imageAt(root,name.."Shadow",4,-5,w,h,C.shadow)
    b.face=imageAt(root,name.."Face",0,0,w,h,primary and C.selected or C.surface)
    -- 文本与检测区域移到新增底图之后，避免底图遮住文字。
    normalize(text,w-12,h); text.text=title; text.fontSize=24
    text.fontColor=primary and C.surface or C.text; text.bgColor=C.clear
    text.enableOutline=false; text.adaptiveFontSize=false
    text.horizontalAlignment=Enum.TextHorizontalAlignment.Middle
    text.verticalAlignment=Enum.TextVerticalAlignment.Middle
    text:SetAsLastSibling()
    normalize(area,w,h); area.raycastTarget=true; area:SetAsLastSibling()
    b.text=text
    local function release()
        if not b.down then return end
        b.down=false; b.face:SetAnchoredPosition(0,0); text:SetAnchoredPosition(0,0)
    end
    bind(area,Enum.CursorEventType.CursorDown,function()
        if S.open and S.ready and not S.disabled and b.enabled then
            b.down=true; b.face:SetAnchoredPosition(2,-3); text:SetAnchoredPosition(2,-3)
        end
    end)
    bind(area,Enum.CursorEventType.CursorUp,release)
    bind(area,Enum.CursorEventType.CursorExit,release)
    bind(area,Enum.CursorEventType.CursorClick,function()
        release()
        if S.open and S.ready and not S.disabled and b.enabled then callback() end
    end)
    S.buttons[#S.buttons+1]=b
    return b
end

local function enableButton(b,enabled)
    b.enabled=enabled; b.area.raycastTarget=enabled
    b.face.imageColor=not enabled and C.shadow or (b.primary and C.selected or C.surface)
    b.text.fontColor=not enabled and C.muted or (b.primary and C.surface or C.text)
end

local function affected(a,b)
    local ar,ac=math.floor((a-1)/BOARD_SIZE),(a-1)%BOARD_SIZE
    local br,bc=math.floor((b-1)/BOARD_SIZE),(b-1)%BOARD_SIZE
    return math.abs(ar-br)+math.abs(ac-bc)<=1
end

local function flipData(index)
    for i=1,CELL_COUNT do
        if affected(index,i) then S.board[i]=not S.board[i] end
    end
    S.remaining[index]=not S.remaining[index]
end

local function tintCell(i)
    local cell=S.cells[i]
    local on=cell.shown
    cell.fill.imageColor=on and C.accent or C.off
    cell.ring.imageColor=on and C.surface or C.offDot
    cell.hole.imageColor=C.off
    cell.hole:SetVisible(not on)
    local marked=i==S.hint or (S.hover>0 and affected(S.hover,i))
    cell.border.imageColor=marked and C.pink or (on and C.selected or C.line)
end

local function resetInput()
    S.hover=0
    for _,b in ipairs(S.buttons) do
        b.down=false; b.face:SetAnchoredPosition(0,0); b.text:SetAnchoredPosition(0,0)
    end
    if S.ready then
        for i=1,CELL_COUNT do tintCell(i) end
    end
end

local function closeGame()
    if not S.open then return end
    S.open=false
    resetInput()
    stopAudio()
    S.view:SetActive(false)
    script:EnableUpdate(false)

    local completed=S.solved and S.level==#LEVELS
    if completed then sound(CFG.winAudio) end
    local callback=game.ServerSignal(CALLBACK_SIGNAL)
    callback:AddString(completed and "Success" or "Failed")
    callback:SendSignal()
end

local function clearMark()
    S.hint=0
    for i=1,CELL_COUNT do tintCell(i) end
end

local function animateChanged(index)
    for i=1,CELL_COUNT do
        if affected(index,i) then
            local c=S.cells[i]
            c.from=c.shown; c.t=0; c.animating=true
        end
    end
    script:EnableUpdate(true)
end

local function countLit()
    local count=0
    for i=1,CELL_COUNT do if S.board[i] then count=count+1 end end
    return count
end

local function refresh()
    S.ui.moves.text=tostring(#S.history)
    S.ui.lit.text=string.format("%d / %d",countLit(),CELL_COUNT)
    enableButton(S.ui.undo,not S.solved and #S.history>0)
    enableButton(S.ui.hint,not S.solved)
    enableButton(S.ui.reset,not S.solved)
end

local function playCell(index)
    if S.solved then return end
    clearMark(); S.history[#S.history+1]=index
    flipData(index); animateChanged(index)
    S.ui.note.text="同一格翻转两次，会回到原状。"
    S.solved=countLit()==CELL_COUNT
    if S.solved then
        S.hover=0
        S.ui.note.text=S.level<#LEVELS and "全部点亮！即将进入下一关。" or "全部点亮！"
    end
    sound(CFG.clickAudio); refresh()
end

local function undo()
    local index=table.remove(S.history)
    if not index then return end
    clearMark()
    flipData(index); animateChanged(index)
    S.ui.note.text="已撤销上一步。"
    sound(CFG.clickAudio); refresh()
end

local function hint()
    S.hover=0; S.hint=0
    for i=1,CELL_COUNT do
        if S.remaining[i] then S.hint=i; break end
    end
    for i=1,CELL_COUNT do tintCell(i) end
    S.ui.note.text="试试粉色边框的那一格。\n这是一条可行解的下一步。"
    sound(CFG.clickAudio)
end

local function resetBoard()
    stopAudio()
    S.solved=false
    S.nextLevelTime=0
    S.hover=0; S.hint=0; S.history={}; S.board={}; S.remaining={}
    for i=1,CELL_COUNT do S.board[i]=true; S.remaining[i]=false end
    local level=LEVELS[S.level]
    for _,index in ipairs(level.taps) do flipData(index) end
    for i,c in ipairs(S.cells) do
        c.animating=false; c.face:SetLocalScale(1,1,1)
        c.shown=S.board[i]; tintCell(i)
    end
    S.ui.title.text=string.format("%d / %d  ·  %s",S.level,#LEVELS,level.title)
    S.ui.note.text="鼠标移到格子上，预览翻转范围。"
    refresh(); script:EnableUpdate(false)
end

local function buildCell(index)
    local name=string.format("Cell%02d",index)
    local size,step=140,154
    local col=(index-1)%BOARD_SIZE
    local row=math.floor((index-1)/BOARD_SIZE)
    local root,_,area=holder(S.view,name,size,size,560+(col-1)*step-800,450-500-(row-1)*step)
    local c={hit=area,t=0,animating=false}
    imageAt(root,name.."Shadow",4,-6,size,size,C.shadow)
    c.face=holder(root,name.."Art",size,size)
    c.border=imageAt(c.face,name.."Border",0,0,size,size,C.line)
    c.fill=imageAt(c.face,name.."Fill",0,0,size-6,size-6,C.off)
    c.ring=imageAt(c.face,name.."Dot",0,0,22,22,C.offDot,true)
    c.hole=imageAt(c.face,name.."Hole",0,0,12,12,C.off,true)
    normalize(area,size,size); area.raycastTarget=true; area:SetAsLastSibling()
    bind(area,Enum.CursorEventType.CursorClick,function()
        if S.open and S.ready and not S.disabled then playCell(index) end
    end)
    bind(area,Enum.CursorEventType.CursorEnter,function()
        if not S.open or not S.ready or S.disabled or S.solved then return end
        S.hover=index
        for i=1,CELL_COUNT do tintCell(i) end
    end)
    bind(area,Enum.CursorEventType.CursorExit,function()
        if S.hover~=index then return end
        S.hover=0
        for i=1,CELL_COUNT do tintCell(i) end
    end)
    S.cells[index]=c
end

local function panel(name,x,y,w,h)
    rect(name.."Shadow",x+7,y+8,w,h,C.shadow)
    rect(name,x,y,w,h,C.surface)
end

local function build()
    local root=script.object
    assert(root,"请将脚本挂在 GameRoot 内层容器")
    assert(typeof(root)=="ClientUIContainerControl","宿主必须是内层容器节点")
    -- 输入属性只修改自有容器；销毁时引擎自动移除，不改宿主原配置。
    S.view=holder(root,"FlipGameView",1600,900)
    S.view.disableKeyEventPassthrough=true
    S.view.disableCursorEventPassthrough=true
    S.view.showCursor=true
    local w,h=game.GetUICanvasSize()
    assert(w>0 and h>0,"画布尺寸无效")
    local scale=math.min(w/1600,h/900)
    S.view:SetLocalScale(scale,scale,1)
    rect("Paper",800-w/scale/2,450-h/scale/2,w/scale,h/scale,C.paper)

    rect("Logo1",220,67,25,25,C.selected); rect("Logo2",252,67,25,25,C.pink)
    rect("Logo3",220,99,25,25,C.pink); rect("Logo4",252,99,25,25,C.accent)
    S.ui.exit=button("Exit",1268,70,112,52,"关闭",closeGame)
    rect("Divider",220,151,1160,2,C.line)

    panel("BoardCard",220,184,680,642)
    S.ui.title=label("BoardTitle",336,198,448,64,"",32,C.text)
    for i=1,CELL_COUNT do buildCell(i) end
    S.ui.undo=button("Undo",292,754,168,48,"撤销",undo)
    S.ui.reset=button("Reset",476,754,168,48,"重置",function()
        resetBoard(); sound(CFG.clickAudio)
    end)
    S.ui.hint=button("Hint",660,754,168,48,"提示",hint,true)

    panel("Guide",936,184,444,642)
    label("Goal",986,217,344,44,"点亮整张棋盘",28,C.text)
    rect("MovesBox",986,290,164,102,C.off)
    rect("LitBox",1166,290,164,102,C.off)
    label("MovesLabel",994,291,148,41,"步数",20,C.muted)
    label("LitLabel",1174,291,148,41,"已点亮",20,C.muted)
    S.ui.moves=label("Moves",994,322,148,68,"0",38,C.text)
    S.ui.lit=label("LitCount",1174,330,148,52,"",32,C.selected)
    label("Rule",986,428,344,38,"点击一格，翻转十字范围",22,C.text)
    for r=0,2 do for col=0,2 do
        rect("RuleTile"..r..col,1088+col*49,491+r*49,42,42,
            (r==1 or col==1) and C.accent or C.off)
    end end
    rect("RuleDot",1150,553,16,16,C.surface,true)
    label("Legend",986,652,344,34,"紫色为亮，浅色为空",21,C.muted)
    rect("GuideRule",986,704,344,2,C.line)
    S.ui.note=label("Note",986,716,344,88,"",20,C.muted)
    S.ready=true
    resetBoard()
    print("[FlipGame] 已就绪：三关翻色解谜")
end

function OnInit()
    -- 宿主保持运行。首次收到入口信号后的 OnUpdate 才构建解谜界面。
    script:EnableUpdate(false)
    script:RegisterServerSignalHandler(ENTER_SIGNAL,function()
        if S.open or (S.attempted and not S.ready) then return end
        S.open=true
        S.level=1
        if S.ready then
            resetBoard()
            S.view:SetActive(true)
        else
            script:EnableUpdate(true)
        end
    end)
end

function OnUpdate(dt)
    if S.destroyed or S.disabled or not S.open then return end
    if not S.attempted then
        S.attempted=true
        local ok,err=pcall(build)
        if not ok then
            S.open=false; S.ready=false; script:EnableUpdate(false)
            if S.view then S.view:SetActive(false) end
            printerr("[FlipGame] 构建失败（不重试）："..tostring(err))
        end
        return
    end
    if not S.ready then script:EnableUpdate(false); return end
    local busy=false
    for i=1,CELL_COUNT do
        local c=S.cells[i]
        if c.animating then
            c.t=math.min(c.t+math.max(dt,0),CFG.flipTime)
            local p=c.t/CFG.flipTime
            local on=S.board[i]
            if p<0.5 then on=c.from end
            if c.shown~=on then c.shown=on; tintCell(i) end
            c.face:SetLocalScale(math.max(0.08,math.abs(math.cos(p*math.pi))),1,1)
            if p>=1 then
                c.animating=false; c.face:SetLocalScale(1,1,1)
            else busy=true end
        end
    end
    if busy then return end
    if not S.solved then
        script:EnableUpdate(false)
        return
    end
    if S.level==#LEVELS then
        closeGame()
        return
    end

    S.nextLevelTime=S.nextLevelTime+math.max(dt,0)
    if S.nextLevelTime>=CFG.nextLevelHold then
        S.level=S.level+1
        resetBoard()
        sound(CFG.winAudio)
    end
end

function OnDisable()
    S.disabled=true
    resetInput()
    stopAudio()
end

function OnEnable()
    S.disabled=false
    if S.open then script:EnableUpdate(true) end
end

function OnDestroy()
    script:UnregisterServerSignalHandler(ENTER_SIGNAL)
    S.destroyed=true; S.ready=false; stopAudio()
    -- 子控件及其监听随宿主销毁；销毁期不调用引擎的控件创建/销毁方法。
    S.buttons={}; S.cells={}; S.ui={}; S.view=nil
end
