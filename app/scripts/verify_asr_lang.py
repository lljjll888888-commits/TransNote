"""量一下"钉死识别语言"到底能提升多少 —— 用真实录音做 A/B。

背景（用户 2026-09 报）：一节意大利语课，实时字幕里却混进了英语/西班牙语/阿拉伯语。
原因不是麦克风也不是模型太小，而是实时字幕每轮都传 `language=None`，
等于**每个几秒的窗口重新猜一次语言** —— 小模型在短窗口上经常猜错，
一猜错整段就变成另一种语言。

本脚本拿一段真实音频，用**同一批窗口**跑两遍实时识别：
  A) language=None（老行为，逐窗猜）
  B) language=<指定语言>（新行为，设置页「课程语言」）
然后对比：出现非目标语言的窗口数、与精校稿（turbo）的词重合度、以及耗时。

用法：
  runtime\\venv\\Scripts\\python.exe scripts\\verify_asr_lang.py [音频路径]
（不给音频就自动找最近一条录音的 recording.wav）
"""
import glob
import os
import sys
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # app\
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
os.environ.setdefault("HF_HOME", os.path.join(DATA, "models"))
sys.path.insert(0, os.path.join(ROOT, "runtime"))

FAILURES = []
WINDOW_SEC = 6.0
STEP_SEC = 4.0
TARGET_LANG = "it"          # 这段测试音频是意大利语（用户那节课）


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)
    return cond


def find_audio():
    if len(sys.argv) > 1 and os.path.isfile(sys.argv[1]):
        return sys.argv[1]
    cands = sorted(glob.glob(os.path.join(DATA, "media", "rec-*", "recording.wav")))
    if cands:
        return cands[-1]
    for ext in ("mp4", "m4a", "wav", "mp3"):
        got = sorted(glob.glob(os.path.join(DATA, "media", "*", f"audio.{ext}")))
        if got:
            return got[0]
    return None


def load_pcm16(path, seconds=None):
    """整段读成 16k 单声道 float32；wav 直接读，其它交给 PyAV。"""
    if path.lower().endswith(".wav"):
        import wave
        with wave.open(path, "rb") as f:
            rate, ch, n = f.getframerate(), f.getnchannels(), f.getnframes()
            raw = f.readframes(n)
        a = np.frombuffer(raw, dtype=np.int16)
        if ch > 1:
            a = a.reshape(-1, ch).mean(axis=1).astype(np.int16)
        if rate != 16000:
            idx = (np.arange(int(len(a) * 16000 / rate)) * rate / 16000).astype(np.int64)
            a = a[np.clip(idx, 0, len(a) - 1)]
        return a.astype(np.float32) / 32768.0
    import av
    c = av.open(path)
    st = next(s for s in c.streams if s.type == "audio")
    res = av.AudioResampler(format="s16", layout="mono", rate=16000)
    out = []
    for frame in c.decode(st):
        for f in res.resample(frame):
            out.append(f.to_ndarray().reshape(-1).astype(np.int16))
    a = np.concatenate(out) if out else np.zeros(0, dtype=np.int16)
    if seconds:
        a = a[: int(16000 * seconds)]
    return a.astype(np.float32) / 32768.0


def norm_words(text):
    out = []
    for w in (text or "").lower().replace("’", "'").split():
        w = "".join(ch for ch in w if ch.isalnum() or ch == "'")
        if w:
            out.append(w)
    return out


def windows(n_samples):
    step = int(STEP_SEC * 16000)
    size = int(WINDOW_SEC * 16000)
    for start in range(0, max(1, n_samples - int(2 * 16000)), step):
        yield start, min(n_samples, start + size)


