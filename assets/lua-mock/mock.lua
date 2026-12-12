--[[
  mock.lua —— 千星奇域客户端 Lua 的离线模拟器（本 Skill 自带，无需编辑器）

  把被测脚本加载进一个有最小桩的 Lua 环境，跑 OnInit → OnStart → 首帧 OnUpdate，
  可选触发一次服务器信号并推进若干秒，然后把「控件树」导出成 JSON，交给
  render_preview.py 画成 PNG 供人眼核对。

  用法：
    lua mock.lua 脚本.lua [秒] [输出.json] [选项]

    秒              触发信号后推进多少秒（默认 0.75）
    输出.json        默认 preview.json
    --host=名字      宿主控件名（脚本的 script.object），默认 GameRoot
    --host-size=WxH  宿主尺寸，默认 1600x900
    --canvas=WxH     画布尺寸（game.GetUICanvasSize 返回值），默认同宿主
    --prefab=ID:种类  模板索引与种类（widget=容器根+文本框+光标区，image=图片根），可重复
    --signal=名字[:参数]  立即触发的服务器信号；未指定信号和时间表时触发首个已注册信号
    --param=a,b       首个信号的参数（带参信号需要）
    --signalat=秒:名字:参数列表  在指定秒触发信号，可重复，名字和参数可省略
    --nosignal        不触发信号，仍按更新开关推进指定秒数（验证开局状态）

  退出码：0 正常；1 脚本报错或桩缺失；2 参数错误。

  它能证明什么：控件树结构、坐标尺寸旋转、显隐、音效调用顺序、信号处理是否执行、
  生命周期违规（创建/销毁回调里动控件）会不会被引擎拒绝。
  它不能证明什么：真实渲染、字体排版、真机性能、服务端是否接受结算信号。
]]

local scriptPath = arg[1]
if not scriptPath or scriptPath:sub(1, 2) == "--" then
    io.stderr:write("用法: lua mock.lua 脚本.lua [秒] [输出.json] [选项]\n")
    os.exit(2)
end

local elapsed, outPath = 0.75, "preview.json"
local hostName = "GameRoot"
local hostW, hostH = 1600, 900
local canvasW, canvasH = nil, nil
local noSignal = false
local signalName = nil
local primaryParams = {}
local explicitParams = false
local extraAt = {}
local prefabs = {}

