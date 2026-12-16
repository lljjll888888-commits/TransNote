# -*- coding: utf-8 -*-
"""实时字幕「快 vs 准」折中：在本机、用**用户真实课堂音频**测出矩阵。

要回答的问题（用户 2026-09 明确要求）：
  实时字幕现在默认 base（贪心）—— 能不能找到一个"既跟得上、又更准"的折中点？

怎么测才算数
------------
1. **音频用真课**：从内容库里挑一条有 turbo 精校稿的录音（精校稿是同一段音频上
   目前最准的结果，当**参照答案**）；不拿演示音频糊弄。
2. **准确度用 WER**：把每种配置在同样窗口上的转写拼起来，和参照稿算词错误率
   （归一化：小写、去标点）。WER 是相对的，但各配置用同一把尺子，比较有效。
3. **速度用量出来的每轮耗时**：实时字幕的"每轮耗时"直接等于字幕滞后，
   所以关键指标是"窗口秒数 ÷ 单轮耗时"（必须 > 1 才跟得上）。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\bench_live_tradeoff.py [--seconds 120] [--start 0]
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\bench_live_tradeoff.py --video-id <录音编号>
"""
import argparse
import os
import re
import sqlite3
import statistics
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
MODELS = os.path.join(DATA, "models")
DB = os.path.join(DATA, "data.db")
os.environ.setdefault("HF_HOME", MODELS)

ALIASES = {
    "tiny": "Systran/faster-whisper-tiny",
    "base": "Systran/faster-whisper-base",
    "small": "Systran/faster-whisper-small",
    "medium": "Systran/faster-whisper-medium",
}

#: 待测配置：(模型, beam, 是否要词级时间戳, 是否开 VAD)
CONFIGS = [
    ("tiny", 1, True, True),    # 现在的"最省"档
    ("tiny", 3, True, True),
    ("base", 1, True, True),    # ← 当前实时默认
    ("base", 3, True, True),
    ("base", 5, True, True),
    ("base", 1, False, True),   # 关掉词级时间戳（省时间，看准度掉多少）
    ("small", 1, True, True),
    ("small", 3, True, True),
    ("medium", 1, True, True),
]

_PUNCT = re.compile(r"[^\w\s']", re.UNICODE)


def norm_words(text):
    t = _PUNCT.sub(" ", (text or "").lower())
    return [w for w in t.split() if w]


def wer(hyp, ref):
    """词错误率（Levenshtein / 参照词数）"""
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


def pick_video():
    """挑一条**音频还在**、且精校稿最长的内容（课堂录音都在「媒体库」下，
    audio_path 记着绝对路径；media/ 里只有下载的视频，别只看那里）。"""
    c = sqlite3.connect(f"file:{DB.replace(chr(92), '/')}?mode=ro", uri=True)
    c.text_factory = lambda b: b.decode("utf-8", "replace")
    rows = list(
        c.execute(
            "SELECT video_id, title, audio_path, transcript_segs FROM videometa "
            "WHERE transcript_segs > 0 ORDER BY transcript_segs DESC"
        )
    )
    c.close()
    for vid, title, ap, n in rows:
        if ap and os.path.exists(ap):
            return (vid, title)
    return None


def reference_text(video_id, start, seconds):
    c = sqlite3.connect(f"file:{DB.replace(chr(92), '/')}?mode=ro", uri=True)
    c.text_factory = lambda b: b.decode("utf-8", "replace")
    rows = list(
        c.execute(
            "SELECT start_ms, text FROM transcript_segments WHERE video_id=? AND source='refined' "
            "AND start_ms >= ? AND start_ms < ? ORDER BY start_ms",
            (video_id, int(start * 1000), int((start + seconds) * 1000)),
        )
    )
    c.close()
    return " ".join(t for _, t in rows), len(rows)


def find_audio(video_id):
    """先信数据库里的 audio_path（课堂录音在「媒体库」），再退回 media/<id>/"""
    c = sqlite3.connect(f"file:{DB.replace(chr(92), '/')}?mode=ro", uri=True)
    row = c.execute("SELECT audio_path FROM videometa WHERE video_id=?", (video_id,)).fetchone()
    c.close()
    if row and row[0] and os.path.exists(row[0]):
        return row[0]

    d = os.path.join(DATA, "media", video_id)
    if not os.path.isdir(d):
        return None
    best = None
    for f in sorted(os.listdir(d)):
        p = os.path.join(d, f)
        if os.path.isfile(p) and os.path.splitext(f)[1].lower() in (
            ".wav", ".mp3", ".m4a", ".mp4", ".mkv", ".webm", ".opus", ".flac", ".aac", ".ogg",
        ):
            sz = os.path.getsize(p)
            if best is None or sz > best[1]:
                best = (p, sz)
    return best[0] if best else None


