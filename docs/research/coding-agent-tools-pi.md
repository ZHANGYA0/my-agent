# Coding Agent 工具设计：以 pi 的 read、write、edit、bash 为例

本文整理最小 Coding Agent 工具集的讨论，重点解释：四个工具分别负责什么、为什么保留专用文件工具，以及它们相对 Bash 增加了哪些能力。

整理日期：2026-10-18。本文是对话与源码调研总结，不表示本项目已经实现这些接口。pi 的行为以对话期间核对的主分支源码为依据；后续版本、用户配置和扩展可能改变实际工具集。

## 1. 最小工具集及其分工

pi 的默认工具配置是 `read`、`bash`、`edit`、`write`。

| 工具 | 主要职责 | 模型提供什么 |
| --- | --- | --- |
| `read` | 读取文本或图片 | 文件路径，可选的起始行和行数 |
| `write` | 创建文件或整体覆盖文件 | 文件路径和完整内容 |
| `edit` | 根据已有内容定位，进行局部替换 | 文件路径、旧片段和新片段 |
| `bash` | 执行通用命令 | 命令字符串，可选的超时时间 |

`bash` 可以完成列目录、搜索文件、搜索内容、运行测试、构建和 Git 操作。单从文件操作能力看，也可以用命令读、写、编辑文本。

pi 另有可选内置工具：`ls` 列目录、`find` 搜索文件路径、`grep` 搜索文件内容，以及 `powershell`。这些不在上述默认四工具组合中。可通过配置调整。

