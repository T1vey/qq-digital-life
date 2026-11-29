# 运维

## 看她在干什么

```bash
docker compose logs --since 30m --no-log-prefix maibot | sed "s/\x1b\[[0-9;]*m//g" | tail -80
```

- 她发了什么：找 `消息发送服务`；插件在干什么：找 `plugin.qq_companion_`。
- 每轮完整提示词在 `runtime/maibot/bots/<id>/logs/maisaka_prompt/`，查「她为什么这么回」先看这里。

## 改配置和插件

- `bot_config.toml`、`model_config.toml`、模型目录改了会热重载。
- 插件文件一变，插件运行时会自动重启。改前先备份。
- `git pull` 后重新跑 `setup.py apply`；它不覆盖插件的 `state.json` 和你改过的 `interests.json`。

## QQ 掉线

网关的看门狗会提醒（QQ 掉了就排给本地 Worker 弹通知）。先看 NapCat 是否自己恢复；不行就开 NapCat WebUI 快速登录或重新扫码。掉线期间的消息她收不到。

同一个号不要在两处协议端登录，会互相挤下线。

## 健康检查和日报

`health/healthcheck.py` 每 10 分钟读 MaiBot 日志：首选模型持续失败、语音失败、插件没加载、你发了消息她没回、她对你说了技术词，会用她的号私聊你「【监控】…」；每天 9 点后发前一天的日报。网关接口：`curl http://127.0.0.1:8787/healthz`。

## 备份和恢复

`deploy/backup/make_backup.py` 打包各实例的 `data/`、`config/` 和网关数据库到 `backups/`（保留 7 份，不含任何密钥）。

想自动拉到自己电脑：服务器建一个只读账号 `qqbackup`，在它的 `authorized_keys` 里把密钥限定为
`restrict,command="cat /opt/qq-digital-life/backups/latest.tar.gz"`，电脑上配 SSH `Host qqbackup`，用 `worker/pull-backup.ps1`（`install-backup-task.ps1` 注册每日任务）。账号的 shell 要用 `/bin/sh`，`nologin` 会让限定命令跑不了。

恢复：停 `maibot`，把备份里对应实例的 `data/`、`config/` 拷回去，再启动。密钥和插件设置用 `setup.py` 重新生成。

## 升级

镜像在 `docker-compose.yml` 里固定了 digest。插件依赖 MaiBot 内部行为（Hook 名、数据库表结构、会话 ID 算法），升级 MaiBot 前请先在测试实例上跑一遍。

## 测试

```bash
uv run pytest -q
```

装了 numpy 和一份干净的 DSH 运行时才会跑全部用例，否则个别用例跳过。
