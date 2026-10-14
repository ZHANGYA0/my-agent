# ScienceDirect：可用数据路径与工具反馈修复

## 结论

**有合法、已经实测可用的数据获取路径，但本题所需的九个学科完整历史计数尚未取得。**

本轮没有运行解题 LLM、没有重跑 GAIA、没有改变分数，也没有修改网络配置、绕过验证码或使用用户既有登录态。

## 1. 哪些数据现在能拿到

### 出版商公开书目：完整下载成功

入口：[Elsevier Books on ScienceDirect](https://www.elsevier.com/products/sciencedirect/books)。
本轮直接下载以下三份公开文件，均 HTTP 200、未截断，SHA256 与 10 月 12 日保存的原文件相同。

| 文件 | 本次字节数 | 能证明什么／不能证明什么 |
| --- | ---: | --- |
| `ebook2022.xlsx` | 136003 | 2022 年度书目；不是截至 2022 的全部 Reference Works |
| `ebooksubcat.xlsx` | 4689520 | 可取得当前学科分类目录；不证明 2022 分类和上线状态 |
| `mrwdet.xlsx` | 27518 | 可取得当前 Major Reference Works 目录；不证明历史全量 |

本轮仅验证传输和原始字节一致性，不重新解析工作簿；上述口径限制沿用此前只读字段审计。
不能把当前目录按出版年过滤，直接当作 2022 网站快照。

### 公开网页档案：本轮连接恢复，已经读到真实历史正文

之前 Arquivo.pt 连接超时；本轮重新调用生产 adapter，连接成功。
**当前不再把该服务描述为仍然连不上。** 未更改 DNS、代理、证书验证或超时上限来促成恢复，具体恢复原因未知。

有限核对结果：

- 原始 `?contentType=RW` 地址的 2022 捕获历史：工具返回 0 条。
- 不带筛选参数的目录地址：API 返回候选捕获，其中存在 2022-08-04、归档状态 200 的记录；
  实际打开该记录，得到完整 153253 字节 HTML，标题为 Browse journals and books，含真实书刊列表及下一页链接。
- 2022 年站内全文搜索：得到候选参考书合集；实际读取 Neuroscience and Biobehavioral Psychology 合集的归档提取文本，
  HTTP 200、4202 字节，捕获时间为 2022-01-12，包含该合集的参考书列表。
- 扩大上述 RW 原地址的日期范围后，命中的是 **2021-02-28 的 403 捕获**，不能当作 2022 有效目录。

可核验的历史目录：
[2022-08-04 目录原始捕获](https://arquivo.pt/noFrame/replay/20220804102827id_/https://www.sciencedirect.com/browse/journals-and-books)。

**边界：**未筛选目录不是 Reference Works 专用全量目录；单个参考书合集也不等于题目所指的学科分类。
搜索估计条数不是已核验有效资料数量。本轮只检查有限候选，不能推断其它历史数据不存在。

### Exa：已有部分正文，但历史身份未核实

重放上一轮实际保存的三份 Exa 原始响应，不新增远端 Exa 请求：

- 出版商公开页：成功，工具保留原文。
- ScienceDirect RW 原地址：逐 URL 抓取失败，而不是本地截断。
- Wayback 形式地址：成功，7407 字符正文原样保留；但是实际捕获时间未核实。

`source=crawled/cached` 与 URL 中含 2022，都不能单独证明得到真实 2022 快照。

## 2. 工具缺陷：现象、原因、修复

| 现象 | 原因 | 本轮修复 |
| --- | --- | --- |
| 档案连接失败时不知道失败的是哪个服务 | 原错误只有通用 connection_failed | 明示 Arquivo.pt／Exa；区分连接建立超时、响应读取超时和其它传输失败；不擅自归因 DNS 或网站宕机 |
| Exa 抓取失败缺少有用类别 | adapter 丢弃逐 URL 的结构化错误 | 保留白名单 tag 和有效整数状态；明确 API HTTP 200 与 provider 报告的状态不是一回事，也不冒称原站状态 |
| 得到正文后容易误认为历史快照已经核实 | 工具提示缺少时间身份边界 | 在工具说明和结果 coverage_guidance 中提示核对实际捕获时间；长结果首屏仍保留提示 |
| 档案搜索命中了 403，也看起来像找到资料 | adapter 未保留归档记录的 statusCode | 新增 archived_http_status；说明它是捕获当时的状态，不是当前 API 状态；403/404 不是目标文档，200 仍需读正文核验 |

异常提示仅使用固定枚举、白名单类别和合法数字，不回显任意上游消息、认证头或密钥。
保留旧的超时异常类型兼容性。未给 ScienceDirect 写特判，也没有把原题计数或答案写进代码／提示词。

## 3. 验证结果

- 反馈、Exa、Web 来源相关：**76 项通过**。
- 工具执行、HTTP 错误证据和分页参数相关：**68 项通过**。
- 长结果分页及恢复相关：**25 项通过**。
- 最终代码合并运行上述测试：**169 项通过，20.28 秒**，不是全项目回归或原题通过。
- 变更文件 Ruff 通过；生产变更文件 Pyright 为 0 错误、0 警告；差异空白检查通过。
- 真实 Exa 响应重放：失败类别可见，成功正文不丢失；3 份真实档案响应经最终工具和输出 schema 重放成功，403 与 200 状态可见。
- 初次新测试有 5 项因测试夹具漏设目标 allowlist 而失败，已补测试配置；未放宽生产安全校验。
  一次扩展回归误写测试文件名，没有收集测试；已修正路径重跑，失败 XML 仍保留。

## 4. 现场与复现入口

本地现场根目录：
`D:/my-agent/workspace/public-benchmarks/gaia/20261013-sciencedirect-public-lists-v1/`。

| 文件 | 内容 |
| --- | --- |
| `report.json` | 三份公开书目的 URL、UTC 时间、字节数、哈希 |
| `feedback-replay.json` | 真实 Exa 响应重放；本轮首次成功的档案请求 |
| `archive-candidates/report.json` 与同名 `.body` | 三组独立档案查询、原始 JSON、连接事件 |
| `archive-content/report.json` 与同名 `.body` | 两份历史正文、捕获元数据、响应哈希 |
| `archive-feedback-replay.json` | 最终归档工具输出及源码指纹；不新增网络调用 |
| `feedback-final-tests.xml` | 76 项反馈及来源测试 |
| `tool-regression-corrected.xml` | 68 项执行及错误证据测试 |
| `paging-regression.xml` | 25 项分页恢复测试 |
| `final-related-tests.xml` | 最终代码一次运行全部 169 项相关测试 |

诊断脚本与现场同级保存；本轮脚本共 9 次公开 HTTP 请求，不含浏览检索工具及其内部访问。
没有新增远端 Exa 调用；不覆盖原 GAIA 运行现场。其它并发任务的修改保留，未提交或推送混合工作区。

## 5. 对本题下一步的判断

**2026-10-14 修订：**用户明确以抓取失败归因和工具缺陷修复为目标，不要求穷尽历史资料恢复。
已补充独立响应对照、原始交付审计，并修复浏览器内部网络错误页误报成功；
当前按外部访问阻塞暂跳过本题，不继续执行下面的历史资料重建建议。
见[归因与修复记录](D:/my-agent/docs/development/sciencedirect-fetch-attribution-2026-10-14.md)。

优先沿已经恢复的公开档案路径，查找能覆盖九个学科的同口径历史目录；必要时寻找出版商明确标注日期的完整目录。
在拿到各计数及可追溯来源之前，不重新运行完整 Agent 碰答案，也不把当前目录、不同合集或 403 捕获凑成计算输入。

参考：[Exa Contents](https://exa.ai/docs/reference/get-contents)、
[Arquivo.pt API](https://github.com/arquivo/pwa-technologies/wiki/Arquivo.pt-API)。
