# 客户端控件及脚本使用指南

# 一、客户端控件和客户端脚本的定义

*服务器控件：*7\.1版本更新前所有的界面控件都是服务器控件，受服务器节点图控制

*客户端控件：*不受服务器节点图控制，而是受到客户端脚本控制，客户端控件需要搭配客户端脚本使用

*客户端脚本：*可以通过脚本对客户端控件进行逻辑控制，需要搭配客户端控件使用，脚本调用的详细接口请参考\[客户端控件API文档\]

# 二、客户端控件的入口

## 1\.从客户端控件模板进入编辑

界面控件组管理\-界面控件组库\-客户端控件模板，点击【添加客户端控件】后可以选择添加所需的客户端控件并存为模板

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MWUwMTk4ZjYxYjgxZTdmZjdiYTQyMzViZjM4YTJlMWZfMTJlOTNhZWJhZDU1YmQzNjgzNDkyZGY5MTEzZTg0ZTRfSUQ6NzY4OTc5NTkyMjg4NDEwMzEyNl8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

## 2\.从客户端控件容器进入编辑

界面控件组管理\-界面布局\-点击【添加界面控件】\-添加并选中【客户端控件容器】\-画布设置\-前往编辑，可以在容器详情中添加并编辑客户端控件

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MzE5ZDFlMjBiODA2NTQwMWUzNGNjMzYyM2NiOWZkZTNfMjU1ODRkNTlhNjZhMWIyMTBkOWQ5NDhhZTJiODIyYjhfSUQ6NzY4OTc5NTkyMzA5MzgzNDY5N18xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

# 三、客户端控件使用方式

要让客户端控件能正常显示在主屏中，需要依托于*客户端控件容器*\(自身为服务器控件\)，所有的*客户端控件*都需要在*客户端控件容器*内进行创建

运行时，仅当客户端控件所处的客户端控件容器状态处于激活且可见时，客户端控件和脚本可正常生效

接下来将示例如何创建一个能够正常生效的客户端控件

## 1\.新增客户端控件容器

在界面控件组管理\-界面布局中，点击添加界面控件\-新增客户端控件容器

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MzU2N2RhZTc2MmI5ZWJlYTkzMThmNDg2N2YxNmFmNzlfMWU0NTZkNmJkNWQ0NDU1ZTJiYmI4YTM5MTg4YjcxMjZfSUQ6NzY4OTc5NTkyNTk0NTk3NzgxMl8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

## 2\.编辑客户端控件容器画布

选中客户端控件容器，可以通过编辑画布设置，来修改客户端控件容器中的客户端控件

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MDczYjE0NjlhZDY2ZDY3MjI3YjhhZGMzY2U5MzNkNDVfNjNhZDk4YTlmMmVlY2EzMGY5ZDRhMzA2MGVlYjA0YTNfSUQ6NzY4OTc5NTkyMTE4OTY1MzQ0NF8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

点击【前往编辑】后会打开客户端控件容器的详情界面，在此界面可以编辑客户端控件

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MzQxYzE0ZTVlNTk5N2VmNDFhNGQ4OTEzNWQ4MzdmODBfZjhiMTk3ZGEyZWQ2Zjg2MzZlYTMyMDI5ZmQ2ODEyODVfSUQ6NzY4OTc5NTkyMDc5OTY4MTQ2NV8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

## 3\.创建客户端控件

在客户端控件容器详情中，可以通过*添加控件*来添加所需的客户端控件

需注意，客户端控件所依赖的客户端容器控件必须处于开启状态，该客户端控件才可在运行时于主屏正常显示，客户端容器控件隐藏或关闭的情况下都会导致其中的客户端控件无法正常显示

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MjRhM2YwNjVjMGI5N2UzN2Q4ZmVmZDFlZWFhYjU0YzJfZDk1ZWExZmVhMmIzYmNkY2Y5NGVhODBmYWVjYTM2NzVfSUQ6NzY4OTc5NTkyMTgwMjEyMDE2NV8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

# 四、相关的界面控件资产

## 1\.服务器控件资产

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=NTE4MjFhMzU3MzI1MTM4YWMxNjlhNTI3NjgwMWNkZmVfOWI0OWU3MzUxY2U5N2RkNjU4ZjJiNDRmMTg4YTlkYTRfSUQ6NzY4OTc5NTkyMTgxODg4MDk2OV8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

