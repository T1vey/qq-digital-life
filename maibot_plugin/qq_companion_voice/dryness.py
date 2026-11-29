"""粗测一段 16 位 PCM WAV 的混响：短语结尾处能量衰减得多慢。

decay_ms：从局部峰值往下 6 dB 到往下 36 dB 用了多少毫秒，取各个短语结尾的中位数。
干声一般在 150 毫秒以内；带混响的常见 300 毫秒以上（用他听过的样张校准过：百炼干声 75–145，
听感有混响的 Breeze 样张 360–460）。
"""

from __future__ import annotations

import io
import wave

import numpy as np

HOP_SECONDS = 0.01


def pcm_mono(wav_bytes: bytes) -> tuple[np.ndarray, int]:
    with wave.open(io.BytesIO(wav_bytes)) as w:
        if w.getsampwidth() != 2:
            raise ValueError("只处理 16 位 PCM WAV")
        rate, channels = w.getframerate(), w.getnchannels()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


def speech_rms_db(x: np.ndarray, rate: int) -> float:
    """说话部分的平均响度（dBFS）：只算比最响的 10 毫秒帧低 40 dB 以内的帧，句间停顿不算。"""
    hop = max(1, int(rate * HOP_SECONDS))
    n = len(x) // hop
    if n == 0:
        return -120.0
    e = 10 * np.log10(np.mean(x[: n * hop].reshape(n, hop) ** 2, axis=1) + 1e-12)
    active = e[e > e.max() - 40]
    return float(10 * np.log10(np.mean(10 ** (active / 10))))


def normalize(wav_bytes: bytes, target_db: float = -19.0, ceiling_db: float = -1.0,
              max_gain_db: float = 20.0) -> tuple[bytes, float]:
    """把说话部分提到 target_db，峰值不超过 ceiling_db，最多加 max_gain_db。只乘一个增益，不压缩不限幅。
    Breeze 出来的说话部分大约 -30～-40 dBFS，比一般语音消息（-18～-20）小一截（11-25 晚他说响度略低）。
    返回 (新的 WAV, 实际加了多少 dB)；只处理 16 位 PCM，增益 ≤ 0 时原样返回。"""
    with wave.open(io.BytesIO(wav_bytes)) as w:
        params = w.getparams()
        raw = w.readframes(w.getnframes())
    if params.sampwidth != 2:
        return wav_bytes, 0.0
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    mono = samples.reshape(-1, params.nchannels).mean(axis=1) if params.nchannels > 1 else samples
    peak = float(np.abs(samples).max()) if samples.size else 0.0
    if peak <= 0:
        return wav_bytes, 0.0
    peak_db = 20 * np.log10(peak)
    gain_db = min(target_db - speech_rms_db(mono, params.framerate), ceiling_db - peak_db, max_gain_db)
    if gain_db <= 0.1:
        return wav_bytes, 0.0
    scaled = np.clip(samples * (10 ** (gain_db / 20)), -1.0, 32767 / 32768)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams(params)
        w.writeframes((scaled * 32768).astype("<i2").tobytes())
    return out.getvalue(), float(gain_db)


def decay_ms(wav_bytes: bytes) -> float:
    """短语结尾的中位衰减时间；测不到结尾时返回 inf（当作不确定）。"""
    x, rate = pcm_mono(wav_bytes)
    hop = max(1, int(rate * HOP_SECONDS))
    n = len(x) // hop
    if n < 10:
        return float("inf")
    frames = x[: n * hop].reshape(n, hop)
    e = 10 * np.log10(np.mean(frames ** 2, axis=1) + 1e-12)
    ref = np.percentile(e, 95)
    decays: list[int] = []
    i = 1
    while i < n - 1:
        if e[i] > ref - 15 and e[i] >= e[i - 1] and e[i] >= e[i + 1]:
            peak = e[i]
            j = i
            while j < n and e[j] > peak - 6:
                j += 1
            k, ended = j, False
            while k < n and k - j < 100:
                if e[k] > peak - 3:  # 又开始说话了，不是结尾
                    break
                if e[k] <= peak - 36:
                    ended = True
                    break
                k += 1
            if ended:
                decays.append((k - j) * 10)
                i = k
                continue
        i += 1
    return float(np.median(decays)) if decays else float("inf")
