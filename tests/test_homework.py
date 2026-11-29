"""homework_logic：挑题、挑视频、他提过的东西、笔记解析、什么时候做功课、回复里带什么。"""

import importlib.util
import json
import random
import sys
from datetime import datetime
from pathlib import Path

import pytest

_DIR = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_life"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, _DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


H = _load("homework_logic")
L = _load("life_logic")


def at(hour, minute=0):
    return datetime(2026, 11, 26, hour, minute)


class Always(random.Random):
    def __init__(self, value):
        super().__init__(0)
        self.value = value

    def random(self):
        return self.value


def hw_slot(start="14:00", end="16:30"):
    return L.Slot(start=start, end=end, doing="做功课：找首歌听", homework=True)


# ── 挑题 ──────────────────────────────────────────────────────────────────
def test_mentions_come_first():
    st = H.HomeworkState(mentions=[{"what": "晴天 周杰伦", "kind": "music", "his_words": "编曲很屌", "at": ""}])
    task = H.choose_task(H.DEFAULT_INTERESTS, st, random.Random(1))
    assert task.origin == "mention" and task.kind == "music" and task.query == "晴天 周杰伦"
    assert task.his_words == "编曲很屌"


def test_interest_avoids_recent_queries():
    interests = {"topics": [{"name": "歌", "kind": "music", "weight": 1, "queries": ["a", "b"]}]}
    st = H.HomeworkState(done=[{"query": "a"}])
    for seed in range(10):
        assert H.choose_task(interests, st, random.Random(seed)).query == "b"


def test_empty_interests_fall_back_to_default():
    task = H.choose_task({"topics": []}, H.HomeworkState(), random.Random(3))
    assert task.origin == "interest" and task.query


def test_pick_video_length_play_and_done():
    items = [
        {"bvid": "BV1aaaaaaaaa", "title": "<em>晴</em>天", "duration": "3:32", "play": 900},
        {"bvid": "BV1bbbbbbbbb", "title": "合集", "duration": "31:54", "play": 99999},
        {"bvid": "BV1ccccccccc", "title": "做过的", "duration": "3:00", "play": 99999},
        {"bvid": "BV1ddddddddd", "title": "晴天 Hi-Res", "duration": "3:27", "play": 119569},
    ]
    v = H.pick_video(items, "music", {"BV1ccccccccc"})
    assert v["bvid"] == "BV1ddddddddd" and v["seconds"] == 207
    # 都没到播放门槛时退一步
    v2 = H.pick_video(items[:1], "music", set())
    assert v2["bvid"] == "BV1aaaaaaaaa" and v2["title"] == "晴天"
    assert H.pick_video(items[1:2], "music", set()) is None  # 太长的歌不要


# ── 他提过什么 ────────────────────────────────────────────────────────────
def test_parse_and_queue_mentions_dedupes():
    raw = '好的 [{"what":"晴天 周杰伦","kind":"music","his_words":"没人觉得晴天的编曲很屌吗"},' \
          '{"what":"x","kind":"music"},{"what":"S16 决赛","kind":"video"}]'
    found = H.parse_mentions(raw, at(10))
    assert [m.what for m in found] == ["晴天 周杰伦", "S16 决赛"]
    assert found[1].kind == "video"
    st = H.HomeworkState(done=[{"query": "S16决赛"}])
    assert H.queue_mentions(st, found) == 1
    assert H.queue_mentions(st, found) == 0  # 第二次不重复排
    assert [m["what"] for m in st.mentions] == ["晴天 周杰伦"]
    assert H.parse_mentions("没有", at(10)) == []
    assert H.parse_mentions("[broken", at(10)) == []


# ── 笔记 ──────────────────────────────────────────────────────────────────
def test_parse_note():
    raw = '```json\n{"note":"听完了，钢琴那几下切分是骨架——他说得对。","mood":"有点得意","mood_why":"想给他讲",' \
          '"share":true,"say":["你说的晴天我去听了","0:14 贝斯进来那下确实舒服"]}\n```'
    n = H.parse_note(raw)
    assert "——" not in n["note"] and n["share"] and len(n["say"]) == 2 and n["mood"] == "有点得意"
    assert not H.parse_note('{"note":"听完了没什么特别的","share":true,"say":[]}')["share"]  # 没话可说就不分享
    with pytest.raises(ValueError):
        H.parse_note('{"note":"短"}')
    with pytest.raises(ValueError):
        H.parse_note("no json")


