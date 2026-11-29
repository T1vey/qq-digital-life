<p align="center">
  <img src="assets/cover.png" alt="qq-digital-life：住在你 QQ 里的数字生命" width="100%">
</p>

# qq-digital-life

**住在你 QQ 里的数字生命。** 她全天在线，有自己的日程和脾气：替你听歌、看视频、上网查资料，记你交代的事，慢慢攒出对你的印象，偶尔主动找你。

基于 [MaiBot](https://github.com/Mai-with-u/MaiBot) + [NapCat](https://github.com/NapNeko/NapCatQQ)，一台 2 核 4 GB 的云服务器就能跑，模型费用可以设月度上限。

[![test](https://github.com/T1vey/qq-digital-life/actions/workflows/test.yml/badge.svg)](https://github.com/T1vey/qq-digital-life/actions/workflows/test.yml)
![license](https://img.shields.io/badge/license-GPL--3.0-blue)
![MaiBot](https://img.shields.io/badge/MaiBot-1.4.8-8fd6a0)
![python](https://img.shields.io/badge/python-3.11%2B-3776ab)

> *English: an always-online companion living in your QQ chats, built as plugins on top of MaiBot. It listens to songs, watches videos, browses the web, keeps your notes and reminders, builds a portrait of you over time, and stays within a monthly model budget. Docs and prompts are in Chinese.*

## 她能做什么

| | |
|---|---|
| **自己的一天** | 每天排一张日程；白天有一两段「功课」：按你的兴趣和你聊天里提过的东西，去 B站 听歌、看视频，或上网读资料，写笔记、记进长期记忆 |
| **听和看** | 你发歌或 B站 视频，她真的把音频、画面交给多模态模型听完看完再聊 |
| **主动找你** | 有想分享的东西、挂念你之前说过的事时会开口；偶尔换个花样给点惊喜 |
| **小助理** | 「明早八点叫我」到点提醒；没时间的事记进小本子 |
| **关系和时间感** | 每天整理一次对你的印象和亲近程度（会升也会降）；知道现在几点、认识了多久、上次聊是什么时候 |
| **表达** | 打字、表情回应、已读和「正在输入」、分享 B站 卡片和网易云歌曲；可选语音合成 |
| **别老套** | 自动发现自己的口头禅和套路并避开 |
| **预算** | 按真实单价算每月花销，超过档位就逐级少做花钱的事 |
| **运维** | 掉线提醒、健康日报、每日备份；可选：派任务给你自己的电脑 |

私聊里的工具、语音、主动搭话和记忆**只对主人开放**；群里只是一个普通群友。

## 结构

```mermaid
flowchart LR
  QQ((QQ)) <--> NapCat
  NapCat <-->|OneBot WS| MaiBot
  subgraph MaiBot
    A[SnowLuma 适配器]
    P[自写插件<br/>life · share · links · presence · voice · tasks]
    M[(长期记忆)]
  end
  MaiBot -->|国内直连| LLM[DeepSeek / 百炼]
  P -->|听歌看视频| Omni[qwen omni]
  P <--> Gateway[网关<br/>通知箱 · 掉线提醒]
  Gateway -. SSH 隧道 .-> Worker[你电脑上的 Worker<br/>可选]
```

## 快速开始

需要：Linux 服务器（实测 2 核 4 GB，常驻约 1.5 GB 内存）、Docker Compose、[uv](https://docs.astral.sh/uv/)、一个**专门给她用的 QQ 小号**、DeepSeek 和阿里云百炼的 API Key。

```bash
git clone https://github.com/T1vey/qq-digital-life /opt/qq-digital-life && cd /opt/qq-digital-life
cp config/local.example.toml config/local.toml     # 填 QQ 号和 key
sudo uv run --with tomlkit python scripts/setup.py init
docker compose up -d                               # 国内构建网关可加 PIP_INDEX=https://mirrors.cloud.tencent.com/pypi/simple
# 浏览器里：NapCat 扫码登录她的号；MaiBot WebUI 装适配器（详见 docs/setup.md）
sudo uv run --with tomlkit python scripts/setup.py apply --bot-id <runtime/maibot/bots 下的目录名>
docker compose restart maibot
```

完整步骤和排错见 **[部署指南](docs/setup.md)**。

## 费用参考

默认用 DeepSeek V4.1 Flash（聊天、规划、看图）、百炼 `qwen3.8-omni-flash`（听和看）和百炼向量模型。按一个人日常聊天的实测用量推算，大约 **0.6–0.8 元/天**；听一首歌约 0.002 元，看两分钟视频约 0.005 元。上限默认 30 元/月，在 `config/local.toml` 里改。语音合成（Breeze）单独计费，不在预算里。价格以各家官网为准。

## 文档

- [部署指南](docs/setup.md)：从空服务器到她回你第一句
- [功能和配置](docs/features.md)：每个插件、开关和预算档位
- [运维](docs/operations.md)：日志、备份、掉线、升级、回滚
- [本地电脑派活](docs/local-tasks.md)（可选，进阶）
- [伊蕾娜人格](persona/elaina/README.md)：性格是怎么写的，怎么换成你的角色

## 已知限制

- 提示词默认主人是男性（用「他」称呼）；需要改的话全局替换插件里的提示词。
- 你发的**音频文件**她还打不开（能听链接和 QQ 语音）；YouTube 视频只能读文字。
- 聊天游戏里的掷骰由模型编，没有真骰子；MaiBot 的消息切分上限会把部分换行合并成空格。
- B站、网易云用的是公开网页接口，对方改了就可能失效。
- 只在 MaiBot **1.4.8**（compose 里固定了镜像）上测过。

## 重要声明

- **账号风险：** 使用第三方 QQ 协议端违反 QQ 服务条款，账号可能被限制或封禁。请用小号，风险自负。
- **隐私：** 聊天内容会发给你配置的模型服务商；记忆和聊天记录存在你自己的服务器上。别把 `runtime/`、`config/local.toml` 提交到任何仓库。
- **同人声明：** `persona/elaina` 是基于《魔女之旅》角色的非官方同人设定，与原作者、出版社及动画制作方无关，不含原作台词和图片，仅供个人非商业使用。权利方有异议请提 issue，会立即下架。

## 许可

代码以 [GPL-3.0](LICENSE) 发布。依赖的第三方项目见 [NOTICE.md](NOTICE.md)。
