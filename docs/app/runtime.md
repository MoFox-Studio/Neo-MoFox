# Runtime 模块说明

本文档对应 src/app/runtime，描述 Bot 在 app 层的完整生命周期控制。

## 模块职责

- 负责系统初始化顺序编排（kernel -> core -> plugin）。
- 负责运行态事件循环、命令交互和信号处理。
- 负责关闭阶段的资源回收和优雅停机。

## 关键文件

- src/app/runtime/bot.py: 生命周期主协调器 Bot。
- src/app/runtime/llm_preflight.py: LLM 启动预检的开关、并发调度、日志和界面状态。
- src/app/runtime/command_parser.py: 交互命令读取与执行。
- src/app/runtime/console_ui.py: 控制台可视化输出与进度显示。
- src/app/runtime/signal_handler.py: SIGINT/SIGTERM 处理和强退策略。
- src/app/runtime/exceptions.py: Runtime 专用异常类型。

## 启动路径

1. main.py 确认启动协议与遥测选择。
2. main.py 创建 Bot 并调用 Bot.start()。
3. Bot.start() 顺序执行 initialize()、run()，最后进入 shutdown()。

## 初始化阶段

Bot.initialize() 采用单条进度链路，按阶段推进。

### 阶段 1：Kernel 初始化

- 配置系统：加载 core/model 配置。
- 日志系统：初始化 logger。
- LLM 预检：`run_llm_preflight()` 在开关关闭时直接显示“已跳过”，不再获取模型配置。启用时，`preflight_llm_providers()` 并发调用 Kernel 的单供应商预检入口，按配置顺序汇总安全诊断和覆盖计数。普通预检失败不阻断启动，取消继续传播。`llm_preflight_timeout` 是每组预算，配置为 `0` 时沿用历史值 `5` 秒。见[技术边界](../llm/model_client/provider_probe.md)和[离线示例](../../examples/src/app/runtime/llm_preflight_example.py)。
- 事件总线、任务管理器、调度器、WatchDog。
- 数据库与 schema 对齐。
- 向量数据库、JSON 存储初始化。
- 本地遥测、LLM 统计及云端遥测运行时准备。

`_initialize_kernel()` 只编排各资源的初始化方法。同步构造使用普通函数，
数据库连接等异步操作使用异步函数；每个方法说明其依赖和副作用。
调度器此时只用于注册任务，看门狗按配置启动以监控后续初始化。

### 阶段 2：Core 组件初始化

- `_initialize_media_manager()`：数据库就绪后显式准备媒体管理器。
- `_initialize_transport()`：初始化 MessageReceiver 与 SinkManager。
- 初始化 adapter/router/event/distribution 管理器。
- `_initialize_mcp_manager()`：准备 MCP 工具连接。
- `_initialize_http_server()`：在配置启用时启动 HTTPServer，供插件挂载路由。

### 阶段 3：插件发现与加载

- `_initialize_plugins()` 编排市场同步、发现、依赖安装和加载。
- 通过 PluginLoader.plan_plugins() 生成 load_order 与 manifests。
- 可选安装插件 Python 依赖（受 plugin_deps 配置控制）。
- 逐个插件加载，失败插件按容错策略继续后续加载。
- 全部加载后发布 ON_ALL_PLUGIN_LOADED 事件。
- `_validate_startup_contract()` 检查必需资源，记录已注册的定时任务。

重复调用已成功完成的 `initialize()` 会直接返回；关闭后的 Bot 不可复用。
此阶段仍可能建立外部连接或由插件事件启动适配器，不能视为完全无后台活动。

## 运行阶段

Bot.run() 的核心行为：

1. 检查初始化、运行和关闭状态，并验证必需资源。
2. `_start_runtime_services()` 依次启动调度器、媒体清理、日志清理、云端遥测发送循环。
3. `_publish_start_event()` 发布 ON_START。
4. `_install_signal_handler()` 注册信号处理器，`_create_command_parser()` 创建命令解析器。
5. `_run_command_loop()` 处理用户命令，遇到退出命令、关闭信号或取消时结束。