依据：[默认配置与可选工具](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/settings.md#tools)、[工具组合源码](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/index.ts)。

## 2. Bash 如何完成目录与内容搜索

`bash` 是命令执行入口，具体工作由 `find`、`grep`、`rg` 等程序完成；这些命令是否可用取决于执行环境。

```bash
# 列出当前目录
ls -la

# 搜索文件夹：名字包含 config
find . -type d -iname '*config*'

# 搜索文件：名字为 package.json
find . -type f -name 'package.json'

# 按文件名或路径筛选项目文件，需要安装 ripgrep
rg --files -g '*config*'

# 搜索整个 src 目录及子目录内的文件内容
rg -n -F 'timeout' ./src/

# 搜索指定文件的内容
rg -n -F 'timeout' src/config.ts

# 搜索多个文件的内容
rg -n -F 'timeout' src/config.ts src/client.ts

# 使用 grep 搜索内容，并跳过依赖目录与 Git 目录
grep -rnF --exclude-dir=node_modules --exclude-dir=.git 'timeout' .
```

其中，`.` 表示当前目录；`find` 的 `-type d` 表示目录，`-type f` 表示普通文件；`rg` 的 `-n` 显示行号，`-F` 将搜索词作为普通文本。`rg` 默认尊重忽略规则，并跳过隐藏文件和二进制文件等内容，因此“搜索整个目录”不代表无条件搜索所有文件。

内容搜索的返回结果可能是：

```text
src/config.ts:12:  timeout: 3000,
src/client.ts:28:  const timeout = options.timeout;
```

模型获得路径和行号后，再通过 `read` 阅读附近代码，然后通过 `edit` 修改。

## 3. 为什么还要提供专用文件工具

高频会增加封装的收益，但不是决定是否单独提供工具的充分条件。搜索同样高频，pi 默认仍将它交给 Bash。

判断一个专用工具的价值，需要同时看它提供的输入方式、执行规则和结果形式。

| 工具 | 相比默认 Bash 接口，额外提供什么 | 通过 Bash 能否实现 |
| --- | --- | --- |
| `read` | 图片内容块；文本分段读取、截断与续读位置提示 | 文本处理可以；默认 Bash 的文本结果不会直接成为图片输入 |
| `write` | 直接接收内容并绕过 Shell 解释；创建父目录；明确使用 UTF-8 | 可以通过命令或脚本实现，但模型需要正确安排这些操作 |
| `edit` | 匹配唯一性校验、修改范围重叠检查、换行处理、修改差异 | 可以通过脚本实现，但需要额外实现这套编辑逻辑 |

这里需要区分两类收益：新增模型输入通道，以及将原本需要模型编写的处理逻辑内置到工具中。

作者在设计文章中说明，默认四个工具已经足以完成编码任务，模型也熟悉这些接口。可选的 `read`、`grep`、`find`、`ls` 组合，还能用于不向模型开放任意命令执行的代码探索。不能据此推断“四个工具在所有场景中都比更多工具效果好”。

参考：[pi 作者关于最小工具集的说明](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/#minimal-toolset)。

## 4. read：图片输入与面向文件的阅读接口

### 4.1 将图片作为视觉输入

任务：“看看 `design.png`，告诉我按钮是什么颜色。”

```json
{
  "path": "design.png"
}
```

`read` 会识别图片，进行必要的图片处理，并返回图片内容块。支持视觉输入的模型可以直接看图。

如果通过 Bash 执行 `cat design.png`，返回的是二进制数据经过文本通道后的输出；即使改为输出 Base64，默认也只是文字，不会自动转成模型的视觉输入。

这是 `read` 与默认 Bash 返回通道之间的明确能力差别。

### 4.2 分段读取文本

假设 `server.ts` 有 5000 行，只需要查看第 100～119 行：

```json
{
  "path": "server.ts",
  "offset": 100,
  "limit": 20
}
```

工具返回从第 100 行开始的 20 行。Bash 也可以完成：

```bash
sed -n '100,119p' server.ts
```

因此，分段读取不是 Bash 缺少的能力；`read` 将它变成了固定参数。

### 4.3 输出过大时截断

假设 `server.log` 有 10 万行，模型请求读取整个文件。`read` 会根据输出行数和字节数上限限制返回内容，避免一次把整个文件送入模型上下文。

以下假设上限为 100 行，仅用于示意，不是 pi 的默认数值：

```text
第1行内容
...
第100行内容

[显示第1～100行，文件还有后续内容]
```

“返回内容受到限制”不等于“底层只从磁盘读取这些字节”。这里讨论的是交给模型的结果大小。

### 4.4 提示从哪里继续读取

截断后，工具还会给出续读位置，提示行为示意如下：

```text
[当前显示第1～100行。使用 offset=101 继续读取。]
```

模型可接着调用：

```json
{
  "path": "server.log",
  "offset": 101,
  "limit": 100
}
```

截断控制单次结果大小，续读提示则说明如何继续阅读原文件。

### 4.5 Bash 也有截断和提示

需要区分命令本身和 Agent 的 Bash 工具封装。

```bash
cat huge.log
```

在没有额外限制时，`cat` 会读取并向标准输出发送整个文件。外层工具决定有多少输出最终进入模型上下文。

pi 的 `bash` 本身也会截断过大的结果，并在截断时提供完整输出所在的临时文件路径。

| 对比 | `read` | pi 的 `bash` |
| --- | --- | --- |
| 分段方式 | `offset`、`limit` 参数 | `sed` 等具体命令 |
| 截断后主要保留什么 | 所读文本的前部 | 命令输出的尾部 |
| 后续读取提示 | 原文件下一次的 `offset` | 完整命令输出的临时文件路径 |
| 图片输入 | 支持图片内容块 | 默认返回文本 |

pi 的 `read` 直接使用文件接口实现，并非内部调用 Bash。

依据：[read 源码](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/read.ts)、[bash 源码](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/bash.ts)。

## 5. write：直接表达“把这些内容写到这个路径”

### 5.1 直接传入内容，绕过 Shell 解释

目标文件 `demo.js` 应包含：

```javascript
console.log("$HOME");
```

如果模型通过 Bash 执行：

```bash
echo "console.log(\"$HOME\");" > demo.js
```

Shell 会把 `$HOME` 展开为环境变量值，文件可能变成：

```javascript
console.log("/home/alice");
```

命令可以成功退出，文件也确实创建了，但内容已偏离模型的原意。如果没有读回或其他检查，模型可能未及时发现。

模型可以用正确引用等方法解决这个问题。例如下面的 Bash 命令会保留 `$HOME`：

```bash
printf '%s\n' 'console.log("$HOME");' > demo.js
```

使用 `write` 时，模型直接提交：

```json
{
  "path": "demo.js",
  "content": "console.log(\"$HOME\");\n"
}
```

工具解析参数后直接写入，不再让文件内容经过 Shell 解释。其价值是减少需要模型同时正确处理的语法层次与隐蔽错误。

### 5.2 自动创建父目录

即使 `reports/2026/10` 不存在，模型也可以提交：

```json
{
  "path": "reports/2026/10/summary.txt",
  "content": "本月工作总结"
}
```

工具会递归创建缺失的父目录，再创建或覆盖文件。通过 Bash 则需要模型安排 `mkdir -p` 等步骤。

### 5.3 明确以 UTF-8 写入

```json
{
  "path": "greeting.txt",
  "content": "你好，世界 🌍"
}
```

pi 的 `write` 明确使用 UTF-8 写入这些字符。Bash 调用其他程序也能做到，但需要保证相应程序与环境的编码行为一致。

`write` 不会判断代码是否符合需求，也不会自动完成测试或独立读回核验。写入完成与代码正确是两个结论。

依据：[write 源码](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/write.ts)。

## 6. edit：带修改前校验的局部替换

`edit` 的核心价值是：旧片段需要能够匹配、位置需要唯一，满足条件后再执行替换，并明确反馈执行结果。

### 6.1 校验旧内容能否匹配

模型先前读到：

```javascript
const timeout = 3000;
```

但模型修改前，文件已经变成：

```javascript
const timeout = 4000;
```

如果执行下面的 Bash 命令，可能正常退出，但没有任何替换：

```bash
sed -i 's/timeout = 3000/timeout = 5000/' config.js
```

`edit` 如果找不到所要求的旧内容，会明确返回错误，使模型可以重新读取文件再调整。

这里的 `sed -i` 示例采用常见 GNU sed 语法，其他平台可能需要不同参数。

### 6.2 校验匹配位置是否唯一

假设文件是：

```yaml
request:
  timeout: 3000

cache:
  timeout: 3000
```

如果模型只提交 `timeout: 3000` → `timeout: 5000`，工具会发现有两处匹配并拒绝修改。

模型需要增加足够的上下文，例如：

```text
旧片段：
request:
  timeout: 3000

新片段：
request:
  timeout: 5000
```

这时目标才唯一。增加上下文的目的是消除歧义，不需要把整个文件重新提交。

### 6.3 检查同一次调用中的修改是否重叠

原文件：

```javascript
const timeout = 3000;
```

模型同时提出：

1. 把整行 `const timeout = 3000;` 改成 `const timeout = 5000;`。
2. 把其中的 `3000` 改成 `8000`。

两处修改的范围重叠，工具会拒绝执行，要求合并成明确的修改。同一次调用中的多处替换以原文件为匹配基础，不按前一处修改后的内容逐个定位。

### 6.4 处理换行格式

原文件可能使用 Windows 常见的 CRLF 换行，而模型提供的文本使用 LF：

```text
原文件：name=demo\r\ntimeout=3000\r\n
模型文本：name=demo\ntimeout=3000\n
```

工具先规范化换行来处理匹配与修改，再按检测到的原文件换行风格写回。模型不用自行编写换行识别和恢复逻辑。

这些内容是在说明换行字节，代码块中的 `\r`、`\n` 为可见表示。

当前源码除精确匹配外，还包含针对部分空白和 Unicode 字符差异的规范化匹配。因此，“校验旧内容”不能理解成所有情况下都要求逐字节一致，也不表示工具能理解任意语义相同的代码。

### 6.5 生成修改差异

将 `3000` 改为 `5000` 后，工具会生成类似这样的差异：

```diff
-const timeout = 3000;
+const timeout = 5000;
```

pi 的 `edit` 返回修改完成的文字反馈，并提供 diff、patch、首次修改行号等结构化细节，供界面展示和定位使用。

这些检查只约束指定的文件替换。它们不保证代码符合业务需求，也不代表所有外部并发修改都能被阻止。

依据：[edit 参数与执行源码](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/edit.ts)、[匹配、重叠检查与换行处理](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/edit-diff.ts)。

## 7. write 与 edit 的区别，以及其他编辑方式

| 对比 | `write` | `edit` |
| --- | --- | --- |
| 模型提交什么 | 整个文件的最终内容 | 旧片段与新片段 |
| 修改范围 | 新建文件或整体覆盖 | 局部替换 |
| 是否校验旧内容 | 不校验 | 校验能否匹配及是否唯一 |
| 适用场景 | 新文件、完整重写 | 修改现有文件的一部分 |

修改 1000 行文件中的一行时，`edit` 只需提交相应片段；`write` 需要重新提交整个文件，存在意外遗漏其他内容的风险。

pi 的内置 `edit` 通过内容定位，没有按行号插入的参数，但可以用内容替换实现插入与删除。

例如，在 `startServer(port);` 前插入日志：

```json
{
  "path": "server.js",
  "edits": [
    {
      "oldText": "startServer(port);",
      "newText": "console.log(port);\nstartServer(port);"
    }
  ]
}
```

删除内容时，将唯一匹配的旧片段替换为空字符串即可。

一般编辑工具还可以采用以下接口。这些是可选设计方式，不表示 pi 的默认 `edit` 同时提供它们。

| 编辑方式 | 示例 | 主要特点 |
| --- | --- | --- |
| 按内容定位 | 将旧片段替换为新片段 | 能检查匹配与歧义 |
| 按行号定位 | 在第 30 行前插入 | 定位直接，但文件变化后行号可能失效 |
| 应用补丁 | 根据上下文和增删行修改 | 适合多处修改，也可设计为跨文件操作 |
| 按代码结构修改 | 重命名某个变量、修改某个函数 | 借助语法树或语言服务定位结构与符号 |

pi 可以通过 `bash` 运行命令或脚本完成按行插入；“Agent 能完成某个操作”与“内置 edit 是否提供相应参数”需要分开判断。

## 8. JSON 转义与 Shell 解释的区别

在本讨论采用的 JSON 工具参数接口下，处理路径为：

```text
write / edit：
JSON 解析 → 文件操作

bash：
JSON 解析 → Shell 解析 → 具体命令处理 → 文件操作
```

### 8.1 JSON 中的换行

以下 JSON 字符串中的 `\n` 是换行的转义写法：

```json
{
  "content": "第一行\n第二行"
}
```

解析后写入：

```text
第一行
第二行
```

如果要写入字面上的反斜杠和字母 n，JSON 中需要使用 `\\n`：

```json
{
  "content": "第一行\\n第二行"
}
```

文件内容将是：

```text
第一行\n第二行
```

### 8.2 Bash 额外的一层解释

Shell 会根据引号规则处理变量展开、反斜杠、命令替换等语法。例如 `"$HOME"` 会展开环境变量，而 `'$HOME'` 会保留字面内容。

如果调用 `sed` 等程序，还可能涉及该程序自己的正则表达式和替换语法。正确引用能避免许多问题，但需要模型同时遵守这些规则。

因此，`write` 和 `edit` 仍有参数格式要求；它们减少的是文件内容再经过 Shell 和相关命令解释的层次。JSON 是这里采用的接口形式，不是所有 Agent 工具都必须使用的唯一格式。

## 9. 对工具设计的结论

- 使用频率影响封装收益；还需要判断专用工具能增加哪些能力、固定哪些行为、减少哪些隐蔽错误。
- `read` 提供图片输入，以及围绕原文件的分段阅读和续读接口；不能把输出截断说成它独有的能力。
- `write` 让模型直接提交要写入的内容，减少 Shell 解释造成的内容变化。
- `edit` 将修改前校验、歧义拒绝和修改差异变成工具自带行为。
- `bash` 保留通用执行能力，适合搜索、测试、构建及其他命令行操作。
- 工具执行成功、内容符合模型原意、代码符合用户需求，是不同层次的结论。退出码或“写入成功”不能代替必要的内容检查和测试。

对最小 Coding Agent，可以从四个工具开始，再根据实际任务中反复出现的问题决定是否单独提供搜索等工具。以上是设计分析，并非对所有模型、仓库和执行环境的统一效果保证。

## 参考资料

- [pi 仓库](https://github.com/earendil-works/pi)：原 `badlogic/pi-mono` 地址现重定向至此。
- [pi 工具配置](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/settings.md#tools)
- [工具组合](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/index.ts)
- [read 实现](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/read.ts)
- [write 实现](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/write.ts)
- [edit 实现](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/edit.ts)
- [编辑匹配与差异处理](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/edit-diff.ts)
- [bash 实现](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/src/core/tools/bash.ts)
- [作者关于最小工具集的设计文章](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/#minimal-toolset)
- [此前整理：Agent 工具调用与 MCP](agent-tools-mcp-dialogue.md)
