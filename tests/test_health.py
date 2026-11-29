"""服务器健康检查：认日志行、首选模型连续失败和恢复、没回消息、技术词、日报、网关 /internal/notify。"""

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "health"))
import health_logic as H  # noqa: E402

WHO = H.Who()
BASE = datetime(2026, 11, 25, 14, 0, 0, tzinfo=timezone.utc).timestamp()  # 北京时间 22:00


def line(offset: float, text: str) -> str:
    """造一行 docker logs -t 的输出；offset 秒，从 11-25 14:00:00 UTC（北京时间 22:00）算。"""
    ts = datetime.fromtimestamp(BASE + offset, timezone.utc)
    return ts.strftime("%Y-%m-%dT%H:%M:%S") + f".{int((offset % 1) * 1e6):06d}000Z [MaiBot] 11-25 22:00:00 " + text


def events(*lines):
    return H.attach_reasons([e for e in (H.parse_line(l, WHO) for l in lines) if e])


def test_parse_real_lines():
    got = events(
        line(1, "[所见] [主人的私聊] 主人: [语音: 你还买本子？]"),
        line(1.5, "[麦麦推理引擎] [主人的私聊] 开始思考 轮次=1 历史消息=103"),
        line(2, "[模型] 任务 'maisaka.replyer' 的模型 'gemini-4-hydrogen-low' 遇到不可重试的HTTP错误: 参数不正确"),
        line(2.1, "  底层异常: ClientError | 400 FAILED_PRECONDITION. {'error': {'code': 400, 'message': 'User location is not supported for the API use.', 'status': 'FAILED_PRECONDITION'}}"),
        line(3, "[plugin.qq_companion_voice] 合成语音 12 字，情绪=日常，1 次（衰减 50 ms），响度 +11.5 dB，用时 3.1s"),
        line(4, "[消息发送服务] [20002:qq:snowluma_gateway] [主人的私聊] 伊蕾娜: 买来记账用的呀，不是看的"),
        line(5, "[扩展插件] 加载插件失败 [local.qq-digital-life-links]: unterminated f-string literal (detected at line 165) (plugin.py, line 165) exception=Traceback"),
        line(6, "[麦麦推理引擎] [主人的私聊] [正文工具调用] Planner 1/1: 工具=read_link 调用ID=call_00_x"),
        line(7, "[所见] [主人、群友甲、小伊] 群友甲: 在吗"),
        line(8, "[记忆内核] [sdk] 记忆运行时初始化完成，向量通道尚不可用: state=verification_pending, code=embedding_fingerprint_unavailable"),
        line(9, "无关的一行"),
        "不是日志格式的行",
    )
    kinds = [e.kind for e in got]
    assert kinds == ["in_owner", "think_owner", "model_fail", "voice_ok", "out_owner", "plugin_fail", "tool", "in_other", "memory"]
    assert got[0].detail == "[语音: 你还买本子？]"
    assert got[2].detail == "maisaka.replyer" and got[2].extra == "gemini-4-hydrogen-low｜User location is not supported for the API use."
    assert got[5].detail == "local.qq-digital-life-links" and "exception" not in got[5].extra
    assert got[8].detail == "degraded" and got[8].extra == "embedding_fingerprint_unavailable"
    assert got[1].ts - got[0].ts == 0.5  # 小数秒保留


def test_same_second_lines_all_counted():
    state = H.State()
    H.ingest(state, events(line(10.1, "[所见] [主人的私聊] 主人: 一"), line(10.2, "[所见] [主人的私聊] 主人: 二")))
    assert state.days["2026-11-25"]["他发"] == 2


def gemini_fail(t):
    return [line(t, "[模型] 任务 'maisaka.replyer' 的模型 'gemini-4-hydrogen-low' 遇到不可重试的HTTP错误: 参数不正确"),
            line(t + 0.1, "  底层异常: ClientError | 400. {'error': {'message': 'User location is not supported for the API use.'}}")]


def reply_done(t):
    return line(t, "[言语] 回复生成完成 耗时=2.60s 重生成=0 续写=0 已选表达=[1]")


