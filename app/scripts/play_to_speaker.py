"""把一段真实语音"喂"给麦克风，让录音里有真正的说话内容。

用途：验证转写 + 自动章节时，静音录不出东西（0 段转写就无从分析）。
这个脚本把指定音频经声卡播放出来，录音就能收到。

用法（后台跑，同时进行录音）：
  python scripts\\play_to_speaker.py [秒数] [音量倍数]
"""
import os
import sys
import time

import av
import numpy as np
import sounddevice as sd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
AUDIO = os.path.join(DATA, "media", os.environ.get("TRANSNOTE_TEST_VIDEO", "demo"), "audio.mp4")


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 20.0
    gain = float(sys.argv[2]) if len(sys.argv) > 2 else 3.0
    start_delay = float(sys.argv[3]) if len(sys.argv) > 3 else 0.0

    if start_delay > 0:
        time.sleep(start_delay)

    src = sys.argv[4] if len(sys.argv) > 4 else AUDIO
    c = av.open(src)
    st = next(s for s in c.streams if s.type == "audio")
    res = av.AudioResampler(format="s16", layout="mono", rate=44100)
    out = []
    need = int(44100 * seconds)
    for frame in c.decode(st):
        for f in res.resample(frame):
            out.append(f.to_ndarray().reshape(-1).astype(np.int16))
        if sum(len(x) for x in out) >= need:
            break
    pcm = np.concatenate(out)
    if gain != 1.0:
        pcm = np.clip(pcm.astype(np.int32) * gain, -32768, 32767).astype(np.int16)
    print(f"playing {len(pcm)/44100:.1f}s @ gain {gain}", flush=True)
    sd.play(pcm, 44100, blocking=True)
    print("played", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