def main():
    audio_path = find_audio()
    if not audio_path or not os.path.isfile(audio_path):
        print("找不到测试音频。用法：verify_asr_lang.py <音频路径>")
        return 2
    print("=" * 78)
    print(f"音频：{audio_path}")
    from faster_whisper import WhisperModel

    models_dir = os.path.join(DATA, "models")
    pcm = load_pcm16(audio_path)
    dur = len(pcm) / 16000
    print(f"时长：{dur:.1f}s   窗口 {WINDOW_SEC}s / 步进 {STEP_SEC}s   共 {len(list(windows(len(pcm))))} 个窗口")
    print()

    # ---- 参考文本：用 turbo 精校一遍（这也正是 App 事后做的那一步）----
    print("== 参考：turbo 精校稿 ==")
    t0 = time.time()
    turbo = WhisperModel("dropbox-dash/faster-whisper-large-v3-turbo",
                         device="cpu", compute_type="int8",
                         download_root=models_dir, num_workers=1, cpu_threads=8)
    segs, info = turbo.transcribe(pcm, language=TARGET_LANG, beam_size=5, vad_filter=True)
    ref_text = " ".join(s.text.strip() for s in segs)
    ref_words = norm_words(ref_text)
    print(f"  用时 {time.time()-t0:.1f}s，{len(ref_words)} 词：{ref_text[:110]}…")
    print()

    # ---- 实时模型（base，App 的默认实时模型）在两套 language 设置下各跑一遍 ----
    base = WhisperModel("Systran/faster-whisper-base", device="cpu", compute_type="int8",
                        download_root=models_dir, num_workers=1, cpu_threads=4)
    wins = list(windows(len(pcm)))

    def run(mode_lang, beam):
        texts, langs, t = [], [], time.time()
        for s, e in wins:
            seg_list, inf = base.transcribe(pcm[s:e], language=mode_lang, beam_size=beam,
                                            best_of=1, temperature=0.0,
                                            condition_on_previous_text=False,
                                            vad_filter=True,
                                            vad_parameters={"min_silence_duration_ms": 300})
            texts.append(" ".join(x.text.strip() for x in seg_list))
            langs.append((getattr(inf, "language", "") or "?",
                          float(getattr(inf, "language_probability", 0.0) or 0.0)))
        el = time.time() - t
        words = norm_words(" ".join(texts))
        hit = sum(1 for w in words if w in ref_words)
        recall = (hit / len(ref_words)) if ref_words else 0.0
        precision = (hit / len(words)) if words else 0.0
        wrong = sum(1 for l, _ in langs if l and l != TARGET_LANG)
        return {"texts": texts, "langs": langs, "sec": el, "recall": recall,
                "precision": precision, "wrong": wrong, "avg": el / max(1, len(wins))}

    print("== A) 老行为：language=None（逐窗猜语言） ==")
    a = run(None, 1)
    for (s, e), (lg, pr), tx in zip(wins, a["langs"], a["texts"]):
        print(f"  [{s/16000:5.1f}s] 判成 {lg:<6}({pr:.2f})  {tx[:62]}")
    print(f"  用时 {a['sec']:.1f}s（每窗 {a['avg']:.2f}s）  词召回 {a['recall']*100:.0f}%  "
          f"精确 {a['precision']*100:.0f}%  非{TARGET_LANG}窗口 {a['wrong']}/{len(wins)}")
    print()

    print("== B) 新行为：language='%s'（设置页钉死课程语言）+ beam=3 ==" % TARGET_LANG)
    b = run(TARGET_LANG, 3)
    for (s, e), (lg, pr), tx in zip(wins, b["langs"], b["texts"]):
        print(f"  [{s/16000:5.1f}s] 判成 {lg:<6}({pr:.2f})  {tx[:62]}")
    print(f"  用时 {b['sec']:.1f}s（每窗 {b['avg']:.2f}s）  词召回 {b['recall']*100:.0f}%  "
          f"精确 {b['precision']*100:.0f}%  非{TARGET_LANG}窗口 {b['wrong']}/{len(wins)}")
    print()

    # ---- C) 再换更大的实时模型：钉死语言 + small ----
    # 「设置 → 转写与翻译 → 实时字幕模型」可以切到 small。这里量出它到底值多少。
    print(f"== C) 钉死语言 + 更大的实时模型 small（beam=3） ==")
    small = WhisperModel("Systran/faster-whisper-small", device="cpu", compute_type="int8",
                         download_root=models_dir, num_workers=1, cpu_threads=4)
    base_model, base = base, None  # 保持引用清晰：下面复用 base 变量名跑 B 的对照
    _ = base_model

    def run_with(model, mode_lang, beam):
        texts, langs, t = [], [], time.time()
        for s, e in wins:
            seg_list, inf = model.transcribe(pcm[s:e], language=mode_lang, beam_size=beam,
                                             best_of=1, temperature=0.0,
                                             condition_on_previous_text=False,
                                             vad_filter=True,
                                             vad_parameters={"min_silence_duration_ms": 300})
            texts.append(" ".join(x.text.strip() for x in seg_list))
            langs.append((getattr(inf, "language", "") or "?",
                          float(getattr(inf, "language_probability", 0.0) or 0.0)))
        el = time.time() - t
        words = norm_words(" ".join(texts))
        hit = sum(1 for w in words if w in ref_words)
        return {"texts": texts, "langs": langs, "sec": el,
                "recall": (hit / len(ref_words)) if ref_words else 0.0,
                "precision": (hit / len(words)) if words else 0.0,
                "wrong": sum(1 for l, _ in langs if l and l != TARGET_LANG),
                "avg": el / max(1, len(wins))}

    c = run_with(small, TARGET_LANG, 3)
    for (s, e), (lg, pr), tx in zip(wins, c["langs"], c["texts"]):
        print(f"  [{s/16000:5.1f}s] 判成 {lg:<6}({pr:.2f})  {tx[:62]}")
    print(f"  用时 {c['sec']:.1f}s（每窗 {c['avg']:.2f}s）  词召回 {c['recall']*100:.0f}%  "
          f"精确 {c['precision']*100:.0f}%  非{TARGET_LANG}窗口 {c['wrong']}/{len(wins)}")
    print()

    print("== 结论 ==")
    check(a["wrong"] > 0, f"复现了问题：逐窗猜语言时出现 {a['wrong']} 个非{TARGET_LANG}窗口")
    check(b["wrong"] == 0, f"钉死语言后不再出现其它语种（{b['wrong']} 个）")
    check(b["recall"] > a["recall"],
          f"只钉语言就有提升：词召回 {a['recall']*100:.0f}% → {b['recall']*100:.0f}%")
    check(c["precision"] > b["precision"],
          f"再换 small 精确率提升：{b['precision']*100:.0f}% → {c['precision']*100:.0f}%")
    print()
    print("  对照表（召回／精确／每窗耗时）：")
    print(f"    A base + 猜语言      {a['recall']*100:5.0f}% / {a['precision']*100:3.0f}% / {a['avg']:.2f}s")
    print(f"    B base + 钉死语言    {b['recall']*100:5.0f}% / {b['precision']*100:3.0f}% / {b['avg']:.2f}s")
    print(f"    C small + 钉死语言   {c['recall']*100:5.0f}% / {c['precision']*100:3.0f}% / {c['avg']:.2f}s")
    print("    （每窗耗时就是字幕的滞后；>4~5 秒会明显跟不上讲课）")

    # ---- 语言锁定逻辑的单元测试（不依赖真音频）----
    print("\n== 语言锁定（auto 模式）逻辑 ==")
    import live_transcribe as lt

    class StubSeg:
        words = []

    class StubModel:
        def __init__(self, lang, prob):
            self.lang, self.prob, self.calls = lang, prob, []

        def transcribe(self, audio, **kw):
            self.calls.append(kw.get("language"))
            info = type("I", (), {"language": self.lang, "language_probability": self.prob})()
            return [StubSeg()], info

    def make(model, seconds):
        tr = lt.LiveTranscriber("", 16000, 1)
        tr._model = model
        buf = np.zeros(int(16000 * seconds), dtype=np.int16)
        tr._transcribe(buf, 0.0, seconds)
        return tr

    m1 = StubModel("it", 0.95)
    tr1 = make(m1, 8.0)                 # 8 秒、置信度 0.95 → 应当锁定
    check(tr1._lang == "it" and m1.calls == [None],
          f"首个长窗口锁定语言（调用参数 {m1.calls}，锁定值 {tr1._lang}）")
    tr1._model = m1
    tr1._scan_end_ms = 0
    tr1._committed_end_ms = 0
    make_call = m1.calls[:]
    tr1._transcribe(np.zeros(int(16000 * 8), dtype=np.int16), 0.0, 8.0)
    check(m1.calls[-1] == "it", f"锁定之后不再重新猜（第二次参数 {m1.calls[-1]}）")
    _ = make_call

    m2 = StubModel("it", 0.30)          # 置信度太低 → 不许锁
    tr2 = make(m2, 8.0)
    check(tr2._lang is None, "置信度不足时不锁定（继续让模型判断）")

    m3 = StubModel("it", 0.99)          # 窗口太短 → 不许锁
    tr3 = make(m3, 3.0)
    check(tr3._lang is None, f"窗口太短（3s < {lt.LOCK_MIN_SEC}s）时不锁定")

    # ---- 语言课（主语言 + 第二语言）：判定策略 ----
    print("\n== 主语言 + 第二语言（语言课）==")
    import asr_lang as al

    def stub(pairs):
        return lambda a: pairs

    # 1) 意大利语音频：英语分数 0.5 上下（实测就是这样）→ 不许切
    for en_score in (0.02, 0.43, 0.51, 0.56):
        lg, why = al.pick_language(stub({"it": 0.05, "en": en_score}), None, "it", "en")
        check(lg == "it", f"意语音频（en={en_score}）留在 it：{why}")
    # 2) 真英语段：en 明显占优 → 切过去
    lg, why = al.pick_language(stub({"it": 0.02, "en": 0.93}), None, "it", "en")
    check(lg == "en", f"英语段切到 en：{why}")
    # 3) 集合外的语言永远选不到（哪怕它分数最高）
    lg, _ = al.pick_language(stub({"ro": 0.99, "it": 0.30, "en": 0.10}), None, "it", "en")
    check(lg == "it", "判成罗马尼亚语时不许切（它不在允许集合里）")
    # 4) 没配第二语言 → 永远是主语言
    lg, _ = al.pick_language(stub({"en": 0.99}), None, "it", None)
    check(lg == "it", "没配第二语言时只用主语言")
    # 5) 判定炸了 → 回退主语言（不能因为判定失败就不转写）
    def boom(a):
        raise RuntimeError("detect 挂了")
    lg, why = al.pick_language(boom, None, "it", "en")
    check(lg == "it", f"判定异常时回退主语言：{why}")

    # ---- 用真实音频验证"长窗口判定才可靠" ----
    # 这条是设计依据本身：6 秒窗口连意大利语都能判成英语，24 秒才稳。
    print("\n== 真实音频：判定窗口长度的影响 ==")
    if os.path.isfile(audio_path):
        import wave as _wave
        with _wave.open(audio_path, "rb") as f:
            fr = f.getframerate()
            pcm16 = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)
        if fr != 16000:
            pcm16 = pcm16[:: max(1, fr // 16000)]
        a16 = pcm16.astype(np.float32) / 32768.0
        base_model = WhisperModel("Systran/faster-whisper-base", device="cpu",
                                  compute_type="int8", download_root=models_dir,
                                  num_workers=1, cpu_threads=4)

        def probs_via(secs):
            out = []
            for s in range(0, max(1, len(a16) // 16000 - secs), max(1, secs)):
                chunk = a16[s * 16000:(s + secs) * 16000]
                if len(chunk) < secs * 16000 * 0.8:
                    break
                out.append(al._probs(
                    base_model.detect_language(chunk, language_detection_segments=1)))
            return out

        short = probs_via(6)
        long_ = probs_via(24)
        if short and long_:
            short_max_en = max((p.get("en", 0.0) for p in short), default=0.0)
            long_max_en = max((p.get("en", 0.0) for p in long_), default=0.0)
            print(f"  6 秒窗口里 en 最高 {short_max_en:.2f}；24 秒窗口里 en 最高 {long_max_en:.2f}")
            check(long_max_en <= short_max_en,
                  f"长窗口判定更稳（en 最高分 {short_max_en:.2f} → {long_max_en:.2f}）")
            check(long_max_en < 0.6,
                  f"24 秒窗口不会把这段意语判成英语（en={long_max_en:.2f} < 0.6）")

    print()
    if FAILURES:
        print(f"FAILED（{len(FAILURES)} 项）：")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过：语言策略在真实音频上成立（钉死、锁定、双语切换、误判进不来）。")
    return 0

if __name__ == "__main__":
    sys.exit(main())