def test_model_failing_alert_then_recovery():
    state = H.State()
    lines = []
    for t in (60, 300, 600):
        lines += [*gemini_fail(t), reply_done(t + 3)]  # 每次失败后备用模型写完
    H.ingest(state, events(*lines))
    now = BASE + 700  # 北京时间 22:11，不在夜间静默
    sent = H.due(state, H.evaluate(state, now), now)
    assert len(sent) == 1 and "写回复的首选模型（gemini-4-hydrogen-low）两小时写回复 3 次里失败了 3 次" in sent[0].text
    assert "User location is not supported" in sent[0].text
    # 冷却内不重复；时间过去但没有新的成功回复，也不算恢复
    later = BASE + 600 + H.WINDOW + 60
    assert H.due(state, H.evaluate(state, BASE + 1300), BASE + 1300) == []
    assert H.due(state, H.evaluate(state, later), later) == []
    # 又写了两次、首选模型没失败 → 恢复；之后再坏还会提醒
    H.ingest(state, events(reply_done(H.WINDOW + 700), reply_done(H.WINDOW + 800)))
    sent = H.due(state, H.evaluate(state, BASE + H.WINDOW + 900), BASE + H.WINDOW + 900)
    assert [a.key for a in sent] == ["model:maisaka.replyer:up"] and "恢复了" in sent[0].text
    assert "model:maisaka.replyer" not in state.alerted
    assert state.days["2026-11-25"]["失败:maisaka.replyer"] == 3


def test_sparse_failures_at_night_still_alert():
    # 11-25 夜里：聊得少，每次写回复都失败，但半小时凑不够 3 次
    state = H.State()
    lines = []
    for t in (0, 2400, 4800):
        lines += [*gemini_fail(t), reply_done(t + 3)]
    H.ingest(state, events(*lines))
    assert [a.group for a in H.evaluate(state, BASE + 4900)] == ["model"]


def test_occasional_failures_among_many_replies_are_fine():
    state = H.State()
    lines = [reply_done(t) for t in range(0, 3000, 300)]  # 10 次
    for t in (100, 1100, 2100):
        lines += gemini_fail(t)
    H.ingest(state, events(*sorted(lines)))
    assert H.evaluate(state, BASE + 3100) == []


def test_two_failures_are_not_an_alert():
    state = H.State()
    H.ingest(state, events(*gemini_fail(60), *gemini_fail(120)))
    assert H.evaluate(state, BASE + 200) == []


def test_unanswered_only_alerts_when_something_went_wrong():
    # 她看了、没出错、就是没回：只计数，不提醒
    state = H.State()
    H.ingest(state, events(line(0, "[所见] [主人的私聊] 主人: 晚安"),
                           line(2, "[麦麦推理引擎] [主人的私聊] 开始思考 轮次=1 历史消息=3")))
    assert H.evaluate(state, BASE + 400) == [] and state.days["2026-11-25"]["没回"] == 1
    # 她根本没开始看（比如 MaiBot 正在重启）：提醒
    state = H.State()
    H.ingest(state, events(line(0, "[所见] [主人的私聊] 主人: 回我"), line(30, "[所见] [主人的私聊] 主人: 在吗")))
    assert H.evaluate(state, BASE + 200) == []  # 还没到 5 分钟
    alerts = H.evaluate(state, BASE + 30 + H.REPLY_GRACE + 1)
    assert len(alerts) == 1 and "22:00 发的「回我」她没回（她根本没开始看）" in alerts[0].text
    assert state.bursts == []
    # 回了就不算
    state = H.State()
    H.ingest(state, events(line(0, "[所见] [主人的私聊] 主人: 吃了吗"),
                           line(9, "[消息发送服务] [x] [主人的私聊] 伊蕾娜: 吃了")))
    assert H.evaluate(state, BASE + 1000) == [] and "没回" not in state.days["2026-11-25"]


def test_tech_word_and_plugin_alerts_and_quiet_hours():
    state = H.State()
    alerts = H.ingest(state, events(
        line(0, "[消息发送服务] [x] [主人的私聊] 伊蕾娜: 语音现在发不了，插件一直报错"),
        line(1, "[扩展插件] 加载插件失败 [local.qq-digital-life-voice]: 插件 local.qq-digital-life-voice 必须实现 on_load() exception=x"),
        line(2, "[maisaka_builtin_reply] [主人的私聊] 生成语音附件失败: 插件 LLM Provider 返回失败")))
    assert [a.group for a in alerts] == ["leak", "plugin", "voice"]
    night = BASE + 4 * 3600  # 北京时间 02:00
    sent = H.due(state, alerts, night)
    assert [a.group for a in sent] == ["plugin"]  # 夜里只发急的