*客户端控件容器*用于使*客户端控件*能在奇域关卡运行时正常显示，但其本身属于服务器控件

详见客户端控件容器

## 2\.客户端控件资产

客户端控件只有在*客户端控件容器*的画布设置，或*客户端控件模板*中才能添加

以下所提到的查询接口，可以在客户端控件API文档中找到更详细的介绍

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MmU0MDljZTI0OGEyYjg0Njg5NzNmOTJkZjdiNWIyMjVfOTQzMTA1OTQxMzU3NGE0OGM1MGE1ODNjYzA5YjY1ZDVfSUQ6NzY4OTc5NTkyNDQyMzM2MzU0MV8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

- **容器节点**

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=YWQzYTQ5NTlhY2E4YjhmZGJhMjQ0ZTIzNDEyODk0YThfMjI2YjNlZTYyZGViNzdjMDhlZTU4NjE4NmIwZDlmMTRfSUQ6NzY4OTc5NTkyMzMyNDUyMTQ0Ml8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

主要作为其他客户端控件的挂点

查询接口：可通过`ContainerControl`在API文档里查询关联脚本接口

- **文本框**

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=NTA1MWM3YjQ5MWQ0ODc1NTdjZjE0MzNmYjEzYTk1YzVfMTkxMTYwOGNjMGRlNjI5ZWUyYmE1M2Y0ZjlkNjQ0YzhfSUQ6NzY4OTc5NTkyMjQ1MjE4ODA5MV8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

基础功能与服务器文本框控件一致，但额外支持了手柄导航

查询接口：可通过`TextBoxControl`在API文档里查询关联脚本接口

- **文本视窗**

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MTNiMGU3NDQ5Nzk5YzRkODUwZmYyNjRhOTQ4ZDYzYjFfMjIyMTJmYzM5NzdkMTA5OTc0Mjk0ZjI4YTkzOTRkNzZfSUQ6NzY4OTc5NTkyNTYzNjQwMjE1Nl8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

在具有所有文本框控件功能的基础上，额外支持了文本框滚动

查询接口：可通过`TextWindowControl`在API文档里查询关联脚本接口

- **图片**

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MDA3OTBiNWYwZTEwNjIxYWZhNTIyYTIzMDA0Nzc5ZDJfYzI1ZTcwYjUyMWI4M2UwMDU5ZDBmYTQ4ZWQ2YjA2Y2RfSUQ6NzY4OTc5NTkyNjU3NTEwNzA0Ml8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

基础功能与服务器图片控件一致，额外支持了遮罩功能和手柄导航

查询接口：可通过`ImageControl`在API文档里查询关联脚本接口

- **界面动效**

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=ZTkxMjE4MWM1Y2U1YzBlYzljODg5YjNiMWM1NmUzMDBfYTZiN2U5N2RlMmQ5ZGJjOTZiYjBkNTljYTdlYjhhZmZfSUQ6NzY4OTc5NTkyMzA5Mzk5ODUzN18xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

基础功能与服务器界面动效控件一致，额外支持了手柄导航

查询接口：可通过`UIAnimationControl`在API文档里查询关联脚本接口

- **全屏界面动效**

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=ZjFmZmVmODY2Yzc0MWIwZjk2NWQzOTE4ZTZlMDkyMGJfZjQ4ZDk0NTVhNjBlMzlmM2I0MmU0NWQ2ZGEyYWRlMzFfSUQ6NzY4OTc5NTkyNTQ3NjE4MzAxOF8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

基础功能与服务器全屏界面动效控件一致，额外支持了手柄导航

查询接口：可通过`FullscreenUIAnimationControl`在API文档里查询关联脚本接口

- **预设按钮**

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=ZDE2NDRmZGUxZDE2MjdkMGE4MTA2ZDI2NTA5ZmRjNTlfZTExM2U2MzNhMGY2YmFjOTcwNzk3Yzk3ZDVjOGI0MGZfSUQ6NzY4OTc5NTkyNjY4OTE3MjQ1Nl8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

特殊的客户端交互按钮，可以配置四种状态的图标和显示文本

查询接口：可通过`PresetButton`在API文档里查询关联脚本接口

- **按键提示**

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=ZWU3NGYyNTBlMDk1MDE5OGRjOTc1NmFkYmZhMWVkZmFfM2FmNmY0MmRkMDlmYjNlZjczZGYwMmUzMzFkMmYwMjdfSUQ6NzY4OTc5NTkyMTgwMjEzNjU0OV8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