媒体启动方法要求调度器已运行。服务启动向外抛出异常时不发布 ON_START，
完整入口 `start()` 的 finally 执行关闭。日志清理和云端遥测启动失败沿用警告后继续的策略。
`run()` 退出时复位运行标记；信号处理器和命令解析器保留到 `shutdown()` 末尾，
保证关闭期间第二次 Ctrl+C 仍可强制退出。

## 关闭阶段

Bot.shutdown() 默认流程如下：

1. 设置停止标记，记录关闭开始遥测。
2. 发布 ON_STOP，停止 HTTP 入口；先停止看门狗防复活，再停止聊天流（使用 Bot 持有的 `_stream_loop_manager` 实例）。
3. 观察聊天任务：捕获 TaskManager 中仍登记的聊天 daemon 句柄（保留强引用），
   仅取消尚未 cancelling 的任务，等待所有任务完成。分别检查已完成任务的异常和未完成的超时任务。
   若该步骤失败，标记有 pending 任务。
4. 按逆序逐个卸载插件，每个插件独立处理超时及异常。
5. 移除日志、媒体清理任务，再停止调度器。
6. 关闭 MCP、云端遥测发送循环，取消并观察任务管理器持有的任务（仅取消尚未 cancelling 的任务，排除协调者和关闭步骤本身）。
   随后在 finally 中清理已退出的任务记录，并调用所持 TaskManager 的 `shutdown_process_pool(wait=False)`；记录清理失败也仍尝试关闭进程池。若任务管理器步骤失败，标记有 pending 任务。
7. 在所有 LLM 任务退出后回收内核默认模型资源。若有 pending 任务，跳过此步骤以保留可能被使用的模型池。
8. 关闭主数据库、向量库和 LLM 统计存储。若有 pending 任务，跳过这些步骤以保留依赖资源。
9. 记录关闭结果，解绑遥测订阅，关闭本地遥测存储。若有 pending 任务，跳过遥测存储关闭。
10. 在 finally 中，若前置步骤退出时任务管理器步骤尚未开始，则同步回收已持有的进程池；不新建管理器，也不追加任务取消。随后恢复 DNS 和默认线程池，关闭日志、命令解析器，最后恢复信号处理器（仅同步操作）。

`initialize()`、内核/Core/插件编排、`run()`、运行服务启动、`shutdown()` 和
`start()` 均有编号步骤注释；各资源函数的文档字符串说明依赖和释放职责。

`shutdown(timeout=30.0)` 的 timeout 表示**每个异步清理步骤**的等待上限，
包括每个插件，不代表整个关闭流程的总时限。内部步骤观察返回成功或失败，公开 `shutdown()` 仍返回 `None`。
每步由 TaskManager 创建受管任务，通过 `asyncio.wait(..., timeout=timeout)` 有界观察；
到期只请求一次取消，不无限等待该步骤的 finally。吞掉取消的步骤仍由强引用跟踪，
不会据此认定资源已经释放；事件循环中的同步阻塞代码仍无法被抢占。
一个步骤失败或超时后仍尝试独立清理，最后汇总固定阶段和错误类型为 `BotShutdownError`，
不拼接供应商或业务错误原文；出错时不会输出“关闭完成”。

