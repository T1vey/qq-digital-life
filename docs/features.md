# 功能和配置

插件在 `maibot_plugin/`，`setup.py apply` 装进实例的 `plugins/`。纯逻辑放在 `*_logic.py`，有单元测试；联网部分在 `plugin.py` / `homework.py`。

| 插件 | 干什么 | 工具 / Hook |
|---|---|---|
| `qq_companion_life` | 日程、功课、听歌看视频、主动搭话、挂念、小本子、提醒、印象与亲近度、时间感、反套路、预算 | `listen_to_song` `watch_video` `notebook`；改写自带的 `schedule` / `web_search` 说明 |
| `qq_companion_share` | 发 B站 小程序卡片、网易云音乐卡片 | `share_bilibili_video` `share_netease_music` |
| `qq_companion_links` | 读链接文字（B站、网页、维基）；可选走你电脑上的浏览器读知乎、小红书等 | `read_link` |
| `qq_companion_presence` | 已读、正在输入、给消息贴表情 | `react_to_message` |
| `qq_companion_voice`（可选） | Breeze TTS 合成，按情绪换语气，挑最干净的一次；只在主人私聊、只发语音 | 注册 LLM Provider `breeze_voice` |
| `qq_companion_tasks`（可选） | 给你电脑派活、查进度 | `submit_local_task` `get_local_task_status` `check_local_computer` |

## life 插件

### settings.json

由 `setup.py` 生成，字段见 `settings.example.json`。常调的：

| 字段 | 说明 |
|---|---|
| `monthly_budget_yuan` | 每月模型预算（元） |
| `owner_name` / `bot_name` / `persona_brief` | 插件提示词里的称呼和一句话人设 |
| `rules` | 主动搭话的时段和频率（键见 `life_logic.py` 里的默认值） |
| `homework_rules` | 功课次数等（`homework_logic.py`） |
| `followup_rules` | 挂念扫描和过期时间（`followup_logic.py`） |

`secrets.json` 里的 `bili_cookie`、`ncm_cookie` 可留空；需要登录态时用 `deploy/media_login.py`。

### interests.json

```json
{"about_him": "他是做什么的、作息、最在意什么",
 "topics": [{"name": "好听的歌", "kind": "music", "weight": 3, "queries": ["编曲 好听"]}]}
```

`kind`：`music`（听）、`video`（读简介和热评）、`read`（上网搜索阅读）。

### 手动开关

在插件目录里 `touch` 下面的文件，下一次检查（约 1 分钟内）生效并删除：

| 文件 | 作用 |
|---|---|
| `force_ping` | 跳过门槛主动找一次 |
| `replan` | 重排今天的日程 |
| `homework_now` | 马上做一次功课（内容写 `music` / `video` / `read` 限定种类） |
| `followup_now` | 马上整理一次挂念的事 |
| `reflect_now` | 马上整理一次对主人的印象 |

## 预算档位

每 10 分钟从 MaiBot 的 `llm_usage` 表按单价（`budget_logic.py`）重算本月花销，加上插件直连的听看调用和搜索次数。

| 档位 | 触发 | 限制 |
|---|---|---|
| normal | | 全部功能 |
| saving | ≥ 75%，或比月度进度快 30% | 不看视频，功课每天最多一次 |
| tight | ≥ 92% | 只留聊天、听歌、主动搭话、每日整理 |
| over | ≥ 100% | 只剩聊天 |

换了模型记得更新 `OFFPEAK_PRICES`。语音合成不计入。

## 模型分工

见 `config/model_config.toml` 和 `config/model_catalog.toml`。默认：

| 任务 | 模型 |
|---|---|
| 规划（回不回、用什么工具） | DeepSeek Flash 开思考 → 关思考 → 千问 flash |
| 回复、杂活 | DeepSeek Flash → 千问 |
| 看图 | DeepSeek Flash（视觉）→ 千问 |
| 听语音 | DeepSeek ASR |
| 记忆向量 | 百炼 `qwen3.7-text-embedding` |
| 听歌、看视频 | 百炼 `qwen3.8-omni-flash`（插件直连） |
| 联网搜索 | DeepSeek 搜索 |

任何 OpenAI 兼容的服务都可以换进目录；DeepSeek 的联网搜索是 MaiBot 的适配器，换服务时看 MaiBot 文档。