def test_daily_report_text():
    counts = {"他发": 40, "她回": 35, "没回": 1, "写回复": 30, "失败:maisaka.replyer": 20,
              "原因:maisaka.replyer": ["User location is not supported for the API use."], "语音": 4, "改成只发语音": 2,
              "读链接": 3, "工具:submit_local_task": 1, "插件加载失败": 2, "重启": 1, "没回明细": ["22:30「回我」她根本没开始看"],
              "监控提醒": 3}
    text = H.daily_report("2026-11-25", counts, worker_hours=6.5, memory="degraded（embedding_fingerprint_unavailable）",
                          alerts_sent=3)
    assert text.startswith("【日报】11-25")
    for part in ("你发了 40 条，她回了 35 条；没回上 1 次", "首选模型失败 20 次", "User location", "语音 4 条",
                 "读链接 3、派活给电脑 1", "电脑在线约 6.5 小时", "向量检索还在降级运行", "插件没加载上 2 次",
                 "MaiBot 重启 1 次", "没回：22:30", "发过 3 条监控提醒"):
        assert part in text, part
    quiet = H.daily_report("2026-11-25", {"他发": 2, "她回": 2, "写回复": 2}, worker_hours=None, memory="ok", alerts_sent=0)
    assert "首选模型都正常" in quiet and "异常" not in quiet and "电脑" not in quiet


def test_state_roundtrip():
    state = H.State(last_ts=5.0, memory="ok")
    state.bump(BASE, "他发")
    again = H.State.load(state.dump() | {"unknown_key": 1})
    assert again.last_ts == 5.0 and again.days == state.days


def test_gateway_notify_endpoint(tmp_path):
    from fastapi.testclient import TestClient
    from gateway.app import create_app
    from gateway.config import Settings
    settings = Settings(worker_token="w", mcp_token="m", db_path=str(tmp_path / "g.db"), watchdog_interval_sec=3600,
                        default_chat="private:123", napcat_http_url="http://napcat")
    app = create_app(settings)
    sent = []

    async def fake_send(text):
        sent.append(text)
        return False  # QQ 发不出去

    app.state.watchdog.send = fake_send
    client = TestClient(app)
    assert client.post("/internal/notify", json={"text": "x"}).status_code == 401
    body = client.post("/internal/notify", json={"text": "【日报】11-25"}, headers={"X-Auth-Token": "w"}).json()
    assert body == {"ok": True, "sent": False} and sent == ["【日报】11-25"]
    queued = client.get("/internal/alerts", headers={"X-Auth-Token": "w"}).json()["alerts"]
    assert [a["text"] for a in queued] == ["【日报】11-25"]  # 排给电脑弹通知
    assert client.post("/internal/notify", json={"text": ""}, headers={"X-Auth-Token": "w"}).status_code == 422


def test_memory_startup_warning_then_enabled_is_ok():
    # 每次启动先报不可用，1 秒后后台探测把向量库启用：算正常
    state = H.State()
    H.ingest(state, events(
        line(0, "[记忆内核] [sdk] 记忆运行时初始化完成，向量通道尚不可用: state=verification_pending, code=embedding_fingerprint_unavailable"),
        line(1, "[A_Memorix.VectorSpaces] 模型向量库已启用: model=qwen3.7-text-embedding, space=08f1")))
    assert state.memory == "ok"
    text = H.daily_report("2026-11-25", {"他发": 1, "她回": 1}, worker_hours=None, memory=state.memory, alerts_sent=0)
    assert "降级" not in text
    # 一直没等到启用：还是降级
    state = H.State()
    H.ingest(state, events(line(0, "[记忆内核] [sdk] 记忆运行时初始化完成，向量通道尚不可用: state=x, code=embedding_fingerprint_unavailable")))
    assert state.memory.startswith("degraded")
