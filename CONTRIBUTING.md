# 贡献指南

## 开发环境

```powershell
uv sync --extra dev
uv run pytest
```

提交改动前运行 Ruff、Pyright 和全部测试。Python 最低版本为 3.12，开发推荐 3.13；不要使用只有
3.13 才支持的语法。

## 修改原则

1. 先确定改动属于哪个模块，避免在 `AgentLoop` 中堆 Provider 或工具特例。
2. 跨模块通过 Protocol 和领域对象通信。
3. 具体框架只进入 adapter 或 `apps`。
4. 新行为先增加事件语义或测试，再修改 reducer。
5. 文档必须明确“已实现”和“目标”，避免接口存在就被描述为能力完成。

## 架构决策

影响公共协议、事件格式、依赖方向、安全默认值或数据所有权的改动，应新增 ADR 文档，说明背景、
选择、替代方案、后果和回滚方式。

## 测试

Bug 修复必须包含能在修复前失败的回归测试。Provider 和 Storage adapter 必须遵守契约测试；权限和
Sandbox 改动必须包含越界/拒绝测试。
