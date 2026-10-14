# Exa：完整保存与上下文展示分离

## 问题现象

World Bank 的 Exa 抽取共 573991 字符，旧 `exa_contents` 在交给保存层前先切成最多
100000 字符。统一结果管理再将这一段分页展示。模型需要两种续读入口，容易把本地
显示结束当作来源结束；`offset_chars` 还会重新请求 Exa，不能保证读取同一份快照。

## 原因

获取/保存预算与模型输入预算混在一起。旧代码另外主动请求最多 1000000 字符，
网络响应上限为 8 MiB。这些都不是模型上下文窗口的限制。

## 最终方案

- 使用官方支持的 `text: true`，不主动传 `maxCharacters`。
- 移除保存前的 100000 字符切段及模型可见的 `offset_chars` 参数。
  旧参数明确拒绝，不能悄悄忽略后重新请求。
- 抽取正文全部交给统一结果管理；长结果完整保存一次，只对模型展示内容分页。
  使用同一个 `ref` 读取或检索，不再为续读重新访问 Exa。
- 单次解码后响应保留 64 MiB 异常兜底；超限明确失败，不返回假成功的半份结果。
  时间、网络权限、审批、上下文展示预算保持不变。其他工具的独立限制本轮未修改。
- `truncated` / `has_more` / `next_cursor` 只表示本地展示分页。
  提示明确其不是来源/API 分页，续读参数是 `cursor=next_cursor`。
- `total_characters` 只统计实际收到的抽取内容；`source_coverage=unverified`，
  `extraction_limit_characters=null`，`extraction_may_be_truncated=true`。
  后一个字段表示服务仍可能省略内容，不代表本地截断，也不声称服务无限制。
- 保存失败仍沿用已有失败捕获提示，不伪造可恢复引用，不要求重跑原动作。

## 实施中实际失败与校正

不能仅靠模拟测试宣称服务接受宽泛参数：

1. 最初尝试 `maxCharacters=100000000`，真实请求 HTTP 400；独立读取的安全校验片段
   显示 `<=6000000 at "text.maxCharacters"`。
2. 改为 6000000 后仍 HTTP 400；业务校验明确返回
   `text.maxCharacters must be an integer between 1 and 1000000.`。
   两层校验不一致，因此不能把第一层范围当成已验证可用的服务能力。
3. 最终改用 `text: true`，同一官方文档 URL 请求成功。
   删除请求字段不等于绕过服务自身的默认抽取量或限制。

官方技能 build-with-exa 和 contents 参考用于核对已知 URL 的请求格式；没有添加
未验证的大参数、摘要服务、重新抓取分页或额外模型审核步骤。
参考：[Exa Contents 官方文档](https://exa.ai/docs/contents/quickstart)。

## 验证现场

模型调用为 0，未提供 GAIA 标准答案，未修改已有评分。

- 新测试在修复前 3 项失败：仍暴露旧 offset、9 MiB 响应被拒绝、资源上限过小。
  修复后测试扩展至 6 项，包括边界恰好通过/超 1 字节失败、短响应也不声称来源完整。
- 合成 120 万字符的中文/emoji 长正文完整保存，保存内容与收到内容逐字一致。
  使用实际结果搜索/读取工具找到末尾标记，外部请求计数仍为 1；每次模型输出满足预算。
- 9 MiB 有效响应完整接收，末尾保留；不再触发旧 8 MiB 限制。
- 相关测试 42 项通过，记录：
  `workspace/public-benchmarks/gaia/20261012-exa-full-capture-related-v3.xml`。
- 真实官方文档请求成功：
  `workspace/public-benchmarks/gaia/20261012-exa-full-capture-live-v3/result.json`。
- World Bank 原 URL 真实抽取成功：573991 字符全部保存，模型预览 2317 字节。
  收到正文与恢复正文 SHA-256 一致，外部请求 1 次。API 头部为 1 页/2660 条，
  保存正文可解析出全部 2660 条。
  现场：`workspace/public-benchmarks/gaia/20261012-exa-full-capture-worldbank-v1/`，
  `preview.json` 为模型预览，`extraction.json` 为本地恢复结果，`result.json` 为统计。
  这仅证明本次 API 返回记录已保存，不证明所有历史版本、国家样本或业务结论无误。

## 回归与剩余边界

全量回归执行记录：
`workspace/public-benchmarks/gaia/20261012-exa-full-capture-regression-v3.xml`。
最终全量 **729 通过、9 跳过，186.34 秒**；此前两次因参数方案更换主动中止，不计为通过。
Ruff 通过，Pyright 0 错误/0 警告；最后单独复测 Exa 相关 12 项也通过。

Exa 仍可能缓存或省略来源内容；不保证图片、PDF 布局或网站原始响应完整。
单次超大 JSON 仍需解析和保存内存，64 MiB 是异常保护而非无限读取承诺。
本轮不重跑 GAIA，不改变得分，不修改系统提示词，不提交或推送代码。