def pcm16(path, start, seconds):
    import av
    import numpy as np

    c = av.open(path)
    st = next(s for s in c.streams if s.type == "audio")
    res = av.AudioResampler(format="s16", layout="mono", rate=16000)
    out = []
    need = int(16000 * (start + seconds))
    for frame in c.decode(st):
        for f in res.resample(frame):
            out.append(f.to_ndarray().reshape(-1).astype(np.int16))
        if sum(len(x) for x in out) >= need:
            break
    a = np.concatenate(out)
    c.close()
    return (a[int(16000 * start): int(16000 * (start + seconds))].astype(np.float32) / 32768.0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video-id", default="")
    ap.add_argument("--seconds", type=float, default=120.0)
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--window", type=float, default=6.0, help="窗口秒数（与实时路径一致）")
    ap.add_argument("--threads", type=int, default=int(os.environ.get("TN_LIVE_THREADS") or 4))
    ap.add_argument("--only", default="", help="只测名字里含这个子串的配置")
    a = ap.parse_args()

    if a.video_id:
        c = sqlite3.connect(f"file:{DB.replace(chr(92), '/')}?mode=ro", uri=True)
        c.text_factory = lambda b: b.decode("utf-8", "replace")
        row = c.execute("SELECT video_id, title FROM videometa WHERE video_id=?", (a.video_id,)).fetchone()
        c.close()
    else:
        row = pick_video()
    if not row:
        print("库里没有可用内容")
        return 2
    vid, title = row
    audio = find_audio(vid)
    if not audio:
        print(f"{vid} 没有音频文件")
        return 2
    ref, n_seg = reference_text(vid, a.start, a.seconds)
    if n_seg < 5:
        print(f"参照稿太少（{n_seg} 段），换个 --start 或 --seconds")
        return 2

    print("=" * 96)
    print(f"音频：{os.path.basename(audio)}（内容「{title[:44]}」）")
    print(f"区间：{a.start:.0f}~{a.start + a.seconds:.0f}s，参照稿 {n_seg} 段 / {len(norm_words(ref))} 词"
          f"（turbo 精校稿）")
    print(f"窗口：{a.window:.0f}s   线程：{a.threads}   模型目录：{MODELS}")
    print("=" * 96)

    samples = pcm16(audio, a.start, a.seconds)
    import numpy as np

    total = len(samples) / 16000
    wins = []
    step = int(a.window * 16000)
    for i in range(0, len(samples) - step + 1, step):
        wins.append(samples[i: i + step])
    print(f"共 {len(wins)} 个窗口，音频 {total:.0f}s\n")

    from faster_whisper import WhisperModel

    print(f"{'配置':>26} {'载入':>7} {'单轮均':>8} {'单轮p95':>8} {'跟得上?':>8} {'WER':>7}  首个窗口转写")
    print("-" * 96)
    rows_out = []
    for alias, beam, wts, vad in CONFIGS:
        label = f"{alias} beam={beam} ts={'on' if wts else 'off'} vad={'on' if vad else 'off'}"
        if a.only and a.only not in label:
            continue
        try:
            t0 = time.time()
            m = WhisperModel(ALIASES[alias], device="cpu", compute_type="int8",
                             cpu_threads=a.threads, download_root=MODELS)
            load = time.time() - t0
        except Exception as e:  # noqa: BLE001
            print(f"{label:>26} 载入失败：{str(e)[:44]}")
            continue
        times, texts = [], []
        try:
            # 预热（第一次推理要建缓冲，算进去会失真）
            list(m.transcribe(wins[0], language="it", beam_size=beam, temperature=0.0,
                              condition_on_previous_text=False, vad_filter=vad,
                              word_timestamps=wts)[0])
            for w in wins:
                t0 = time.time()
                segs, _ = m.transcribe(w, language="it", beam_size=beam, temperature=0.0,
                                       condition_on_previous_text=False, vad_filter=vad,
                                       word_timestamps=wts)
                texts.append(" ".join(s.text.strip() for s in segs))
                times.append(time.time() - t0)
            hyp = " ".join(texts)
            err = wer(hyp, ref)
            if err > 0.5:
                # WER 高得离谱时把两边原文打出来：多半是"音频与参照稿对不上"，
                # 而不是模型太差（第一版就差点把这种情况当成模型问题）
                print(f"\n  ⚠ {label} WER {err * 100:.0f}%，核对一下音频与参照稿是否对得上：")
                print(f"    参照：{ref[:130]}")
                print(f"    转写：{hyp[:130]}\n")
            avg = statistics.mean(times)
            p95 = sorted(times)[max(0, int(len(times) * 0.95) - 1)]
            ok = "是" if avg < a.window else "**否**"
            print(f"{label:>26} {load:6.1f}s {avg:7.2f}s {p95:7.2f}s {ok:>9} {err * 100:6.1f}%  {texts[0][:26]}")
            rows_out.append((label, avg, p95, err, len(norm_words(hyp))))
        except Exception as e:  # noqa: BLE001
            print(f"{label:>26} 失败：{str(e)[:50]}")
        finally:
            del m

    print("-" * 96)
    if rows_out:
        print("\n【按 WER 排序（越低越准）】")
        for label, avg, p95, err, nw in sorted(rows_out, key=lambda r: r[3]):
            print(f"  {err * 100:5.1f}%  {avg:5.2f}s/窗口  {label}  （{nw} 词）")
        fastest = min(rows_out, key=lambda r: r[1])
        best = min(rows_out, key=lambda r: r[3])
        print(f"\n最快的：{fastest[0]}（{fastest[1]:.2f}s/窗口，WER {fastest[3] * 100:.1f}%）")
        print(f"最准的：{best[0]}（WER {best[3] * 100:.1f}%，{best[1]:.2f}s/窗口）")
        fit = [r for r in rows_out if r[1] < a.window]
        if fit:
            b = min(fit, key=lambda r: r[3])
            print(f"**跟得上的里面最准的**：{b[0]}（WER {b[3] * 100:.1f}%，{b[1]:.2f}s/窗口，"
                  f"余量 {a.window / b[1]:.1f}×）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
