# 启动探测与默认资源边界

`src/kernel/llm/model_client/provider_probe.py` 是给运行时调用的技术入口，不是新的聊天客户端或全供应商生命周期容器。现有 `ChatModelClient.create`、`LLMRequest`、流消费和聊天插件 API 不变。

## 职责与调用链

- Bot 在配置和日志就绪后调用 `src/app/runtime/llm_preflight.py` 的 `run_llm_preflight()`。该模块判断预检开关，通过 `preflight_llm_providers()` 并发调用单供应商入口，按配置顺序记录结果并更新界面。停机时仍由 Bot 等待活动任务退出后安排默认资源回收。
- `src/core/managers/llm_provider.py` 的 `preflight_provider()` 为单个供应商准备输入。需要模型条目时复用 `ModelConfig.get_model_set_by_name()`，沿用每个条目合并时取得的密钥。配置合并失败逐项返回未验证，全部失败也不改用供应商默认配置。
- `get_provider_probe(client_type)` 选择测活能力；探测器只接收技术条目，不读取 Core 或 App 配置。OpenAI、Responses、Anthropic 与 Gemini 的测活复用相应的模型列表实现。
- 插件查询完整清单时，`llm_api.list_provider_models()` 直接委托 Core 的 `list_provider_models()`，不经过启动预检。后者先用 `get_model_lister(client_type)` 确认默认适配器支持清单，再获取密钥。持有自定义注册表的调用方可用 `ModelClientRegistry.list_models_for_model()` 按注入的客户端分发，详见[模型列表公共能力](./model_listing.md)。
- 测活只检查首个响应，不收集或报告完整模型清单，也不发送生成请求。Gemini 使用官方 `google-genai` SDK 并设置 `page_size=1`；探测使用独占临时资源，不借用生成池。OpenAI 与 Anthropic 的 HTTP 状态仍可作为端点可达性信息，例如 403 说明收到服务端响应，但不证明认证、生成权限或配额可用。
- Jev、Vertex AI 和无效 `client_type` 在请求前拒绝；已识别的 Bedrock 保留原有 legacy 测活路径，不代表它支持公共模型列表能力。

轻量共享契约 `probe_contract.py` 不依赖 adapter，`provider_probe.py` 重导出同一类型。探测结果 `ProviderProbeResult` 仅含状态 `available/unverified/unsupported`、安全说明、模型覆盖数量、分组数量和条目／组序号；App 的 `preflight_llm_providers()` 按配置顺序追加供应商序号，便于定位而不输出敏感名称。不返回 SDK、池、lease、凭据、URL、模型清单或响应原文。`available` 仅说明该非生成探测完成，不保证模型生成、认证配额或计费可用。

列表入口不静默降级到其他协议，缺少列表能力时会明确报告不支持；HTTP/SDK 错误不会被伪装成空清单。启动测活对普通错误按既有条目隔离规则处理，取消继续传播。

## 资源所有权

`close_default_model_clients()` 只回收由内核惰性默认工厂拥有的资源，当前委托现有 `close_gemini_clients()`。它不创建默认实例、不遍历注入的 registry、不接管外部客户端；历史 OpenAI/Anthropic 缓存不因这个名字自动纳入回收。

Gemini 关闭仍为当前循环 idle-only。活动请求必须先完成响应关闭；超时不能以强关共享 client 代替。Bot 的正常/兜底回收都受现有共同截止时间约束，终端与信号在 finally 中独立恢复。

调用方显式创建的 Gemini client 应在原循环关闭；借用 transport 由调用方最终关闭。

## 客户端类型校验

请求分发和 `get_provider_probe()` 共用受支持的类型与别名映射。未知、空白、缺失或非字符串的 `client_type` 统一抛出 `LLMProviderUnavailableError`；不回退到 OpenAI 或通用 `/models` 探测。启动预检将该提供商标记为未验证，不读取或轮询其密钥，也不发出网络请求。已支持的类型和别名仍使用原有探测能力，Vertex AI 仍不受支持。请求策略若显式配置了其他候选模型，仍可按原策略尝试下一候选；这与换用其他协议发送同一个模型条目的请求不同。

工具续轮的来源目标匹配由注册表技术入口负责，通用执行器不导入 Gemini codec。目标仍精确绑定 `api_provider + 规范化端点/版本 + model_identifier`，不放宽签名来源锁。SDK 异常的安全日志标记由错误归一化层产生，执行器不猜第三方包名。

离线示例：[Core 单供应商预检](../../../examples/src/core/llm_provider_example.py)使用替身探测器；[App 批量预检](../../../examples/src/app/runtime/llm_preflight_example.py)演示按配置顺序汇总结果。两者均不读取真实配置或访问网络。
