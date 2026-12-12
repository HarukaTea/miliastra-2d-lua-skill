# 工程辅助工具：Scratch 原稿清点、Lua 残留审计与性能采样

除了日常的 `verify` 本地预览和素材查询，`run.cmd` 还集成了三件轻量工具：

| 工具 | 用途 |
|---|---|
| `inventory-sb3` | 移植拆包：清点 Scratch 原稿 |
| `audit-residue` | 交稿前代码体检：扫 Lua 残留线索 |
| `performance_probe.lua` + `perf-report` | 长局帧耗/泄漏排查 |

三者都只依赖本机 Python 3.10+ 标准库，开箱即用。

---

## 1. Scratch 原稿清点（`inventory-sb3`）

用户丢给你一个现成的 Scratch 作品（`.sb3` 文件），想往千星奇域 Lua 移植时：

- **不用手动解压整个包**，去翻几百张零碎图片和混杂的 `project.json`；
- 直接用 `inventory-sb3` 只读清点角色结构与广播调用链。

```powershell
# 查看整个项目的角色列表，以及每个角色的造型数、音效数、顶层积木栈数和缺失文件
.\run.cmd inventory-sb3 原作.sb3

# 指定查看某个角色（或 Stage 舞台）的全部造型文件名、旋转中心坐标、音效与入口积木
.\run.cmd inventory-sb3 原作.sb3 --target "主角"

# 导出全项目所有角色的完整明细（适合写脚本批量比对移植完成度）
.\run.cmd inventory-sb3 原作.sb3 --full

# 按广播消息名（或 ID）追查所有“发送广播 / 广播并等待 / 接收到广播”积木落在哪个角色的哪一摞代码里
.\run.cmd inventory-sb3 原作.sb3 --broadcast "回合结束"
```

**看结果时留意两个细节：**
- **下标起点不同，换算时别差 1**：
  - 输出里造型列表的序号 `index` 从 `1` 开始（正好对齐 Lua 习惯）；
  - `saved_state.currentCostume` 保留了 Scratch 原始的下标，从 `0` 开始。
- **顶层积木栈里可能混着废草稿**：即原作者随手拖在画布角落、从没连上事件帽子的积木。
  - 移植时，顺着真会触发的事件入口和 `--broadcast` 广播链路理逻辑，最稳。
  - 动态拼接出来的广播名，会统计在 `unresolved_totals` 里，提醒你人工看一眼。

---

## 2. 交稿前 Lua 残留线索扫描（`audit-residue`）

多轮迭代改版之后，脚本里容易留下：

- 忘了删的调试开关；
- 只隐藏、没停掉的循环音；
- 再也没人调过的废弃局部函数。

交稿前可以跑一遍只读扫描：

```powershell
.\run.cmd audit-residue .\你的游戏.lua
```

它会输出文件字节数、SHA-256 哈希，并按行号列出几类值得人工扫一眼的线索：

| 线索类别 | 列出什么 |
|---|---|
| `debug_or_placeholder_name` | 名字里带 `debug`、`mock`、`placeholder`、`test_only`、`legacy` 等的疑似临时调试变量 |
| `hidden_allocation_review` | 调了 `SetVisible(false)` 的位置。提醒你核对：**只是隐藏了控件，背后的计时器、监听或对象池回收了没？** |
| `event_registration_review` / `loop_or_timer_review` / `native_creation_review` | 所有的事件注册、循环计时/播放音效、控件实例化位置。并在 `repeated_call_hints` 里标出文本一模一样的重复注册或播音调用 |
| `single_mention_local_function` | 全文只出现过一次名字（即定义完从未被调用）的 `local function` |

> **注意边界**：
> - 这是一个纯文本正则扫描器：不会自动删你一行代码，也没做完整 Lua AST 解析。
> - 被它点名的隐藏遮罩、备用池或防穿透层，完全可能是正常逻辑。
> - **删任何东西前，务必顺着入口确认它真的废弃了**；删完重跑 `.\run.cmd verify`。

---

## 3. 局内帧耗与资源增长采样（`performance_probe.lua` + `perf-report`）

适用场景：排查「玩久了越来越卡」，或对比优化前后的真实收益。

做法：用随附的轻量环形探针 [`assets/lua-mock/performance_probe.lua`](../assets/lua-mock/performance_probe.lua) 采样，再用 `perf-report` 汇总数据。

### 第一步：在测试版脚本里挂入探针（正式交付版记得拿掉常驻高频采样）

探针的特点：

- 本身是纯 Lua 表，不假定任何未知引擎接口；
- 由你传入工程可用的单调秒级时钟函数，以及本次测试的环境标签；
- 最多只留最近 **600 帧**耗时（环形覆盖，不涨内存）和 **128 次**同状态资源快照。

```lua
-- 把 assets/lua-mock/performance_probe.lua 里的 M 嵌进测试版脚本后：
local probe = Probe.new(getMonotonicSeconds, {
    artifact_sha256 = "填当前脚本的64位SHA256十六进制",
    evidence = "native_trial",          -- offline_mock / native_trial / published 三选一
    device = "PC-1080p",
    canvas = "1600x900",
    settings = "default",
    scenario = "play_3_rounds_revisit_menu",
    clock = "cumulative_dt",
    frame_metric = "host_dt_ms",        -- host_dt_ms / lua_cpu_ms / presented_frame_ms 三选一
})

-- 在真正到达四个关键里程碑时各打一次点（自动换算成相对起点的毫秒数）：
-- 'first_visible' / 'home_interactive' / 'resources_ready' / 'level_playable'
probe:mark("first_visible")

-- 在 OnUpdate(dt) 里记录单帧毫秒数：
probe:frame_ms(dt * 1000)

-- 每次回到同一个稳定状态（例如每次退回选关主菜单 'menu_idle'）时记录当前活跃资源数：
probe:snapshot("menu_idle", activeControlCount, activeListenerCount, #liveAudioIds)
```

测完一轮后，在非热路径调用 `probe:export()` 拿到结果表并转成 JSON 存盘。

### 第二步：用 `perf-report` 统计 P95 峰值与前后对比

```powershell
# 单独汇总一份采样的首屏里程碑、帧耗时均值 / P95 / 峰值，以及重复回到同一状态时的资源净增减
.\run.cmd perf-report .\after.json

# 跟优化前的基线同条件对比（若设备、画布、场景或指标口径不一致会自动拦截并返回 1）
.\run.cmd perf-report .\after.json --baseline .\before.json
```

重点看输出里的 `revisit_resource_deltas`：

- 例子：第一次进 `menu_idle` 是 120 个控件，玩三局再退回 `menu_idle` 变成了 360 个控件（`last_minus_first` 持续为正）。
- 这通常说明重开时漏回收了控件、监听或音效实例。

两点注意：

- 要区分首次进关的对象池正常预热，和真正的每局泄漏；
- 本地模拟里的 `host_dt_ms`，不能等同于《原神》客户端的真实渲染帧率。
