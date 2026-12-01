# ZipPOS 接入新版 Devtool 的设计反馈（2026-11-30）

验证基线：上游 `261b1ce0b43726774fab3f05b285dc3c84387e1c`（版本号仍为 0.12.0），Linux x86-64 独立二进制，Debian Bullseye 无 Python 容器自测通过。ZipPOS 已改用 `devtool.json` 原生任务和普通业务脚本。本文件仅记录接入中实测的通用设计局限，不修改 Devtool 实现。

## 1. 长事务和资源清理缺少可配置的中断策略（高优先级）

**现状**：`src/devtool_core/execution/process.py:stop_process` 对子进程组发送 SIGTERM，固定等待 3 秒，随后 SIGKILL；`execution/runner.py` 只在已知正常返回失败时执行恢复或清理，不在中断/超时后自动执行。这对一般编译合理，但长时间发布切换、数据库迁移、容器退出等任务无法声明“允许安全收尾”或更长的清理窗口。

**实测**：在临时目录配置一个 Python 命令，注册 SIGTERM handler，收到信号后等待 4 秒再创建 `cleanup-complete` 文件，随后退出；命令自身睡眠 30 秒、Devtool step `timeout: 1`。结果退出码 124，约 4.37 秒结束，`cleanup-complete` 不存在。只使用本地合成进程，没有真实容器、数据库、SSH 操作。

**影响**：原项目操作器可以在发布进入临界区后等待事务完成，现在通用外层会强制终止该操作器。构建容器的归属检查及 `docker stop` 也可能来不及完成。若远端 SSH 在发布中断，外层不能推出远端事务已经结束。

**建议**：考虑通用 task/step 级中断策略（例如 `terminate`、`drain`、可配置 `termination_grace_seconds`），仅由项目作者对特定操作显式声明；在 drain 状态保留资源锁、输出进度及操作状态，允许第二次中断或明确超时终止，并区分用户取消、已知失败、外部状态未知。不要自动回退数据库或自动重试未知结果。测试应覆盖普通中断、长收尾、SSH 断开、外层二次中断及资源锁持有情况。

**ZipPOS 当前处理**：发布业务锁、兼容预检、备份、失败恢复仍保留于目标；真实切换使用独立 SSH 会话外的目标进程，日志及结果保存在该次私有操作目录，不因浏览器/控制终端断开即认为事务失败；不重试未知结果。构建只清理具备本仓库标签的容器。

## 2. 脚本转发的已确认 OCI 跳过记录无法在统一传输历史中表达（中优先级）

**现状**：`execution/transfer_history.py:RsyncReports` 支持 `DEVTOOL_TRANSFER` 描述标签和精确 rsync 输出；只有 `transfer_info.kind == "oci-delta"` 的原生传输步骤识别 `already_present: true`。由项目业务脚本调用共享 OCI helper 并转发其真实结果时，外层步骤类型是 deployment，因此已验证目标镜像相同、未进行 rsync 的情况仍记 `measurement: unavailable`、sent/received 为 null。

**实测**：临时 JSON 配置启用 `transfer_history`，命令依次输出 `DEVTOOL_TRANSFER {"module":"api","direction":"send","target":"example.invalid"}` 和 `{"transport":"oci-delta","image":"fixture:1","already_present":true}`，退出成功，无实际网络。生成记录 `{ "module": "api", "measurement": "unavailable", "sent_bytes": null, "received_bytes": null, "status": "SUCCEEDED" }`。这符合现有谨慎未知语义，但无法给脚本化复杂发布完整、准确地统计已确认跳过的模块。

**建议**：在不允许任意标签伪造计数或结果的前提下，增加共享 helper 产生的结构化、可识别的转发结果契约，让外层可以识别经同一共享 helper 实际核验的 `skipped`，并绑定已声明的模块、镜像/目标及报告序号；其他缺少精确统计或不可信输出继续记录 null。考虑单独记录真正发生的传输和未执行传输，不把它们混为一谈。测试应覆盖多个模块混合真实 rsync、skipped、未知/失败，并确保任意业务脚本的描述标签不能注入计数或成功状态。

**ZipPOS 当前处理**：启用统一 JSONL，实测 rsync 字节与标签由新引擎记录；保留原私有 per-release JSON，记录各模块实测字节、已存在跳过和未知值，云端发布仍以实际镜像摘要及版本清单为准。

## 3. 冻结二进制经外部脚本再次调用自身时继承 PyInstaller 内部身份（高优先级，已复现）

**现状**：`src/devtool_core/runtime/__init__.py:external_environment` 为冻结程序恢复 `LD_LIBRARY_PATH`；仅当此次直接调用的 `executable` 与 `sys.executable` 相同时设置 `PYINSTALLER_RESET_ENVIRONMENT=1`。若引擎启动普通 Python/Shell 项目脚本，再由脚本调用同一 Devtool 二进制，其进程仍继承 `_PYI_*` 内部身份。PyInstaller 将其错误地当作同一应用的子进程，父可执行文件却已是 Python/Shell。

**实测**：以最新独立二进制在临时根目录创建 `devtool.json`，`commands.probe` 为 `python3 -c 'import subprocess,sys; subprocess.run([sys.argv[1], "--version"], check=True)' /absolute/devtool`。直接执行该二进制 `--version` 成功；通过 `devtool probe` 嵌套调用时，内层退出 255，错误为 `[PYI-...:ERROR] Security validation failure: parent process has different executable!`。外层任务失败。ZipPOS 的 `devtool test tool` 因两个测试从 Python 内调用原生 `devtool plan` 出现相同错误；将外部调用环境按下面方式清理后恢复。

**建议**：在冻结引擎启动任何独立外部进程时统一清理 PyInstaller 私有 `_PYI_*` 环境，并设置独立重新提取所需的 `PYINSTALLER_RESET_ENVIRONMENT=1`（注意保留明确的内部 helper 调用契约和系统原始动态库路径）。不要仅判断即时子进程的可执行文件。加上“无 Python 基线容器内调用 shell 再调用同一二进制”的二进制回归，以及有 Python 的外部项目脚本嵌套调用本地 helper 的回归。

**ZipPOS 当前处理**：在所有项目脚本需要再次调用冻结 Devtool 时复用已有 `remote_release.direct_environment()` 清理身份及库加载环境；验证真实远端 OCI helper 和新原生计划均成功。该绕行不应由每个接入项目重复实现。

## 已符合需求、无需改动的能力

严格 JSON、独立配置及根目录选择、原生任务依赖/条件分支、单命令透传、构建与部署分离、`update` 显式服务更新、传输标签/历史均可正常适配。`--check` 与业务脚本的同名参数冲突是已文档化的边界，使用 `-- --check` 即可；多步构建参数改用原生配置选项，不需要恢复旧 backend 委托。