def test_listen_prompt_forbids_lyrics():
    p = H.listen_prompt("晴天", "编曲很屌")
    assert "不要引用或转写歌词" in p and "编曲很屌" in p and "不是歌" in p


def test_note_prompt_is_about_him_and_honest_about_videos():
    task = H.Task(kind="video", query="q", why="他喜欢某游戏", origin="interest")
    video = {"bvid": "BV1x", "title": "决赛集锦", "author": "官方"}
    p = H.note_prompt(task, video, "材料", False, "主人，学生", ["他：好困"], 5.2, at(15))
    assert "主人" in p and "视频本身你没法看" in p and "5 小时前" in p and "他：好困" in p


def _done(st, now, share=True, origin="interest"):
    task = H.Task(kind="music", query="q", why="他喜欢编曲", origin=origin)
    video = {"bvid": "BV1ddddddddd", "title": "晴天", "author": "a"}
    note = {"note": "笔记内容在这里", "mood": "开心", "mood_why": "想讲给他听", "share": share, "say": ["你听这个"]}
    entry = H.make_entry(task, video, True, "0:14 贝斯进来", note, now)
    H.record_done(st, entry, note, now, "14:00")
    return entry


def test_record_done_updates_everything():
    st = H.HomeworkState(mentions=[{"what": "m", "kind": "music", "his_words": "", "at": ""}])
    entry = _done(st, at(14, 30), origin="mention")
    assert st.count_today == 1 and st.slots_done == ["14:00"] and st.mentions == []
    assert st.pending_share["bvid"] == "BV1ddddddddd" and st.mood["text"] == "开心"
    text = H.memory_text(entry)
    assert "伊蕾娜为 主人 做功课" in text and "晴天" in text and "11月26日" in text


def test_share_and_mood_expire():
    st = H.HomeworkState()
    _done(st, at(10))
    assert H.live_share(st, at(15))
    assert H.live_share(st, datetime(2026, 11, 27, 6))  # 20 小时后仍在（36h TTL）
    assert H.live_share(st, datetime(2026, 11, 27, 23)) == {} and st.pending_share == {} and st.pending_shares == []
    assert H.live_mood(st, at(15))
    assert H.live_mood(st, at(16, 30)) == {}  # 过了 6 小时


def test_share_queue_preserves_multiple_and_fifo():
    st = H.HomeworkState()
    note = {"note": "笔记内容在这里", "mood": "开心", "mood_why": "想讲", "share": True, "say": ["说说"]}
    for i, (bv, title, q) in enumerate([
        ("BV1111111111", "《晴天》", "晴天 周杰伦"),
        ("BV2222222222", "《2026全球总决赛冠亚军决赛宣传片》", "决赛宣传片"),
        ("BV3333333333", "《第三首》", "第三首"),
        ("BV4444444444", "《第四首》", "第四首"),
        ("BV5555555555", "《第五首》", "第五首"),
    ]):
        t = H.Task(kind="music", query=q, why="测试", origin="interest")
        v = {"bvid": bv, "title": title, "author": "a"}
        now_i = datetime(2026, 11, 26, 10 + i, 0)
        H.record_done(st, H.make_entry(t, v, True, "m", note, now_i), note, now_i)
    assert [s["bvid"] for s in st.pending_shares] == ["BV2222222222", "BV3333333333", "BV4444444444", "BV5555555555"]
    assert st.pending_share["bvid"] == "BV2222222222"
    assert H.consume_share(st, "BV2222222222") is True
    assert st.pending_share["bvid"] == "BV3333333333"
    # 旧版单条 pending_share 自动迁移
    legacy = H.HomeworkState(pending_share={"bvid": "BV9999999999", "title": "旧条", "note": "n", "say": ["x"],
                                            "at": at(12).timestamp()})
    assert len(H.live_shares(legacy, at(13))) == 1
    assert legacy.pending_shares[0]["bvid"] == "BV9999999999"


def test_already_mentioned_in_chat():
    s1 = {"bvid": "BV1ggggggggg", "title": "在百万豪装录音棚大声听周杰伦《晴天》【Hi-res】",
          "query": "晴天 周杰伦", "at": at(10, 15).timestamp()}
    s2 = {"bvid": "BV1eeeeeeeee", "title": "2026全球总决赛冠亚军决赛宣传片",
          "query": "翻山覆海，以我之名｜2026全球总决赛冠亚军决赛宣传片", "at": at(15, 0).timestamp()}
    assert not H.already_mentioned_in_chat(s1, [(at(9, 0).timestamp(), "昨晚提过晴天")])
    assert H.already_mentioned_in_chat(s1, [(at(12, 0).timestamp(), "上午刚听了晴天，贝斯挺绝")])
    assert not H.already_mentioned_in_chat(s1, [(at(12, 0).timestamp(), "今天好困啊")])
    assert H.already_mentioned_in_chat(s2, [(at(18, 5).timestamp(), "我下午倒是顺手看了眼那个决赛宣传片")])
    assert not H.already_mentioned_in_chat(s2, [(at(18, 5).timestamp(), "行啊，你想聊啥")])


