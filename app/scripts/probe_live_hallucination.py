# -*- coding: utf-8 -*-
"""探针：whisper 在小窗口上"编造"时，各个置信度字段长什么样？

目的（用户 2026-09-29 报实时稿没法用）：给"幻觉窗口"找一个**可判定的信号**，
比如 no_speech_prob / avg_logprob / compression_ratio，然后才能在实时路径里过滤。
先把真实的数值打出来，再决定阈值 —— 不凭感觉拍。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\probe_live_hallucination.py [video_id]
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runtime"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
MODELS = os.path.join(DATA, "models")

import av  # noqa: E402
import numpy as np  # noqa: E402
from faster_whisper import WhisperModel  # noqa: E402

VIDEO = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("TRANSNOTE_TEST_VIDEO", "demo")
WAV = os.path.join(DATA, "media", VIDEO, "recording.wav")


def pcm(start, seconds, rate=16000):
    c = av.open(WAV)
    st = next(s for s in c.streams if s.type == "audio")
    res = av.AudioResampler(format="s16", layout="mono", rate=rate)
    out, need = [], int(rate * (start + seconds))
    for frame in c.decode(st):
        for f in res.resample(frame):
            out.append(f.to_ndarray().reshape(-1).astype(np.int16))
        if sum(len(x) for x in out) >= need:
            break
    c.close()
    a = np.concatenate(out)[int(rate * start): need]
    return a.astype(np.float32) / 32768.0, a


print(f"音频：{WAV}")
print(f"模型：{MODELS}")
m = WhisperModel("Systran/faster-whisper-small", device="cpu", compute_type="int8",
                 cpu_threads=4, download_root=MODELS)

#: 用户现场出问题的区间（0~16s 是那段韩语/俄语复读），30~45s 是真实说话
CASES = [(0.0, 8.0), (8.0, 8.0), (30.0, 8.0), (52.0, 8.0)]

for start, sec in CASES:
    audio, raw = pcm(start, sec)
    peak = float(np.abs(raw).max())
    rms = float(np.sqrt(np.mean(raw.astype(np.float64) ** 2)))
    print("=" * 96)
    print(f"窗口 {start:.0f}~{start + sec:.0f}s：峰值 {peak:.0f}  RMS {rms:.0f}")
    for label, kw in (
        ("现在实时路径（beam=1, temp=0, 无防复读, auto 语言）",
         dict(beam_size=1, temperature=0.0, condition_on_previous_text=False,
              vad_filter=True, word_timestamps=True)),
        ("加了防复读（ngram=3 + 温度梯队）",
         dict(beam_size=1, temperature=[0.0, 0.4, 0.8], no_repeat_ngram_size=3,
              repetition_penalty=1.1, condition_on_previous_text=False,
              vad_filter=True, word_timestamps=True)),
        ("同一窗口钉死 it + 防复读",
         dict(language="it", beam_size=1, temperature=[0.0, 0.4, 0.8],
              no_repeat_ngram_size=3, repetition_penalty=1.1,
              condition_on_previous_text=False, vad_filter=True, word_timestamps=True)),
    ):
        segs, info = m.transcribe(audio, **kw)
        print(f"  · {label}")
        print(f"      检测语言={info.language} p={info.language_probability:.2f} "
              f"VAD后时长={getattr(info, 'duration_after_vad', None)}")
        for s in segs:
            print(f"      no_speech={s.no_speech_prob:.2f} logprob={s.avg_logprob:+.2f} "
                  f"压缩比={s.compression_ratio:.2f} temp={s.temperature:.1f} | {s.text.strip()[:70]}")
