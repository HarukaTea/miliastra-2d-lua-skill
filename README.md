# 千星奇域 2D Lua 开发工具包

这套 Skill 用于在原神千星奇域的客户端 UI 上开发、预览和调试 2D 单人小游戏。

它也能单独用：检索、预览千星的 UI 图片、图标、音效、特效和 BGM。

日常开发流程：

1. 在本地工作区写代码。
2. 在本地做模拟预览。
3. 最后放进千星编辑器挂载试玩。

从哪开始看：

- **第一次上手**：照着[五分钟上手](QUICKSTART.md)跑一遍。内容是素材查询，加上自带「翻色棋」的本地预览。
- **按任务查资料**：看 [SKILL.md](SKILL.md)。里面有完整导航，覆盖关卡设计、编码、配色、图片转控件、Scratch 移植、排错与上架发布。

## 运行环境

Codex 和 Antigravity 可以共用同一个技能目录。

在 Windows x64 下，从游戏工程里这样调用：`& "<Skill绝对路径>\run.cmd" <工具> [参数]`。相对路径按当前目录解析。

### 依赖与常用命令

| 用途 | 需要什么 / 怎么用 |
|---|---|
| **基础依赖** | 本机要有 Python 3.10+。Lua 5.3.0 解释器已随包附带，不用单独装。素材/音效查询、GIA/日志解析、`inventory-sb3`、`audit-residue`、`perf-report` 只需要 Python 标准库。 |
| **图片相关** | 生成预览图、像素转换、风格采集需要装 Pillow。不想出图时，可以用 `verify --no-render` 做无图模拟。 |
| **图片转控件** | 规则网格像素画用 [`pixel2lua`](references/pixel-reconstruction.md)。[柔边插画拟合](references/mw-splat.md)随包附带 Windows x64 原生程序，另需安装 [`mw-splat` 的 Python 依赖](assets/mw-splat/requirements.txt)。 |
| **云端素材搜索与试听** | 用 `.\run.cmd ugc-search`，需要 Node.js 22+。 |
| **游戏脚本静态检查** | 用 `.\run.cmd check-lua 游戏.lua`。 |
| **改了技能工具或准备分发** | 运行 `.\run.cmd release-check`。 |

其他平台、怎么指定 Python 解释器、内置预览字体的说明，见[运行环境](assets/bin/README.md)。

## 资料来源与许可

### 官方离线文档

内置两份米哈游官方文档快照（2026-10-20 版）：

- [客户端 Lua API](references/lua-client-control-api.md)
- [客户端控件及脚本使用指南](references/client-control-script-guide.md)

编辑器更新后，如果字段或表现对不上，以对应版本的官方文档为准。

### 内置索引与样例

- 图片与音效索引：整理自游戏配置，并经过人工复核。
- 图标合集截图：用来核对外观。
- 包内另附：
  - 基础控件导入包（`[PACKAGE]LUA2D_UIBases.gia`）
  - 本地验证用的翻色棋样例
  - 拟合测试小样
- 相关游戏素材和字体的权利归各自权利人所有。

### 工具与经验沉淀

- 搭建、排错和上架清单整理自实战项目记录。
- 柔边插画拟合器 `mw_splat` 源自 [BillGoldenWater/mw_splat](https://github.com/BillGoldenWater/mw_splat)，遵循 [`MPL-2.0`](assets/mw-splat/MPL-2.0.txt) 许可。
- [云端素材搜索与预览](references/ugc-asset-search.md)（`ugc-asset-search`）源自 [ugc-asset-search-dsh-plugin](https://github.com/xiaomoL444/ugc-asset-search-dsh-plugin)。感谢沫沫！

### 开源许可

- 本社区项目主体采用 [MIT License](LICENSE) 分发。第三方组件的许可见各自的原项目或随附说明。
- 随包附带的 Lua 二进制，版权与许可说明见[运行环境 · 许可](assets/bin/README.md#许可)。
- `assets/mw-splat/` 保留 MPL-2.0 许可。
