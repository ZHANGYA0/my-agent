# 本地 Skill

Skill 是带有 `SKILL.md` 的本地目录，用来封装某一类任务的操作方法、参考资料和脚本。
它复用现有 Agent loop、工具与权限策略，不创建另一套执行器。

## 安装与查看

把技能目录放在以下任一位置，无需注册或重启应用：

| 位置 | 生效范围 |
| --- | --- |
| `~/.my-agent/skills/<name>/SKILL.md` | 当前用户的所有工作区 |
| `<workspace>/.agents/skills/<name>/SKILL.md` | 当前工作区；有效的同名技能优先于用户级技能 |

每次新建 Run 或继续对话时刷新目录；正在运行、恢复和同输入重试沿用当次快照。
只发现技能根目录的直接子目录，不递归扫描整个仓库。

```powershell
uv run my-agent skills
uv run my-agent skills --workspace D:\my-project
uv run my-agent skills summarize-changes --workspace D:\my-project
```

查看命令不启动模型，也不初始化事件数据库。无效技能会显示 `Skipped` 原因；其他有效技能
继续可用。查询不存在的技能时退出码为 1。

## 编写技能

例如 `.agents/skills/summarize-changes/SKILL.md`：

```markdown
---
name: summarize-changes
description: 汇总代码改动，适用于代码评审准备和变更说明。
---

先读取当前改动，确认影响的功能和调用方。
按用户关心的行为变化说明结果，再说明验证情况和已知限制。
需要统一格式时，读取 references/format.md。
```

`name` 必须与目录名一致，使用小写英文字母、数字和单连字符，最长 64 字符。
`description` 是 1–1024 字符的用途说明，支持 YAML 多行文本。正文不能为空。
文件使用 UTF-8，可带 BOM；使用 YAML 安全解析，不执行自定义标签。
其他元数据可以保留，但本版不解释 `allowed-tools`、hooks 或其他 Agent 专属配置。

可选目录结构：

```text
summarize-changes/
├─ SKILL.md
├─ references/
│  └─ format.md
├─ scripts/
│  └─ check.py
└─ assets/
```

在对话中写“使用 summarize-changes”或“使用 $summarize-changes”，模型即可根据目录选择。
模型也可根据用途说明自行选择适用技能。`demo` 是固定规则 Provider，不会自行选择技能；
实际任务需要支持工具调用的模型。

## 按需加载与运行记录

模型初始只收到技能名称、说明、路径、范围与内容哈希，不注入所有技能正文。
通过现有工具调用链读取：

- `skill_list`：列出当次 Run 的目录与跳过原因，不返回正文。
- `skill_read(name)`：读取当次快照中的技能正文。
- `skill_read(name, path="references/format.md")`：读取技能目录内的 UTF-8 参考文件。

Run 开始时把技能正文和来源哈希存入 `run.started.instruction_snapshot.skills`。
同一次 Run 中修改或删除 `SKILL.md` 不改变读取结果；恢复与重试也从事件快照读取。
Follow-up 会重新发现技能。正文读取记录在正常的工具事件中，长结果复用现有的分页交付，
不会通过系统指令绕过上下文预算。

参考文件和脚本在被读取时取当前内容，工具结果附带独立 SHA-256；它们不属于 Run 开始时的
正文快照。`snapshot: true` 表示正文来自快照，`snapshot: false` 表示资源是本次现场读取。

## 边界与限制

Skill 仅提供任务指导，用户要求优先；不能授予权限或跳过审批。读取脚本只返回文本，
不会执行，也不会展开正文中的 shell 命令。实际执行仍须使用普通命令工具并通过现有策略。
用户级技能脚本位于工作区之外时，不会因此获得工作区外命令执行权限。

资源路径必须位于该技能目录内，拒绝绝对路径、`..`、越界符号链接和敏感文件名。
正文和单个参考文本均限制为 64 KiB；不静默截断。目录最多保留 128 个技能，正文快照总量
上限 2 MiB；每个根目录最多检查 512 个直接目录项及其中 128 个技能包，超限会报告原因。
显式替换为隔离执行环境的 `isolated_tools` 模式不注册宿主技能工具，也不发现宿主技能。

本版提供本地发现、校验、按需读取和 CLI 查看；不含远程市场安装、自动更新或图形管理页。
