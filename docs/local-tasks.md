# 本地电脑派活（可选，进阶）

让她在主人私聊里把任务派给你自己的电脑：云端网关排队，电脑上的 Worker 长轮询领走，用 DSH（DeepSeek Harness）无头模式执行，结果以文字或 QQ 文件发回。

> 这等于允许一个聊天机器人在你电脑上跑任务。只在你理解下面的限制时开启。目前只在 Windows 上用过，需要自己准备 DSH 环境，不保证开箱即用。

## 安全设计

- 工具只在主人私聊里出现，网关另有 `GATEWAY_ALLOWED_CHATS` 名单。
- 任务只能点名 `worker.toml` 里配置的工作区别名，写不了路径。
- 指令作为单个参数传给 DSH，不经过 shell；并发 1，超时杀整棵进程树。
- Worker 启动时检查权限参数（`--profile qq-headless --permission-mode qq-worker --approval-policy never`），缺了就拒绝启动。请使用一份**干净、未经修改**的 DSH，并确认它的 `workspace-write` 沙箱确实拦得住工作区外的写入。

## 步骤

1. `config/local.toml` 里设 `local_tasks = true`，重新 `setup.py apply`，重启 MaiBot。
2. 电脑上装 Node、DSH（单独一个目录）、uv；在 DSH 里建一个名为 `qq-headless` 的 profile：沙箱 `workspace-write`，只提供 `qq-worker`（审批 never）和 `read-only` 两个权限预设。
3. SSH：在 `~/.ssh/config` 里配 `Host qqtunnel`，把本地 `127.0.0.1:18787` 转到服务器 `127.0.0.1:8787`。建议用只能做端口转发的专用账号和密钥。
4. 把服务器 `runtime/secrets/gateway.env` 里的 `GATEWAY_WORKER_TOKEN` 存到电脑的 `%USERPROFILE%\.qq-digital-life\worker-token`（别发到任何聊天里）。
5. `copy worker\worker.example.toml worker\worker.toml`，改路径。
6. `pwsh -NoProfile -File worker\run-worker.ps1` 试跑；`worker\install-worker-task.ps1` 注册登录自启。

可选环境变量：`QDL_SSH`（ssh 路径）、`QDL_WORKER_VENV`（Worker 的 Python 环境位置）、`QDL_BACKUP_DIR`。

## 读链接中转

`worker.toml` 里填 `opencli_command` 后，`read_link` 遇到需要登录态的站点（知乎、小红书、微博、B站 AI 总结）会借你电脑上 Chrome 里的 [OpenCLI](https://github.com/jackwener/opencli) 读取。只会执行 `worker/links.py` 里列出的只读命令。