封装的提示信息控件，可配置PC、键鼠和手柄端的快捷键

查询接口：可通过`UIKeyHintControl`在API文档里查询关联脚本接口

- **光标检测区域**

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=YTU3NDdmYzY0ZjIxMWMzYjJjMWFjNGRhOTI5NjM3ZmFfNmQ2YjFkOGIwNjNjNjZmYmViM2Q0YjQ3YmI3NzA3MTJfSUQ6NzY4OTc5NTkyNDY2MjQyMjQ5MF8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

可以用于制作光标的事件检测

查询接口：可通过`CursorEventArea`在API文档里查询关联脚本接口

- **网格视窗**

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=YjA2ZGVlZDk2MWFjYjA1YTBhZmEyZTQ0N2UzNTYxMzVfZjk5MDliZGU2MDZhMDliYzY4YjlkZTc4NTI5ZjhjMzJfSUQ6NzY4OTc5NTkyNjU3NTA3NDI3NF8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

可以作为滚动列表使用，制作道具背包、商品列表等

查询接口：可通过`GridScrollerControl`在API文档里查询关联脚本接口

- **模板引用控件**

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=ZDQwZDdkNzhiZjA0NTVkYTg3M2JiNGM4ZGUyZjI4OTZfY2U1Nzc5Y2QyMDZlMWRhZWRiNzBiNWQ1N2MwZTdiOTJfSUQ6NzY4OTc5NTkyNzAyMzgzMjAyMl8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

可以引用其他模板，并提供预览

查询接口：可通过`ReferenceControl`在API文档里查询关联脚本接口

# 五、客户端控件关联功能

## 1\.客户端和服务器的通信规则

- *客户端脚本向服务器发送信号：*客户端脚本通过`ServerSignal:SendSignal()`方法向服务器发送信号，可以通过`ServerSignal`相关的方法为信号添加不同参数

- *服务器通过节点图向客户端脚本发送信号：*通过服务器节点【发送客户端脚本信号】可以向客户端脚本发送信号，客户端脚本通过 `script:RegisterServerSignalHandler(signalName: string, callback: fun(signalName: string, signalParams: any[]))` 方法监听服务器信号

- *发送信号延迟：*联机情况下，服务器发送信号的延迟最低为100ms

## 2\.客户端控件和客户端容器控件的联动规则

- *客户端控件的显示：*客户端控件挂载的客户端容器控件显示时，控件和脚本正常运行

- *客户端控件会销毁的情况：*客户端容器控件隐藏或销毁时，客户端控件销毁

## 3\.客户端控件断线重连的处理

- 玩家传送、断线重连时，所有的客户端控件都会被销毁然后回到初始状态，若需在传送后仍保留传送前的界面显示，需要奇匠自行处理界面恢复逻辑

## 4\.客户端按键事件响应规则

- 客户端按键事件按照控件的渲染顺序传递，层级和排序靠前的控件响应优先级更高

- 可以通过`AddKeyEventListener`接口处理按键的响应规则

## 5\.手柄导航

- 仅在当前界面存在已聚焦控件\(即手柄导航的框定位到对应控件\)的情况下，才能响应手柄导航事件的触发

- 当前界面若无已聚焦控件，所有的手柄导航事件无法正常触发和响应

### \(1\)容器节点手柄导航配置方法

- 启用隔离手柄导航的情况下，手柄按照距离最近控件导航时，内外相互不穿透

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=OGNiZjIxOGNiYjg4OWQ0MzA4MGU3YWEzZjZmMDgyMDJfYmEzODM4YTE1MjYwNGQyNGFjYzkyZGQ3OTUyZTAxNzBfSUQ6NzY4OTc5NTkyNDEwMDU4MjMzMl8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

### \(2\)脚本配置方法

- 仅靠控件无法进行完整的手柄导航配置，需要在脚本里处理适配的相关逻辑

- 需要在脚本中规定界面默认选中的控件，使用`SetControllerFocus`和`GetControllerFocus`接口

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=YzBmOTM2NjEyYmQxZjM2ZDk1MTNhOWI3M2Y3ZDliZmJfN2RhMzg1NDk0Y2IwOThiYjQ2OTljNTRlZWU3ZjAzMzNfSUQ6NzY4OTc5NTkyNTA3MzU5NTM4MF8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

