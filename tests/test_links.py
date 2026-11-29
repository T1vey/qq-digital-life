"""读链接：认平台、抽正文、挡内网，网关中转，Worker 白名单。"""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path

import httpx

from tests.test_gateway import make, worker_client
from worker.links import build_argv, run_opencli

_PATH = Path(__file__).resolve().parents[1] / "maibot_plugin" / "qq_companion_links" / "links_logic.py"
_spec = importlib.util.spec_from_file_location("links_logic", _PATH)
L = importlib.util.module_from_spec(_spec)
sys.modules["links_logic"] = L
_spec.loader.exec_module(L)


def test_find_url_in_card_text():
    text = "[小程序] 哔哩哔哩：猫猫合集 链接: https://b23.tv/AbC123x，你看看"
    assert L.find_url(text) == "https://b23.tv/AbC123x"
    assert L.find_url("没有链接") == ""


def test_classify_platforms():
    bili = L.classify("https://www.bilibili.com/video/BV1GJ411x7h7/?spm_id_from=333")
    assert bili.platform == "bili" and bili.bvid == "BV1GJ411x7h7"
    assert bili.pc == [("bili_summary", "BV1GJ411x7h7"), ("bili_subtitle", "BV1GJ411x7h7")]
    assert L.needs_resolve(L.classify("https://b23.tv/AbC123x"))  # 短链先打开
    assert not L.needs_resolve(bili)

    xhs = L.classify("https://www.xiaohongshu.com/discovery/item/" + "a" * 24 + "?xsec_token=AB-c%3D&xsec_source=pc_share&foo=1")
    assert xhs.pc == [("xhs_note", "https://www.xiaohongshu.com/explore/" + "a" * 24 + "?xsec_token=AB-c%3D&xsec_source=pc_share")]
    assert L.classify("https://www.xiaohongshu.com/explore/" + "b" * 24).pc == []  # 没 token 的 opencli 读不了

    assert L.classify("https://www.zhihu.com/question/123/answer/456").pc == [("zhihu_answer", "456")]
    assert L.classify("https://www.zhihu.com/question/123").pc == [("zhihu_question", "123")]
    assert L.classify("https://weibo.com/1234567/OaBcDeF12").pc == [("weibo_post", "OaBcDeF12")]
    assert L.classify("https://youtu.be/dQw4w9WgXcQ").platform == "youtube"
    assert L.classify("https://zh.wikipedia.org/wiki/%E9%AD%94%E5%A5%B3").platform == "wiki"
    assert L.classify("https://sspai.com/post/1").platform == "web"


def test_pc_targets_match_gateway_and_worker_rules():
    from gateway.links import valid
    samples = [L.classify(u).pc[0] for u in (
        "https://www.bilibili.com/video/BV1GJ411x7h7", "https://www.zhihu.com/question/123/answer/456",
        "https://www.zhihu.com/question/123", "https://weibo.com/1234567/OaBcDeF12",
        "https://www.xiaohongshu.com/explore/" + "a" * 24 + "?xsec_token=AB-c%3D&xsec_source=pc_share")]
    for kind, target in samples:
        assert valid(kind, target), (kind, target)
        assert build_argv(["node", "main.js"], kind, target) is not None, (kind, target)


def test_host_allowed_blocks_internal():
    for host in ("gateway", "napcat", "localhost", "127.0.0.1", "10.0.0.5", "192.168.1.1", "172.18.0.3", "[::1]",
                 "169.254.169.254", "foo.internal", "0.0.0.0", ""):
        assert not L.host_allowed(host), host
    for host in ("www.bilibili.com", "b23.tv", "8.8.8.8"):
        assert L.host_allowed(host), host
    assert not L.ip_public("100.64.0.1")  # 运营商内网


def test_extract_html_prefers_article_and_meta():
    page = """<html><head><title>别用这个</title><meta property="og:title" content="真标题 &amp; 副标题">
    <meta name="description" content="一句话摘要"><script>var x = "<p>脚本</p>";</script></head>
    <body><nav>导航 首页 关于</nav><article><h1>真标题</h1><p>第一段正文，讲了一件事情，足够长足够长足够长足够长足够长足够长。</p>
    <p>第二段正文，接着讲，足够长足够长足够长足够长足够长足够长足够长足够长足够长。</p></article><footer>版权</footer></body></html>"""
    got = L.extract_html(page)
    assert got.title == "真标题 & 副标题" and got.description == "一句话摘要"
    assert "第一段正文" in got.text and "第二段正文" in got.text
    assert "脚本" not in got.text and "data-x" not in L.extract_html('<body><span data-x="a>b">好的正文</span></body>').text
    assert "脚本" not in got.text and "导航" not in got.text and "版权" not in got.text


