# 文档总目录

本文件是 `docs` 目录的统一入口，用于快速导航到各层模块文档。

## 应用层（app）

- [app 总览](./app/README.md)
- [app 架构](./app/architecture.md)
- [app runtime](./app/runtime.md)
- [app plugin_system](./app/plugin_system.md)
- [app 命令手册](./app/command_reference.md)

## 领域层（core）

- [core 总览](./core/README.md)
- [core/components](./core/components/README.md)
- [core/config](./core/config/README.md)
- [core/managers](./core/managers/README.md)
- [core/models](./core/models/README.md)
- [core/prompt](./core/prompt/README.md)
- [core/transport](./core/transport/README.md)
- [core/utils](./core/utils/README.md)

## 内核层（kernel）

- [concurrency](./concurrency/README.md)
- [config](./config/README.md)
- [db](./db/README.md)
- [event](./event/README.md)
- [llm](./llm/README.md)
- [LLM 启动预检](./app/runtime.md)与[供应商探测](./llm/model_client/provider_probe.md)：App 批量调度、Core 单供应商配置准备和 Kernel 默认资源所有权。
- [LLM 模型列表公共能力](./llm/model_client/model_listing.md)：统一列表 API、适配器差异与测活边界。
- [logger](./logger/README.md)
- [scheduler](./scheduler/README.md)
- [storage](./storage/README.md)
- [vector_db](./vector_db/README.md)

## 其他文档

- [examples](./examples/)
- [guides](./guides/)
- [插件市场设计总览](./guides/plugin-market/README.md)

## 重构计划

- [启动循环重写：任务注册前置与显式初始化](./plan/startup-lifecycle-redesign.md)

## 建议维护规则

1. 新增模块文档时，先更新对应子目录 README，再更新本总目录。
2. 子目录入口建议统一命名为 README.md，降低跳转成本。
3. 对外公开的文档优先放在本目录可见路径下，避免深层隐藏。