## 6\.本地化功能

- 可以通过多语言文本管理\-脚本文本变量，管理脚本相关的多语言配置

- 已经配置的TextmapID，可以在脚本中通过`GetText`方法在API文档中查到

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=NjFlYWUzMTFlYjljY2RmMjg5OTljNjQyYzdkZGVmOTBfYmVhNTlmMmE1ODMyMzA3NDE2NDBiYzkyZWVjMjM4NTFfSUQ6NzY4OTc5NTkyNDc2NzI5NjQ5M18xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

## 7\.音频功能

- 可以通过`PlayAudio2D`在API文档中查询音频相关的接口

## 8\.日志功能

- 日志功能将用于查看客户端脚本运行期间的信息和报错内容

### \(1\)使用方法

- *开始调试：*在日志中勾选客户端脚本\-确认选择

- *调试显示：*运行过程中若脚本存在错误，可通过双击对应条目查看具体的错误信息

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MzhjMmRkMjhhNTgwOWU1ZmZmOGMzOTNkZGNkOGY1YjFfNWFmNjMzNTMyNGQ2Y2RiY2M5MjQ5M2JmYjQ5ZmEyZjdfSUQ6NzY4OTc5NTkyMTgwMjEwMzc4Ml8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

### \(2\)本地日志

- 如果运行时出现了*循环调用*等情况，可能导致进关加载变久或卡死，且正常日志无法报告此情况，此时可以通过本地日志查询具体的日志信息

- 本地日志的路径和客户端脚本的储存路径一致，文件名为ErrorLog\.txt\(本地日志仅在出现正常日志无法报告的错误时才会创建\)

# 六、客户端脚本的入口

千星沙箱\-客户端脚本资源管理器\-客户端脚本映射文件夹内

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=YjgzNzk2NWFiZGRiYmVkNWQ5Yjc1NmJmYjk2ZDg3MjFfZjM3OGY0MWQ3YzY5OTg2NjU4MmZlZTUzMmU5MmUzNjVfSUQ6NzY4OTc5NTkyMjE1OTM1Njg1OV8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=NWY5YzQ4MzM4YjU4N2UyY2ExNTRlZDlmY2QwOWY1YzVfNWQ0MWM0ZTU4Y2I2ZTc2NjBiYTgzMmZlY2E2MTliM2JfSUQ6NzY4OTc5NTkyMzg2OTc0ODIxMl8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

# 七、客户端脚本的使用方式

客户端脚本可以实现绝大多数2D玩法，以及界面的动态效果

接下来将示例如何创建一个可以正常运行的客户端脚本：

## 1\.使用脚本映射创建

通过编辑文件路径将客户端脚本与本地文件关联，保存并试玩时就能使对应文件的lua脚本正常运行

### \(1\)新建脚本映射

- 在任意客户端脚本文件夹内右键\-新建脚本映射

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MDE0ODNmNmMxMjE0ZDE3ZjQ4OGJkZGQ5OTdmNGU1NWNfZGM5M2EzNTNiYWQwM2JmNWY0MWQ1M2RiODhjZjlhOTJfSUQ6NzY4OTc5NTkyMjcyODk5NTgyMF8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

### \(2\)编辑脚本映射路径

- 脚本映射需要和本地文件关联，才能使本地文件中的脚本在试玩时正常运行

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=ODViYmY5OWJhYzYzZTc3YmUxYmMxMzc1ZmZhZDE2NTFfYjhkNThmOTBkODdiYTE3NWQxODllZjM0YzNmNmI0MTdfSUQ6NzY4OTc5NTkyNjE5MzM3NjIyNV8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

### \(3\)选择与脚本映射关联的本地文件

- 在打开的文件夹中选择需要与脚本映射关联的本地文件

- 成功关联的状态如下图所示

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=NTFiNTMxNDAwZWViNTRhNWUzMDFjMDVmYjcyOWYzZmNfNThiMjdmYmRjMmU3OWUwYmZhNjliZmE1ZTc1MDZlMmFfSUQ6NzY4OTc5NTkyMzg2OTY5OTAyM18xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

## 2\.使用客户端脚本创建

使用新建客户端脚本选项，可以在本地创建脚本文件的同时新建脚本映射，并将二者进行关联

### \(1\)新建客户端脚本

