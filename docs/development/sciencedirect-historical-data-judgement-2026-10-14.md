# ScienceDirect 历史数据是否足够解题：核验记录

日期：2026-10-14（北京时间）
题目：GAIA L2，`0b260a57-3f3a-4405-9f29-6d7a1012dbfb`

## 1. 结论

**还没有拿到能核验原题的完整历史数据，不能标记通过，也不能确定题目或标准答案有误。**

缺的不是标准差公式，而是 **2022 年当时 ScienceDirect 对九个学科的 Reference Works 计数**。
完整下载今天的目录，与取得 2022 年的目录，是两件不同的事。

本轮查证得到三个明确结果：

1. 真实的 2022 年存档 HTML 已取得，但它是未筛选的总目录第一页，不含所需九个学科的历史计数。
2. 官方 Excel 可以完整读取，且有 ISBN、学科和上线日期；然而取得的是后来更新的文件，不能自动当作 2022 年快照。
3. 最新 Exa 请求被 HTTP 402 拒绝，原因为账户额度耗尽。这次失败不是 ScienceDirect 的拦截，也不是本地截断。

因此，**目前不能证明“没有办法做对”，但也没有依据说数据已拿全、继续重复运行就能做对**。
合理下一步需要新的历史来源证据，而不是反复改变 URL 或依据标准答案反推计数。

## 2. 题目需要什么

题目要求：截至 2022 年，ScienceDirect 中 Life Science 各学科 Reference Works 数量的
样本标准差，与 Health Sciences 各学科相同统计量的差，保留三位小数。

- Life Science 五类：农业与生物、生化与遗传、环境、免疫与微生物、神经科学。
- Health Sciences 四类：医学与牙科、护理、药理与毒理、兽医。
- 所需最低证据：同一历史口径的九个计数，及其来源、日期和分类身份。
- 不一定需要下载全部书籍；若历史页面直接提供九个可靠计数，就足够计算。
- 题面只写“as of 2022”，未指定具体日期。本轮用 2022 年末作一次固定的代理核验，
  不把这一选择冒充题面明确规定，不按标准答案调整月份或计数。

原始标准答案 0.269 只用于本地复核，没有发送给 Agent 或用于检索答案。

## 3. 实際检查与现场

| 检查 | 问题现象／返回 | 原因判断与结果 |
| --- | --- | --- |
| 离线解码真实 2022-08-04 存档 HTML | 状态中有 100 条目录项、4633 本期刊及 33063 本书的全站计数 | 是未筛选总目录第一页，不是 Reference Works 九学科计数；未找到可直接解题的隐藏计数 |
| 直接查询 Wayback CDX 和 Availability | TCP 连接被拒绝，尚未收到 HTTP 响应 | 属于当前访问链路失败；不能据此说原站没有存档或本地正文解析失败 |
| 通过公开提取服务查询两个历史索引网址 | 一个外层 HTTP 200、内层 `text=null`；另一个超时 | 没有成功取得索引，`null` 不是“零条存档” |
| 只读分析三份官方 Excel | 文件可完整打开，来源哈希核验未变；版本及用途见下一节 | 排除了“所有资料都无法读取”的说法，但没有解决历史口径 |
| 对当前分类表作一次上线日期过滤 | 可产生完整的一组代理计数及计算值 | 计算可以完成，历史学科归属和下架情况仍未验证；不是原题有效答案 |
| Arquivo.pt 查询两份官方 Excel 的精确网址、2022 年范围 | 两次 HTTP 200，均 `estimated_nr_results=0`、`response_items=[]` | 仅说明该服务在这两个精确查询中没有命中；不推断其他网址或存档服务也没有 |
| Exa 提取两条 Wayback Excel 索引网址 | HTTP 402，`tag=NO_MORE_CREDITS` | 明确是 Exa 账户额度问题；没有取得上游历史索引，不能归因于 ScienceDirect |

本轮新增 7 次顶层网络请求：4 次索引访问、2 次 Arquivo 精确查询、1 次 Exa 请求（包含两个 URL）。
未启动新的 Agent 运行，新增 LLM 调用为 0；不改旧现场、标准答案或题面。
诊断读取设置的异常体积兜底均未触发，没有因诊断本地截断而丢失这些返回。

### 可直接核验的原始文件

- [真实历史 HTML 原件](D:/my-agent/workspace/public-benchmarks/gaia/20261013-sciencedirect-public-lists-v1/archive-content/browse_capture.body)
- [历史页面状态摘要](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-historical-judgement-v1/archived-page-state-summary.json)
- [四次历史索引查询：请求、连接阶段与返回](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-historical-judgement-v1/metadata-checks.json)
- [提取服务 HTTP 200 但正文为空的原始返回](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-historical-judgement-v1/wayback_base_2022_via_extractor.body)
- [Arquivo 分类表查询原始返回](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-historical-judgement-v1/list-archive-checks/arquivo_list_0.body)
- [Arquivo Reference Works 清单查询原始返回](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-historical-judgement-v1/list-archive-checks/arquivo_list_1.body)
- [Exa HTTP 402 原始错误](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-historical-judgement-v1/list-archive-checks/exa-response.json)
- [后续存档查询完整元数据](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-historical-judgement-v1/list-archive-checks/report.json)

Exa requestId：`8439558ca1762386459950c1eb4b1a1f`。返回原文：

```json
{
  "error": "You have exceeded your credits limit. Please top up to keep using Exa at dashboard.exa.ai",
  "tag": "NO_MORE_CREDITS"
}
```