全局资源在初始化调用前登记，以便释放初始化中途失败产生的资源；未尝试初始化的
数据库不会被关闭，关闭时不通过懒加载 getter 新建聊天流管理器。任务清理仅针对
TaskManager 持有的任务（排除当前关闭任务），不会遍历并取消宿主事件循环的所有任务。
线程池先恢复宿主引用；已知 owner 或清理步骤仍未退出时，保留本 Bot 自有池，
由既有完成回调在真实退出后以 `wait=False, cancel_futures=False` 温和关闭，不取消排队工作。
这不证明所有线程作业已排空，也不接管宿主之后新发出的 `to_thread()`。
Bot 统一管理其持有的 TaskManager 和进程池；`main.py` 只通过 `asyncio.run(main())` 调用
Bot 的完整生命周期，不在入口建立另一套进程池所有权上下文。未持有 TaskManager 时，
任务管理器关闭步骤直接返回，不通过 getter 新建实例。进程终止、必要时强杀、管理线程等待
和错误聚合仍封装在 TaskManager 内；所有等待共享有界预算，但不承诺整个解释器的硬退出时限。
任务异常或关闭步骤取消不跳过进程池回收；同时发生的清理错误作为附注和日志保留原错误，
无原错误时沿现有关闭步骤汇总为 `BotShutdownError`。初始化或运行失败后的清理错误不覆盖原始错误。

聊天任务停止策略：Bot 在 SLM.stop 前和 finally 中交接其既有精确 owner 身份，
补充 TaskManager 中仍登记的旧聊天句柄。SLM owner 继续由 SLM 独占取消权，Bot 只观察；
旧兼容聊天句柄仅在尚未 cancelling 时请求取消（避免二次取消打断清理）。
owner 等待使用不传播取消的观察，步骤预算由外层限制；没有 pending 时仍检查已退出任务的普通错误。
任务退出只证明不再运行，清理失败不宣称资源已成功回收。迟到任务的异常由完成回调取回，
随后释放 Bot 保存的强引用；不提供新的 StopSnapshot 公共接口。

资源保留策略：若 HTTP 停止、聊天来源、聊天任务或任务管理器步骤失败，或仍有已知 owner／关闭步骤未退出，
则保守跳过尚未开始的默认模型池、主数据库、向量库、LLM 统计和本地遥测的关闭。
主数据库、向量库和 LLM 统计的每个关闭入口前都重新检查 pending，不只在存储组入口检查一次。
前一存储步骤超时取消后若 finally 尚未退出，后续存储及本地遥测不得继续关闭。
这是保守契约，不表示已证明各存储间的真实依赖，也不回滚此前已经完成的关闭。
已退出（成功或普通异常）的存储步骤不因此新增永久 pending；没有其他既有保留条件时，
后续关闭仍可继续，普通失败仍汇总报告，每个实际执行的步骤保持独立 timeout。
即使其他独立步骤继续，不能把这些依赖资源的跳过报告为回收成功。

合并兼容边界：已创建的普通消息分发改由现有 TaskManager 登记，不新增 Receiver
准入协议；保持 dev 既有“清理所有受管任务”的行为，不区分同一共享 manager 内的宿主来源。
HTTPServer 成功返回、serve 退出或句柄被清空都不能证明请求/lifespan 已排空，持续消息来源
也可能在快照之后创建工作。完整 HTTP/持续入站退出协议属于独立 dev 生命周期事项，
本候选不能据此声称完整停机安全；放行前须按维护者确定的前置/残余风险边界处理。

外部取消关闭协程时仍会执行 finally 中的同步恢复，但尚未执行的异步清理步骤
不会继续。关闭请求具有幂等保护，重复调用直接返回，不表示重新尝试失败步骤。
`start()` 在已有启动异常时把关闭错误作为异常附注保留，避免覆盖最初的故障原因。


SignalHandler 策略：

- 第一次 Ctrl+C：请求优雅关闭。
- 3 秒内第二次 Ctrl+C：强制退出。

## 异常模型

- BotRuntimeError: runtime 基础异常。
- BotInitializationError: 初始化阶段失败。
- BotShutdownError: 关闭阶段失败。
- PluginLoadError: 插件加载失败。
- CommandExecutionError: 命令执行失败。

## 运行排障建议

- 初始化失败：优先查看日志输出中的阶段状态（配置、数据库、插件加载）。
- 插件依赖问题：检查 plugin_deps 配置及插件声明的 python_dependencies。
- 无法退出：检查 task_manager 活动任务是否持续新增。
- HTTP 路由不可用：确认 http_router.enable_http_router 和监听地址配置。
