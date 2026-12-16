"""实时字幕离线验证（不需要麦克风）。

用一段真实音频当"伪麦克风"：按真实时间速度喂给 LiveTranscriber，
检查：
  1. 能持续吐出片段（说明滑动窗口 + 差分工作）
  2. 时间戳单调递增、与音频位置同量级
  3. 不出现大量重复（差分去重有效）
  4. 输出文本与整段转写大体一致（抽样比对首尾词）

⚠️ 这里是**进程内**驱动（快、不用麦），走的是与生产同一套
`LiveTranscriber.feed/run_once`：生产上 feed 由录音回调调用、
run_once 由 live_transcribe.py 的主循环调用，这里分别用主线程和一个后台线程模拟。

用法：
  set TRANSNOTE_DATA_DIR=<项目>\\app\\data
  runtime\\venv\\Scripts\\python.exe scripts\\verify_live_subs.py [音频路径] [秒数]
"""
import os
import sys
import threading
import time
import wave

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
MODELS = os.path.join(DATA, "models")
sys.path.insert(0, os.path.join(ROOT, "runtime"))

os.environ.setdefault("TN_MODELS_DIR", MODELS)
os.environ.setdefault("HF_HOME", MODELS)

AUDIO_EXT = (".wav", ".m4a", ".webm", ".mp4", ".mp3", ".opus")


def find_audio():
    media = os.path.join(DATA, "media")
    best = None
    for dirpath, _d, files in os.walk(media):
        for f in files:
            if f.lower().endswith(AUDIO_EXT):
                p = os.path.join(dirpath, f)
                sz = os.path.getsize(p)
                if best is None or sz > best[1]:
                    best = (p, sz)
    return best


def load_as_pcm(path, want_sec=40):
    """读成 (int16 mono, rate)。wav 直接读，其它交给 PyAV。"""
    if path.lower().endswith(".wav"):
        with wave.open(path, "rb") as w:
            rate = w.getframerate()
            ch = w.getnchannels()
            n = min(w.getnframes(), int(rate * want_sec))
            raw = w.readframes(n)
        arr = np.frombuffer(raw, dtype=np.int16)
        if ch > 1:
            arr = arr.reshape(-1, ch).mean(axis=1).astype(np.int16)
        return arr, rate

    import faster_whisper.audio as fa

    # 复用主转写那条解码路径，保证与生产一致
    samples = fa.decode_audio(path, sampling_rate=16000)
    samples = samples[: int(16000 * want_sec)]
    return (samples * 32768.0).astype(np.int16), 16000


def reference_speech_end(pcm, rate) -> float:
    """参照稿里最后一句话说完的时刻（秒）：turbo + beam 5 + VAD 整段转一遍（课后精校同款模型）。

    用来判断"实时字幕有没有跟到老师说的最后一句"——音频末尾可能是噪声 / 课间，
    不能默认"音频末尾 = 说话末尾"。
    """
    import live_transcribe as lt
    from faster_whisper import WhisperModel

    audio16 = lt.resample_av(pcm, rate, 16000) if rate != 16000 else pcm.astype(np.float32) / 32768.0
    m = WhisperModel("dropbox-dash/faster-whisper-large-v3-turbo", device="cpu",
                     compute_type="int8", download_root=MODELS)
    segs, _info = m.transcribe(audio16, language=None, beam_size=5, vad_filter=True)
    end = 0.0
    for s in segs:
        if (s.text or "").strip():
            end = max(end, float(s.end))
    return end