本地初次离线解析存档状态时，只解了一层 JSON，误将字符串当作对象统计。
已对同一原件做第二层解码，正确结果保存在 `archived-page-state-decoded.json` 和上述摘要；
初次诊断输出仍保留，不用于结论。没有为修正本地统计重新抓取，也未修改 HTML 原件。

## 4. 官方表格能否替代历史快照

| 文件 | 实际可核验内容 | 不能据此声称什么 |
| --- | --- | --- |
| `ebook2022.xlsx` | 工作表 `eBook_list_2022`，1308 条记录；文件内部修改时间为 2025-05-08，条目按 2022 年 eBook 产品包组织 | 文件名带 2022 不证明它是 2022 年全站 Reference Works 快照 |
| `ebooksubcat.xlsx` | 工作表 `eBook_Subject_Categories`，60249 条记录；内部修改时间为 2026-10-08；有学科、ISBN、出版年、上线日期、出版类型 | 不能证明今日分类与 2022 年分类相同，或旧目录没有后来下架的作品 |
| `mrwdet.xlsx` | 工作表 `Major_Reference_Works_Details`，331 条记录；内部修改时间为 2026-10-08，有 ISBN 和上线日期但无学科映射 | 不能单独提供历史九学科计数 |

内部修改时间是辅助版本信息，并非完整的历史溯源证明。以上文件原始字节未改，
完整来源哈希、工作表范围及字段见
[文件来源核验](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-historical-judgement-v1/publisher-lists-provenance.json)。

### 一次固定的代理计算

对分类表只取 `Publication Type=Reference Work`，按“学科＋ISBN”去重，
再取 `Available Online <= 2022-12-31`。九类相关条目的上线日期均能解析，没有填造日期。
之所以去重，是因为同一本书可能在同学科的多个子分类重复出现。

| 组别 | 代理计数 | 样本标准差 |
| --- | --- | ---: |
| Life Science（按前述顺序） | 52、60、45、20、26 | 17.0528589978 |
| Health Sciences（按前述顺序） | 46、12、27、8 | 17.2312700248 |

Life − Health 为 −0.1784110269；差的绝对值约 0.178。
**这是本轮离线代理核验，不是 Agent 最终答复，更不是已验证的历史答案。**
它说明“当前分类＋历史上线日期”仍不足以验证 0.269；不能由此认定标准答案错误。

此前 Agent 使用当前条目的出版年过滤，算得约 0.360。
上线日期与出版年不是同一字段；两种代理口径结果不同，恰好说明不能只用年份筛选替代历史取证。

另有一处待核验的一致性差异：当前 Excel 的 Neuroscience 去重计数为 33，
此前 Exa 当前页面提取为 32。尚未确认是目录版本／分类口径变化还是提取遗漏，
因此不将该差异直接认定为工具缺陷，也不宣称当前网页与官方表格完全一致。

[完整计数及计算输入](D:/my-agent/workspace/public-benchmarks/gaia/20261014-sciencedirect-historical-judgement-v1/publisher-availability-counts.json)

## 5. 是 Agent 问题，还是外部问题

需要分别判断，不能选一个原因解释全部失败：

- **已确认的外部障碍**：原站挑战页（此前现场）、当前直连 Wayback 被拒、最新 Exa 额度耗尽。
  尤其 HTTP 402 不是目标网站的拒绝，不靠修改网页解析器修复。
- **仍未闭环的资料问题**：没有核验九类 2022 年历史计数；这是目前最直接的解题缺口。
- **已观察到的 Agent 策略不足**：此前长期变换历史网址与服务，未能及时收敛为明确的证据缺口报告。
  连续调用参数完全相同的保护，不能识别语义相同但 URL 不同的失败分支。
  这是通用改进方向，不能因外部障碍就宣布 Agent 没有任何问题。
- **本轮未发现新的公式缺陷**：既有计算对各自输入能复算一致；但输入口径正确性仍未成立。

此前工具反馈修复能帮助区分缓存未命中、挑战页、上游覆盖不明等情况，
不代表修复后必然获得历史数据。本轮没有改生产代码，也没有声称新增修复已经通过原题验证。

## 6. 后续解题门槛与本轮边界

继续解题至少要获得下面一种新证据：

1. 可核验日期和筛选条件的 2022 年页面，直接给出九类 Reference Works 计数；或
2. 可核验的 2022 年官方完整分类清单，可按稳定标识统计九类计数；或
3. 对同一时期完整目录的其他可靠存档，能验证作品类型、学科映射及覆盖完整性。

Exa 恢复额度只会解除一项访问障碍，不保证它能取得这些历史资料。
依据 build-with-exa 技能及 [Exa Snapshot 官方文档](https://exa.ai/docs/search/snapshot)，
当前 Snapshot 仅保留滚动五个月的历史，不能用它直接恢复 2022 年页面；
普通 contents 的缓存刷新也不是历史时点选择。

本轮使用 spreadsheets 只读分析规则检查版本、字段及重复行，未编辑或覆盖源表。
未升级套餐、充值、修改网络设置、绕过验证码，未暴露密钥。
未用标准答案拟合分类数量，未重新执行整题或全量 GAIA。

当前状态：**历史数据待核验；外部服务额度阻塞已确认；原题仍未通过，标准答案未判错。**

相关记录：[上一轮 Flash 续跑](D:/my-agent/docs/development/sciencedirect-flash-continuation-2026-10-14.md)
· [DeepSeek 跨 Provider 原生历史续接失败](D:/my-agent/docs/development/sciencedirect-deepseek-continuation-2026-10-14.md)。
