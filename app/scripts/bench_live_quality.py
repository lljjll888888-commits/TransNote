# -*- coding: utf-8 -*-
"""实时字幕**质量**基准：用真实课堂音频跑**真正的实时路径**，和精校稿比准确率。

为什么要有它（用户 2026-09-29 报「实时翻译没办法使用」）：
  用户贴出来的实时稿里有这种东西 ——
      「아, 진짜. 아, 진짜. …」（韩语，同一句复读 11 遍）
      「A kicsit kérlek, hogy a …」（匈牙利语，复读 22 遍）
  而同一段音频的 **turbo 精校稿**是正确的意大利语。
  也就是说问题出在**实时那条链路**（短滑窗 + 贪心 + temperature=0 + 语言自动锁定），
  不是音频、也不是精校链路。所以基准必须：
    ① 用真音频（用户的课）；② 跑真链路（live_transcribe.LiveTranscriber，不是另写推理代码）；
    ③ 参照答案是同一条录音的精校稿；④ 把"复读循环"单独数出来（它是这次的主要症状）。

指标：
  · 覆盖率：实时稿推进到音频的第几秒（实时允许落后）
  · WER：与精校稿（同一区间）的词错误率
  · 最长复读：任意 2~4-gram 在实时稿里重复出现的最高次数（复读循环的信号）
  · 语言锁定：日志里"识别语言锁定为 xx"那一行（锁错语言 = 后面整场都错）

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\bench_live_quality.py
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\bench_live_quality.py --video-id <录音编号> --lang auto
  TN_LIVE_NGRAM=0 app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\bench_live_quality.py   # 关掉防复读做对照
"""
import argparse
import os
import re
import sqlite3
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
MODELS = os.path.join(DATA, "models")
DB = os.path.join(DATA, "data.db")
RUNTIME = os.path.join(ROOT, "runtime")

_PUNCT = re.compile(r"[^\w\s']", re.UNICODE)


def norm_words(text):
    return [w for w in _PUNCT.sub(" ", (text or "").lower()).split() if w]


def wer(hyp, ref):
    h, r = norm_words(hyp), norm_words(ref)
    if not r:
        return 0.0
    prev = list(range(len(h) + 1))
    for i, rw in enumerate(r, 1):
        cur = [i]
        for j, hw in enumerate(h, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (rw != hw)))
        prev = cur
    return prev[-1] / len(r)


def max_repeat(text, n_max=4):
    """任意 2~n_max 元组在文本里重复出现的最高次数（复读循环的信号）"""
    ws = norm_words(text)
    best = 0
    for n in range(2, n_max + 1):
        if len(ws) < n * 2:
            continue
        c = Counter(tuple(ws[i: i + n]) for i in range(len(ws) - n + 1))
        best = max(best, c.most_common(1)[0][1])
    return best


def pick_audio(video_id):
    c = sqlite3.connect(f"file:{DB.replace(chr(92), '/')}?mode=ro", uri=True)
    c.text_factory = lambda b: b.decode("utf-8", "replace")
    row = c.execute("SELECT audio_path, title FROM videometa WHERE video_id=?", (video_id,)).fetchone()
    c.close()
    if row and row[0] and os.path.exists(row[0]):
        return row[0], row[1]
    d = os.path.join(DATA, "media", video_id)
    if os.path.isdir(d):
        for f in sorted(os.listdir(d)):
            if f.lower().endswith((".wav", ".m4a", ".mp3", ".mp4", ".mkv", ".webm")):
                return os.path.join(d, f), (row[1] if row else video_id)
    return None, (row[1] if row else video_id)


def reference(video_id, end_ms):
    """精校稿作为参照答案，只取实时稿已经推进到的那一段（实时允许落后）"""
    c = sqlite3.connect(f"file:{DB.replace(chr(92), '/')}?mode=ro", uri=True)
    c.text_factory = lambda b: b.decode("utf-8", "replace")
    rows = list(c.execute(
        "SELECT start_ms, text FROM transcript_segments WHERE video_id=? AND source='refined' "
        "AND start_ms < ? ORDER BY start_ms", (video_id, int(end_ms))))
    c.close()
    return " ".join(t for _, t in rows), len(rows)