def test_homework_prompt_includes_notes_pending_shares_and_mood():
    st = H.HomeworkState()
    _done(st, at(14, 30))
    p = H.homework_prompt(st, at(15))
    assert "晴天" in p and "笔记内容在这里" in p and "0:14 贝斯进来" in p and "开心" in p
    assert "你攒着还没告诉他的功课" in p and "BV1ddddddddd" in p
    assert H.homework_prompt(H.HomeworkState(), at(15)) == ""


def test_share_intent_has_bvid_and_allows_skip():
    st = H.HomeworkState()
    _done(st, at(14))
    p = H.share_intent(st.pending_share, at(16), 3.0)
    assert "BV1ddddddddd" in p and "share_bilibili_video" in p and "这次不发" in p


# ── 什么时候做 ────────────────────────────────────────────────────────────
def test_homework_due_gates():
    st = H.HomeworkState()
    slot, end = hw_slot(), L.hm("16:30")
    yes, no = Always(0.0), Always(0.99)
    assert H.homework_due(at(14, 10), slot, end, st, None, rng=yes)[0]
    assert not H.homework_due(at(14, 10), slot, end, st, None, rng=no)[0]
    assert H.homework_due(at(16, 20), slot, end, st, None, rng=no)[0]  # 快结束了一定做
    plain = L.Slot(start="14:00", end="16:30", doing="散步")
    assert H.homework_due(at(14, 10), plain, end, st, None, rng=yes)[1] == "不是功课时段"
    busy_ts = at(14, 5).timestamp()
    assert H.homework_due(at(14, 10), slot, end, st, busy_ts, rng=yes)[1] == "他正在聊，先陪他"
    assert H.homework_due(at(16, 28), slot, end, st, busy_ts, rng=no)[0]  # 时段最后几分钟就不等了


def test_homework_due_once_per_slot_cap_and_gap():
    st = H.HomeworkState()
    _done(st, at(14, 30))
    yes = Always(0.0)
    assert H.homework_due(at(15), hw_slot(), L.hm("16:30"), st, None, rng=yes)[1] == "这个时段做过了"
    later = hw_slot("15:30", "18:00")
    assert H.homework_due(at(16), later, L.hm("18:00"), st, None, rng=yes)[1] == "离上次功课太近"
    assert H.homework_due(at(17, 30), later, L.hm("18:00"), st, None, rng=yes)[0]
    st.count_today = 2
    assert H.homework_due(at(17, 30), later, L.hm("18:00"), st, None, rng=yes)[1] == "今天功课做够了"
    # 第二天重新计
    tomorrow = datetime(2026, 11, 27, 14, 10)
    assert H.homework_due(tomorrow, hw_slot(), L.hm("16:30"), st, None, rng=yes)[0]


# ── 聊天里听歌、关于他 ────────────────────────────────────────────────────
def test_bvid_from_links():
    assert H.bvid_from("https://www.bilibili.com/video/BV1xx411c7mD?p=1") == "BV1xx411c7mD"
    assert H.bvid_from("BV1xx411c7mD") == "BV1xx411c7mD"
    assert H.bvid_from("https://b23.tv/abcd") == ""
    assert H.bvid_from(None) == ""


def test_ncm_links_and_fallback_queries():
    assert H.ncm_song_id("https://y.music.163.com/m/song?id=2000000001&uct2=xxx") == "2000000001"
    assert H.ncm_song_id("https://music.163.com/#/song?id=123456") == "123456"
    assert H.ncm_song_id("https://music.163.com/song?id=998877") == "998877"
    assert H.ncm_song_id("https://music.163.com/song/556677") == "556677"
    assert H.ncm_song_id("https://www.bilibili.com/video/BV1xx411c7mD") == ""
    assert H.is_ncm_short_link("https://163cn.tv/abc") is True
    assert H.is_ncm_short_link("https://music.163.com/song?id=1") is False
    assert H.fallback_queries("Moonlight Alex Rivera Sam Lee Harbor") == [
        "Moonlight Alex Rivera Sam Lee Harbor",
        "Moonlight Alex",
        "Moonlight",
    ]


