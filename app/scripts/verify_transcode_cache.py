# -*- coding: utf-8 -*-
"""单独验 transcode_to_wav（审计里改了它：加缓存 + 先写 .tmp 再原子改名）。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_transcode_cache.py
"""
import os
import re
import subprocess
import sys
import tempfile
import time
import wave

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "runtime"))

FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


def make_wav(path, seconds=2.0, rate=44100):
    """造一个 44.1k 立体声 wav（转码要真的重采样到 16k 单声道）"""
    t = np.arange(int(seconds * rate)) / rate
    mono = (np.sin(2 * np.pi * 440 * t) * 8000).astype(np.int16)
    stereo = np.repeat(mono, 2)
    with wave.open(path, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(stereo.tobytes())


def main():
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except AttributeError:
        pass

    import asr_worker

    tmp = tempfile.mkdtemp(prefix="tn-tc-")
    src = os.path.join(tmp, "lecture.wav")
    make_wav(src)
    src_mb = os.path.getsize(src) / 1024

    print("① 第一次转码（应当真的解码）")
    t0 = time.time()
    dst = asr_worker.transcode_to_wav(src, "probe")
    first = time.time() - t0
    check(os.path.isfile(dst), f"产出文件存在：{os.path.basename(dst)}")
    check(dst.endswith(".16k.wav"), "输出名是 <stem>.16k.wav")
    with wave.open(dst, "rb") as f:
        info = (f.getframerate(), f.getnchannels(), f.getsampwidth(), f.getnframes())
    check(info[0] == 16000 and info[1] == 1 and info[2] == 2,
          f"16kHz 单声道 16bit（实际 {info[0]}Hz {info[1]}ch {info[2] * 8}bit）")
    frames_first = info[3]
    check(frames_first > 0, f"有音频数据（{frames_first} 帧 ≈ {frames_first / 16000:.1f}s）")

    print(f"    （第一次耗时 {first * 1000:.0f} ms，源 {src_mb:.0f} KB）")

    print("\n② 第二次调用应当**复用缓存**（不再解码）")
    t0 = time.time()
    dst2 = asr_worker.transcode_to_wav(src, "probe")
    second = time.time() - t0
    check(dst2 == dst, "返回同一个路径")
    check(second < first / 5 or second < 0.02,
          f"第二次明显更快（{second * 1000:.0f} ms vs 第一次 {first * 1000:.0f} ms）")

    print("\n③ 源文件改了 → 缓存必须失效（否则改过的录音永远用旧音频）")
    time.sleep(1.1)                      # 让 mtime 确定变大
    make_wav(src, seconds=4.0)
    dst3 = asr_worker.transcode_to_wav(src, "probe")
    with wave.open(dst3, "rb") as f:
        frames_third = f.getnframes()
    check(frames_third > frames_first * 1.5,
          f"重新转了（{frames_third} 帧 > 旧的 {frames_first} 帧）")

    print("\n④ 中途失败不能留下半截文件（否则下次当有效缓存用）")
    bad = os.path.join(tmp, "broken.wav")
    with open(bad, "wb") as f:
        f.write(b"not a real media file at all")
    try:
        asr_worker.transcode_to_wav(bad, "probe")
        check(False, "坏文件应当抛错")
    except Exception as e:  # noqa: BLE001
        check(True, f"坏文件抛错（{e.__class__.__name__}）")
    leftover = [n for n in os.listdir(os.path.join(tmp, "converted")) if n.endswith(".tmp")]
    check(not leftover, f"没有残留 .tmp（实际：{leftover}）")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败：")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("全部通过（转码缓存 + 原子改名）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
