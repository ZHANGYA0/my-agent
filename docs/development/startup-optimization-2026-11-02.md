# 启动优化与当前历史库实测

日期：2026-11-02。已实现历史投影增量同步和依赖按需加载。

## 实测结果

使用当前共享历史数据库的一致性快照：**17,874 条事件、182 个 Run**，待同步事件为 0。
修改前冻结的是当时完整工作区源码，包含已有的本地修改。两组使用同一份快照、用户模型配置、
依赖环境和实际 PATH 入口对应的 Python 3.12，分别启动三个全新进程。

| 阶段（三轮中位数） | 修改前 | 修改后 |
| --- | ---: | ---: |
| 界面可用 | 47.457 秒 | 4.639 秒 |
| 整个验证进程，包含进程创建与退出 | 48.449 秒 | 5.095 秒 |
| CLI 模块加载 | 19.593 秒 | 1.036 秒 |
| 服务初始化 | 27.207 秒 | 1.557 秒 |
| 其中：历史投影追赶 | 25.658 秒 | 0.010 秒 |
| 逐事件 `apply()` 调用次数 | 17,874 | 0 |

界面可用中位数缩短约 **90.2%**，约为原来的 **1/10**。

| 轮次 | 修改前界面可用 | 修改后界面可用 |
| --- | ---: | ---: |
| 1 | 50.546 秒 | 7.945 秒 |
| 2 | 47.457 秒 | 4.639 秒 |
| 3 | 38.501 秒 | 4.373 秒 |

“界面可用”从子进程加载应用入口之前开始计时，截止到欢迎文字、实际模型和输入区首次完成渲染；
此列不包含解释器启动和验证脚本自身的标准库加载。验证进程总耗时包含这些开销和退出清理。
服务初始化与历史追赶为包含关系，不能重复相加。

计时通过真实 CLI 初始化路径，使用 pipe input 与 DummyOutput 获取稳定的渲染完成信号，显示后
输入 `/exit`。计时期间停止其他本次测试。随后另用 Windows 原生 PTY 启动实际 PATH 中的
`my-agent.exe`，确认全屏欢迎界面、模型、底部输入区与退出恢复正常。
实际入口 `my-agent --help` 另测约 1.98 秒，退出码 0。

## 已完成的改动

- SQL 端关联事实与每个 Run 的投影游标，只返回尚未同步的事件；正常无增量时仅执行一次查询。
- 保留原有 `apply()` 的顺序检查、缺口拒绝、幂等与事务语义，以及显式全量重建入口。
- 包级公开导出改为按需加载并缓存；CLI 帮助与配置解析不加载完整应用。
- 模型默认值、能力上限与 SDK 实现分离；按所选 Provider 加载 adapter。
- SDK 和 HTTP client 延后到首次实际使用，创建后复用；线程安全地初始化，保留注入 client、重试选项和 API capture。
- Word、Excel、PowerPoint、PDF 解析库在对应文件操作时导入；音视频工具首次使用才初始化 Ark。

启动时已不加载 OpenAI、Anthropic、Ark Runtime 和上述文档解析库。**首次模型调用或首次处理某类
文档会承担一次对应库的加载成本，后续在同一进程中复用。**

## 验证

- 单元与集成全量回归：1409 passed、8 skipped；3 个旧测试夹具失败。旧夹具分别依赖固定 Schema
  版本 21（当前声明为 22）、跳过构造器初始化，以及隐含的缓冲流模式。
- 修正夹具：版本断言核对 `CURRENT_EVENT_SCHEMA_VERSION`；模型参数测试使用真实的轻量构造器；
  缓冲流测试明确启用 `transactional_stream=True`。生产事件版本、默认流模式和重试策略保持原值。
- 包含上述失败项、事件存储契约、增量同步和首次 SDK 请求的最终定向复测：**29 passed、2 skipped**。
- 验证覆盖部分落后、新 Run、缺失游标、幂等、缺口拒绝、单查询无增量、并发 client 初始化、模型别名、
  请求记录及关闭生命周期。首次 SDK 请求使用 HTTP MockTransport；实际启动无需发送模型请求。
- 相关源码 Pyright：0 errors、0 warnings；相关文件 Ruff 与差异空白检查通过。
- 快照中事实、Run、消息、工具、审批、游标、产物和产物引用共 **8 张表**，启动前后逐行 SHA-256
  校验完全一致；原共享数据库事件数仍为 17,874。

## 依据与原始记录

- 架构决定：[ADR](../architecture/adr-startup-loading-and-projection-catchup.md)
- `tmp/startup-optimization-20261102/measure.py`
- `tmp/startup-optimization-20261102/database-metadata.json`
- `tmp/startup-optimization-20261102/before-timings.json`
- `tmp/startup-optimization-20261102/after-timings.json`
- `tmp/startup-optimization-20261102/summary.json`
- `tmp/startup-optimization-20261102/history-digests-before-final-run.json`
