"""语音插件的纯函数。合成本身只在服务器上实测。"""

import importlib.util
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_voice" / "voice_text.py"
_spec = importlib.util.spec_from_file_location("voice_text", _PATH)
V = importlib.util.module_from_spec(_spec)
sys.modules["voice_text"] = V
_spec.loader.exec_module(V)


def test_speakable_cleans():
    assert V.speakable("想得美😏，一张五百——[得意]\n白天再说~") == "想得美，一张五百，白天再说"
    assert V.speakable("（叹气）行吧") == "行吧"
    assert V.speakable("🙂") == ""


def reply_tool(wrapped=True):
    # MaiBot 1.4.8 里真实的参数名是 attach_voice
    fn = {"name": "reply", "parameters": {"type": "object", "properties": {"msg_id": {}, "attach_voice": {}},
                                          "required": ["attach_voice"]}}
    return {"type": "function", "function": fn} if wrapped else fn


def test_strip_voice_param_both_shapes():
    other = {"type": "function", "function": {"name": "wait", "parameters": {"properties": {"voice": {}}}}}
    for wrapped in (True, False):
        defs, changed = V.strip_voice_param([other, reply_tool(wrapped)])
        assert changed
        fn = defs[1]["function"] if wrapped else defs[1]
        assert "attach_voice" not in fn["parameters"]["properties"] and "msg_id" in fn["parameters"]["properties"]
        assert fn["parameters"]["required"] == []
        assert defs[0] is other  # 别的工具不动


def test_describe_voice_param_keeps_enum():
    tool = reply_tool()
    tool["function"]["parameters"]["properties"]["attach_voice"] = {"type": "string", "enum": ["voice_only", "with_text"],
                                                             "description": "平时省略。"}
    defs, changed = V.describe_voice_param([tool], "收到语音就用语音回")
    voice = defs[0]["function"]["parameters"]["properties"]["attach_voice"]
    assert changed and voice["description"] == "收到语音就用语音回" and voice["enum"] == ["voice_only", "with_text"]
    assert tool["function"]["parameters"]["properties"]["attach_voice"]["description"] == "平时省略。"  # 原定义不被改


def test_strip_voice_param_noop():
    defs, changed = V.strip_voice_param([{"type": "function", "function": {"name": "reply", "parameters": {"properties": {}}}}])
    assert not changed


def test_dryness_separates_dry_from_reverb():
    np = __import__("pytest").importorskip("numpy")
    import io
    import wave

    _p = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_voice" / "dryness.py"
    spec = importlib.util.spec_from_file_location("dryness", _p)
    D = importlib.util.module_from_spec(spec)
    sys.modules["dryness"] = D
    spec.loader.exec_module(D)

    rate = 16000

    def render(tail_seconds):
        out = []
        rng = np.random.default_rng(0)
        for _ in range(6):  # six "words": 0.3 s tone, then an exponential tail, then silence
            t = np.arange(int(0.3 * rate)) / rate
            word = 0.5 * np.sin(2 * np.pi * 220 * t)
            tail_t = np.arange(int(0.6 * rate)) / rate
            tail = 0.5 * np.exp(-tail_t * 6.9 / tail_seconds) * rng.standard_normal(len(tail_t)) * 0.7
            out += [word, tail, np.zeros(int(0.3 * rate))]
        x = np.concatenate(out)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
            w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
        return buf.getvalue()

    assert D.decay_ms(render(0.05)) < 160      # 50 ms tail = dry
    assert D.decay_ms(render(0.5)) > 160       # 500 ms tail = reverb


def test_parse_mood():
    assert V.parse_mood("不耐烦") == "不耐烦"
    assert V.parse_mood("情绪：开心。") == "开心"
    assert V.parse_mood("") == V.DEFAULT_MOOD == "日常"
    assert V.parse_mood("生气") == "日常"  # 不在列表里就按日常
    assert all(V.MOODS[m] for m in V.MOODS) and "日常" in V.MOODS


def test_mood_prompt_lists_all_moods():
    prompt = V.mood_prompt("好困啊")
    assert "好困啊" in prompt and all(m in prompt for m in V.MOODS)


def test_normalize_raises_quiet_speech_without_clipping():
    np = __import__("pytest").importorskip("numpy")
    import io, wave
    sys.path.insert(0, str(_PATH.parent))
    from dryness import normalize, pcm_mono, speech_rms_db
    rate = 24000
    t = np.arange(rate) / rate
    x = 0.02 * np.sin(2 * np.pi * 220 * t) * (t < 0.6)  # 很小声的一段，后面是静音
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes((x * 32767).astype("<i2").tobytes())
    out, gain = normalize(buf.getvalue())
    y, _ = pcm_mono(out)
    assert gain > 10 and abs(speech_rms_db(y, rate) + 19) < 0.5
    assert np.abs(y).max() <= 10 ** (-1 / 20) + 1e-3  # 峰值不过 -1 dBFS
    loud, g2 = normalize(out)
    assert g2 == 0.0 and loud == out  # 已经够响就不动


def test_describe_voice_param_can_narrow_enum():
    tool = reply_tool()
    tool["function"]["parameters"]["properties"]["attach_voice"] = {"type": "string", "enum": ["voice_only", "with_text"]}
    defs, _ = V.describe_voice_param([tool], "只发语音", enum=["voice_only"])
    assert defs[0]["function"]["parameters"]["properties"]["attach_voice"]["enum"] == ["voice_only"]
    assert tool["function"]["parameters"]["properties"]["attach_voice"]["enum"] == ["voice_only", "with_text"]


def test_force_voice_only_rewrites_with_text():
    # 11-25 22:06 存下来的 planner 输出就是这个样子
    item = {"item_type": "FunctionCallItem", "meta": {"item_id": "x"},
            "tool_call": {"call_id": "c1", "func_name": "reply",
                          "args": {"attach_voice": "with_text", "msg_id": "500000001", "reply_style": "简短表达"}}}
    other = {"item_type": "FunctionCallItem", "tool_call": {"func_name": "read_link", "args": {"url": "with_text"}}}
    text = {"item_type": "TextItem", "text": "with_text"}
    out, changed = V.force_voice_only([text, item, other])
    assert changed == 1 and out[1]["tool_call"]["args"]["attach_voice"] == "voice_only"
    assert out[1]["tool_call"]["args"]["msg_id"] == "500000001" and out[0] is text and out[2] is other
    assert item["tool_call"]["args"]["attach_voice"] == "with_text"  # 原对象不被改
    # 参数是 JSON 字符串的写法
    raw = {"tool_call": {"name": "reply", "arguments": '{"attach_voice": "with_text"}'}}
    out, changed = V.force_voice_only([raw])
    assert changed == 1 and '"voice_only"' in out[0]["tool_call"]["arguments"]
    # 已经是 voice_only、或者没带语音的，不动
    assert V.force_voice_only([{"tool_call": {"func_name": "reply", "args": {"attach_voice": "voice_only"}}}])[1] == 0
    assert V.force_voice_only([{"tool_call": {"func_name": "reply", "args": {}}}])[1] == 0
