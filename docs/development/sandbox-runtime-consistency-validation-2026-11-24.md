# 沙箱基础运行环境一致性修复与验证

日期：2026-11-24，Asia/Shanghai。用户批准继续修复工具调用bug，并确认采用统一、稳定的基础环境，不按最外层程序名提供不同软件资源。

**结论：保留本轮修复。** 已复现的“直接Office正常、Python子进程Office失败”在有界零模型验证中消除：直接命令、Python内联、Python脚本、Shell四条路径均可查询版本并转换同一Word副本，均得到20页PDF，提取文本SHA一致。59项离线回归通过，Ruff通过，生产文件Pyright零错误/零警告；没有启动正式评测或真实模型。

## 问题与证据

旧后端只检查 `CommandRequest.executable` 是否为Office程序。直接Office入口会额外获得只读配置/字体资源、匿名身份初始化，以及1GiB虚拟地址空间；Python/Shell入口按普通命令处理，只有512MiB，内部启动Office也继承这套不完整环境。

旧的原始复现结果（本地记录 `workspace/implementation-audits/20261124-plan-multicase-v1/layout-review-result.json`）显示：直接 `soffice --version` exit0，Python内部同一命令子进程134/UNO RuntimeException；不是所有Office不可用，也不能据此认定Word交付损坏。旧样本、日志和结论均保留。本轮核对旧故障源码SHA后使用旧证据，不重新执行或覆盖旧夹具。

本轮消除整个入口相关分支；未逐一剥离资源/身份/地址空间确定唯一触发因素，因此结论是“统一运行环境解决已复现差异”，不声称仅某个目录或内存数字就是唯一根因。

## 实际修改

仅修改一份生产文件：[wsl_bubblewrap.py](../../src/my_agent/sandbox/wsl_bubblewrap.py)。对应测试与说明同步更新。

1. 移除Office入口名称列表及环境分支。所有入口统一只读提供 `/etc/libreoffice`、`/etc/fonts`、`/var/lib/libreoffice`、`/var/cache/fontconfig`；使用原有 `--ro-bind-try`，不安装缺失的软件。
2. 所有入口统一提供由当前UID/GID生成的匿名passwd/group/nsswitch/hosts数据及默认 `HOME=/tmp`。不读取宿主身份文件；显式请求的环境变量仍按既有授权机制覆盖默认值。
3. 已选择Python依赖环境时，将 `/opt/my-agent-python/bin` 加入默认PATH。外层Python与通过PATH启动的Python子进程使用同一套预装依赖。
4. 所有入口统一为1GiB虚拟地址空间上限。**普通入口从512MiB增至1GiB，Office原1GiB保持。** 这是每进程继承的虚拟地址空间限制，不是RSS、进程树总内存配额或cgroup内存限制。

时间/CPU计算、64MiB单文件上限、网络/PID/挂载命名空间隔离、工作区读写权限和审批机制均保持。不挂整个宿主 `/etc` 或home，不加入其它宿主目录，不增加宿主执行兜底，不修改Docker/WSL/网络/安全系统配置，不下载或安装依赖。

这是一套共享的基础环境约定，不是运行前静态解析Python/Shell，也不保证任何未预装程序及其任意依赖都能使用。若以后增加软件，应在基础环境中统一维护和验收；本轮没有迁移Docker或构建新镜像。

## 验证过程与结果

审计目录：20261124-sandbox-runtime-consistency-v1（本地记录 `workspace/implementation-audits/20261124-sandbox-runtime-consistency-v1`）。所有检查均零模型、零正式题目测试。

### 离线检查

- 59项测试通过（pytest内部13.85秒，外层含启动15.915秒），覆盖统一入口资源、合成身份、Python环境与显式环境变量、工作区读写、命令授权、工具集成，以及超时/取消清理的模拟回归。
- Ruff通过。生产文件Pyright报告0 errors、0 warnings；另有工具升级提示，未升级工具或环境。
- 首轮为56通过、1失败，原因是新测试模拟OS漏了 `SEEK_SET`；另有一行测试超长。修正的是测试夹具，无需修改候选生产实现。首轮结果、测试修正前原字节及说明均保留，不冒称第一次全绿。
- 超时/取消清理为离线模拟验证，不把它称为完整Linux进程树强制终止的真实验收。

