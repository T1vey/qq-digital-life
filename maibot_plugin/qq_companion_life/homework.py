"""功课里要联网的部分：B站 搜索/音频/热评、听歌看视频（百炼 qwen3.8-omni-flash）、写进她的长期记忆。不依赖 maibot_sdk。

- B站 国内直连（trust_env=False）。匿名接口要先拿首页给的 buvid3 cookie。音频取最低码率（3 分半的歌约 1.3 MB）。
- 听/看：百炼 qwen3.8-omni-flash。key 从 MaiBot 的模型目录里读，不另存、不打印。
  base64 编码后必须小于 10 MB，所以音频转成 mp3、视频用 ffmpeg 压成 240p、每秒 1 帧再发。
- 写记忆走 MaiBot WebUI 的记忆导入接口（容器里 127.0.0.1:8001），用 host/webui.json 的口令换会话 cookie。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import tempfile
import time
import tomllib
from pathlib import Path
from typing import Any

import httpx

try:
    from .budget_logic import omni_cost
except ImportError:  # 单独加载时（测试）
    from budget_logic import omni_cost  # type: ignore[no-redef]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/130.0 Safari/537.36")
CATALOG = Path("/MaiMBot/host/model_catalog.toml")
WEBUI_TOKEN = Path("/MaiMBot/host/webui.json")
WEBUI_BASE = "http://127.0.0.1:8001"
MAX_AUDIO_BYTES = 12 * 1024 * 1024
OMNI_MODEL = "qwen3.8-omni-flash"
OMNI_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
OMNI_RAW_MAX = 7_000_000          # base64 后约 9.3 MB，留余量


class HomeworkIO:
    def __init__(self, *, bot_id: str, owner_chat: str, proxy: str = "", bili_cookie: str = "", ncm_cookie: str = "",
                 on_cost: Any = None, **_ignored: Any) -> None:
        self.bot_id, self.owner_chat = bot_id, owner_chat
        self.on_cost = on_cost            # on_cost(元, 说明)：插件记这个月插件自己花的钱
        self.bili_cookie = bili_cookie.strip()
        self.ncm_cookie = ncm_cookie.strip()
        self.proxy = proxy or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""
        bili_headers = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
        if self.bili_cookie:
            bili_headers["Cookie"] = self.bili_cookie
        ncm_headers = {"User-Agent": UA, "Referer": "https://music.163.com/"}
        if self.ncm_cookie:
            ncm_headers["Cookie"] = self.ncm_cookie
        self.bili = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(20.0, connect=6.0), follow_redirects=True,
                                      headers=bili_headers)
        self.ncm = httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(20.0, connect=6.0), follow_redirects=True,
                                     headers=ncm_headers)
        self._cookie_at = 0.0

    async def aclose(self) -> None:
        await self.bili.aclose()
        await self.ncm.aclose()

    # ── B站 ────────────────────────────────────────────────────────────────
    async def _cookie(self) -> None:
        if "buvid3" in self.bili.cookies and time.monotonic() - self._cookie_at < 6 * 3600:
            return
        await self.bili.get("https://www.bilibili.com/")
        self._cookie_at = time.monotonic()

    async def search(self, query: str) -> list[dict[str, Any]]:
        await self._cookie()
        r = await self.bili.get("https://api.bilibili.com/x/web-interface/search/type",
                                params={"search_type": "video", "keyword": query, "page": 1})
        data = r.json()
        if data.get("code") != 0:
            raise RuntimeError(f"B站搜索返回 {data.get('code')} {data.get('message')}")
        return list((data.get("data") or {}).get("result") or [])

    async def view(self, bvid: str) -> dict[str, Any]:
        await self._cookie()
        data = (await self.bili.get("https://api.bilibili.com/x/web-interface/view", params={"bvid": bvid})).json()
        if data.get("code") != 0:
            raise RuntimeError(f"B站视频信息返回 {data.get('code')} {data.get('message')}")
        return data["data"]

    async def audio_with_mime(self, bvid: str, cid: int) -> tuple[bytes, str]:
        await self._cookie()
        data = (await self.bili.get("https://api.bilibili.com/x/player/playurl",
                                    params={"bvid": bvid, "cid": cid, "fnval": 16, "fnver": 0, "fourk": 0})).json()
        pdata = data.get("data") or {}
        tracks = (pdata.get("dash") or {}).get("audio") or []
        if tracks:
            track = min(tracks, key=lambda t: t.get("bandwidth") or 1 << 30)
            urls = [track.get("baseUrl") or track.get("base_url")] + list(track.get("backupUrl") or track.get("backup_url") or [])
            return await self.fetch([u for u in urls if u], MAX_AUDIO_BYTES), "audio/mp4"
        durl = pdata.get("durl") or []
        if durl and isinstance(durl[0], dict):
            urls = [durl[0].get("url")] + list(durl[0].get("backup_url") or [])
            clean_urls = [u for u in urls if u]
            if clean_urls:
                return await self.fetch(clean_urls, MAX_AUDIO_BYTES), "video/mp4"
        raise RuntimeError(f"拿不到音频（code {data.get('code')}）")

    async def audio(self, bvid: str, cid: int) -> bytes:
        data, _ = await self.audio_with_mime(bvid, cid)
        return data

    # ── 网易云音乐（直连）──────────────────────────────────────────────────
    async def resolve_ncm(self, url: str) -> str:
        r = await self.ncm.get(url)
        return str(r.url)

    async def ncm_detail(self, song_id: str) -> dict[str, Any]:
        r = await self.ncm.get("https://music.163.com/api/song/detail/",
                               params={"id": song_id, "ids": f"[{song_id}]"})
        r.raise_for_status()
        songs = (r.json() or {}).get("songs") or []
        if not songs:
            raise RuntimeError(f"网易云没找到这首歌（id={song_id}）")
        song = songs[0]
        artists = [str(a.get("name") or "").strip() for a in (song.get("artists") or []) if a.get("name")]
        return {
            "song_id": song_id,
            "title": str(song.get("name") or "").strip(),
            "author": " / ".join(artists),
            "first_artist": artists[0] if artists else "",
            "seconds": int((song.get("duration") or 0) // 1000),
            "source": "网易云音乐",
        }

    async def _stream_audio(self, client: httpx.AsyncClient, url: str, default_mime: str) -> tuple[bytes, str] | None:
        async with client.stream("GET", url) as resp:
            if resp.status_code != 200:
                return None
            ct = (resp.headers.get("content-type") or "").lower()
            if "audio/" not in ct and "octet-stream" not in ct:
                return None
            chunks, size = [], 0
            async for chunk in resp.aiter_bytes():
                size += len(chunk)
                if size > MAX_AUDIO_BYTES:
                    raise RuntimeError("音频太大")
                chunks.append(chunk)
        data = b"".join(chunks)
        if len(data) < 64 * 1024:
            return None
        mime = ct.split(";")[0].strip() if "audio/" in ct else default_mime
        return data, mime

    async def ncm_audio(self, song_id: str) -> tuple[bytes, str] | None:
        if self.ncm_cookie:
            try:
                r = await self.ncm.get("https://music.163.com/api/song/enhance/player/url",
                                       params={"ids": f"[{song_id}]", "br": 320000})
                if r.status_code == 200:
                    items = (r.json() or {}).get("data") or []
                    direct = str((items[0] if items else {}).get("url") or "").strip()
                    if direct:
                        got = await self._stream_audio(self.ncm, direct, "audio/mpeg")
                        if got is not None:
                            return got
            except Exception:
                pass
        url = f"https://music.163.com/song/media/outer/url?id={song_id}.mp3"
        return await self._stream_audio(self.ncm, url, "audio/mpeg")

    @staticmethod
    async def slice_audio_clip(audio: bytes, target_sec: int, mime_type: str = "audio/mpeg",
                               before: int = 15, after: int = 20) -> tuple[bytes, str, str] | None:
        """用 imageio_ffmpeg 精确截取 [target_sec-before, target_sec+after] 片段，失败返回 None。"""
        try:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return None
        start = max(0, target_sec - before)
        end = target_sec + after
        dur = end - start
        suffix = ".m4a" if "mp4" in mime_type else ".mp3"
        in_path = out_path = ""
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as fin:
                fin.write(audio)
                in_path = fin.name
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as fout:
                out_path = fout.name
            proc = await asyncio.create_subprocess_exec(
                ffmpeg, "-y", "-ss", str(start), "-t", str(dur),
                "-i", in_path, "-vn", "-acodec", "libmp3lame", "-b:a", "128k", out_path,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(proc.wait(), timeout=20.0)
            if proc.returncode != 0:
                return None
            clip = Path(out_path).read_bytes()
            if len(clip) < 8192:
                return None
            window = f"{start // 60}:{start % 60:02d}–{end // 60}:{end % 60:02d}"
            return clip, "audio/mpeg", window
        except Exception:
            return None
        finally:
            for p in (in_path, out_path):
                if p:
                    try:
                        os.unlink(p)
                    except OSError:
                        pass

    async def bili_subtitle_snippet(self, bvid: str, cid: int, limit: int = 600) -> str:
        """尝试读取 B站 中文字幕前 limit 字，拿不到静默返回空字符串。"""
        try:
            await self._cookie()
            r = await self.bili.get("https://api.bilibili.com/x/player/wbi/v2", params={"bvid": bvid, "cid": cid})
            subs = (((r.json().get("data") or {}).get("subtitle") or {}).get("subtitles") or [])
            chosen = next((s for s in subs if "zh" in str(s.get("lan") or "").lower()), subs[0] if subs else None)
            sub_url = str((chosen or {}).get("subtitle_url") or "").strip()
            if not sub_url:
                return ""
            if sub_url.startswith("//"):
                sub_url = "https:" + sub_url
            sr = await self.bili.get(sub_url)
            body = (sr.json() or {}).get("body") or []
            lines = [str(item.get("content") or "").strip() for item in body if item.get("content")]
            return " ".join(lines)[:limit]
        except Exception:
            return ""

    async def resolve(self, url: str) -> str:
        """b23.tv 这类短链跟一下跳转，返回最终网址。"""
        r = await self.bili.get(url)
        return str(r.url)

    async def hot_comments(self, aid: int, limit: int = 8) -> list[str]:
        try:
            data = (await self.bili.get("https://api.bilibili.com/x/v2/reply",
                                        params={"type": 1, "oid": aid, "sort": 1, "ps": 20, "pn": 1})).json()
        except Exception:
            return []
        replies = ((data.get("data") or {}).get("replies") or []) if data.get("code") == 0 else []
        out = []
        for reply in replies:
            text = " ".join(str((reply.get("content") or {}).get("message") or "").split())
            if len(text) >= 4:
                out.append(text)
        return out[:limit]

    # ── 听 / 看（百炼 qwen3.8-omni-flash）────────────────────────────────
    @staticmethod
    def _bailian_key() -> str:
        catalog = tomllib.loads(CATALOG.read_text(encoding="utf-8"))
        for provider in catalog.get("api_providers") or []:
            if provider.get("name") == "Bailian" and provider.get("api_key"):
                return str(provider["api_key"])
        raise RuntimeError("模型目录里没有百炼的 key")

    @staticmethod
    async def _ffmpeg(args: list[str], data: list[tuple[bytes, str]], out_suffix: str, timeout: float) -> bytes | None:
        """用 imageio_ffmpeg 处理：data 是 [(字节, 后缀)]，按顺序当作输入；args 里用 {in0} {in1} {out} 占位。"""
        try:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return None
        paths: list[str] = []
        try:
            for blob, suffix in data:
                with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as f:
                    f.write(blob)
                    paths.append(f.name)
            with tempfile.NamedTemporaryFile(suffix=out_suffix, delete=False) as f:
                out = f.name
            paths.append(out)
            mapping = {f"{{in{i}}}": path for i, path in enumerate(paths[:-1])}
            mapping["{out}"] = out
            argv = [ffmpeg, "-y", "-loglevel", "error"] + [mapping.get(a, a) for a in args]
            proc = await asyncio.create_subprocess_exec(*argv, stdout=asyncio.subprocess.DEVNULL,
                                                        stderr=asyncio.subprocess.DEVNULL)
            try:
                await asyncio.wait_for(proc.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                proc.kill()
                return None
            if proc.returncode != 0:
                return None
            result = Path(out).read_bytes()
            return result if len(result) > 4096 else None
        except Exception:
            return None
        finally:
            for path in paths:
                try:
                    os.unlink(path)
                except OSError:
                    pass

    async def _audio_for_omni(self, audio: bytes, mime_type: str) -> tuple[bytes, str]:
        """mp3 且不大就原样发；别的（B站 m4a 等）转成 mp3：先 96k 立体声，太大再 48k、24k 单声道。"""
        if "mpeg" in mime_type and len(audio) <= OMNI_RAW_MAX:
            return audio, "mp3"
        suffix = ".m4a" if "mp4" in mime_type else ".mp3"
        for bitrate, channels in (("96k", "2"), ("48k", "1"), ("24k", "1")):
            out = await self._ffmpeg(["-i", "{in0}", "-vn", "-ac", channels, "-c:a", "libmp3lame", "-b:a", bitrate, "{out}"],
                                     [(audio, suffix)], ".mp3", 60.0)
            if out and len(out) <= OMNI_RAW_MAX:
                return out, "mp3"
        raise RuntimeError("音频转码失败或太长")

    async def _video_for_omni(self, video: bytes, audio: bytes) -> bytes:
        """画面压成 240p、每秒 1 帧，声音单声道 32k，合成一个 mp4；太大再压一档。"""
        for height, fps, crf in (("240", "1", "32"), ("180", "0.5", "38")):
            vf = f"scale=-2:{height},fps={fps}"
            if audio:
                args = ["-i", "{in0}", "-i", "{in1}", "-map", "0:v:0", "-map", "1:a:0", "-vf", vf, "-c:v", "libx264",
                        "-preset", "veryfast", "-crf", crf, "-c:a", "aac", "-ac", "1", "-b:a", "32k", "-shortest", "{out}"]
                data = [(video, ".mp4"), (audio, ".m4a")]
            else:
                args = ["-i", "{in0}", "-vf", vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", crf,
                        "-c:a", "aac", "-ac", "1", "-b:a", "32k", "{out}"]
                data = [(video, ".mp4")]
            out = await self._ffmpeg(args, data, ".mp4", 180.0)
            if out and len(out) <= OMNI_RAW_MAX:
                return out
        raise RuntimeError("视频压缩失败或太长")

    async def omni(self, media: list[dict[str, Any]], prompt: str, label: str, timeout: float = 150.0) -> str:
        """一次 qwen3.8-omni-flash 请求（流式，关思考），返回文字；花的钱交给 on_cost。"""
        body = {"model": OMNI_MODEL, "stream": True, "stream_options": {"include_usage": True},
                "modalities": ["text"], "enable_thinking": False,
                "messages": [{"role": "user", "content": [*media, {"type": "text", "text": prompt}]}]}
        last = ""
        for _ in range(2):
            text, usage = "", {}
            try:
                async with httpx.AsyncClient(trust_env=False, timeout=httpx.Timeout(timeout, connect=10.0)) as c:
                    async with c.stream("POST", OMNI_URL, json=body,
                                        headers={"Authorization": "Bearer " + self._bailian_key()}) as r:
                        if r.status_code != 200:
                            last = f"HTTP {r.status_code} {(await r.aread()).decode('utf-8', 'replace')[:160]}"
                            if r.status_code in (400, 401, 403):
                                break
                            continue
                        async for line in r.aiter_lines():
                            if not line.startswith("data:") or "[DONE]" in line:
                                continue
                            chunk = json.loads(line[5:])
                            usage = chunk.get("usage") or usage
                            for choice in chunk.get("choices") or []:
                                text += (choice.get("delta") or {}).get("content") or ""
            except (httpx.HTTPError, ValueError) as error:
                last = type(error).__name__
                continue
            if usage and self.on_cost:
                self.on_cost(omni_cost(usage), label)
            if text.strip():
                return text.strip()
            last = "没给文字"
        raise RuntimeError(f"qwen omni 失败：{last}")

    async def listen(self, audio: bytes, prompt: str, timeout: float = 120.0, attempts: int = 2,
                     mime_type: str = "audio/mp4") -> str:
        del attempts
        data, fmt = await self._audio_for_omni(audio, mime_type)
        media = [{"type": "input_audio",
                  "input_audio": {"data": f"data:;base64,{base64.b64encode(data).decode()}", "format": fmt}}]
        return await self.omni(media, prompt, "听歌", timeout=timeout)

    # ── 写记忆 ────────────────────────────────────────────────────────────
    async def remember(self, content: str, name: str) -> str:
        token = json.loads(WEBUI_TOKEN.read_text(encoding="utf-8"))["access_token"]
        api = f"/api/host/bots/{self.bot_id}/proxy/api/webui/memory"
        async with httpx.AsyncClient(base_url=WEBUI_BASE, trust_env=False, timeout=60) as c:
            r = await c.post("/api/webui/auth/verify", json={"token": token})
            r.raise_for_status()
            r = await c.post(api + "/import/paste", json={"content": content, "name": name, "input_mode": "text",
                                                          "scope_type": "chat", "chat_id": self.owner_chat})
            data = r.json()
            if r.status_code != 200 or not data.get("success", True):
                raise RuntimeError(f"记忆导入失败：HTTP {r.status_code} {str(data)[:160]}")
            return str((data.get("task") or data).get("task_id") or "")

    async def profile_text(self, person_id: str) -> str:
        """记忆里这个人的人物画像（文字）。回复时用，不强制刷新。"""
        token = json.loads(WEBUI_TOKEN.read_text(encoding="utf-8"))["access_token"]
        api = f"/api/host/bots/{self.bot_id}/proxy/api/webui/memory"
        async with httpx.AsyncClient(base_url=WEBUI_BASE, trust_env=False, timeout=60) as c:
            r = await c.post("/api/webui/auth/verify", json={"token": token})
            r.raise_for_status()
            r = await c.get(api + "/profiles/query", params={"person_id": person_id})
            data = r.json()
            if r.status_code != 200 or not data.get("success"):
                raise RuntimeError(f"人物画像读不了：HTTP {r.status_code}")
            return str(data.get("profile_text") or "")

    # ── 看视频（watch_video）─────────────────────────────────────────────
    async def dash(self, bvid: str, cid: int) -> dict[str, Any]:
        await self._cookie()
        data = (await self.bili.get("https://api.bilibili.com/x/player/playurl",
                                    params={"bvid": bvid, "cid": cid, "fnval": 16, "fnver": 0, "qn": 16})).json()
        dash = (data.get("data") or {}).get("dash") or {}
        if not dash:
            raise RuntimeError(f"拿不到视频流（code {data.get('code')}）")
        return dash

    async def durl_video(self, bvid: str, cid: int) -> list[str]:
        await self._cookie()
        data = (await self.bili.get("https://api.bilibili.com/x/player/playurl",
                                    params={"bvid": bvid, "cid": cid, "fnval": 16, "fnver": 0, "qn": 16})).json()
        durl = (data.get("data") or {}).get("durl") or []
        if durl and isinstance(durl[0], dict):
            return [u for u in [durl[0].get("url"), *(durl[0].get("backup_url") or [])] if u]
        return []

    async def fetch(self, urls: list[str], cap: int) -> bytes:
        last: Exception | None = None
        for url in urls:
            try:
                async with self.bili.stream("GET", url) as resp:
                    resp.raise_for_status()
                    chunks, size = [], 0
                    async for chunk in resp.aiter_bytes():
                        size += len(chunk)
                        if size > cap:
                            raise RuntimeError("文件太大")
                        chunks.append(chunk)
                return b"".join(chunks)
            except Exception as error:
                last = error
        raise RuntimeError(f"下载失败：{last}")

    async def watch(self, prompt: str, *, video: bytes = b"", audio: bytes = b"", youtube_url: str = "",
                    name: str = "video") -> str:
        """B站：压成小 mp4 交给 qwen omni 看（画面+声音）。YouTube 不再支持（omni 不能直接看 YouTube 网址）。"""
        del name
        if youtube_url:
            raise RuntimeError("YouTube 现在看不了")
        if not video:
            raise RuntimeError("没有画面")
        small = await self._video_for_omni(video, audio)
        media = [{"type": "video_url", "video_url": {"url": f"data:;base64,{base64.b64encode(small).decode()}"}}]
        return await self.omni(media, prompt, "看视频", timeout=180.0)
