# ScienceDirect 切换 DeepSeek Provider（2026-10-14）

## 结论先看

**配置切换已完成；旧历史的原生跨 Provider 续跑被 DeepSeek HTTP 400 拒绝。**
只发起一次新请求，接口返回 `reasoning_text` 必须回传，未重试；
无新答案、无新工具执行，不是额度失败，也不是强制收尾。
原始现场库保持不变，火山 Provider／凭据保留。

[本次公开执行现场](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-deepseek-continuation-v1/review-v1/0b260a57-3f3a-4405-9f29-6d7a1012dbfb.md)
· [原始结果](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-deepseek-continuation-v1/run/results.json)
· [新增请求错误](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-deepseek-continuation-v1/public-execution-audit.json)
· [字段存在性核查](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-deepseek-continuation-v1/migration-field-check.json)。

用户要求 Provider 改为 DeepSeek，模型继续使用 `deepseek-v4.1-flash`。
模型显示名不变，现有适配器在请求边界映射为官方 `deepseek-flash`；
[DeepSeek Responses 官方说明](https://api-docs.deepseek.com/guides/responses_api/)支持该模型和无状态历史输入。

## 实施范围

- 使用现有独立 `MY_AGENT_DEEPSEEK_API_KEY` 用户级凭据；不复用 Ark 密钥，不输出或保存密钥。
- 用户级 Provider／模型设为 deepseek／deepseek-v4.1-flash；火山 Provider 和凭据保留。
- 本题显式切 Provider，复制上一轮现场，从安全事件 3489 继续；原题、资料、原库均不改。
- 保持原 Agent 冻结版本，仅更新续跑器支持受控 Provider 切换。
- 总上限 200 轮（历史已完成 159 轮），追加时间上限 18000 秒，不强制收尾。
- 历史原生续接不预先承诺兼容：159 次历史工具调用中，156 次有已保存的思考字段，
  2552、2611、3192 三轮缺失。仅核查字段存在性，不展示正文、不补造字段、不关闭思考。
- 本次性质为跨 Provider 诊断续跑，不是独立 benchmark 分数。

## 准备与验证

续跑器增加 `--provider`，仅支持有已验证模型属性的 DeepSeek／Volcengine 组合；
复制状态、实际 Settings、模型输出预算与 manifest 同步，记录原 Provider。
16 项单元测试通过（28.98 秒）；Pyright 0 错误／0 警告；
初次 Ruff 报两个超长行，启动前仅折行修正后 Ruff 通过，源码哈希同步更新。
冻结 Agent 的 src 未改，缺失历史思考字段没有被恢复或伪造。

现场根目录：
`D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-deepseek-continuation-v1/`。
`plan.json` 保存来源与版本，`run/manifest.json` 保存实际配置和修改范围，
`run/cases/0b260a57-3f3a-4405-9f29-6d7a1012dbfb/events.db` 保存续接现场。

## 结果

实际复制状态和 manifest 均为 deepseek／deepseek-v4.1-flash；
默认用户级环境也已设为同一配置，使用独立 DeepSeek 凭据。
新增运行约 7.58 秒，只有一次模型请求：

```text
事件 3493：model.failed
HTTP 400 / invalid_request_error
The `reasoning_text` in the thinking mode must be passed back to the API.
category=invalid_request, retryable=false, attempts=1
事件 3494：run.failed
```

### 问题现象、原因与处理

| 项目 | 核验结果 |
| --- | --- |
| 问题是什么 | 接口拒绝导入旧原生工具调用历史，未开始继续解题 |
| 为什么出现 | DeepSeek 明确要求历史思考字段；旧历史 159 次工具调用有 3 次缺少已保存字段，仍原样保留。不能据接口通用错误反推供应商未保存的原始 SDK 对象 |
| 能否精确恢复 | 2552、2611、3192 对应完成记录没有正文，原日志对应思考增量也各为 0 字符；没有可据此恢复的已记录文本 |
| 如何处理 | 保持缺失、不填占位或虚构文本、不关闭思考、不删除部分历史以冒充无损；只验证一次，不重复同条件请求 |
| 原资料是否丢失 | 没有。原库哈希未变，下载文件和公开工具证据完整保留在原现场及新副本 |
| 是否证明 DeepSeek 本身不能运行本题 | 没有。这是旧原生历史续接的失败，不能推论新 DeepSeek 会话无法执行工具或解题 |
| 是否有新消耗用量 | 没有新的成功响应用量。结果文件的 input/output 仍为导入历史的累计数，不是这次新增用量；无法据此断言失败请求的计费 |

需要区分：**Provider 配置成功**、**旧历史迁移成功**、**原题答对**是三件事；
本次只有第一件完成，后二者没有完成。

### 后续选择

可考虑保留当前工作区证据，转入新的 DeepSeek 运行，并将旧公开工具记录作为可查阅资料，
不用带有缺失思考字段的原生 assistant/function_call 历史直接续接。
这属于文件证据续跑，不是无损原生迁移、也不是干净独立分数；需用户确认后执行。
本轮没有擅自启动新会话、重跑其它题或改标准答案，未提交／推送代码。
