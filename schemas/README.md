# 桌面协议 Schema

| 协议 | v1 定义 | 版本标识 |
| --- | --- | --- |
| Event Protocol | [事件信封与载荷](events/v1/envelope.schema.json) | `schema_version: 1` |
| Desktop API | [HTTP 与 Tauri IPC 数据](desktop/v1/api.schema.json) | `/api/v1/` |
| Plugin UI API | [UI 清单与主题消息](plugin-ui/v1/manifest.schema.json) | `ui.api_version: 1`、`fc.plugin-ui.v1` |

依据 [ADR-02、ADR-04 和 ADR-05](../docs/tauri-vue-migration-adr.md)，各协议独立版本化。Registry Schema、后端 Plugin API（清单顶层 `api_version`）和 Plugin RPC API 各有自己的版本。新增可选字段前需验证旧消费者能够忽略该字段，且新消费者可以读取缺少该字段的旧数据。删除字段、改变类型或语义、增加必填字段等破坏性变更应新增 `v2/` 并更换 `$id`，保留 v1 供旧消费者使用。涉及 Registry 发布规则时，同时验证 0.2.0 和 0.3.0 客户端的安装兼容性，保留历史 Release 的不可变身份。

## 校验入口

- Event Schema 根节点校验信封，并根据已知事件类型校验载荷。新事件类型仍需遵守信封格式。Tauri `fc://bootstrap` 的数据使用 `#/$defs/BootstrapStatus`。
- Desktop API 从 `$defs` 选择对应响应、请求或 IPC 值。演示任务请求可省略请求体或传 `null`，成功响应与 `TaskCancelResponse` 同形。
- Plugin UI Schema 根节点校验 `plugin.json`。Level 1 的导航项和设置区块以 `id`、`label` 标识，具体设置字段保留为声明式 JSON 对象。Level 2 使用 `ui/` 下的相对入口，`media_capabilities` 使用字符串列表。宿主发送的主题消息使用 `#/$defs/ThemeSyncMessage`。
- 启用校验器的 `format` 检查以校验 UUID 与 RFC 3339 时间戳。任务记录和日志的时间字段沿用 Sidecar 当前输出的本地时间格式 `YYYY-MM-DD HH:mm:ss`。

## 跨语言同步

修改协议时，在同一变更中核对 Python 的响应与事件序列化、Rust 的 Serde 类型与字段命名，以及 [TypeScript 类型](../packages/contracts/src/index.ts) 的必填性、可空性和枚举值。可空字段可显式传 `null`，可选字段可以省略。Schema 描述线上格式，数字范围和字符串格式等约束由运行时校验或测试检查。

在项目根目录执行 `.venv/Scripts/python.exe -B -m unittest tests.test_protocol_schemas`，校验示例清单、Sidecar 响应和实际序列化的事件。Rust 消费端变更时应同步验证对应的 Serde 序列化和反序列化。

外部插件可安装固定版本的 `@fuckclassroom/contracts` 发布 tarball，并用 `import type` 引用。也可检出固定 Git tag，在 `packages/contracts` 中运行 `npm pack` 生成 tarball。打包前需安装 TypeScript 构建依赖，tarball 仅包含构建产物和包元数据，无运行时依赖。
