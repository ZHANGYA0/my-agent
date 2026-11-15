# 全工作区代码提交核验（2026-11-09）

用户确认一起提交当前项目的全部代码改动，排除临时文件和测试数据。本次整理到独立分支
`codex/agent-runtime-improvements-20261109`，覆盖终端界面、模型目录、输出截断恢复、
浏览器接管、观测界面、Skills 和评测辅助代码。

## 已通过的检查

- `pytest tests --import-mode=importlib -q -x --tb=short --durations=10`：1596 passed，
  11 skipped，394.47 秒。跳过项由环境条件决定，没有把失败项改成无条件跳过。
- Phase 1 无凭据质量门禁：30/30 通过，无安全失败，无人工介入。
- 前端 Vitest：13 个文件、42 项测试通过。
- 前端 TypeScript 检查和正式构建通过，生成的 Web 静态资源一起提交。
- `npm audit --audit-level=high`：0 vulnerabilities。Vite 升至 8.3.6、Vitest 升至
  5.1.0，并更新了兼容范围内的间接依赖。
- `ruff check src scripts tests integrations examples` 通过。
- `pyright src`：176 个生产源码文件，0 errors，0 warnings。
- 提交内容没有包含本机配置中的实际凭据。架构测试的密钥检查也通过；脱敏用例的模拟
  字符串改为运行时拼接，保留原来的脱敏断言。
- 历史 v1 评测执行器保持原始字节哈希；Python 文件统一 LF，避免检出换行破坏此契约。

诊断脚本已适配新的 output_limit 响应：单次诊断不会把尚未完成的回答标为完成，仍保留
用量并排除私有思考。客户端协议测试验证 additive 兼容与最低可读版本，不再写死旧版本。

## 已知限制

完整 `pyright` 仍有 582 个诊断，全部位于已有实验评测脚本，生产源码检查通过。
全仓 `ruff format --check` 仍报告已有排版差异，未为了格式化改写冻结评测证据的源文件。
因此本记录不宣称 GitHub 全量 CI 全部通过，代码推送到独立分支供审阅。

## 排除内容

临时核验目录、数据库、截图和运行生成文件，Hermes 第三方源码参考副本、本机安装的
第三方 Skill 副本及其锁文件，以及大型 Terminal-Bench 逐例原始评测结果，均未提交。
这些文件保留在本地，没有删除。回归测试代码和项目自身需要的测试夹具属于代码，正常提交。

输出预算修复的真实 DeepSeek 接口实测和历史库只读重放结果见
[输出额度与自动续写核验](output-limit-recovery-2026-11-09.md)。该文档引用的 `tmp/`
文件仅供本机复验，不进入 Git 提交。