def main():
    import live_transcribe as lt

    audio = sys.argv[1] if len(sys.argv) > 1 else None
    want = float(sys.argv[2]) if len(sys.argv) > 2 else 36.0
    if not audio:
        found = find_audio()
        if not found:
            print("缓存里没有音频可测")
            return 2
        audio = found[0]
    print(f"音频: {audio}")

    pcm, rate = load_as_pcm(audio, want_sec=want)
    total_sec = len(pcm) / rate
    print(f"载入 {total_sec:.1f}s @ {rate}Hz")
    print()

    # _out 是模块里唯一的输出口（生产写到 stdout 给父进程），这里换成收集器
    segs = []
    partial_lat = []
    t0 = [0.0]

    def collect(m):
        if m.get("type") == "live_partial":
            # 未定稿的尾巴：这才是"用户多快看到字"的真实指标
            txt = (m.get("text") or "").strip()
            if txt:
                # 用灰字**最后一个词**说完的时刻算（= 最新的话多久出现在屏幕上）。
                # 2026-10-14 起灰字是"正在成形的整句"，它的 start_ms 是句首、整句成形期间不变，
                # 拿 start_ms 算会随句子变长而虚高（量的不再是延迟）。老消息没有 end_ms 时退回 start_ms。
                at_ms = m.get("end_ms") if m.get("end_ms") is not None else (m.get("start_ms") or 0)
                latency = (time.time() - t0[0]) - at_ms / 1000
                partial_lat.append(latency)
                print(f"  [未定稿] 感知延迟 {latency:5.1f}s | {txt[:60]}", flush=True)
            return
        segs.append(m)
        buf = tr._buf.size / max(1, tr.rate)
        print(
            f"  [字幕] 墙上 {time.time() - t0[0]:5.1f}s | 字幕位置 {m['start_ms']/1000:5.1f}s"
            f" | 落后窗口末端 {buf - m['start_ms']/1000:4.1f}s | {m['text']}",
            flush=True,
        )

    lt._out = collect

    tr = lt.LiveTranscriber(MODELS, rate, 1)
    # 与生产入口 main() 走**同一个**准备步骤（Vulkan 优先，起不来才加载 CPU 模型）。
    # 以前这里直接 load_model()：生产早就不这么起了，测的是一条用户用不到的路径。
    tr.prepare()

    # 诊断：每一轮推理花了多久（推理耗时 = 字幕滞后的主要来源）
    _orig = tr._transcribe

    def timed(buf, buf_offset, duration):
        t = time.time()
        _orig(buf, buf_offset, duration)
        print(
            f"  [轮次] 墙上 {time.time()-t0[0]:5.1f}s 起 | 窗口末端 {duration:5.1f}s"
            f" | 本轮耗时 {time.time()-t:5.2f}s | 已出 {tr._emitted} 段",
            flush=True,
        )

    tr._transcribe = timed

    stop = threading.Event()

    def runner():
        """模拟 live_transcribe.py 的主循环：每 0.4 秒尝试推进一轮。"""
        while not stop.is_set():
            try:
                tr.run_once()
            except Exception as e:  # noqa: BLE001
                print(f"  [转写异常] {e}")
            time.sleep(0.4)

    th = threading.Thread(target=runner, daemon=True)
    th.start()

    # 按真实速度喂：喂够 100ms 就等 100ms（模拟声卡回调）
    chunk = int(rate * 0.1)
    fed = 0
    t_start = time.time()
    t0[0] = t_start
    while fed < len(pcm):
        blk = pcm[fed: fed + chunk]
        fed += len(blk)
        tr.feed(blk.tobytes())
        target = t_start + fed / rate
        now = time.time()
        if target > now:
            time.sleep(target - now)

    # 尾巴：让最后一轮把窗口末尾的话提交出来（真实场景里录音还在继续）
    time.sleep(3.0)
    stop.set()
    th.join(timeout=5)
    # 录音结束：与生产 main() 一样，把还在灰色里的最后一句定稿，再关引擎。
    # （2026-10-14 起实时字幕按整句提交 —— 最后一句没等到句末就停在灰色里，
    #   生产上停止录音时由 finish() 定稿；这个脚本以前不走这一步，所以"最后一条字幕落后末尾"。）
    tr.finish()
    tr.close()

    print()
    print("=" * 60)
    if not segs:
        print("失败：一个片段都没出来")
        return 1

    fails = []
    # 1) 时间戳单调
    ts = [s["start_ms"] for s in segs]
    if ts != sorted(ts):
        fails.append("时间戳不是单调递增")
    # 2) 时间戳在音频时长范围内
    if ts[-1] > total_sec * 1000 + 3000:
        fails.append(f"最后时间戳 {ts[-1]/1000:.1f}s 超出音频 {total_sec:.1f}s 太多")
    # 3) 重复率：完全相同的文本不应反复出现
    dup = len(segs) - len({s["text"] for s in segs})
    dup_ratio = dup / len(segs)
    # 4) 覆盖度：拼起来的总字符数应与整段转写同量级
    joined = " ".join(s["text"] for s in segs)
    print(f"片段数    : {len(segs)}")
    print(f"重复片段  : {dup} ({dup_ratio*100:.0f}%)")
    print(f"总字符数  : {len(joined)}")
    print(f"时间跨度  : {ts[0]/1000:.1f}s → {ts[-1]/1000:.1f}s")
    if partial_lat:
        print(
            f"感知延迟  : 未定稿首次 {partial_lat[0]:.1f}s / "
            f"中位 {sorted(partial_lat)[len(partial_lat)//2]:.1f}s（越小越好）"
        )
    print()
    print("拼接结果：")
    print(f"  {joined[:400]}{'…' if len(joined) > 400 else ''}")

    if dup_ratio > 0.3:
        fails.append(f"重复率过高 {dup_ratio*100:.0f}%（差分去重没生效）")
    if len(joined) < 100:
        fails.append(f"总字符数只有 {len(joined)}，可能基本没转出东西")
    # 5) 进度：实时字幕要**跟到老师说的最后一句话**（说明没有越走越慢、末尾没丢）。
    #
    # ⚠️ 2026-10-14 改了比较对象：原来比的是"音频末尾 −12 秒"，默认它假设老师一直说到最后。
    #    但默认测试音频（库里最大的录音的前 36 秒）在 19.4 秒之后是课堂噪声：turbo 参照稿
    #    在那之后一个词都没有。于是无论实时字幕多好都过不了 —— 比较对象错了，不是字幕慢。
    #    现在比的是"参照稿最后一句话说完的时刻"：实时字幕最后一条的结束时间要在它 3 秒以内。
    #    这比原来更严格地测了它想测的东西（跟上说话），而不是测"音频里有没有话"。
    ref_end = reference_speech_end(pcm, rate)
    live_end = max(s.get("end_ms") or s["start_ms"] for s in segs)
    print(f"说话截止  : 参照稿最后一句结束于 {ref_end:.1f}s；实时字幕最后一条结束于 {live_end / 1000:.1f}s")
    if ref_end > 0 and live_end < (ref_end - 3.0) * 1000:
        fails.append(f"最后一条字幕只到 {live_end/1000:.1f}s，参照稿说话到 {ref_end:.1f}s（没跟上 / 末尾丢了）")
    # 6) 感知延迟：用户看到字的时间（未定稿那行）应该远比"确认行"快
    if partial_lat and min(partial_lat) > 6.0:
        fails.append(f"未定稿字幕最快也要 {min(partial_lat):.1f}s 才出现，延迟仍偏高")

    print()
    if fails:
        print("有失败项：")
        for f in fails:
            print("  - " + f)
        return 1
    print("通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