原始入口：离线最终结果（本地记录 `workspace/implementation-audits/20261124-sandbox-runtime-consistency-v1/offline-results-v2.json`）、初轮结果（本地记录 `workspace/implementation-audits/20261124-sandbox-runtime-consistency-v1/offline-results.json`）、测试夹具修正说明（本地记录 `workspace/implementation-audits/20261124-sandbox-runtime-consistency-v1/offline-fixture-correction.json`）。

### 一次真实WSL验收

预声明总上限120秒、Office单调用最多20秒，实际完整用时 **19.961611秒**，一次排他claim，无重试。只在已经Running的Ubuntu里运行，没有启动Docker或重启WSL。

使用此前SOP-A的原始Word逐字节副本（20页）；每条转换写入各自的新目录，不修改旧文档或旧PDF。

| 入口 | 版本查询 | Word转PDF | 页数 | 提取文本 |
| --- | --- | --- | --- | --- |
| 直接soffice | exit0 | exit0，3.131秒 | 20 | 相同 |
| Python `-c` → subprocess | exit0 | exit0，2.304秒 | 20 | 相同 |
| 已保存Python脚本 → subprocess | exit0 | exit0，2.389秒 | 20 | 相同 |
| Shell → soffice | exit0 | exit0，2.430秒 | 20 | 相同 |

Python包装脚本显式传播Office子进程退出码，避免“外层Python0、内层Office134”被误判通过。PDF原始二进制可能因元数据不同而不同，不要求文件SHA一致；核对的是页数及提取文本SHA。没有据此声称逐像素相同或完成题目语义评分。

边界检查确认：

- 合成用户/组均可解析，HOME为沙箱 `/tmp`，临时文件可写。
- 父、子Python的 `sys.prefix` 同为 `/opt/my-agent-python`，docx/openpyxl/pypdf均可导入。
- 只读工作区写入被拒，errno30，未留下越权写入文件。
- 沙箱外自建非敏感canary、宿主用户目录和 `/etc/shadow` 均不可见；只检查可见性，不读取敏感内容。
- 沙箱网络命名空间与WSL宿主不同，命令仍带 `--unshare-all`。未发起外部网络请求；这不是完整网络安全审计。
- 实际地址空间软硬限制均为1GiB。原输入文档及验收期间声明的候选字节保持。

原始入口：运行前声明（本地记录 `workspace/implementation-audits/20261124-sandbox-runtime-consistency-v1/plan.md`）、唯一验收claim（本地记录 `workspace/implementation-audits/20261124-sandbox-runtime-consistency-v1/runtime-claim.json`）、完整运行结果（本地记录 `workspace/implementation-audits/20261124-sandbox-runtime-consistency-v1/runtime-result.json`）。

## 保留与记录边界

用户已确认采用统一基础环境，本轮保留上述生产修复及测试。不是题目专用修复，不改规划候选A/B的回滚决定，不将本轮工具验证记为GDPval正式通过。

修改前保存3个目标文件、原dirty工作树状态、190份运行源及1908项受保护旧证据。最终核对只允许1份生产源变化，另外189份运行源不变；旧冻结源、claim、HTTP、执行记录、原交付及旧报告不覆盖。

真实验收后仅进一步澄清使用文档中“统一只读资源”的访问范围措辞，未再改候选生产代码或测试；最终收证分别记录验收时与收尾文档SHA，不热改正在运行的版本，也不因此重复工具验收。

最终保全核对（本地记录 `workspace/implementation-audits/20261124-sandbox-runtime-consistency-v1/final-preservation.json`）。本轮没有正式模型调用、正式attempt claim或新题目成绩。