def pcm16(path, seconds):
    import av
    import numpy as np

    c = av.open(path)
    st = next(s for s in c.streams if s.type == "audio")
    res = av.AudioResampler(format="s16", layout="mono", rate=16000)
    out, need = [], int(16000 * seconds)
    for frame in c.decode(st):
        for f in res.resample(frame):
            out.append(f.to_ndarray().reshape(-1).astype(np.int16))
        if sum(len(x) for x in out) >= need:
            break
    c.close()
    if not out:
        return b""
    import numpy as np

    a = np.concatenate(out)[:need]
    return a.astype(np.int16).tobytes()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video-id", default=os.environ.get("TRANSNOTE_TEST_VIDEO", "demo"),
                    help="默认用用户报问题的那条录音")
    ap.add_argument("--seconds", type=float, default=0, help="0 = 整条音频")
    ap.add_argument("--lang", default="auto", help="auto 或语言码（相当于设置页「课程语言」）")
    ap.add_argument("--model", default=os.environ.get("TN_LIVE_MODEL", "small"))
    ap.add_argument("--fast", action="store_true",
                    help="尽快喂（只看质量，不看滞后）。⚠️ 别用它比 WER："
                         "喂太快会让滑窗涨到 25 秒上限，推理窗口跟真实情况完全不同")
    ap.add_argument("--show", type=int, default=12, help="打印前 N 段实时稿")
    a = ap.parse_args()

    audio, title = pick_audio(a.video_id)
    if not audio:
        print(f"{a.video_id} 找不到音频")
        return 2

    # 这些环境变量必须在 import live_transcribe **之前**设好（它在 import 时读）
    os.environ["TN_LIVE_MODEL"] = a.model
    os.environ["TN_LIVE_LANG"] = a.lang
    os.environ.setdefault("TN_LIVE_THREADS", "4")
    sys.path.insert(0, RUNTIME)

    import live_transcribe as lt

    emitted = []
    lt._out = lambda m: emitted.append(m)          # 只收协议消息，不打 stdout
    logs = []
    lt._log = lambda s: logs.append(str(s))

    print("=" * 100)
    print(f"内容：{title[:60]}")
    print(f"音频：{os.path.basename(audio)}   模型：{a.model}   语言：{a.lang}   "
          f"防复读：ngram={os.environ.get('TN_LIVE_NGRAM', '默认')} "
          f"温度梯度={os.environ.get('TN_LIVE_TEMP_FALLBACK', '默认')}")
    print("=" * 100)

    raw = pcm16(audio, a.seconds or 1e9)
    total_sec = len(raw) / 2 / 16000
    print(f"音频 {total_sec:.0f}s，开始喂…")

    tr = lt.LiveTranscriber(MODELS, rate=16000, channels=1, compute_type="int8")
    tr.load_model()
    step = int(0.1 * 16000) * 2   # 100ms 一块（与真实音频回调同量级）
    import time as _time

    t0 = _time.time()
    rounds = 0
    last_report = 0.0
    for i in range(0, len(raw), step):
        tr.feed(raw[i: i + step])
        before = tr._emitted
        tr.run_once()
        if tr._emitted != before:
            rounds += 1
        fed = (i + step) / 2 / 16000
        if not a.fast:
            # 按真实速度喂：这才是"实时"的负载与窗口长度
            dt = fed - (_time.time() - t0)
            if dt > 0:
                _time.sleep(dt)
        # 每 15 秒音频报一次进度（长跑时能看出是否跟得上）
        if fed - last_report >= 15:
            last_report = fed
            print(f"  …音频 {fed:.0f}s  已提交 {tr._emitted} 段 / "
                  f"推进 {tr._committed_end_ms / 1000:.0f}s  "
                  f"墙钟 {_time.time() - t0:.0f}s  推理轮数 {rounds}", flush=True)
    tr._stop.set()

    segs = [m for m in emitted if m.get("type") == "live_segment"]
    hyp = " ".join((m.get("text") or "").strip() for m in segs)
    committed_end_ms = tr._committed_end_ms
    ref, n_ref = reference(a.video_id, committed_end_ms)
    cov = committed_end_ms / 1000 / total_sec * 100 if total_sec else 0

    print(f"\n实时稿：{len(segs)} 段 / {len(norm_words(hyp))} 词，"
          f"推进到 {committed_end_ms / 1000:.0f}s（覆盖 {cov:.0f}%）")
    print(f"参照稿（精校稿同区间）：{n_ref} 段 / {len(norm_words(ref))} 词")
    print(f"WER = {wer(hyp, ref) * 100:.1f}%    最长复读（2~4-gram 最高重复次数）= {max_repeat(hyp)}")
    lock = [x for x in logs if "锁定为" in x]
    print(f"语言锁定：{lock[-1] if lock else '（没有锁定）'}")
    print(f"闸门拦下：静音 {tr._silent_rounds} 轮 / 语音太少 {tr._speech_rounds} 轮 / "
          f"语言没定 {tr._unsure_rounds} 轮 / 复读回路 {tr._loop_rounds} 轮")
    drops = [x for x in logs if "复读" in x or "跳过" in x or "先不提交" in x]
    if drops:
        print(f"过滤日志 {len(drops)} 条，例：{drops[0][:96]}")

    if a.show:
        print(f"\n前 {a.show} 段实时稿：")
        for m in segs[: a.show]:
            t = (m.get("text") or "").strip()
            print(f"  [{m.get('start_ms', 0) // 1000:4d}s r{max_repeat(t)}] {t[:96]}")
    print("\n参照稿前 200 字：")
    print("  " + ref[:200])
    return 0


if __name__ == "__main__":
    sys.exit(main())
