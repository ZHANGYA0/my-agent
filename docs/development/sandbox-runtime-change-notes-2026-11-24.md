# 变更说明：修复WSL沙箱脚本内调用Office失败

2026-11-24。本次仅修复WSL Bubblewrap后端的基础运行环境一致性，不包含规划提示词、
图片策略、Provider、正式评测结果或其它工作区中的未提交功能。

## 用户可见变化

以前直接执行 `soffice --version` 可以成功，Python通过subprocess执行同一命令却可能
因运行条件不同退出134。现在直接命令、Python内联、Python文件和Shell入口共享基础运行环境。

- 所有入口统一提供已支持的只读Office配置/字体资源、合成用户身份和默认 `HOME=/tmp`。
- 配置Python依赖环境时，默认PATH包含该环境的bin目录，子进程沿用同一套依赖。
- 地址空间统一1GiB，普通入口从512MiB提高，Office保持原值；这不是实际内存占用或总内存配额。
- 执行时限、CPU计算、64MiB单文件上限、工作区读写和断网边界保持；不安装或下载依赖。

统一环境不会自动补全任意工具。旧新只读盘点检查45个命令、21个Python模块，没有发现原有
可发现项目丢失；仍有原本就缺少的命令/模块。发现程序或模块也不等于其所有功能均已验收。

## 验证证据

已完成工作区的59项针对性回归、Ruff和生产文件Pyright检查。一次真实WSL零模型工具验收
在120秒上限内实际19.962秒完成：直接、Python内联、Python脚本、Shell四种入口均查询版本
并转换同一份20页Word副本，PDF页数及提取文本SHA一致；父子Python环境、只读写入拒绝、
宿主路径不可见和独立网络命名空间也已核对。超时/取消为离线模拟覆盖，不宣称真实进程树终止验收。

最新主分支独立检出完整pytest结果：1646通过、13跳过、0失败/错误；Ruff全仓检查、全仓格式检查及Pyright全仓检查通过。新增两项回归在旧生产实现上均失败，验证了对原问题的检出能力；它们在修复后的完整测试中通过。原始故障、验收与旧评测记录均保存在本地
`workspace/implementation-audits/20261124-sandbox-runtime-consistency-v1/`；本次不改写任何旧成绩。
发布前首轮完整检查的控制会话中断，未生成终局报告；已保留部分日志并确认原控制进程退出，
随后独立重跑质量检查。未将未完成的首轮当作通过，也未追加正式评测或模型调用。

完整质量检查命令：

```text
python -m pytest -q
python -m ruff check .
python -m ruff format --check .
python -m pyright
```

## 代码与设计

- [生产实现](../../src/my_agent/sandbox/wsl_bubblewrap.py)
- [回归测试](../../tests/unit/test_wsl_bubblewrap.py)
- [运行边界说明](../guides/sandbox-and-permissions.md)
- [设计决策及回滚方式](../architecture/adr-uniform-wsl-sandbox-runtime.md)
