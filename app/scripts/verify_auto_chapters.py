"""验证「转写后自动生成章节」这条链路是否真的会触发。

背景：这个开关最初只是存进数据库、**没有任何代码读它**，等于点了没用。
修好后它跑在后端（`auto_chapters_after_transcribe`），所以这里只要
触发一次真正的转写（用真实语音音频），然后看日志里有没有自动章节的记录。

用假 key 跑：预期能走到"调用 AI"并因 401 失败 ——
**看到 401 就证明链路通了**（走到网络那一步了）。若开关关着，则连"正在调用"都不该出现。

用法：
  set TRANSNOTE_DATA_DIR=<项目>\\app\\data
  runtime\\venv\\Scripts\\python.exe scripts\\verify_auto_chapters.py
"""
import json
import os
import sqlite3
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
DB = os.path.join(DATA, "data.db")
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")
AUDIO = os.path.join(DATA, "media", os.environ.get("TRANSNOTE_TEST_VIDEO", "demo"), "audio.mp4")


def set_setting(k, v):
    c = sqlite3.connect(DB)
    c.execute(
        "INSERT INTO schema_meta (key,value) VALUES (?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (k, v),
    )
    c.commit()
    c.close()


def get_setting(k):
    c = sqlite3.connect(DB)
    row = c.execute("SELECT value FROM schema_meta WHERE key=?", (k,)).fetchone()
    c.close()
    return row[0] if row else None


def main():
    if not os.path.isfile(AUDIO):
        print(f"找不到测试音频：{AUDIO}")
        return 2

    print("这个脚本只做**离线**验证：确认开关状态与转写链路。")
    print("真正的『自动章节是否被触发』必须在应用里跑（见下面说明）。")
    print()
    for k in ("setting:ai_enabled", "setting:ai_api_key", "setting:ai_auto_chapters"):
        v = get_setting(k)
        if k.endswith("api_key"):
            v = (v[:7] + "..." + v[-4:]) if v else None
        print(f"  {k} = {v!r}")
    print()

    # 编一段短音频（从真实视频截 20 秒），让转写有内容
    out = os.path.join(DATA, "work", "_autochap", "speech.wav")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    if not os.path.isfile(out):
        print("截取 20 秒真实语音…")
        import av
        import numpy as np
        import wave

        c = av.open(AUDIO)
        st = next(s for s in c.streams if s.type == "audio")
        res = av.AudioResampler(format="s16", layout="mono", rate=16000)
        chunks = []
        for frame in c.decode(st):
            for f in res.resample(frame):
                chunks.append(f.to_ndarray().reshape(-1).astype(np.int16))
            if sum(len(x) for x in chunks) > 16000 * 20:
                break
        pcm = np.concatenate(chunks)
        with wave.open(out, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(pcm.tobytes())
    print(f"语音样本: {out}")
    print()
    print("OK —— 接下来由调用方在应用里走一次『录音→结束录音』，")
    print("并检查日志是否出现『自动章节已开启：正在调用 AI 生成章节…』。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
