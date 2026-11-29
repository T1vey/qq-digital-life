# 部署指南

在一台全新的 Linux 服务器上从零部署。下面假设仓库放在 `/opt/qq-digital-life`。

## 0. 准备

| 东西 | 说明 |
|---|---|
| 服务器 | 实测 2 核 4 GB、60 GB 盘（Docker 29、Compose v5）。不需要向公网开放任何端口 |
| uv | `curl -LsSf https://astral.sh/uv/install.sh \| sh`（只用来跑配置脚本和测试） |
| 她的 QQ | 专门的小号，手机 QQ 上登录着，用来扫码 |
| DeepSeek Key | https://platform.deepseek.com |
| 百炼 Key | 阿里云百炼控制台（备用模型、记忆向量、听歌看视频） |
| Breeze（可选） | 语音合成。注册后设计一个音色，拿到 API Key 和 voice_id |

## 1. 填配置

```bash
cd /opt/qq-digital-life
cp config/local.example.toml config/local.toml
chmod 600 config/local.toml
nano config/local.toml
```

必填：`[owner] qq`、`[bot] qq`、`[keys] deepseek`、`[keys] bailian`。

## 2. 生成口令并启动

配置脚本要写 `runtime/`（容器以 root 运行），用 root 执行。uv 装在普通用户下时写成 `sudo env "PATH=$PATH" uv …`。

```bash
sudo uv run --with tomlkit python scripts/setup.py init
docker compose up -d
```

`init` 会生成网关和 NapCat 的口令（`runtime/secrets/`）和 NapCat 的 OneBot 配置。国内服务器拉镜像慢时先配 Docker 镜像加速；网关构建时可以 `PIP_INDEX=https://mirrors.cloud.tencent.com/pypi/simple docker compose up -d`。

## 3. 打开两个管理页面

服务只监听服务器的 127.0.0.1。在你自己的电脑上转发端口：

```bash
ssh -L 18001:127.0.0.1:18001 -L 6099:127.0.0.1:6099 <user>@<server>
```

- **NapCat** http://127.0.0.1:6099/webui ，口令在 `runtime/napcat/config/webui.json` 的 `token`。扫码登录她的号。
- **MaiBot** http://127.0.0.1:18001 ，口令在 `runtime/maibot/host/webui.json`。

## 4. 装 QQ 适配器

首次启动 MaiBot 会自动建一个 Bot 实例，目录是 `runtime/maibot/bots/<id>/`，记下这个 `<id>`。

在 MaiBot WebUI 里进入这个 Bot 的插件市场，安装 **SnowLuma 适配器**（`maibot-team.snowluma-adapter`，实测 1.3.3）并启用一次，让它生成 `config.toml`。

## 5. 应用配置

```bash
ls runtime/maibot/bots
sudo uv run --with tomlkit python scripts/setup.py apply --bot-id <id>
docker compose restart maibot
```

`apply` 做的事：

1. 把模型目录模板填上 key，合并进 `runtime/maibot/host/model_catalog.toml`；
2. 写任务分配（`config/model_config.toml`）、非人设设置（`config/bot_config.toml`）和人设（`persona/elaina/persona.toml`）到这个实例，原文件备份为 `.bak-setup`；
3. 安装插件并按你的 QQ 号生成各自的 `settings.json` / `secrets.json`（权限 600）；
4. 配好适配器连 NapCat 的地址和口令；
5. 生成健康检查配置。

可以反复运行。

## 6. 检查

```bash
docker compose logs --since 5m maibot | grep -E "扩展插件\] 已启动|加载插件失败"
```

应看到 `已加载=4（local.qq-companion-life, …），失败=0`（填了 Breeze 多一个语音插件，开了本地派活再多一个）。适配器日志里不再重连，说明接上了 NapCat。

然后用主人 QQ 给她发一句话。第一句回得慢一点是正常的（要建记忆索引）。

## 7. 定时任务（推荐）

```bash
sudo cp deploy/crontab.example /etc/cron.d/qq-digital-life
cd health && python3 healthcheck.py tick --dry-run     # 先试一次
```

健康检查靠日志里的昵称识别你的私聊；如果你的 QQ 昵称和 `[owner] name` 不同，在 `config/local.toml` 里填 `chat_name` 后重新 `apply`。

## 8. 个性化

- `runtime/maibot/bots/<id>/plugins/qq_companion_life/interests.json`：你的兴趣和自我介绍，决定她做什么功课。改完下一次检查就生效。
- `config/local.toml` 的 `[owner] name` / `[bot] name` / `persona_brief`：称呼和一句话人设。
- 想换角色：见 [persona/elaina/README.md](../persona/elaina/README.md)。

## 排错

| 现象 | 看哪里 |
|---|---|
| 她完全不回 | `docker compose logs --since 10m maibot`；确认适配器连上、模型没有 401/402 |
| 适配器一直重连 | NapCat 没登录（扫码后才开 WS）；或没跑过第二次 `apply`，口令没写进去 |
| 插件没加载 | `grep 加载插件失败`；确认 `plugins/*/settings.json` 存在 |
| 记忆报向量错误 | 百炼 key 或 `qwen3.7-text-embedding` 不可用；换嵌入模型需要重建向量库 |
| 访问不到 Breeze | 见 `deploy/proxy/config.example.yaml`，配 `proxy_url`，`docker compose --profile proxy up -d`。**NapCat 不要走代理** |
