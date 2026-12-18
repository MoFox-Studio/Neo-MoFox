# 启动探测与默认资源边界

`src/kernel/llm/model_client/provider_probe.py` 是给运行时调用的技术入口，不是新的聊天客户端或全供应商生命周期容器。现有 `ChatModelClient.create`、`LLMRequest`、流消费和聊天插件 API 不变。

## 职责与调用链

- Bot 在配置和日志就绪后调用 `src/app/runtime/llm_preflight.py` 的 `run_llm_preflight()`。该模块判断预检开关，通过 `preflight_llm_providers()` 并发调用单供应商入口，按配置顺序记录结果并更新界面。停机时仍由 Bot 等待活动任务退出后安排默认资源回收。
- `src/core/utils/llm_provider.py` 的 `preflight_provider()` 为单个供应商准备输入。需要模型条目时复用 `ModelConfig.get_model_set_by_name()`，沿用每个条目合并时取得的密钥。配置合并失败逐项返回未验证，全部失败也不改用供应商默认配置。
- `get_provider_probe(client_type, *, registry=None)` 按注册表中的能力声明选择策略。显式注入或替换的列表能力优先；有密钥时调用其 `list_models(..., first_page_only=True)`，不收集返回的模型，也不凭空补写 HTTP 状态码。
- 插件查询完整清单时，`llm_api.list_provider_models()` 直接委托 Core 的 `list_provider_models()`，不经过启动预检。后者先用 `get_model_lister(client_type)` 确认默认适配器支持清单，再获取密钥。持有自定义注册表的调用方可用 `ModelClientRegistry.list_models_for_model()` 按注入的客户端分发，详见[模型列表公共能力](./model_listing.md)。
- OpenAI、Responses 通过 SDK 获取原始 HTTP 响应，Anthropic 直接请求 `/models`。允许匿名检查的协议在空密钥时移除 `Authorization`，保留附加请求头、查询参数、环境代理策略、IPv4 设置和供应商超时上限。
- Gemini 按传输快照去重，每组用独占临时客户端请求一次 `GET /{version}/models?pageSize=1`。这里不调用 SDK 的列表分页器，也不借用生成池。
- Jev、Vertex AI 和无效 `client_type` 在请求前拒绝；已识别的 Bedrock 保留原有 legacy 测活路径，不代表它支持公共模型列表能力。

## 如何解读结果

内置测活只判断首个响应的 HTTP 状态，不解析 JSON、不跟随游标、不发送生成请求。只有 2xx 且临时资源成功关闭才记为 `available`，例如 `HTTP 204（非生成检查）`。这不保证指定模型可以生成或账户仍有配额。

所有非 2xx（包括 403、404、429 和 501）、配置错误、超时、协议异常和清理失败均记为 `unverified`，`groups=0`。普通错误逐项隔离，取消与系统控制异常继续传播。`probe_contract.py` 的 `unsupported` 字面值仅为类型兼容保留。

`ProviderProbeResult` 只携带安全说明、覆盖模型数、成功组数与条目或分组序号。App 按配置顺序追加供应商序号；日志不包含密钥、URL、模型清单或响应原文。完整清单查询会向调用方抛出错误，不能用测活结果替代。

## 资源所有权

`close_default_model_clients()` 只回收由内核惰性默认工厂拥有的资源，当前委托现有 `close_gemini_clients()`。它不创建默认实例、不遍历注入的 registry、不接管外部客户端；历史 OpenAI/Anthropic 缓存不因这个名字自动纳入回收。

Gemini 关闭仍为当前循环 idle-only。活动请求必须先完成响应关闭；超时不能以强关共享 client 代替。Bot 的正常/兜底回收都受现有共同截止时间约束，终端与信号在 finally 中独立恢复。

调用方显式创建的 Gemini client 应在原循环关闭；借用 transport 由调用方最终关闭。

## 客户端类型校验

请求分发和 `get_provider_probe()` 共用受支持的类型与别名映射。未知、空白、缺失或非字符串的 `client_type` 统一抛出 `LLMProviderUnavailableError`；不回退到 OpenAI 或通用 `/models` 探测。启动预检将该提供商标记为未验证，不读取或轮询其密钥，也不发出网络请求。已支持的类型和别名仍使用原有探测能力，Vertex AI 仍不受支持。请求策略若显式配置了其他候选模型，仍可按原策略尝试下一候选；这与换用其他协议发送同一个模型条目的请求不同。

工具续轮的来源目标匹配由注册表技术入口负责，通用执行器不导入 Gemini codec。目标仍精确绑定 `api_provider + 规范化端点/版本 + model_identifier`，不放宽签名来源锁。SDK 异常的安全日志标记由错误归一化层产生，执行器不猜第三方包名。

离线示例：[Core 单供应商预检](../../../examples/src/core/llm_provider_example.py)使用替身探测器；[App 批量预检](../../../examples/src/app/runtime/llm_preflight_example.py)演示按配置顺序汇总结果。两者均不读取真实配置或访问网络。