local function parseParams(str)
    local out = {}
    if not str or str == "" then return out end
    for piece in string.gmatch(str, "([^,]+)") do
        local value = tonumber(piece) or piece
        if piece == "true" then value = true elseif piece == "false" then value = false end
        out[#out + 1] = value
    end
    return out
end

local function usageError(msg)
    io.stderr:write(msg, "\n")
    os.exit(2)
end

local function seconds(value)
    local n = tonumber(value)
    if not n or n ~= n or n < 0 or n == math.huge then usageError("Invalid seconds: " .. value) end
    return n
end

local function dimensions(value)
    local w, h = value:match("^(%d+)[xX](%d+)$")
    w, h = math.tointeger(tonumber(w)), math.tointeger(tonumber(h))
    if not w or not h or w <= 0 or h <= 0 then usageError("Invalid dimensions: " .. value) end
    return w, h
end

local seenElapsed, seenOutput = false, false
for i = 2, #arg do
    local a = arg[i]
    local key, value = a:match("^%-%-([%w%-]+)=(.*)$")
    if key == "signalat" then
        local t, tail = value:match("^([^:]+):(.*)$")
        if not t then t, tail = value, "" end
        local name, params = tail:match("^([^:]*):?(.*)$")
        extraAt[#extraAt + 1] = {t=seconds(t), order=i, name=name ~= "" and name or nil, params=parseParams(params)}
    elseif a == "--nosignal" then noSignal = true
    elseif key == "prefab" then
        local id, kind = value:match("^(%d+):(%a+)$")
        if kind ~= "image" and kind ~= "widget" then usageError("Invalid --prefab=ID:image|widget: " .. a) end
        prefabs[tonumber(id)] = kind
    elseif key == "host" and value ~= "" then hostName = value
    elseif key == "canvas" then canvasW, canvasH = dimensions(value)
    elseif key == "host-size" then hostW, hostH = dimensions(value)
    elseif key == "param" then primaryParams, explicitParams = parseParams(value), true
    elseif key == "signal" and value ~= "" then signalName = value
    elseif a:sub(1, 2) == "--" or seenOutput then usageError("Unexpected argument: " .. a)
    elseif not seenElapsed and (tonumber(a) or a:lower():match("^[+-]?nan$") or a:lower():match("^[+-]?inf$") or a:lower():match("^[+-]?infinity$")) then
        elapsed, seenElapsed = seconds(a), true
    elseif a:lower():match("%.lua$") then usageError("Output cannot be a Lua script: " .. a)
    else outPath, seenOutput = a, true
    end
end
if signalName and not explicitParams then
    local name, params = signalName:match("^([^:]+):(.+)$")
    if name then signalName, primaryParams = name, parseParams(params) end
end
if noSignal and signalName then
    io.stderr:write("--signal 和 --nosignal 不能同时使用\n")
    os.exit(2)
end
table.sort(extraAt, function(a, b) return a.t < b.t or (a.t == b.t and a.order < b.order) end)

-- 默认模板索引：与真实工程一致的两套（自定义文本模板、图片模板）
if not next(prefabs) then
    prefabs[1073741848] = "widget"
    prefabs[1073741852] = "image"
end

-- ---------- Enum 与 Color ----------
Enum = {}
local enumInfo = {}
local enumItem = {
    __index = function(item, key) return enumInfo[item][key] end,
    __newindex = function(_, key) error("read-only EnumItem field: " .. key, 2) end,
    __tostring = function(item) return item.FullName end,
}
local function addEnumItem(group, name)
    local items = Enum[group]
    if not items then items = {}; Enum[group] = items end
    local item = setmetatable({}, enumItem)
    enumInfo[item] = {Name=name, FullName=group .. "." .. name, EnumType=group}
    items[name] = item
end

local function enum(group, names)
    for name in names:gmatch("%S+") do addEnumItem(group, name) end
end

enum("EaseType", [[
Linear InSine OutSine InOutSine InQuad OutQuad InOutQuad InCubic OutCubic InOutCubic InQuart
OutQuart InOutQuart InQuint OutQuint InOutQuint InExpo OutExpo InOutExpo InCirc OutCirc
InOutCirc InBack OutBack InOutBack InElastic OutElastic InOutElastic InBounce OutBounce
InOutBounce
]])
enum("CustomVariableEntityType", "Level PlayerSelf AvatarSelf")
enum("Device", "KeyboardAndMouse Mobile Controller MobileController")
enum("StageMode", "Beyond Classic")
enum("LanguageType", [[
LanguageNone LanguageEng LanguageChs LanguageCht LanguageFra LanguageDeu LanguageSpa
LanguagePor LanguageRus LanguageJpn LanguageKor LanguageTha LanguageVie LanguageInd
LanguageTur LanguageIta
]])
enum("ParamType", [[
Entity EntityList Int IntList Bool BoolList Float FloatList String StringList Vector3
Vector3List Guid GuidList ConfigId PrefabId ConfigIdList PrefabIdList
]])
enum("CursorEventType", [[
CursorDown CursorUp CursorEnter CursorExit CursorDrag CursorBeginDrag CursorEndDrag
CursorClick
]])
enum("ScrollDirection", "Horizontal Vertical")
enum("ScrollLayoutConstraint", "AutoWrap Fixed")
enum("ScrollAlignType", "Bottom Center Top")
enum("ControllerNavigationDir", "Up Down Left Right")
enum("ControllerNavigationEventType", [[
Confirm Cancel Focus LostFocus RightStickUp RightStickDown RightStickRight RightStickLeft
LeftStickUp LeftStickDown LeftStickRight LeftStickLeft
]])
enum("ControllerNavigationMode", "None NearestControl Specified")
enum("TextHorizontalAlignment", "Left Middle Right")
enum("TextVerticalAlignment", "Top Middle Bottom")
enum("ImageType", "Basic Stretch")
enum("ImageSource", "StaticReference Item Equipment Skill UnitStatus Faction Currency Prefab")
enum("ImageFillType", "Unused Horizontal Vertical Radial90 Radial180 Radial360")
enum("ImageFillHorizontalType", "Left Right")
enum("ImageFillVerticalType", "Bottom Top")
enum("ImageFillRadial90Type", "BottomLeft TopLeft TopRight BottomRight")
enum("ImageFillRadialType", "Bottom Left Top Right")
enum("ImageMaskSoftEdgeMode", "Percentage Pixel")
enum("UIAnimationLayer", "AboveAllControls BelowAllControls")
enum("KeyboardKeyCode", [[
MoveForwardKey MoveBackwardKey MoveLeftKey MoveRightKey SwitchToWalkOrRunKey SprintKey JumpKey
DropKey OpenShortcutWheelKey InteractKey NormalAttackKey CharacterSkill1Key CharacterSkill2Key
CharacterSkill3Key CharacterSkill4Key None
]])
enum("ControllerKeyCode", [[
SprintKey JumpKey InteractKey NormalAttackKey CharacterSkill1Key CharacterSkill2Key
CharacterSkill3Key CharacterSkill4Key MenuConfirmKey MenuBackKey None
]])

for device, count in pairs({Keyboard=43, Controller=14}) do
    local group = device .. "KeyCode"
    for i = 1, count do addEnumItem(group, "CraftspersonKey" .. i) end
    for key in pairs(Enum[group]) do
        if not Enum.KeyCode or not Enum.KeyCode[key] then addEnumItem("KeyCode", key) end
        if key ~= "None" then
            addEnumItem("KeyEventType", device .. key .. "Down")
            addEnumItem("KeyEventType", device .. key .. "Up")
        end
    end
end
Enum.NavigationDirection = Enum.ControllerNavigationDir
Enum.NavigationEventType = Enum.ControllerNavigationEventType
Enum.NavigationRule = Enum.ControllerNavigationMode
Enum.ImageFillRadial180Type = Enum.ImageFillRadialType
Enum.ImageFillRadial360Type = Enum.ImageFillRadialType
Enum.LayoutConstraint = Enum.ScrollLayoutConstraint

Color = {}
function Color.FromRGBA(r, g, b, a)
    return {__color=true, r=r, g=g, b=b, a=a == nil and 255 or a}
end
function Color.FromRGB(r, g, b) return Color.FromRGBA(r, g, b) end
function Color.ToRGBA(c) return c.r, c.g, c.b, c.a end
setmetatable(Color, {__call=function(_, ...) return Color.FromRGBA(...) end})
math.isnan = function(n) return n ~= n end
math.isinf = function(n) return n == math.huge or n == -math.huge end

function printerr(...)
    local pieces = {}
    for i = 1, select("#", ...) do
        local ok, value = pcall(tostring, (select(i, ...)))
        pieces[i] = ok and value or "<unprintable>"
    end
    io.stderr:write("[printerr] ", table.concat(pieces, " "), "\n")
end

-- ---------- 控件 ----------
local uid = 0
local Control = {}
local state = setmetatable({}, {__mode="k"})
local live, roots = {}, {}
local readonly = {alive=true, id=true, prefabIndex=true, active=true, activeInHierarchy=true,
                  visible=true, imageSource=true, imageId=true}

function Control:__index(key)
    if key == "activeInHierarchy" then
        local c = self
        while c do
            if not c.alive or not c.active then return false end
            c = c.parent
        end
        return true
    end
    if readonly[key] or key == "parent" then return state[self][key] end
    return Control[key]
end

local function siblings(c) return c.parent and c.parent.children or roots end
local function detach(c)
    local list = siblings(c)
    for i, item in ipairs(list) do
        if item == c then table.remove(list, i); return end
    end
end

function Control:__newindex(key, value)
    if readonly[key] then error("read-only control field: " .. key, 2) end
    if key ~= "parent" then rawset(self, key, value); return end
    if not self.alive or (value ~= nil and (not state[value] or not value.alive)) then
        error("reparent requires live controls", 2)
    end
    local ancestor = value
    while ancestor do
        if ancestor == self then error("control parent cycle", 2) end
        ancestor = ancestor.parent
    end
    if self.parent == value then return end
    detach(self)
    state[self].parent = value
    table.insert(siblings(self), self)
end

local function baseControl(cls, parent, name, prefabIndex)
    uid = uid + 1
    local c = setmetatable({
        __class = cls, name = name or cls, children = {},
        bgColor = Color(0, 0, 0, 0),
        anchoredPositionX = 0, anchoredPositionY = 0,
        sizeDeltaX = 100, sizeDeltaY = 100,
        anchorMinX = 0.5, anchorMinY = 0.5, anchorMaxX = 0.5, anchorMaxY = 0.5,
        pivotX = 0.5, pivotY = 0.5,
        localRotationX = 0, localRotationY = 0, localRotationZ = 0,
        localScaleX = 1, localScaleY = 1, localScaleZ = 1,
        imageColor = { __color = true, r = 255, g = 255, b = 255, a = 255 },
        fontColor = { __color = true, r = 255, g = 255, b = 255, a = 255 },
        outlineColor = { __color = true, r = 0, g = 0, b = 0, a = 255 },
        text = "", fontSize = 24, enableOutline = false,
        previewRadius = 0, -- 只给 render_preview.py 画圆角用；真机没有这个字段，示例里会判空
        horizontalAlignment = Enum.TextHorizontalAlignment.Middle,
        verticalAlignment = Enum.TextVerticalAlignment.Middle,
    }, Control)
    state[c] = {id=uid, prefabIndex=prefabIndex or 0, parent=parent, alive=true, active=true, visible=true}
    live[uid] = c
    table.insert(siblings(c), c)
    return c
end

function Control:SetAnchorMin(x, y) self.anchorMinX, self.anchorMinY = x, y end
function Control:SetAnchorMax(x, y) self.anchorMaxX, self.anchorMaxY = x, y end
function Control:SetPivot(x, y) self.pivotX, self.pivotY = x, y end
function Control:SetSizeDelta(x, y) self.sizeDeltaX, self.sizeDeltaY = x, y end
function Control:SetAnchoredPosition(x, y) self.anchoredPositionX, self.anchoredPositionY = x, y end
function Control:GetAnchoredPosition() return self.anchoredPositionX, self.anchoredPositionY end
function Control:GetSizeDelta() return self.sizeDeltaX, self.sizeDeltaY end
function Control:GetAnchorMin() return self.anchorMinX, self.anchorMinY end
function Control:GetAnchorMax() return self.anchorMaxX, self.anchorMaxY end
function Control:GetPivot() return self.pivotX, self.pivotY end
function Control:SetLocalRotation(x, y, z) self.localRotationX, self.localRotationY, self.localRotationZ = x, y, z end
function Control:GetLocalRotation() return self.localRotationX, self.localRotationY, self.localRotationZ end
function Control:SetLocalScale(x, y, z) self.localScaleX, self.localScaleY, self.localScaleZ = x, y, z end
function Control:GetLocalScale() return self.localScaleX, self.localScaleY, self.localScaleZ end
function Control:SetActive(v) state[self].active = (v and true or false) end
function Control:SetVisible(v) state[self].visible = (v and true or false) end
function Control:GetChildren() return table.move(self.children, 1, #self.children, 1, {}) end
function Control:GetChild(name)
    for _, c in ipairs(self.children) do
        if c.name == name then return c end
    end
end
function Control:FindChild(path)
    local first, rest = path:match("^([^/]+)/(.+)$")
    if first then
        local node = self:GetChild(first)
        for part in rest:gmatch("[^/]+") do node = node and node:GetChild(part) end
        return node
    end
    local found = self:GetChild(path)
    if found then return found end
    for _, child in ipairs(self.children) do
        found = child:FindChild(path)
        if found then return found end
    end
end
function Control:GetSiblingIndex()
    for i, c in ipairs(siblings(self)) do
        if c == self then return i - 1 end
    end
    return 0
end
function Control:SetSiblingIndex(index)
    local list = siblings(self)
    if not self.alive or not math.tointeger(index) or index < 0 or index >= #list then return false end
    detach(self)
    table.insert(list, index + 1, self)
    return true
end
function Control:SetAsFirstSibling() return self:SetSiblingIndex(0) end
function Control:SetAsLastSibling() return self:SetSiblingIndex(#siblings(self) - 1) end
function Control:SetImage(src, id) state[self].imageSource, state[self].imageId = src, id end
function Control:SetSoftEdgeWidth(x, y) self.softEdgeWidthX, self.softEdgeWidthY = x, y end
function Control:SetFillUnused() self.fillType = Enum.ImageFillType.Unused end
for mode, field in pairs({Horizontal="fillHorizontalType", Vertical="fillVerticalType",
                          Radial90="fillRadial90Type", Radial180="fillRadialType", Radial360="fillRadialType"}) do
    Control["SetFill" .. mode] = function(self, direction, amount)
        self.fillType, self[field], self.fillAmount = Enum.ImageFillType[mode], direction, amount
    end
end
function Control:PlayAnimation() self.playing = true end
function Control:StopAnimation() self.playing = false end
function Control:SetControllerNavigation(dir, mode, target)
    self.navigation = self.navigation or {}
    self.navigation[dir] = {mode, target}
end
function Control:GetControllerNavigation(dir)
    local entry = self.navigation and self.navigation[dir]
    if entry then return entry[1], entry[2] end
    return Enum.ControllerNavigationMode.None, nil
end

-- 仅本地预览用：告诉渲染器这张图是圆角矩形，真机没有这个方法。
function Control:SetPreviewRadius(r) self.previewRadius = r or 0 end

local CLASS = {
    image = "ClientUIImageControl",
    text = "ClientUITextBoxControl",
    area = "ClientUICursorEventAreaControl",
    container = "ClientUIContainerControl",
}

function typeof(v)
    if getmetatable(v) == enumItem then return "EnumItem" end
    if type(v) == "table" and v.__color then return "ColorValue" end
    if type(v) == "table" and v.__class then return CLASS[v.__class] end
    return type(v)
end

-- ---------- 生命周期守卫 ----------
-- 引擎事实：宿主处于「创建中 / 销毁中」时，任何 InstantiateClientUIControl /
-- DestroyClientUIControl 都会被拒绝，并打印客户端脚本日志；它不抛 Lua 异常。
local lifecycle = false
local lifecycleViolations = {}
local function guardLifecycle(api)
    if lifecycle then
        local msg = string.format("客户端控件生命周期处于创建或销毁时，无法调用 %s(parent), ID:%s", api, hostName)
        lifecycleViolations[#lifecycleViolations + 1] = msg
        error(msg, 0)
    end
end

local cursorMethods = {}
local function listenerMethods(methods, kind, field)
    methods["Add" .. kind .. "EventListener"] = function(self, event, callback)
        assert(event and type(callback) == "function", "event and callback required")
        self[field] = self[field] or {}
        local list = self[field][event] or {}
        list[#list + 1] = callback
        self[field][event] = list
    end
    methods["Remove" .. kind .. "EventListener"] = function(self, event, callback)
        local list = self[field] and self[field][event] or {}
        for i = #list, 1, -1 do
            if list[i] == callback then table.remove(list, i) end
        end
    end
    methods["Remove" .. kind .. "EventListeners"] = function(self, event)
        if self[field] then self[field][event] = nil end
    end
    methods["RemoveAll" .. kind .. "EventListeners"] = function(self) self[field] = {} end
end
listenerMethods(cursorMethods, "Cursor", "cursorListeners")
listenerMethods(Control, "Key", "keyListeners")
listenerMethods(Control, "Navigation", "navigationListeners")

local function zeroAxis() return 0, 0 end
function cursorMethods:SimulateCursorClick()
    local data = {dragging=false, touchId=0, GetUIPos=game.GetCursorUIPos,
                  GetPressUIPos=game.GetCursorUIPos, GetUIPosDelta=zeroAxis}
    for _, name in ipairs({"CursorDown", "CursorUp", "CursorClick"}) do
        local list = self.cursorListeners[Enum.CursorEventType[name]] or {}
        for _, cb in ipairs(table.move(list, 1, #list, 1, {})) do cb(data) end
    end
end

local function instantiate(prefabIndex, parent)
    guardLifecycle("InstantiateClientUIControl")
    if parent and (not state[parent] or not parent.alive) then error("父控件已销毁", 0) end
    local kind = prefabs[prefabIndex]
    if not kind then
        error("未知模板索引 " .. tostring(prefabIndex) .. "（用 --prefab=ID:widget 声明）", 0)
    end
    if kind == "image" then
        return baseControl("image", parent, "Image", prefabIndex)
    end
    local holder = baseControl("container", parent, "WidgetBase", prefabIndex)
    baseControl("text", holder, "文本框")
    local area = baseControl("area", holder, "光标检测区域")
    area.cursorListeners = {}
    for name, method in pairs(cursorMethods) do area[name] = method end
    area.raycastTarget = true
    return holder
end

local function invalidateTree(control)
    live[control.id] = nil
    state[control].alive = false
    state[control].parent = nil
    for _, child in ipairs(control.children) do invalidateTree(child) end
    control.children = {}
end

-- ---------- 宿主 ----------
local host = baseControl("container", nil, hostName)
host.sizeDeltaX, host.sizeDeltaY = hostW, hostH
host.showCursor = true

local handlers, handlerOrder = {}, {}
local updateEnabled, updateCalls = false, 0
local audioSeq, audioAlive, audioLog, signalLog = 0, {}, {}, {}
local simTime = 0
local levelTimePaused, controllerFocus = false, nil

-- Preview tweens apply their final values and callbacks on explicit completion.
local Tween = {}
Tween.__index = Tween
local function newTween(target, values)
    return setmetatable({target=target, values=values, steps={}}, Tween)
end
for method, field in pairs({SetEase="ease", SetRelative="relative", SetLoops="loops",
                            SetOnComplete="onComplete", SetOnStepComplete="onStepComplete"}) do
    Tween[method] = function(self, value) self[field] = value; return self end
end
function Tween:Play() self.playing = true; return self end
function Tween:Pause() self.playing = false end
Tween.Resume, Tween.Restart = Tween.Play, Tween.Play
function Tween:Append(step) table.insert(self.steps, step); return self end
Tween.Join, Tween.AppendCallback = Tween.Append, Tween.Append
function Tween:Insert(time, step) return self:Append(step) end
Tween.InsertCallback = Tween.Insert
function Tween:AppendInterval(time) return self end
function Tween:Complete()
    for k, v in pairs(self.values or {}) do
        self.target[k] = self.relative and self.target[k] + v or v
    end
    for _, step in ipairs(self.steps) do
        if type(step) == "function" then step() else step:Complete() end
    end
    self.playing = false
    if self.onStepComplete then self.onStepComplete() end
    if self.onComplete then self.onComplete() end
end
function Tween:Kill(complete)
    if complete then self:Complete() end
    self.playing = false
end

local Signal = {}
Signal.__index = Signal
function Signal:AddParam(kind, value)
    self.params[#self.params + 1] = {type=kind, value=value}
end
for name, kind in pairs(Enum.ParamType) do
    Signal["Add" .. name] = function(self, value) self:AddParam(kind, value) end
end
local function describeParam(value)
    if type(value) ~= "table" or getmetatable(value) == enumItem then return tostring(value) end
    if value.x ~= nil then return string.format("(%s,%s,%s)", value.x, value.y, value.z) end
    local items = {}
    for i, item in ipairs(value) do items[i] = describeParam(item) end
    return "[" .. table.concat(items, ",") .. "]"
end
function Signal:SendSignal()
    self.sent = self.sent + 1
    local params = {}
    for i, p in ipairs(self.params) do params[i] = tostring(p.type) .. "=" .. describeParam(p.value) end
    signalLog[#signalLog + 1] = {name=self.name, t=simTime, params=table.concat(params, ", ")}
end

game = {
    InstantiateClientUIControl = instantiate,
    DestroyClientUIControl = function(c)
        guardLifecycle("DestroyClientUIControl")
        if not c or not c.alive then return end
        detach(c)
        invalidateTree(c)
    end,
    PlayAudio2D = function(audioId)
        audioSeq = audioSeq + 1
        local inst = 700000 + audioSeq
        audioAlive[inst] = true
        audioLog[#audioLog + 1] = { ev = "play", id = audioId, inst = inst, t = simTime }
        return inst
    end,
    StopAudio = function(inst)
        if audioAlive[inst] then
            audioAlive[inst] = false
            audioLog[#audioLog + 1] = { ev = "stop", inst = inst, t = simTime }
        end
    end,
    IsAudioAlive = function(inst) return audioAlive[inst] == true end,
    GetUICanvasSize = function() return canvasW or hostW, canvasH or hostH end,
    GetClientUIControl = function(id) return live[id] end,
    GetClientUIRoots = function() return table.move(roots, 1, #roots, 1, {}) end,
    FindClientUIRoot = function(name)
        for _, c in ipairs(roots) do if c.name == name then return c end end
    end,
    PrintClientUITree = function() end,
    IsLevelTimePaused = function() return levelTimePaused end,
    PauseLevelTime = function(b) levelTimePaused = not not b end,
    GetDevice = function() return Enum.Device.KeyboardAndMouse end,
    GetCursorUIPos = zeroAxis,
    SetControllerFocus = function(c) controllerFocus = c end,
    GetControllerFocus = function() return controllerFocus and live[controllerFocus.id] end,
    GetControllerLeftStickAxis = zeroAxis,
    GetControllerRightStickAxis = zeroAxis,
    GetLanguageType = function() return Enum.LanguageType.LanguageChs end,
    GetStageMode = function() return Enum.StageMode.Beyond end,
    IsTestPlay = function() return true end,
    GetText = tostring,
    GetGlobalCustomVariableValue = function() return nil end,
    Tween = newTween, TweenSequence = newTween,
    ServerSignal = function(name) return setmetatable({name=name, sent=0, params={}}, Signal) end,
}

local scriptInfo = {object=host, alive=true, path=scriptPath, scriptMappingId=1}
script = setmetatable({enabled=true}, {
    __index=scriptInfo,
    __newindex=function(self, key, value)
        if scriptInfo[key] ~= nil then error("read-only script field: " .. key, 2) end
        rawset(self, key, value)
    end,
})
function script:GetParam(name) return _G[name] end
function script:Invoke(name, ...) return _G[name](...) end
local variableHandlers = {}
function script:RegisterCustomVariableChangedHandler(entity, name, cb)
    variableHandlers[entity] = variableHandlers[entity] or {}
    variableHandlers[entity][name] = cb
end
function script:UnregisterCustomVariableChangedHandler(entity, name)
    if variableHandlers[entity] then variableHandlers[entity][name] = nil end
end
function script:EnableUpdate(v) updateEnabled = (v and true or false) end
function script:RegisterServerSignalHandler(name, cb)
    if not handlers[name] then handlerOrder[#handlerOrder + 1] = name end
    handlers[name] = cb
end
function script:UnregisterServerSignalHandler(name)
    handlers[name] = nil
    for i = #handlerOrder, 1, -1 do
        if handlerOrder[i] == name then table.remove(handlerOrder, i) end
    end
end

-- os.time 跟随模拟时间：否则整段播放压在同一真实秒里，按秒算的窗口永远判不到期
local realOsTime, timeBase = os.time, os.time()
os.time = function(t)
    if t ~= nil then return realOsTime(t) end
    return timeBase + math.floor(simTime)
end

-- ---------- 运行被测脚本 ----------
local chunk, err = loadfile(scriptPath)
if not chunk then
    io.stderr:write("加载失败: ", tostring(err), "\n")
    os.exit(1)
end
local okLoad, errLoad = pcall(chunk)
if not okLoad then
    io.stderr:write("执行脚本失败: ", tostring(errLoad), "\n")
    os.exit(1)
end

local function callback(name, ...)
    if type(_G[name]) ~= "function" then return end
    local ok, message = pcall(_G[name], ...)
    if not ok or #lifecycleViolations > 0 then
        io.stderr:write(name, " failed: ", lifecycleViolations[1] or tostring(message), "\n")
        os.exit(1)
    end
end
local hasLifecycle = false
for _, name in ipairs({"OnInit", "OnEnable", "OnStart", "OnUpdate", "OnLevelUpdate", "OnDestroy"}) do
    if type(_G[name]) == "function" then hasLifecycle = true end
end
if not hasLifecycle then io.stderr:write("No lifecycle callbacks defined\n"); os.exit(1) end

lifecycle = true
callback("OnInit")
lifecycle = false
callback("OnEnable")
callback("OnStart")

local function frame(step)
    if not updateEnabled then return end
    if type(OnUpdate) == "function" then
        callback("OnUpdate", step)
        updateCalls = updateCalls + 1
    end
    if updateEnabled and not levelTimePaused then callback("OnLevelUpdate", step) end
end

local fired = {}
local function fireSignal(name, params)
    local cb = handlers[name]
    if not cb then
        io.stderr:write("未注册的服务器信号: ", tostring(name), "\n")
        os.exit(1)
    end
    local okS, eS = pcall(cb, name, params)
    if not okS then
        io.stderr:write("信号处理失败: ", tostring(eS), "\n")
        os.exit(1)
    end
    fired[#fired + 1] = name
end

local nextSig = 1
local function dispatchScheduled()
    local firedNow = false
    while not noSignal and extraAt[nextSig] and extraAt[nextSig].t <= simTime do
        local ev = extraAt[nextSig]
        fireSignal(ev.name or signalName or handlerOrder[1], ev.params)
        nextSig = nextSig + 1
        firedNow = true
    end
    return firedNow
end
local function nextFrameEnd()
    local finish = math.min(elapsed, simTime + 1 / 60)
    if elapsed - finish < 1e-12 then finish = elapsed end
    local event = not noSignal and extraAt[nextSig]
    if event and event.t <= elapsed and event.t <= finish + 1e-12 then finish = event.t end
    return finish
end

-- The startup frame precedes the primary signal and consumes part of elapsed.
local firstEnd = nextFrameEnd()
local started = updateEnabled
if started then frame(firstEnd) end
local sig = signalName or handlerOrder[1]
local primary = not noSignal and sig and (signalName or #extraAt == 0)
if primary then fireSignal(sig, primaryParams) end
local atStart = dispatchScheduled()
if started then simTime = firstEnd end
if elapsed == 0 and (not started or primary or atStart) then frame(0) end
while simTime < elapsed do
    dispatchScheduled()
    local finish = nextFrameEnd()
    frame(finish - simTime)
    simTime = finish
end
-- Flush work deferred by an endpoint signal without advancing the clock.
if dispatchScheduled() then frame(0) end

-- ---------- 导出 ----------
local function num(v)
    if type(v) ~= "number" or math.isnan(v) or math.isinf(v) then return "0" end
    return string.format("%.3f", v)
end
local function col(c)
    if type(c) ~= "table" or not c.__color then return "[255,255,255,255]" end
    return string.format("[%s,%s,%s,%s]", num(c.r), num(c.g), num(c.b), num(c.a))
end
local function esc(s)
    return (string.gsub(tostring(s), '[%z\1-\31\\"]', function(c)
        if c == '"' then return '\\"' end
        if c == '\\' then return '\\\\' end
        return string.format('\\u%04x', string.byte(c))
    end))
end

local cw, ch = game.GetUICanvasSize()
local out = { '{"canvas":[' .. cw .. "," .. ch .. '],"nodes":[' }
local first = true
local total, shown = 0, 0
local function walk(c, px, py, vis, sx, sy, rotation, parentW, parentH, pivotX, pivotY)
    local rad = math.rad(rotation)
    local cos, sin = math.cos(rad), math.sin(rad)
    local rotationSign = (sx < 0) ~= (sy < 0) and -1 or 1
    local w = c.sizeDeltaX + (c.anchorMaxX - c.anchorMinX) * parentW
    local h = c.sizeDeltaY + (c.anchorMaxY - c.anchorMinY) * parentH
    local dx = (c.anchoredPositionX + ((c.anchorMinX + c.anchorMaxX) / 2 - pivotX) * parentW) * sx
    local dy = (c.anchoredPositionY + ((c.anchorMinY + c.anchorMaxY) / 2 - pivotY) * parentH) * sy
    local x, y = px + dx * cos - dy * sin, py + dx * sin + dy * cos
    local rot = rotation + rotationSign * c.localRotationZ
    local nsx, nsy = sx * c.localScaleX, sy * c.localScaleY
    local v = vis and c.alive and c.visible and c.active
    if c ~= host then
        total = total + 1
        if v then shown = shown + 1 end
        local rec = {
            '"cls":"' .. c.__class .. '"',
            '"vis":' .. tostring(v and true or false),
            '"x":' .. num(x), '"y":' .. num(y),
            '"w":' .. num(w * nsx), '"h":' .. num(h * nsy),
            '"s":' .. num(nsy), '"rot":' .. num(rot),
            '"px":' .. num(c.pivotX), '"py":' .. num(c.pivotY),
        }
        if c.__class == "image" then
            rec[#rec + 1] = '"asset":' .. num(c.imageId)
            rec[#rec + 1] = '"radius":' .. num(c.previewRadius or 0)
            rec[#rec + 1] = '"color":' .. col(c.imageColor)
        elseif c.__class == "text" then
            rec[#rec + 1] = '"text":"' .. esc(c.text or "") .. '"'
            rec[#rec + 1] = '"sx":' .. num(nsx)
            rec[#rec + 1] = '"hAlign":"' .. esc(c.horizontalAlignment.Name or "Middle") .. '"'
            rec[#rec + 1] = '"vAlign":"' .. esc(c.verticalAlignment.Name or "Middle") .. '"'
            rec[#rec + 1] = '"bgColor":' .. col(c.bgColor)
            rec[#rec + 1] = '"fontSize":' .. num(c.fontSize or 0)
            rec[#rec + 1] = '"color":' .. col(c.fontColor)
            rec[#rec + 1] = '"outline":' .. tostring(c.enableOutline and true or false)
            rec[#rec + 1] = '"outlineColor":' .. col(c.outlineColor)
        else
            rec[#rec + 1] = '"color":' .. col(nil)
        end
        if not first then out[#out + 1] = "," end
        first = false
        out[#out + 1] = "{" .. table.concat(rec, ",") .. "}"
    end
    for _, child in ipairs(c.children) do
        walk(child, x, y, v, nsx, nsy, rot, w, h, c.pivotX, c.pivotY)
    end
end

for _, root in ipairs(roots) do walk(root, 0, 0, true, 1, 1, 0, cw, ch, 0, 0) end
out[#out + 1] = "]}"

local f = assert(io.open(outPath, "wb"))
f:write(table.concat(out))
f:close()

-- 销毁阶段守卫：销毁回调里若有引擎侧创建/销毁，这里会直接报错
lifecycle = true
callback("OnDestroy")
lifecycle = false

local parts = {}
for _, e in ipairs(audioLog) do
    if e.ev == "play" then
        parts[#parts + 1] = string.format("%.2fs play %d", e.t, e.id)
    else
        parts[#parts + 1] = string.format("%.2fs stop#%d", e.t, e.inst)
    end
end
for _, e in ipairs(signalLog) do
    parts[#parts + 1] = string.format("%.2fs send %s %s", e.t, e.name, e.params)
end

print(string.format(
    "导出 %s：宿主 %s %dx%d，控件 %d 个（可见 %d）；信号=%s，推进 %.2fs，OnUpdate %d 次，EnableUpdate=%s",
    outPath, hostName, hostW, hostH, total, shown,
    #fired > 0 and ("已发 " .. table.concat(fired, ", ")) or "未发", elapsed, updateCalls, tostring(updateEnabled)))
print("事件: " .. (#parts > 0 and table.concat(parts, " | ") or "无"))
