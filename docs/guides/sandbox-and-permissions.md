# 沙箱与权限

## 方案里有沙箱吗

有，而且 Sandbox 是独立模块，不与某个命令工具绑死。`SandboxBackend` 定义统一执行协议，当前
实现 `LocalProcessSandbox` 和 `DockerContainerSandbox`，由 composition root 配置切换。

## 当前实现提供什么

- 命令通过参数数组执行，不经过 shell。
- 工作目录必须位于配置的 workspace 内。
- 只继承运行所需的少量环境变量，并允许显式添加。
- 有执行超时和输出截断。
- 支持受限 stdin，供 configured stdio MCP 等无 shell 协议使用。
- 提供 workspace 路径映射，使同一工具在 local/container 中使用各自可见路径。
- `run_command` 被标为 R2，执行前必须由用户批准。

Web 使用专用网络 adapter 完成 URL、解析地址、redirect 和正文大小边界；真实浏览器与 stdio MCP 进程
仍通过 SandboxBackend。网络访问、浏览器交互和 MCP 调用均为 R2，Prompt 和工具返回内容不能跳过逐次审批。
交互式浏览器把一组有界步骤绑定为一个 action digest，使用临时 profile；下载只能落到新的工作区路径，
付款和 CAPTCHA 不在支持范围。Secret reference 在执行边界解析，并在浏览器结果返回前再次消毒。

容器 backend 额外提供：

- 非 root 用户、只读根文件系统、临时 `/tmp`、capability 清空和 `no-new-privileges`；
- 只挂载 workspace；声明 read access 的 MCP/命令使用只读 bind mount，需要产物的工具才使用可写 mount；
- 默认 `network=none`，只有 composition root 明确加入 allowlist 的 Docker network 才可使用；
- CPU、内存、进程数和时间限制，超时或取消时强制删除容器。

## 当前实现不提供什么

`LocalProcessSandbox` 与宿主机共享用户权限、文件系统能力、系统调用和网络，因此它不是对恶意代码
的强隔离。路径限制和审批能降低误操作风险，但不能抵挡刻意绕过。

`DockerContainerSandbox` 是当前容器隔离边界，不等于最终生产沙箱。上线不可信代码前还需补齐：

- workspace 独立磁盘配额和 artifact manifest/hash；
- 对需要容器联网的复杂页面增加独立 egress proxy 和连接 IP 固定；当前 Web/浏览器 adapter 已实施域名
  白名单，默认容器网络仍为 `none`；
- 镜像签名、固定 digest、漏洞扫描和更严格的 seccomp/AppArmor 等平台策略；
- 文件变更清单和资源使用量写入事件/Trace；
- 对高风险任务按需切换微虚拟机或远程隔离 worker。

## 为什么权限和沙箱都需要

权限回答“这次操作是否被允许”，沙箱回答“即使工具失控，它最多能影响哪里”。二者不能互相替代。