def test_chat_listen_prompt_puts_focus_first_and_forbids_lyrics():
    p = H.chat_listen_prompt("晴天", "副歌前叠了几层")
    assert "副歌前叠了几层" in p and "先回答这个" in p
    assert "不要引用或转写歌词" in p and "不是歌" in p
    assert "特别想知道" not in H.chat_listen_prompt("x", "  ")
    assert "网易云音乐：Moonlight" in H.chat_listen_prompt("Moonlight", "", source="网易云音乐")
    clipped = H.chat_listen_prompt("After the show", "4:45 音色", source="网易云音乐", clip_window="4:30–5:05")
    assert "4:30–5:05" in clipped and "绝不套模板编造" in clipped


def test_parse_focus_timestamp_and_recent_url_and_strict_match():
    assert H.parse_focus_timestamp("4:45，每个音色都是什么") == 285
    assert H.parse_focus_timestamp("01:30 副歌") == 90
    assert H.parse_focus_timestamp("第3分钟那里") == 180
    assert H.parse_focus_timestamp("整体什么风格") is None

    now = at(12, 10).timestamp()
    msgs = [
        (at(11, 50).timestamp(), "[网易云音乐] Old - X 链接: https://y.music.163.com/m/song?id=1111"),
        (at(12, 5).timestamp(), "[网易云音乐] Zeta - Blue Paper Planes 链接: https://y.music.163.com/m/song?id=30000001&uct2=abc"),
        (at(12, 8).timestamp(), "这首好听吗"),
    ]
    assert H.find_recent_song_url("Zeta Blue Paper Planes", msgs, now) == "https://y.music.163.com/m/song?id=30000001&uct2=abc"
    assert H.find_recent_song_url("未知词", msgs, now) == "https://y.music.163.com/m/song?id=30000001&uct2=abc"
    assert H.find_recent_song_url("Old", msgs[:1], now) == ""

    bad_items = [
        {"bvid": "BV1hhhhhhhhh", "title": "Someone - Dancing in Planes", "author": "SomeUP", "duration": "3:25", "play": 50000},
        {"bvid": "BV1jjjjjjjjj", "title": "【翻唱】Emotion(感情)", "author": "up", "duration": "3:40", "play": 50000},
    ]
    assert H.pick_music_match(bad_items, "Zeta Blue Paper Planes", set()) is None
    good_items = bad_items + [
        {"bvid": "BV1fffffffff", "title": "夜间电台 MOONLIGHT by Alex Rivera", "author": "up", "duration": "2:50", "play": 20000},
    ]
    assert H.pick_music_match(good_items, "Moonlight Alex Rivera", set())["bvid"] == "BV1fffffffff"


def test_listen_result_says_she_really_listened():
    out = H.listen_result({"title": "示例歌", "author": "某歌手", "seconds": 205}, "前奏 0-15 秒只有合成器。")
    assert "真的" in out and "3 分 25 秒" in out and "前奏 0-15 秒" in out and "别引用歌词" in out and "UP 主" in out
    ncm_out = H.listen_result(
        {"title": "Moonlight", "author": "Alex Rivera", "seconds": 165, "source": "网易云音乐"},
        "氛围电子摇滚。",
    )
    assert "歌手 Alex Rivera" in ncm_out and "2 分 45 秒" in ncm_out


PROFILE = """# 人物画像
人物ID: x
## 身份设定
- 主人之前学过画画。
- 主人不太会做饭。
## 关系设定
- 伊蕾娜的头像和昵称保持原样，不再改；主人 提起时就说现在这样挺好
## 稳定了解
- 主人之前学过画画
- 主人 有早课（早上八点的课）
使用时把它当作对当前人物的背景理解
"""


def test_profile_lines_dedups_and_drops_avatar_items():
    lines = H.profile_lines(PROFILE)
    assert lines == ["主人之前学过画画", "主人不太会做饭", "主人 有早课（早上八点的课）"]


def test_about_him_prompt_has_facts_ability_and_self_profile():
    p = H.about_him_prompt("主人，学生。", ["主人之前学过画画"], {"nickname": "小伊", "sign": ""})
    assert "主人，学生。" in p and "- 主人之前学过画画" in p
    assert "端到端" in p and "不用自己训模型" in p
    assert "小伊" in p and "（空）" in p and "看不到" in p and "他点头" in p
    assert "QQ 资料" not in H.about_him_prompt("", [], None)