- 在任意客户端脚本文件夹内右键\-新建客户端脚本

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=OTg5NWJmMzNmYzc2NTYyNWUyM2U3MzYwZDdkZTVjNTlfNTYxMzdhZjY5ZmE3NmM5N2Y0MDcyMTFjZDY2MTRlMzJfSUQ6NzY4OTc5NTkyNjY1NDgxNTIxOV8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

### \(2\)创建客户端脚本和本地文件

- 在打开的文件夹中，编辑本地文件名称并保存，以此方法创建的脚本映射将与本地文件使用相同的命名

- 成功创建脚本和关联本地文件的状态如下图所示

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=NmQ0MDJkODMzNDBlZDM2ODAwOTk5ZDk3MTBiZDBhZjVfMGQzMjU1NjM0OTMzYTIxOTA3OTk1YWI0MTU1YmZjMjlfSUQ6NzY4OTc5NTkyMzA5ODA3ODE0MF8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

## 3\.将脚本与客户端控件关联

脚本需要与客户端控件关联才能正常生效

- 在任意客户端控件\-脚本页签中，点击添加脚本，为该控件挂载客户端脚本

- *脚本上传规则：*只有在千星沙箱里建立了映射的lua文件才会被打包上传，仅在本地创建文件但未建立映射的脚本，无法在运行时正常上传

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MTBlZTdlMjU3YzJmYzI4Yzk5ZWZiOTlmYzA2YWFlMTNfMmVjMzZkODVjYTFhMjU5MDQ0OTFjMzdhZGJlMjRiYjVfSUQ6NzY4OTc5NTkyMjM5NzY2MjE4MV8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

# 八、客户端脚本的使用规则

客户端脚本只能获取到客户端控件的模板索引，客户端脚本可以通过调用客户端控件的模板索引在运行时动态创建客户端控件，或修改对应控件中的内容

除客户端控件容器画布中的客户端控件以及客户端控件模板中的控件外，其他控件均为服务器控件，服务器控件的模板索引无法被客户端脚本调用

## 1\.如何在脚本中调用客户端控件

调用客户端控件要用到控件的控件模板索引，接下来将介绍控件模板索引的概念及如何调用控件模板索引

### \(1\)调用客户端控件的模板索引

- 编辑时，可以通过点击客户端控件查看对应的控件模板索引ID

- 可以通过`ControlPrefabIndex`在API文档中查询控件模板索引ID的相关接口并使用脚本调用

- *运行时：*客户端控件会生成运行时ID供脚本调用，可通过`controlId`在API文档中查询运行时ID的相关接口

    - *注意：*仅存为模板的客户端控件的*父节点*，支持通过接口`ClientUIBaseControl`被动态创建

    - *注意：*挂载在主屏中的客户端控件，以及存为模板的客户端控件的*子节点*，均不支持通过脚本接口动态创建

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=MDJjNjg1NTQxMDQyZjg5ZGQ0MzYyNmQ1YWNhY2Q3MzlfOGVmOGFjZDI4ODA0MzkyMmQ4OGUxYWNmZGNjMDJhNjBfSUQ6NzY4OTc5NTkyMzgyNzk1MjYyMF8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

### \(2\)调用脚本映射ID

- 可以通过脚本映射ID在脚本中调用其他脚本

- 可以通过`scriptMappingId`在API文档中查询脚本映射ID的相关接口

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=OWMxMTllMGI4YTAyY2Y3MWI1ZTMzODk5ZDkxMjRkNDFfZTMwMmUzYTA4ZDIwYjZiZDExYTBjZTBiNzdlYWMyNjRfSUQ6NzY4OTc5NTkyNDE0MjM2MTU2OV8xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

## 2\.客户端脚本变量

客户端脚本资源管理器\-右键任意客户端脚本\-编辑脚本变量，可以配置脚本中的变量内容

- *客户端控件ID：*编辑时需填写客户端控件对应的模板索引，运行时脚本可以通过变量拿到此模板索引对应的运行时ID

![Image](https://internal-api-drive-stream.feishu.cn/space/api/box/stream/download/authcode/?code=ZWM2NzI5OWUyYjdjMTQzYTBmMGZhOTI1NWVhNWQ2YjFfMjc0YjVlZGNmZWM4YTMyMTVkNGEyZmNmZDUzOWI0M2RfSUQ6NzY4OTc5NTkyNzMyOTk5OTg0N18xNzkyNTA5ODczOjE3OTI1OTYyNzNfVjM)