def test_xhs_initial_state():
    state = {"note": {"noteDetailMap": {"abc": {"note": {"title": "周末去爬山", "desc": "路线很好走 #徒步", "type": "normal",
                                                          "user": {"nickname": "小李"}}}}}}
    page = "<script>window.__INITIAL_STATE__=" + json.dumps(state, ensure_ascii=False).replace("null", "undefined") + "</script>"
    assert L.xhs_note(page) == {"title": "周末去爬山", "desc": "路线很好走 #徒步", "author": "小李", "type": "normal"}
    assert L.xhs_note("<html></html>") == {}


def test_bili_text_and_flatten():
    view = {"title": "猫猫合集", "owner": {"name": "某UP"}, "duration": 245, "stat": {"view": 12345, "like": 678},
            "pubdate": 1764038100, "tname": "动物圈", "desc": "-"}
    replies = [{"member": {"uname": "甲"}, "content": {"message": "太可爱了"}}, {"content": {"message": ""}}]
    text = L.bili_text(view, replies)
    assert "《猫猫合集》" in text and "4:05" in text and "播放 12345" in text and "甲：太可爱了" in text
    assert "简介" not in text  # 简介是「-」就不写
    assert L.flatten(json.dumps([{"time": "00:10", "content": "开场"}, {"time": "01:00", "content": "高潮"}])) == "00:10：开场\n01:00：高潮"
    assert L.flatten(json.dumps([{"field": "title", "value": "标题"}])) == "title：标题"
    assert L.flatten("not json") == "not json"


def test_compose_caps_and_tells_her_not_to_pretend():
    out = L.compose(["x" * 5000])
    assert out.startswith("【读到的链接】") and "略" in out and "别说成自己看过" in out and len(out) < 2800


def test_worker_whitelist():
    assert build_argv(["node", "m.js"], "bili_summary", "BV1GJ411x7h7") == [
        "node", "m.js", "bilibili", "summary", "BV1GJ411x7h7", "-f", "json", "--window", "background"]
    assert build_argv(["node", "m.js"], "bili_summary", "BV1GJ411x7h7; rm -rf /") is None
    assert build_argv(["node", "m.js"], "xiaohongshu_publish", "x") is None
    assert build_argv([], "bili_summary", "BV1GJ411x7h7") is None
    assert build_argv(["node", "m.js"], "xhs_note", "https://evil.com/explore/" + "a" * 24) is None


async def test_run_opencli_reports_failure_and_output():
    py = [sys.executable, "-c", "import sys,json; print(json.dumps({'argv': sys.argv[1:]}))"]
    ok = await run_opencli(py, "zhihu_question", "123")
    assert ok["ok"] and json.loads(ok["text"])["argv"][:4] == ["zhihu", "question", "123", "--limit"]
    bad = await run_opencli([sys.executable, "-c", "import sys; sys.stderr.write('Extension not connected'); sys.exit(1)"],
                            "zhihu_question", "123")
    assert not bad["ok"] and "Extension not connected" in bad["error"]
    assert not (await run_opencli(py, "nope", "123"))["ok"]


async def test_gateway_link_roundtrip(tmp_path):
    app, *_ = make(tmp_path)
    maibot = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw",
                               headers={"Authorization": "Bearer m-secret"})
    async with maibot, worker_client(app) as w:
        # 电脑不在线：立刻返回
        r = await maibot.post("/api/links/read", json={"kind": "zhihu_question", "target": "123"})
        assert r.json() == {"ok": False, "error": "offline"}
        await w.post("/internal/heartbeat", json={"worker_id": "pc", "workspaces": ["default"]})
        # 格式不对的目标在网关就挡掉
        r = await maibot.post("/api/links/read", json={"kind": "zhihu_question", "target": "../x"})
        assert r.json()["ok"] is False
        # 正常一来一回
        reading = asyncio.create_task(maibot.post("/api/links/read", json={"kind": "zhihu_question", "target": "123", "timeout": 5}))
        request = None
        for _ in range(20):
            request = (await w.get("/internal/links/next", params={"wait": 0.5})).json()["request"]
            if request:
                break
        assert request["kind"] == "zhihu_question" and request["target"] == "123"
        assert (await w.post("/internal/links/done", json={"id": request["id"], "ok": True, "text": "问题和回答"})).json() == {"ok": True}
        result = (await reading).json()
        assert result["ok"] is True and result["text"] == "问题和回答"
        # 交回第二次不算
        assert (await w.post("/internal/links/done", json={"id": request["id"], "ok": True})).json() == {"ok": False}
        # 没令牌不行
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gw") as anon:
            assert (await anon.post("/api/links/read", json={"kind": "zhihu_question", "target": "1"})).status_code == 401
            assert (await anon.get("/internal/links/next")).status_code == 401
