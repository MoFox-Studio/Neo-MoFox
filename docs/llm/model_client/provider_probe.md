# 启动探测与默认资源边界

`src/kernel/llm/model_client/provider_probe.py` 是给运行时调用的技术入口，不是新的聊天客户端或全供应商生命周期容器。现有 `ChatModelClient.create`、`LLMRequest`、流消费和聊天插件 API 不变。

## 职责与调用链

- Bot 在配置和日志就绪后调用 `src/app/runtime/llm_preflight.py` 的 `run_llm_preflight()`。该模块判断预检开关，通过 `preflight_llm_providers()` 并发调用单供应商入口，按配置顺序记录结果并更新界面。停机时仍由 Bot 等待活动任务退出后安排默认资源回收。
- `src/kernel/llm/lister.py` 的 `preflight_provider()` 为单个供应商准备预检输入。它接收结构化供应商与模型配置协议，需要模型条目时调用配置对象的 `get_model_set_by_name()`，沿用每个条目合并时取得的密钥。配置合并失败逐项返回未验证，全部失败也不改用供应商默认配置。
- `get_provider_probe(client_type)` 与客户端分发只共用 `resolve_client_type()` 解析类型和别名。探测器直接选择协议的状态检查方法，不读取注册表中的客户端或调用模型清单接口。注入、替换或清空聊天客户端不会改变测活行为。
- 插件的 `llm_api.list_provider_models()` 接受 `APIProviderSection` 供应商配置节，并委托 Kernel 的 `src/kernel/llm/lister.py` 查询[完整模型清单](./model_listing.md)，不经过启动预检。Kernel 入口按客户端类型选择默认适配器，在读取凭据前拒绝不支持的类型，再通过供应商配置构造默认传输条目；清单查询严格校验每一页，失败时向调用方抛错。
- OpenAI、Responses 通过 SDK 获取原始 HTTP 响应，Anthropic 直接请求 `/models`。允许匿名检查的协议在空密钥时移除 `Authorization`，保留附加请求头、查询参数、环境代理策略、IPv4 设置和供应商超时上限。
- Gemini 按传输快照去重，每组用独占临时客户端请求一次 `GET /{version}/models?pageSize=1`。这里不调用 SDK 的列表分页器，也不借用生成池。
- Jev、Vertex AI 和无效 `client_type` 在请求前拒绝；已识别的 Bedrock 无论是否有密钥都走公共 HTTP 测活路径，不代表它支持公共模型列表能力。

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

离线示例：[Kernel 单供应商预检](../../../examples/src/kernel/llm/provider_example.py)使用替身探测器；[App 批量预检](../../../examples/src/app/runtime/llm_preflight_example.py)演示按配置顺序汇总结果。两者均不读取真实配置或访问网络。
