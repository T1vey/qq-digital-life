"""watch_logic：认链接、挑码流、提示词。"""

import importlib.util
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_life" / "watch_logic.py"
_spec = importlib.util.spec_from_file_location("watch_logic", _PATH)
W = importlib.util.module_from_spec(_spec)
sys.modules["watch_logic"] = W
_spec.loader.exec_module(W)


def test_parse_bilibili_links_and_pages():
    t = W.parse_target("https://www.bilibili.com/video/BV1eeeeeeeee?p=3&spm=x")
    assert (t.site, t.ref, t.page) == ("bili", "BV1eeeeeeeee", 3)
    assert W.parse_target("BV1eeeeeeeee").page == 1
    assert W.parse_target("https://m.bilibili.com/video/BV1eeeeeeeee?p=abc").page == 1
    assert W.parse_target("https://evil.example.com/BV1eeeeeeeee") is None
    assert W.parse_target("") is None


def test_parse_youtube_forms():
    want = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    for url in ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=10", "https://youtu.be/dQw4w9WgXcQ",
                "youtube.com/shorts/dQw4w9WgXcQ", "https://m.youtube.com/live/dQw4w9WgXcQ"):
        t = W.parse_target(url)
        assert t is not None and (t.site, t.ref) == ("youtube", want), url
    assert W.parse_target("https://www.youtube.com/watch?v=short") is None
    assert W.parse_target("https://notyoutube.com/watch?v=dQw4w9WgXcQ") is None


def test_short_link():
    assert W.is_short_link("https://b23.tv/abc") and W.is_short_link("b23.tv/abc")
    assert not W.is_short_link("https://www.bilibili.com/video/BV1eeeeeeeee")


def test_pick_page():
    view = {"cid": 1, "duration": 100, "pages": [{"cid": 1, "duration": 100, "part": "上"}, {"cid": 2, "duration": 50, "part": "下"}]}
    assert W.pick_page(view, 2) == (2, 50, "下")
    assert W.pick_page(view, 9) == (1, 100, "")
    assert W.pick_page({"cid": 5, "duration": 7}, 1) == (5, 7, "")


def test_pick_streams_smallest_and_urls():
    dash = {"video": [{"bandwidth": 400, "baseUrl": "a"}, {"bandwidth": 160, "base_url": "b", "backup_url": ["c"]}, {"bandwidth": 1}],
            "audio": [{"bandwidth": 90, "baseUrl": "x"}, {"bandwidth": 60, "baseUrl": "y"}]}
    v, a = W.pick_streams(dash)
    assert v["bandwidth"] == 160 and a["baseUrl"] == "y"
    assert W.stream_urls(v) == ["b", "c"]
    assert W.pick_streams({}) == (None, None)


def test_prompts_and_intents():
    p = W.watch_prompt("决赛宣传片", "主播 说了啥", True, meta_hint="UP 主 某游戏赛事")
    assert "第二段是同一个视频的声音" in p and "先回答这个" in p and "不要转写歌词" in p
    assert "UP 主 某游戏赛事" in p and "绝不脑补" in p
    assert "第二段" not in W.watch_prompt("x", "", False)
    s = W.watch_started("决赛宣传片", 370, 60)
    assert "6 分 10 秒" in s and "60 秒" in s and "等我看看" in s and "别现在编" in s
    i = W.watch_intent("决赛宣传片", "00:17 主播 登场", "主播")
    assert "从头看完了" in i and "00:17 主播 登场" in i and "主播" in i
    assert "没看成" in W.watch_failed_intent("x")
    assert W.estimate_seconds(10_500_000) == 60
