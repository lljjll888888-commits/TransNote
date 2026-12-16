#!/usr/bin/env python3
"""
TransNote —— ASR worker

常驻进程，通过 stdin/stdout 的 JSON 行协议与 Rust 后端通信。

协议
----
Rust -> worker:
    {"id":"1","cmd":"ping"}
    {"id":"2","cmd":"transcribe","audio":"D:\\\\x\\\\audio.m4a",
     "language":"auto","model":"turbo","model_dir":"D:\\\\...\\\\models"}
    {"id":"3","cmd":"shutdown"}

worker -> Rust:
    {"type":"ready","version":"...","pid":123}
    {"id":"2","type":"progress","stage":"loading_model","pct":null}
    {"id":"2","type":"progress","stage":"transcribing","pct":42.0,"segments_done":30}
    {"id":"2","type":"segment","index":0,"start_ms":89,"end_ms":1089,"text":"Hi!"}
    {"id":"2","type":"done","segments":329,"language":"en","language_probability":0.99,
     "duration_sec":840.0,"elapsed_sec":95.2}
    {"id":"2","type":"error","message":"...","kind":"model_download"}

注意
----
* stdout 只用于协议消息，任何日志一律走 stderr，否则会污染协议。
* 模型只加载一次并缓存；换模型时才重新加载。
* 模型下载由 faster-whisper 自己完成（从 HuggingFace），带进度回调。
"""

import json
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import wave

# 强制 UTF-8：项目路径可能含中文，而 Windows 默认用 ANSI 代码页，
# 会导致路径里的非 ASCII 字节被解成非法代理字符。
# Rust 侧也会设置这些变量，这里是双保险（单独手动跑 worker 时也安全）。
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
# 关掉 huggingface_hub 关于 symlink 的警告（Windows 非开发者模式必然出现）
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

if hasattr(sys.stdin, "reconfigure"):
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# 允许的最大音频时长（秒）。超过就拒绝，避免误传超大文件。
MAX_AUDIO_SECONDS = 6 * 3600

# whisper 要的采样率（16k 单声道）。与 live_transcribe.WHISPER_RATE 是同一个值，
# 那边是实时链路自己的常量；这里是批处理/分块用的（2026-09-30 分块续跑开始用它）。
WHISPER_RATE = 16000

# 麦克风电平发给前端的间隔（秒）。10Hz —— 音频回调本身就是 ~100ms 一块，
# 发得更密只是重复同一个数（真正的 60fps 由前端的 requestAnimationFrame 补）。
LEVEL_EMIT_INTERVAL = float(os.environ.get("TN_LEVEL_INTERVAL", "0.1"))
# 低于这个 RMS 就算"这一小段几乎没有声音"（与会话静音秒数的累加有关）
SILENT_RMS = float(os.environ.get("TN_SILENT_RMS", "60"))

# 转写时的防复读解码参数（2026-09-30 用户报"同一句连着重复 11 条"）。
# 现场证据（用户库里已有的精校稿，用 probe_duplicate_segments.py 数出来的）：
#   「文件分析 2026-09-30 16:15」44:10 起连续 **11 条** "se è 0"（时长 40ms~3.4s 不等）
#   「文件分析 2026-09-30 14:31」43:26 起连续 **10 条** "Non c'è"
#   「录音 2026-09-30 07:04」01:46 起连续 **9 条** "15."
# 这是 whisper 在"没听清/停顿/杂音"的片段上掉进了解码回路：同一个 3-gram 反复生成。
# 关掉它最省事的办法就是这两项（默认 no_repeat_ngram_size=0 等于不设防）。
NO_REPEAT_NGRAM = int(os.environ.get("TN_ASR_NGRAM", "3"))
REPETITION_PENALTY = float(os.environ.get("TN_ASR_REP_PENALTY", "1.1"))

# 译文质量闸门（判"复读式退化" + 解码参数）。与实时字幕那条路径**共用同一套**
# 判据与参数，避免两处各写一份然后不一致（这个项目里出现过）。
# 背景：2026-09-25 用户截图「字母字母字母…」，实测 beam 加大治不了，
# 必须禁重复 3-gram —— 见 runtime/mt_quality.py 顶部的实测表。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mt_quality as mt  # noqa: E402
import mt_lang as ml  # noqa: E402

# 原生崩溃（段错误）不会抛 Python 异常，进程直接消失、日志里什么都没有。
# faulthandler 能在崩溃时打印 C 层栈，是排查这类问题的唯一线索。
# 默认开启：开销可忽略，而"无声死亡"的排查成本极高。
try:
    import faulthandler

    faulthandler.enable(all_threads=True)
except Exception as e:  # noqa: BLE001
    # 不能静默：faulthandler 是排查原生崩溃的**唯一**线索，
    # 它没启用的话，以后每次段错误又变回"无声死亡"（这正是它存在的理由）。
    print(f"[asr] faulthandler 启用失败（原生崩溃将没有栈可查）：{e}", file=sys.stderr)


# ---------------------------------------------------------------------------
# 非 ASCII 路径兼容：sentencepiece 的内存加载回退
#
# 背景（实测结论，别删）：
#   sentencepiece 的 C++ 层用窄字符 API 打开模型文件，路径里只要含中文
#   （我们的便携目录就是 `...\课程\TransNote\app\data\models\...`），
#   就会抛
#       NOT_FOUND: "...\sentencepiece.bpe.model": Illegal byte sequence Error #42
#   受影响的只有**需要 sentencepiece 的翻译模型**：
#     - M2M100  → M2M100Tokenizer(slow) 必须读 sentencepiece.bpe.model  ❌
#     - NLLB-200 → NllbTokenizerFast 读 tokenizer.json，走纯 Rust     ✅
#   所以 NLLB 一直正常，只有切到 M2M100 才炸。
#
# 对策：把文件读进内存，用 LoadFromSerializedProto 载入。
#   `sentencepiece.SentencePieceProcessor.Load(path)` 失败时回退到内存版本；
#   transformers 若用 `SentencePieceProcessor(model_file=...)` 构造，同样兜住。
# 这样翻译模型可以放在任意含中文的目录，不再依赖 ASCII 路径。
# ---------------------------------------------------------------------------
# sentencepiece 的非 ASCII 路径补丁已搬到 mt_lang.py（实时翻译子进程也要用），
# 这里保留同名转发，调用点不用改。
_patch_sentencepiece_unicode_paths = ml.patch_sentencepiece_unicode_paths

# ---------------------------------------------------------------------------
# 录音（P5）
#
# 关于采样率：**按设备原生采样率录制，不做重采样**。
# 实测本机 WASAPI 只支持 48000，MME/DirectSound 支持 16000–48000。
# 而 faster-whisper 用 PyAV 解码，会自动重采样到 16 kHz，
# 所以录成 44.1/48 kHz 的 WAV 直接交给它即可，无需额外处理。
#
# 关于系统回环：实测本机 PortAudio 的 WASAPI **没有暴露回环设备**
# （只有麦克风和扬声器）。若要录电脑播放的声音，需要 cpal+wasapi 直接调 COM，
# 或安装 VB-Cable 之类虚拟声卡。当前实现以麦克风为主 —— 这正是上课场景需要的。
#
# ⚠️ 2026-09-26：这段注释下面原本跟着 `import queue / threading / wave`，
# 上一轮审计把它们当"重复导入"删了 —— 其实全文件只有这一份，
# 后果是 worker 一启动就 `NameError: name 'threading' is not defined`（整个转写/翻译全废）。
# 现在三个导入统一提到文件顶部（见 import 区），这里只留说明。
# ---------------------------------------------------------------------------

def _make_gain(gain):
    """把 1/2/4/8 倍增益编译成一个 int16 乘法函数（1.0 时返回 None，零开销）。

    Windows 的麦克风输入音量只能在系统设置里调，用户报过"识别不到我说话"，
    所以给一个录音链路内的软件增益：WAV、实时字幕、事后精校稿用同一个电平。
    """
    try:
        g = float(gain or 1.0)
    except Exception:  # noqa: BLE001
        g = 1.0
    if g <= 0:
        g = 1.0
    if abs(g - 1.0) < 1e-6:
        return None

    def apply(b: bytes) -> bytes:
        import numpy as np

        a = np.frombuffer(b, dtype=np.int16).astype(np.float32)
        a = np.clip(a * g, -32768.0, 32767.0).astype(np.int16)
        return a.tobytes()

    return apply


class Recorder:
    """后台录音器：采集 → 写入 WAV 文件。"""
    def __init__(self):
        self._stream = None
        #: 仅测试用：把音频文件当"伪麦克风"的喂音频线程（见 _feed_from_file）
        self._file_src = None
        self._file_src_stop = threading.Event()
        self._wav = None
        #: 麦克风软件增益（1 = 原样）。系统输入音量只能去 Windows 设置里调，
        #: 这里给一个录音链路内的增益，用户报过"有时完全识别不到我说话"。
        self._gain = None
        #: 电平统计（给界面显示"有没有收到声音"）
        self._level = {"sumsq": 0.0, "n": 0, "peak": 0}
        self._level_lock = threading.Lock()
        self._level_thread = None
        #: 连续"几乎没声音"的秒数（后端按真实时间累加，随 live_level 一起发）
        self._silent_sec = 0.0
        #: 本轮录音用的实时字幕模型（record_start 时确定）
        self.live_model = ""
        self._q = None
        self._writer = None
        self._stop = threading.Event()
        # 暂停标志：置位时回调不入队，流本身保持打开（不重开设备）
        self._paused = threading.Event()
        self._pause_started = 0.0
        self.paused_sec = 0.0
        self.path = None
        self.samplerate = 0
        self.channels = 1
        self.frames = 0
        self.started_at = 0.0
        self.device_name = ""

    def _clear_dead_stream(self):
        """清掉"其实已经不在跑"的流。

        为什么需要它（真机踩过）：`active` 是 `_stream is not None` 算出来的，
        而 `stop()` 是在 `stream.stop()` / `close()` **之后**才把 `_stream` 置空的 ——
        只要这两步里任何一步抛异常（设备被拔掉、蓝牙断开、驱动抽风），
        `_stream` 就永远留着，`active` 永远是 True，用户之后**每次**点录音都得到
        「已经在录音中」，而且只留下一个空目录。现场证据：同一分钟里连续两次失败、
        两次都只建了目录、没有 WAV。
        """
        s = self._stream
        if s is None:
            return
        try:
            if s.active:
                return  # 真的还在录 → 不能动
        except Exception:  # noqa: BLE001
            pass  # 连 .active 都读不了 → 当它坏了
        log("检测到上一次的录音流已失效，自动清理（否则之后无法再开始录音）")
        try:
            s.close()
        except Exception:  # noqa: BLE001
            pass
        self._stream = None

    def start(self, path, device=None, samplerate=None, channels=1, test_source=None,
              gain=1.0, live_model="", asr_lang="auto", asr_lang2="none", mt_model="nllb",
              live_step=None, live_glossary=False, initial_prompt=""):
        self._clear_dead_stream()
        if self.active:
            raise RuntimeError("已经在录音中")

        import sounddevice as sd

        # ---- 公共初始化（两种模式都要）----
        # 顺序很关键：候选设备循环里回调**已经在跑**了，所以队列/事件/增益
        # 必须先就位；WAV 则要等采样率定下来才能建（见 on_audio 的丢帧规则）。
        self.channels = channels
        self.path = path
        self.frames = 0
        self.paused_sec = 0.0
        self._pause_started = 0.0
        self.started_at = time.time()
        self.live_model = live_model or ""
        #: 语音识别语言（"auto" 或语言码）。实时字幕子进程与精校共用。
        #: 钉死语言能大幅提升准确率：whisper 在小窗口上逐窗猜语言经常猜错，
        #: 真机上把一节意大利语课的实时稿猜成了日语/俄语/西班牙语碎片。
        self.asr_lang = (asr_lang or "auto").strip().lower() or "auto"
        #: 第二语言（可选）：语言课老师说两种语言时用（"none" = 不启用）
        self.asr_lang2 = (asr_lang2 or "none").strip().lower() or "none"
        #: 实时翻译用哪个翻译模型（与批量翻译同一个设置；nllb / m2m100）
        self.mt_model = (mt_model or "nllb").strip().lower() or "nllb"
        #: 实时字幕频率档：多久重算一次窗口（秒）。None = 用 live_transcribe 的默认值。
        try:
            self.live_step = float(live_step) if live_step else None
        except (TypeError, ValueError):
            self.live_step = None
        #: 实时那层是否吃课程词表（只有"追准"档开）
        self.live_glossary = bool(live_glossary)
        #: 术语提示（课程词表等）：给 whisper 的 initial_prompt，本地免费
        self.initial_prompt = (initial_prompt or "").strip()
        self._gain = _make_gain(gain)
        self._q = queue.Queue()
        self._paused.clear()
        self._stop.clear()
        with self._level_lock:
            self._level = {"sumsq": 0.0, "n": 0, "peak": 0}
        # WAV 还没建：`on_audio` 与 `_level_add` 都靠它判断"现在该不该收帧"
        self._wav = None

        def on_audio(indata, frames_count, time_info, status):  # noqa: ARG001
            if status:
                log(f"录音状态: {status}")
            # 暂停期间照常回调，但**不入队、不写盘** ——
            # 这样暂停的部分不会进文件，也不会额外占用队列。
            if self._paused.is_set():
                return
            # 正在试设备/试采样率（WAV 还没建好）→ 丢掉这几帧（几十毫秒），
            # 免得往一个还不存在的 writer 里灌数据
            if self._wav is None:
                return
            # 拷贝一份再入队（indata 的缓冲会被复用）
            self._q.put(bytes(indata))

        if test_source:
            # ---- 仅测试：不打开任何录音设备，用音频文件当"伪麦克风" ----
            # 走的是与真实麦克风完全同一条路径（入队 → 写 WAV + 喂实时字幕），
            # 所以能不出声、不用真人就验证"录音 + 实时字幕 + 暂停/继续"。
            # 正式界面（App.tsx/SettingsView）永远不发 test_source 这个字段。
            chosen = int(samplerate or 44100)
            info = {"name": "测试音源(文件)"}
        else:
            chosen, _dev_index, info = self._open_first_working(
                sd, device, samplerate, channels, on_audio
            )

        self.samplerate = chosen
        self.device_name = info["name"] if isinstance(info, dict) else str(info)

        # 先建好 WAV 头
        self._wav = wave.open(path, "wb")
        self._wav.setnchannels(channels)
        self._wav.setsampwidth(2)  # int16
        self._wav.setframerate(chosen)

        def writer():
            while True:
                try:
                    chunk = self._q.get(timeout=0.5)
                except queue.Empty:
                    if self._stop.is_set():
                        break
                    continue
                if chunk is None:
                    break
                try:
                    # 软件增益在**写盘之前**应用：这样 WAV、实时字幕、事后精校稿
                    # 看到的是同一个电平（否则各处理各的，用户没法判断到底修好了没）
                    if self._gain is not None:
                        chunk = self._gain(chunk)
                    self._level_add(chunk)
                    self._wav.writeframes(chunk)
                    self.frames += len(chunk) // (2 * self.channels)
                    # 旁路喂给实时字幕子进程。写盘与实时互不影响：
                    # 子进程崩了/卡了都不影响 WAV（它只是收一份拷贝）。
                    feed_live(chunk)
                except Exception as e:  # noqa: BLE001
                    log(f"写 WAV 失败: {e}")
                    break

        self._writer = threading.Thread(target=writer, daemon=True)
        self._writer.start()

        # 电平上报：界面据此显示"有没有收到声音"（用户报过"识别不到我说的话"）。
        # 只在真的有音频时发，暂停期间不发 —— 否则会被误判成"没声音"。
        self._level_thread = threading.Thread(target=self._level_pump, daemon=True)
        self._level_thread.start()

        if test_source:
            self._file_src_stop.clear()
            self._file_src = threading.Thread(
                target=self._feed_from_file,
                args=(test_source, chosen, channels),
                daemon=True,
            )
            self._file_src.start()
            log(
                f"[test] 开始录音（测试音源=文件，不出声）: {test_source} "
                f"@ {chosen}Hz x{channels} -> {path}"
            )
            return

        # 真实麦克风：流已经在 `_open_first_working` 里开好并启动了
        log(f"开始录音: {self.device_name} @ {chosen}Hz x{channels} -> {path}")

    def _open_first_working(self, sd, device, samplerate, channels, on_audio):
        """在候选设备 × 候选采样率里找到**第一个真的能打开**的组合。

        为什么这样找（而不是像老代码那样先 `check_input_settings` 再开）：
          1. `check_input_settings` 只问"格式支持吗"，**不等于能开**。
             实测本机就有设备过了格式检查、`stream.start()` 才报
             「Failed to read capture position register」的。
          2. 更重要的是**要能回退**：App 会把设置页选中的设备索引固定传下来，
             那个设备一旦不可用（蓝牙耳机断开、USB 麦克风拔了、被别的程序独占、
             索引因为设备增删而变化），老代码就直接失败 ——
             用户看到的是"麦克风收不到声音"，其实只是"指错了设备"。
             真机现场：同一分钟连续两次失败、目录建了但没 WAV。

        返回 (采样率, 实际用的设备索引, 设备信息)。
        """
        cands = []
        if device is not None:
            cands.append(device)
        cands.append(None)  # None = 系统默认输入设备
        seen = set()
        errs = []
        for dev in cands:
            if dev in seen:
                continue
            seen.add(dev)
            try:
                info = sd.query_devices(kind="input") if dev is None else sd.query_devices(dev)
            except Exception as e:  # noqa: BLE001
                errs.append(f"设备 {dev if dev is not None else '默认'}: 查询失败 {e}")
                continue
            rates = []
            for sr in (samplerate, int(info["default_samplerate"]), 48000, 44100, 16000):
                if sr and sr not in rates:
                    rates.append(int(sr))
            stream = None
            for sr in rates:
                try:
                    stream = sd.InputStream(device=dev, samplerate=sr, channels=channels,
                                            dtype="int16", callback=on_audio)
                    stream.start()
                except Exception as e:  # noqa: BLE001
                    errs.append(f"设备 {dev if dev is not None else '默认'}({info['name']}) @{sr}Hz: {e}")
                    try:
                        if stream is not None:
                            stream.close()
                    except Exception:  # noqa: BLE001
                        pass
                    stream = None
                    continue
                # 找到了
                self._stream = stream
                # 不是第一个候选 = 发生了回退，必须让用户知道（否则他会以为
                # "我选的设备在录"，其实录的是另一个）
                if cands and dev != cands[0]:
                    log(f"指定的设备不可用，已自动退回系统默认设备：{info['name']}")
                return sr, dev, info
        raise RuntimeError(
            "没有可用的录音设备（已尝试："
            + ("；".join(errs[-4:]) if errs else "无候选设备")
            + "）。" + _mic_failure_hint(errs)
        )

    def _level_add(self, chunk: bytes) -> None:
        """累计这一块的电平（每块约 100ms，开销可忽略）。"""
        import numpy as np

        a = np.frombuffer(chunk, dtype=np.int16)
        if a.size == 0:
            return
        with self._level_lock:
            # ⚠️ 必须显式升到 int64，别写 `np.dot(a, a)`。
            #
            # 历史：审计时为了省掉"两次 astype(np.float64) 复制"，改成 `np.dot(a, a)`，
            # 注释还写着"直接 int64 累加即可"—— 但 numpy 的整型 dot **不会**自动升位，
            # 输出就是 int16，4800 个 32767² 直接溢出。实测 `verify_level_sumsq.py`：
            # 真实 rms 2981 被算成 **2.0**（电平条几乎不动，还会一路误报「已静音」——
            # 正是 asr.rs 里那条注释记过的老毛病，等于把它又请回来了）。
            #
            # 现在这样只分配一份 int64（每 100ms 约 38KB），比原来两遍 float64 复制更省，
            # 且结果与 float64 完全一致。
            self._level["sumsq"] += float(np.multiply(a, a, dtype=np.int64).sum())
            self._level["n"] += int(a.size)
            peak = int(np.abs(a).max())
            if peak > self._level["peak"]:
                self._level["peak"] = peak

    def _level_pump(self) -> None:
        """把麦克风电平发给前端（`live_level`），默认每 100ms 一次。

        为什么要它：用户报"有时完全识别不到我说的话"。麦克风选错、被静音、
        系统输入音量为 0 时，程序原本**安静地什么都不出**，用户只能猜。
        有了电平条，一眼就能看出"到底有没有收到声音"。

        ⚠️ 2026-09-27（用户要求"电平刷新率提高到 60 帧"）：
        - 发送间隔从 **1 秒改成 100ms**（10Hz）。真正的 60fps 靠前端
          requestAnimationFrame 平滑补出来（见 src/RecordFooter.tsx）——
          这里不需要也不可能 60Hz：音频回调本身就是 ~100ms 一块，
          发得再密也只是重复同一个数、白占 IPC。
        - **静音秒数改由后端算**（`silent_sec`）。原来前端拿"收到几条
          `live_level`"当秒数（因为旧实现固定 1 秒一条），间隔一改那个假设就废了；
          现在后端按真实时间累加，前端直接显示。
        """
        while not self._stop.is_set():
            time.sleep(LEVEL_EMIT_INTERVAL)
            with self._level_lock:
                sumsq, n, peak = self._level["sumsq"], self._level["n"], self._level["peak"]
                self._level = {"sumsq": 0.0, "n": 0, "peak": 0}
            if n == 0:
                continue  # 暂停中 / 还没数据：不发，也不累加静音秒数（暂停 ≠ 没声音）
            rms = (sumsq / n) ** 0.5
            if rms < SILENT_RMS:
                self._silent_sec += LEVEL_EMIT_INTERVAL
            else:
                self._silent_sec = 0.0
            emit({
                "type": "live_level",
                "rms": round(rms, 1),
                "peak": peak,
                #: 连续"几乎没声音"的秒数（前端到阈值就提示"检查麦克风"）
                "silent_sec": round(self._silent_sec, 1),
            })

    def _feed_from_file(self, spec, samplerate, channels):
        """仅测试用：按真实速度把音频文件喂进录音队列。

        为什么需要它：端到端验收要证明"录音 + 实时字幕 + 暂停/继续"这条链路，
        而这条链路必须有声音进麦克风。用扬声器放声音会被系统音量、物理环境
        干扰（实测就踩过：系统音量≈0 时麦克风只录到底噪，字幕当然是空的），
        而且会**打扰正在用电脑的人**。所以这里直接按同一条代码路径喂音频：
        文件 → 队列 → 写 WAV + 喂实时字幕子进程。

        `spec` 可以是路径字符串，也可以是
          {"path": ..., "offset_sec": 0, "seconds": 60}
        暂停语义与真麦克风一致：暂停期间不产帧；恢复后从**原来的位置**继续
        （时间轴不含暂停时长）。
        """
        try:
            import av
            import numpy as np

            if isinstance(spec, dict):
                src_path = spec.get("path") or ""
                offset = float(spec.get("offset_sec") or 0.0)
                seconds = float(spec.get("seconds") or 0.0)
            else:
                src_path, offset, seconds = str(spec), 0.0, 0.0
            if not src_path or not os.path.isfile(src_path):
                log(f"[test] 测试音源不存在：{src_path}")
                return

            c = av.open(src_path)
            st = next(s for s in c.streams if s.type == "audio")
            res = av.AudioResampler(format="s16", layout="mono", rate=samplerate)
            blocks = []
            got = 0  # 累计样本数：不要每帧重算 sum(len(b) for b in blocks)（那是 O(n^2)）
            want = int(samplerate * (seconds + offset)) if seconds else 0
            for frame in c.decode(st):
                for f in res.resample(frame):
                    # to_ndarray()：bytes(plane) 会带上对齐填充的垃圾采样（见 live_transcribe.py）
                    arr = np.frombuffer(f.to_ndarray().tobytes(), dtype=np.int16)
                    blocks.append(arr)
                    got += arr.size
                if want and got >= want:
                    break
            pcm = np.concatenate(blocks) if blocks else np.zeros(0, dtype=np.int16)
            if offset:
                pcm = pcm[int(samplerate * offset):]
            if seconds:
                pcm = pcm[: int(samplerate * seconds)]
            if channels > 1:
                pcm = np.repeat(pcm[:, None], channels, axis=1).reshape(-1)
            log(f"[test] 测试音源载入 {pcm.size / max(1, channels) / samplerate:.1f}s 音频")

            chunk = int(samplerate * 0.1)  # 100ms 一块，模拟声卡回调
            sent = 0
            paused_local = 0.0
            anchor = time.time()
            while not self._file_src_stop.is_set() and sent < pcm.size:
                if self._paused.is_set():
                    t_p = time.time()
                    while self._paused.is_set() and not self._file_src_stop.is_set():
                        time.sleep(0.05)
                    paused_local += time.time() - t_p
                    continue
                target = anchor + paused_local + (sent / channels) / samplerate
                now = time.time()
                if target > now:
                    time.sleep(min(0.05, target - now))
                    continue
                blk = pcm[sent: sent + chunk * channels]
                sent += blk.size
                self._q.put(blk.tobytes())
            done = sent >= pcm.size
            log(
                f"[test] 测试音源{'播完' if done else '已停止'}（已送 "
                f"{sent / max(1, channels) / samplerate:.1f}s）"
            )
        except Exception as e:  # noqa: BLE001
            log(f"[test] 测试音源异常：{e}")

    def pause(self):
        """暂停录音：流保持打开，但音频不再写盘。可反复调用（幂等）。"""
        if not self.active:
            raise RuntimeError("当前没有在录音")
        if self._paused.is_set():
            return self.status()
        self._pause_started = time.time()
        self._paused.set()
        log("录音已暂停")
        return self.status()

    def resume(self):
        """继续录音：写回**同一个** WAV 文件（绝不拆成多个文件）。"""
        if not self.active:
            raise RuntimeError("当前没有在录音")
        if not self._paused.is_set():
            return self.status()
        self.paused_sec += max(0.0, time.time() - self._pause_started)
        self._pause_started = 0.0
        self._paused.clear()
        log(f"录音已继续（累计暂停 {self.paused_sec:.1f}s）")
        return self.status()

    def status(self):
        """当前状态。duration 由**已写入的帧数**决定，所以不含暂停时间。"""
        paused = self._paused.is_set()
        paused_total = self.paused_sec
        if paused and self._pause_started:
            paused_total += max(0.0, time.time() - self._pause_started)
        dur = self.frames / self.samplerate if self.samplerate else 0.0
        return {
            "active": self.active,
            "paused": paused,
            "path": self.path,
            "samplerate": self.samplerate,
            "channels": self.channels,
            "device": self.device_name,
            "frames": self.frames,
            "duration_sec": round(dur, 2),
            "paused_sec": round(paused_total, 2),
        }

    def stop(self):
        if not self.active:
            raise RuntimeError("当前没有在录音")

        # 停止时若还处于暂停，把这段暂停时间也结算掉（只用于统计）
        if self._paused.is_set() and self._pause_started:
            self.paused_sec += max(0.0, time.time() - self._pause_started)
            self._pause_started = 0.0
        self._paused.clear()

        if self._file_src is not None:
            self._file_src_stop.set()
            self._file_src.join(timeout=2.0)
            self._file_src = None

        if self._stream is not None:
            st = self._stream
            # ⚠️ **先摘引用再收尾**：老代码是 "stop() → close() → 置空"，
            # 只要 stop/close 抛异常（设备被拔、驱动抽风），`_stream` 就永远留着，
            # active 永远是 True，用户之后每次录音都得到「已经在录音中」。
            # 摘掉引用之后，即使收尾失败，也不再阻塞下一次录音。
            self._stream = None
            try:
                st.stop()
            except Exception as e:  # noqa: BLE001
                log(f"停止录音流失败（已录到的部分不受影响）：{e}")
            try:
                st.close()
            except Exception as e:  # noqa: BLE001
                log(f"关闭录音流失败：{e}")

        self._stop.set()
        self._q.put(None)
        if self._writer:
            self._writer.join(timeout=5)
            self._writer = None

        if self._wav:
            try:
                self._wav.close()
            except Exception as e:  # noqa: BLE001
                log(f"关闭录音文件失败：{e}")
            self._wav = None

        # ⚠️ 时长必须用**实际写入的帧数**算，不能用 wall clock：
        #    wall clock 会把暂停时间也算进去，导致时长与实际音频不符，
        #    播放器/字幕时间轴就会对不上。
        dur = self.frames / self.samplerate if self.samplerate else 0.0
        self._q = None

        log(
            f"录音结束: {dur:.1f}s（{self.frames} 帧，暂停 {self.paused_sec:.1f}s 未计入）"
            f" -> {self.path}"
        )
        return {
            "path": self.path,
            "duration_sec": round(dur, 2),
            "paused_sec": round(self.paused_sec, 2),
            "samplerate": self.samplerate,
            "channels": self.channels,
            "device": self.device_name,
        }

    @property
    def active(self):
        return self._stream is not None or self._file_src is not None

    def elapsed(self):
        """已录制时长（不含暂停）。

        用**已写入的帧数**而不是 wall clock 计算 —— 暂停期间不写帧，
        所以时长天然把暂停排除掉，与最终 WAV 的实际长度一致。
        停止后也保留最终值（早期版本写成「不在录音就返回 0」，会让 UI 拿到错误时长）。
        """
        if not self.samplerate:
            return 0.0
        return self.frames / self.samplerate


RECORDER = Recorder()


def _pretty_device_name(name):
    """把系统给的设备名洗成人看得懂的（**不改可识别的部分**）。

    为什么需要（用户 2026-10-03 报"检测不到我耳机的麦克风"）：
    蓝牙耳机的麦克风在 PortAudio 里只有 WDM-KS 一条通路，而它给出的名字是
      `耳机 (@System32\\drivers\\bthhfenum.sys,#2;%1 Hand...`
    —— 里面混着驱动路径和未展开的资源串。旧代码嫌难看，干脆把 WDM-KS **整类丢掉**，
    结果耳麦就永远不出现在设置页里。现在改成保留、但把名字洗干净。

    规则：截断驱动路径 / 去掉 `%1` 之类未展开的占位、去掉尾部 `,`。
    """
    n = (name or "").strip()
    # 去掉 "(@System32\drivers\....)" 这类驱动路径尾巴
    if "(@" in n or "(@" in n:
        head = n.split("(@")[0].strip()
        tail = n.split("(@", 1)[1] if "(@" in n else ""
        low = tail.lower()
        if "bthhfenum" in low or "hand" in low:
            # 蓝牙免提通路有两条（16k / 8k），PortAudio 给的名字一条是「耳机」、
            # 另一条干脆叫「Input」—— 后者对用户毫无意义，统一叫「蓝牙耳机麦克风」。
            if not head or head.lower().startswith("input"):
                return "蓝牙耳机麦克风"
            return head + "（蓝牙免提麦克风）"
        if "usb" in low:
            return (head or "USB 麦克风") + "（USB）"
        return head or n
    # 去掉未展开的资源占位（%1 之类）与尾部的逗号
    for junk in ("%1", "%2", "%3"):
        n = n.replace(junk, "")
    return n.strip().rstrip(",").strip()


def _device_name_key(name):
    """去重用的"同一支麦克风"判定键。

    同一支麦克风在不同 hostapi 下的名字会差一点（WDM-KS 那条叫
    `麦克风阵列 (Senary Audio capture)`，MME 那条叫 `麦克风阵列 (Senary Audio)`），
    按原名去重会把它当成两支、在设置页里出现两行。
    所以先把 ` capture` / ` output` 这类尾巴（**可能在括号里面**）去掉再比；
    蓝牙免提的 16k / 8k 两条也归成同一个键（同一支耳机麦克风，留质量好的那条）。
    """
    # 蓝牙免提的 16k / 8k 两条是**同一支耳机麦克风**（PortAudio 给的名字一条叫「耳机」、
    # 一条叫「Input」），用原始名字里有没有 bthhfenum 判定，归成一个键 ——
    # 否则设置页会出现两行"耳机"，用户分不清该选哪个。
    if "bthhfenum" in (name or "").lower():
        return "bluetooth-handsfree"
    n = _pretty_device_name(name).lower()
    n = n.replace(" capture", "").replace(" output", "")
    for suf in ("（蓝牙免提麦克风）", "(蓝牙免提麦克风)"):
        if n.endswith(suf):
            n = n[: -len(suf)]
    return n.strip(" ()")


def _mic_failure_hint(errs):
    """设备一个都打不开时，给用户**能照做**的建议。

    为什么单独抽出来（用户 2026-10-03 报"检测不到我耳机的麦克风"的后续）：
    实测本机蓝牙耳机的麦克风**能枚举、但打不开**：
      `WdmSyncIoctl: DeviceIoControl GLE = 0x48F`（WDM-KS 报的底层错误）。
    原因是蓝牙耳机停在「音乐(A2DP)」模式 —— 这个模式下**根本没有麦克风通路**，
    只有系统切到「免提(Hands-Free)」才会出现。PortAudio 不会替我们切，
    所以打不开是**正常的**，必须告诉用户怎么让系统切过去（否则他只会看到"失败"）。
    """
    text = " ".join(errs)
    bt = ("bthhfenum" in text.lower()) or ("蓝牙" in text) or ("WdmSyncIoctl" in text)
    common = ("请检查 Windows 的声音设置里麦克风是否被禁用/独占，或换个设备再试。"
              "设置页的「刷新」可以重新枚举。")
    if not bt:
        return common
    return (
        "看起来你选的是**蓝牙耳机的麦克风**：蓝牙耳机平时停在「音乐(A2DP)」模式，"
        "那个模式下没有麦克风通路，程序打不开它是正常的。请任选一种让它切到「免提」："
        "① 打开 Windows「设置 → 系统 → 声音 → 输入」，把输入设备选成你的耳机麦克风"
        "（或「耳机 (Hands-Free)」）；"
        "② 或者先用 Windows 自带的「录音机」App 录一句（它会触发系统切换），"
        "再回到本程序点设置页的「刷新」重选一次；"
        "③ 如果还是不行，先录内置麦克风 —— 录到声音比追求设备更重要。"
        + common
    )


def handle_audio_devices(msg):
    """列出可用的录音输入设备。

    同一支麦克风会被 MME / DirectSound / WASAPI / WDM-KS 四种技术各暴露一次，
    直接列出来会得到一堆看不懂的重复项（实测 10 个）。
    所以这里做去重：**按设备名归并**，优先保留 MME（兼容性最好，
    实测支持 16000–48000 全采样率），并丢掉 "Microsoft 声音映射器" 之类的重定向项。

    ⚠️ 2026-10-03 修：**不再整类丢掉 WDM-KS**。
    旧注释说"WDM-KS 会暴露没名字的条目和蓝牙免提设备"，于是把这一整类排除了 ——
    但**蓝牙耳机的麦克风只有 WDM-KS 一条通路**（本机实测：`bthhfenum.sys` 那两条），
    结果用户插着耳机，设置页里却只有内置麦克风可选（用户报的就是这个）。
    现在：保留 WDM-KS，只丢掉**真的没用的条目**（没名字的、系统重定向的），
    并给名字洗干净 + 排在最后（MME/WASAPI 优先，兼容性更好）。

    输出：
      {"type":"audio_devices",
       "devices":[{"name":"麦克风阵列 (Senary Audio)","index":1,"hostapi":"MME",...}],
       "default_index":1}
    """
    job_id = msg.get("id", "?")
    try:
        import sounddevice as sd

        devs = sd.query_devices()
        apis = sd.query_hostapis()

        # hostapi 优先级：MME 兼容性最好，其次 DirectSound / WASAPI，WDM-KS 最后
        def prio(api_name):
            a = api_name.lower()
            if "mme" in a:
                return 0
            if "directsound" in a:
                return 1
            if "wasapi" in a:
                return 2
            # WDM-KS：保留（蓝牙耳麦唯一的通路），但排在最后
            return 3

        by_name = {}
        skipped = []
        for i, d in enumerate(devs):
            if d["max_input_channels"] <= 0:
                continue
            raw_name = d["name"].strip()
            api = apis[d["hostapi"]]["name"]
            api_low = api.lower()
            name = _pretty_device_name(raw_name)

            # 丢掉系统重定向设备（不是真实麦克风）
            if "声音映射器" in raw_name or "Sound Mapper" in raw_name:
                skipped.append((raw_name, api, "系统重定向项"))
                continue
            if "主声音捕获" in raw_name or "Primary Sound Capture" in raw_name:
                skipped.append((raw_name, api, "系统重定向项"))
                continue
            # 丢掉真的没名字的条目（实测 WDM-KS 里的 "Input ()" / "Input"）
            if not name or name in ("Input ()", "Input") or name.startswith("Input ("):
                skipped.append((raw_name, api, "没有设备名"))
                continue

            cand = {
                "index": i,
                "name": name,
                "hostapi": api,
                "channels": d["max_input_channels"],
                "default_samplerate": int(d["default_samplerate"]),
                "_prio": prio(api),
                "_key": _device_name_key(raw_name),
            }
            prev = by_name.get(cand["_key"])
            # 同一支麦克风有多条通路时怎么选：
            #   ① 先比 hostapi 优先级（MME 兼容性最好 → 再 DirectSound/WASAPI → WDM-KS 最后）；
            #   ② 优先级相同再比**采样率**，高的优先。
            # ⚠️ 为什么必须加第 ②（2026-10-04 用户要求）：蓝牙耳机的免提通路在系统里
            #    有两条（16 kHz 和 8 kHz，同一支麦克风），PortAudio 枚举顺序**每次可能不一样**，
            #    老代码"先到先得"就会出现"这次装出来是 8 kHz、上次是 16 kHz"的随机结果 ——
            #    8 kHz 直接把 4 kHz 以上的频段丢掉，语音识别质量明显更差。
            if (
                prev is None
                or cand["_prio"] < prev["_prio"]
                or (cand["_prio"] == prev["_prio"]
                    and int(cand["default_samplerate"]) > int(prev["default_samplerate"]))
            ):
                by_name[cand["_key"]] = cand

        out = sorted(by_name.values(), key=lambda x: (x["_prio"], x["name"]))

        # 默认设备：取系统默认输入，按名字映射到合并后的条目
        default_name = None
        try:
            di = sd.default.device[0]
            if di is not None and di >= 0:
                default_name = devs[di]["name"].strip()
        except Exception as e:  # noqa: BLE001
            # 读不到系统默认就退回"列表里第一个"，但**要写日志说明**：
            # 否则设置页显示的是一个不是默认设备的设备，用户看不出为什么。
            log(f"读系统默认输入设备失败（{e}），界面上把第一项当默认")

        default_index = None
        for d in out:
            # 默认设备按"归一化名字"匹配（同一个麦克风不同 hostapi 名字可能差一点）
            if default_name and d.get("_key") == _device_name_key(default_name):
                default_index = d["index"]
                break
        if default_index is None:
            # 名字对不上（例如系统默认是蓝牙免提、而列表里它的名字被洗过）：
            # 退一步按**设备索引**直接找，仍找不到才用第一项。
            try:
                di = sd.default.device[0]
                if di is not None and di >= 0:
                    for d in out:
                        if d["index"] == di:
                            default_index = d["index"]
                            break
            except Exception:  # noqa: BLE001
                pass
        if default_index is None and out:
            default_index = out[0]["index"]

        # 去掉内部字段
        for d in out:
            d.pop("_prio", None)
            d.pop("_key", None)

        # 日志里写清"被丢掉了什么、为什么"：用户报"检测不到我的耳机麦克风"时，
        # 这条日志是唯一能一眼看出"是系统没有这个设备"还是"被程序过滤掉了"的证据。
        log(f"枚举到 {len(out)} 个可用录音设备")
        for name, api, why in skipped:
            log(f"  跳过设备：{name[:40]}（{api}；{why}）")
        if out:
            log("  可用：" + "；".join(f"{d['name']}（{d['hostapi']}）" for d in out))
        emit({"id": job_id, "type": "audio_devices", "devices": out, "default_index": default_index})
    except Exception as e:  # noqa: BLE001
        emit({
            "id": job_id,
            "type": "error",
            "message": f"枚举音频设备失败：{e}",
            "kind": "audio_devices",
        })


def handle_record_start(msg):
    job_id = msg.get("id", "?")
    try:
        if RECORDER.active:
            emit({"id": job_id, "type": "error", "message": "已经在录音中", "kind": "record"})
            return
        live_model = str(msg.get("live_model") or "").strip()
        info = RECORDER.start(
            path=msg["path"],
            device=msg.get("device"),
            samplerate=msg.get("samplerate"),
            channels=int(msg.get("channels") or 1),
            # 只有测试脚本会带这个字段（正式界面永远不发）：
            # 用音频文件代替麦克风，静音跑通"录音 + 实时字幕 + 暂停/继续"。
            test_source=msg.get("test_source"),
            gain=msg.get("mic_gain"),
            live_model=live_model,
            asr_lang=msg.get("asr_lang") or "auto",
            asr_lang2=msg.get("asr_lang2") or "none",
            mt_model=msg.get("mt_model") or "nllb",
            # 实时字幕频率档（用户 2026-10-04）：多久重算一次窗口。
            # 窗口约 10 秒时，间隔 1 秒要 1.3 倍算力、4 秒只要 0.33 倍（可换大模型）。
            live_step=msg.get("live_step"),
            # 实时那层要不要吃课程词表（只有"追准"档开；词表提示在实时链路上有被续写的风险）
            live_glossary=bool(msg.get("live_glossary")),
            initial_prompt=str(msg.get("initial_prompt") or ""),
        )
        # 实时字幕：启动独立子进程（失败也不影响录音）
        want_live = bool(msg.get("live", True))
        proc = start_live_proc() if want_live else None
        # 实时中文译文：再开一个独立子进程（同一个开关控制；没装翻译模型就跳过）
        if want_live:
            start_xlate_proc(log)
        emit({
            "id": job_id,
            "type": "record_started",
            "path": info if isinstance(info, str) else RECORDER.path,
            "samplerate": RECORDER.samplerate,
            "device": RECORDER.device_name,
            "live": proc is not None,
            "liveModel": (RECORDER.live_model or os.environ.get("TN_LIVE_MODEL") or "small")
            if proc else None,
        })
    except Exception as e:  # noqa: BLE001
        emit({
            "id": job_id,
            "type": "error",
            "message": f"开始录音失败：{e}",
            "kind": "record_start",
            "detail": traceback.format_exc(limit=3),
        })


def handle_record_stop(msg):
    job_id = msg.get("id", "?")
    try:
        if not RECORDER.active:
            emit({"id": job_id, "type": "error", "message": "当前没有在录音", "kind": "record"})
            return
        # 分步日志：这段曾经让进程无声崩溃过，留着方便下次定位
        log("[stop] 1/3 收尾录音文件")
        info = RECORDER.stop()
        log("[stop] 2/3 停止实时字幕并等它空闲")
        ok = stop_live_proc(log)
        log(f"[stop] 3/3 实时字幕收尾完成（safe={ok}）")
        emit({"id": job_id, "type": "record_stopped", **info})
    except Exception as e:  # noqa: BLE001
        emit({
            "id": job_id,
            "type": "error",
            "message": f"停止录音失败：{e}",
            "kind": "record_stop",
            "detail": traceback.format_exc(limit=3),
        })


def handle_record_pause(msg):
    job_id = msg.get("id", "?")
    try:
        st = RECORDER.pause()
        emit({"id": job_id, "type": "record_paused", **st})
    except Exception as e:  # noqa: BLE001
        emit({
            "id": job_id,
            "type": "error",
            "message": f"暂停录音失败：{e}",
            "kind": "record_pause",
            "detail": traceback.format_exc(limit=3),
        })


def handle_record_resume(msg):
    job_id = msg.get("id", "?")
    try:
        st = RECORDER.resume()
        emit({"id": job_id, "type": "record_resumed", **st})
    except Exception as e:  # noqa: BLE001
        emit({
            "id": job_id,
            "type": "error",
            "message": f"继续录音失败：{e}",
            "kind": "record_resume",
            "detail": traceback.format_exc(limit=3),
        })


def handle_record_cancel(msg):
    """取消录音：停止并**丢弃**本次录制内容（文件由 Rust 侧删除）。"""
    job_id = msg.get("id", "?")
    try:
        if not RECORDER.active:
            emit({"id": job_id, "type": "error", "message": "当前没有在录音", "kind": "record"})
            return
        path = RECORDER.path
        paused = RECORDER.paused_sec
        RECORDER.stop()
        stop_live_proc(log)
        # 把文件删掉，避免留下垃圾
        try:
            if path and os.path.isfile(path):
                os.remove(path)
        except Exception as e:  # noqa: BLE001
            log(f"取消录音时删除文件失败: {e}")
        emit({
            "id": job_id,
            "type": "record_cancelled",
            "path": path,
            "paused_sec": round(paused, 2),
        })
    except Exception as e:  # noqa: BLE001
        emit({
            "id": job_id,
            "type": "error",
            "message": f"取消录音失败：{e}",
            "kind": "record_cancel",
            "detail": traceback.format_exc(limit=3),
        })


def handle_record_status(msg):
    st = RECORDER.status()
    emit({
        "id": msg.get("id"),
        "type": "record_status",
        "elapsed": round(RECORDER.elapsed(), 2),
        **st,
    })

# ---------------------------------------------------------------------------
# 翻译（P3）
#
# 为什么用 M2M100 而不是「Opus-ine(it→en) + Bergamot(en→zh)」两跳：
#   1. 一个模型同时覆盖 it→zh 和 en→zh，工具链统一（都是 CTranslate2）
#   2. 直译少一次误差叠加
#   3. 许可是 MIT（facebook/m2m100_418M），最干净
#
# 上游与 revision 记录在项目文档里；模型由本机脚本转换，不依赖任何第三方 CDN。
# ---------------------------------------------------------------------------

TRANSLATE_MODELS = ml.TRANSLATE_MODELS
DEFAULT_TRANSLATE_MODEL = ml.DEFAULT_TRANSLATE_MODEL
M2M100_MARKER = ml.M2M100_MARKER
NLLB_LANG = ml.NLLB_LANG


def is_nllb(alias):
    return ml.is_nllb(alias)

_translator_cache = {}
#: 分词器缓存：`get_translator` 早就缓存了昂贵的 Translator，但分词器
#: 原来**每次 handle_translate 都重新 from_pretrained**（读 config、建词表），
#: 批量重译多条录音时这笔开销每次都付。
#: 键必须带 **源语言**：源语言是构造时烘进分词器的（NLLB 的 src_lang、
#: M2M100 的 src_lang），只按目录缓存会让下一次换语言时用错源语言。
_tokenizer_cache = {}


def _cached_tokenizer(kind, tok_dir, src_lang, build):
    key = (kind, tok_dir, src_lang)
    if key not in _tokenizer_cache:
        _tokenizer_cache[key] = build()
    return _tokenizer_cache[key]


def models_root():
    """模型根目录。

    ⚠️ 必须放在**纯 ASCII 路径**下。
    sentencepiece 的 C++ 层无法处理含中文的路径，会抛
        RuntimeError: NOT_FOUND: "...": Illegal byte sequence Error #42
    （whisper 走 PyAV/CTranslate2 不受影响，所以只有翻译模型会踩这个坑。）

    Rust 侧通过 TN_MODELS_DIR 传入应用数据目录（纯 ASCII）。
    单独手动跑 worker 时，退回脚本同级目录下的 models/。
    """
    env = os.environ.get("TN_MODELS_DIR")
    if env:
        return env
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")


def translate_dir(name):
    return os.path.join(models_root(), "translate", name)


def get_translator(alias):
    """按别名加载（并缓存）一个 CTranslate2 翻译模型。"""
    name = TRANSLATE_MODELS.get(alias, alias)
    path = translate_dir(name)

    if alias in _translator_cache:
        return _translator_cache[alias]

    if not os.path.isfile(os.path.join(path, "model.bin")):
        if not is_nllb(alias):
            raise FileNotFoundError(
                f"翻译模型不存在：{path}\n"
                f"请先运行：python runtime/convert_translate_model.py {alias}"
            )
        # 首次启动时跳过了下载页：用到时自己补
        import fetch_models
        fetch_models.ensure("translate", models_root(), log=log)

    import ctranslate2

    threads = int(os.environ.get("TN_MT_THREADS") or 4)
    log(f"加载翻译模型 {name}（线程 {threads}）")
    translator = ctranslate2.Translator(path, device="cpu", inter_threads=1, intra_threads=threads)
    _translator_cache[alias] = translator
    return translator


def handle_translate(msg):
    """翻译一批文本。

    请求：
        {"id":"t1","cmd":"translate","texts":["...","..."],
         "source":"it","target":"zh","model":"m2m100","batch_size":16,
         "glossary":[["mass","质量"],["acceleration","加速度"]]}
    响应：
        {"id":"t1","type":"translated","texts":["...","..."]}

    关于术语表（实验性，默认不用）
    ------------------------------
    ⚠️ 实测失败：把术语表拼进源文本时，模型会**把术语表本身也当成正文翻译**，
    输出形如 "(重量=质量,加速=加速) 力量等于重量时间加速。"。
    结论：小模型的 decoder prefix 约束力不足，这条路走不通。
    保留参数是为了将来换模型时复用，默认传空即可。
    """
    job_id = msg.get("id", "?")
    texts = msg.get("texts") or []
    source = (msg.get("source") or "auto").lower()
    target = (msg.get("target") or "zh").lower()
    alias = msg.get("model") or DEFAULT_TRANSLATE_MODEL
    batch_size = int(msg.get("batch_size") or 16)
    glossary = msg.get("glossary") or []

    if not texts:
        emit({"id": job_id, "type": "translated", "texts": []})
        return

    if target in ("zh", "zh-cn", "zh-hans", "chinese"):
        target = "zh"

    # 术语表当前不使用（见上）。留空以免污染输入。
    glos_hint = ""
    _ = glossary

    try:
        translator = get_translator(alias)
    except Exception as e:  # noqa: BLE001
        emit(
            {
                "id": job_id,
                "type": "error",
                "message": f"加载翻译模型失败：{e}",
                "kind": "mt_load",
            }
        )
        return

    try:
        tok_dir = translate_dir(TRANSLATE_MODELS.get(alias, alias))

        if is_nllb(alias):
            # ---------- NLLB-200 ----------
            # 用 FLORES-200 语言码，且 tokenizer 在 encode 时就会带上源语言码，
            # 目标语言码通过 forced_bos_token_id 指定。
            from transformers import AutoTokenizer

            src_code = NLLB_LANG.get(source)
            tgt_code = NLLB_LANG.get(target)
            if not src_code or not tgt_code:
                emit({
                    "id": job_id,
                    "type": "error",
                    "message": f"NLLB 不支持的语言对：{source} -> {target}",
                    "kind": "mt_lang",
                })
                return

            tokenizer = _cached_tokenizer(
                "nllb", tok_dir, src_code,
                lambda: AutoTokenizer.from_pretrained(tok_dir, src_lang=src_code),
            )
            forced_bos = tokenizer.convert_tokens_to_ids(tgt_code)
        else:
            # ---------- M2M100 ----------
            # ⚠️ 必须用具体的 M2M100Tokenizer，不能用 AutoTokenizer。
            # transformers 5.x 的 AutoTokenizer 强制走 fast 后端，而 M2M100 只有
            # slow（sentencepiece）实现，会报
            #   "Couldn't instantiate the backend tokenizer ... sentencepiece"
            from transformers import M2M100Tokenizer

            # M2M100 走 sentencepiece（slow tokenizer），而 sentencepiece 打不开
            # 含中文的路径 —— 见文件上方的 `_patch_sentencepiece_unicode_paths`。
            _patch_sentencepiece_unicode_paths()

            def _mk_m2m():
                tk = M2M100Tokenizer.from_pretrained(tok_dir)
                # 设置 src_lang 后 encode() 会**自动**在开头加 __xx__，不用手动拼
                tk.src_lang = source
                return tk

            tokenizer = _cached_tokenizer("m2m100", tok_dir, source, _mk_m2m)
            forced_bos = tokenizer.lang_code_to_token.get(target) or M2M100_MARKER.format(target)
            if forced_bos is None:
                emit({
                    "id": job_id,
                    "type": "error",
                    "message": f"目标语言不受支持：{target}",
                    "kind": "mt_lang",
                })
                return

        # beam_size：实测 M2M100 用 5 比贪心更差 —— 会出现严重幻觉
        # ("Buongiorno Squidward, come va la caccia?" -> "哈哈哈哈哈哈哈哈,狩猎怎么办?")。
        # NLLB 更稳，可以用 3 提升流畅度。可用 TN_MT_BEAM 覆盖。
        default_beam = 3 if is_nllb(alias) else 1
        beam = int(os.environ.get("TN_MT_BEAM") or default_beam)

        # 目标语言标记（token 字符串形式）：
        #   NLLB 用 "zho_Hans" 这样的 FLORES 码
        #   M2M100 用 "__zh__"
        if is_nllb(alias):
            tgt_token = tokenizer.convert_ids_to_tokens(forced_bos)
        else:
            tgt_token = forced_bos

        # 解码参数 + 退化兜底（2026-09-25 用户截图「字母字母字母…」）。
        # ⚠️ 关键不是 beam，是 **禁重复 3-gram**：实测 beam=5 照样复读，
        #    加上 no_repeat_ngram_size=3 才修住（见 runtime/mt_quality.py 顶部的实测表）。
        base_opts = dict(mt.BATCH_OPTS if is_nllb(alias) else mt.RETRY_OPTS)
        base_opts["beam_size"] = beam
        base_opts["max_batch_size"] = batch_size

        results = []
        degenerate = 0
        t0 = time.time()
        total = len(texts)

        for start in range(0, total, batch_size):
            chunk = texts[start : start + batch_size]
            batch_tokens = [
                tokenizer.convert_ids_to_tokens(tokenizer.encode(glos_hint + t))
                for t in chunk
            ]

            opts = dict(base_opts)
            opts["max_decoding_length"] = max(
                mt.max_decoding_length(len(tk)) for tk in batch_tokens
            )
            out = translator.translate_batch(
                batch_tokens,
                target_prefix=[[tgt_token]] * len(batch_tokens),
                **opts,
            )

            for src_text, hyp in zip(chunk, out):
                tokens = hyp.hypotheses[0]
                # 去掉开头的目标语言标记
                if tokens and tokens[0] == tgt_token:
                    tokens = tokens[1:]
                zh = tokenizer.decode(
                    tokenizer.convert_tokens_to_ids(tokens),
                    skip_special_tokens=True,
                ).strip()
                bad, why = mt.is_degenerate(zh)
                if bad and is_nllb(alias):
                    # 换更狠的参数重试，长句还会按逗号切开分别翻（见 mt_quality）：
                    # 实测 188/229 字的长句只有切分才治得住。
                    degenerate += 1
                    log(f"译文退化（{why}），单独重译：{(src_text or '')[:40]}")

                    def _one(text, opts, _src=src_text):
                        tk = tokenizer.convert_ids_to_tokens(
                            tokenizer.encode(glos_hint + text)
                        )
                        r = translator.translate_batch(
                            [tk],
                            target_prefix=[[tgt_token]],
                            max_decoding_length=mt.max_decoding_length(len(tk)),
                            **opts,
                        )
                        toks = r[0].hypotheses[0]
                        if toks and toks[0] == tgt_token:
                            toks = toks[1:]
                        return tokenizer.decode(
                            tokenizer.convert_tokens_to_ids(toks),
                            skip_special_tokens=True,
                        ).strip()

                    zh2 = mt.translate_with_fallback(
                        _one, src_text or "", primary=mt.BATCH_OPTS, retry=mt.RETRY_OPTS
                    )
                    if zh2:
                        zh = zh2
                    else:
                        # 三层都不行 → 丢弃译文（界面上只显示原文，比给一句
                        # 「字母字母字母」诚实）。**不写坏数据进库。**
                        log("重译后仍退化，丢弃该条译文")
                        zh = ""
                results.append(zh)

            emit(
                {
                    "id": job_id,
                    "type": "progress",
                    "stage": "translating",
                    "pct": round(min(99.9, (start + len(chunk)) / total * 100), 1),
                    "done": start + len(chunk),
                    "total": total,
                }
            )

        # 中文输出统一转**简体**（用户 2026-10-07："有时候是繁体"）。
        # m2m100 的中文语料繁简都有，偶尔会吐"這個練習"这种写法 —— 这是模型特性，
        # 在输出侧统一转最省事（离线、免费、不动模型）。非中文目标语言不受影响。
        try:
            import zh_norm
            if zh_norm.is_chinese_target(target):
                results = [zh_norm.to_simplified(t) for t in results]
        except Exception as e:  # noqa: BLE001
            log(f"繁体转简体跳过（{e}）")

        log(f"翻译完成：{total} 段，{source}->{target}，耗时 {time.time() - t0:.1f}s")
        if degenerate:
            log(f"其中 {degenerate} 段被判为退化译文并已重试（坏的丢弃，不写进库）")
        emit(
            {
                "id": job_id,
                "type": "translated",
                "texts": results,
                "source": source,
                "target": target,
                "elapsed_sec": round(time.time() - t0, 2),
            }
        )
    except Exception as e:  # noqa: BLE001
        emit(
            {
                "id": job_id,
                "type": "error",
                "message": f"翻译失败：{e}",
                "kind": "mt_translate",
                "detail": traceback.format_exc(limit=4),
            }
        )


def log(*args):
    """日志走 stderr，绝不污染 stdout 协议流。"""
    print("[asr]", *args, file=sys.stderr, flush=True)


def emit(obj):
    """向 Rust 发送一条协议消息。"""
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


# ---------------------------------------------------------------------------
# 实时字幕（P6 第 1 刀）—— 跑在**独立进程**里
#
# 为什么不是线程（踩过坑，别再改回去）：
#   把实时转写放在本进程的线程里时，CTranslate2 的原生线程 + GIL 会让
#   主循环的 stdin 读取长期拿不到调度权 —— 表现是"录音中点结束录音，
#   worker 读不到 stop 命令"，录音一直录下去（实测 14s 涨到 78s），
#   进程收尾时还会抛
#     Fatal Python error: _enter_buffered_busy ... possibly due to daemon threads
#   而完整录音是用户的唯一底稿，**绝不能被实时字幕拖死**。
#
# 所以：实时字幕 = 子进程。
#   - 父进程只做两件事：把 PCM 写进它的 stdin、把它的 stdout 转发给前端
#   - 它卡了/崩了 → 直接 kill，录音与主循环毫发无损
# ---------------------------------------------------------------------------

LIVE_PROC = None  # subprocess.Popen | None
#: 中文翻译子进程（只翻实时稿，独立进程，见 live_translate.py 顶部说明）
XLATE_PROC = None
_XLATE_Q = None
_XLATE_DROPPED = 0
#: 音频中转队列的长度（块数）。按声卡回调块估算约 2–3 秒缓冲，
#: 用来吸收"子进程正忙"的抖动；满了就丢帧（丢的是实时稿，不是录音）。
LIVE_Q_CHUNKS = 128
#: 音频中转队列：录音回调只入队，绝不等子进程（见 feed_live 注释）
_LIVE_Q = None  # queue.Queue | None
_LIVE_FEEDER = None
_LIVE_READY = False
#: 因为"还没就绪/队列满"而没送出去的字节数。这些字节会以**等长静音**补回，
#: 保证子进程的时间轴与录音文件帧数始终对齐（否则字幕会整体提前）。
_LIVE_GAP_BYTES = 0


def _live_env():
    # ⚠️ 这里**不要**再塞 TN_LIVE_LAG / TN_LIVE_WINDOW：它们会把
    # live_transcribe.py 里的新默认值（护栏 1.0 秒、增量窗口）覆盖回旧值，
    # 实测就是因此让"护栏"变成 1.6 秒、第一句迟迟不出来。默认值只在一处维护。
    return {
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "TN_LIVE_MODELS_DIR": models_root(),
        "TN_LIVE_RATE": str(RECORDER.samplerate or 16000),
        "TN_LIVE_CHANNELS": str(RECORDER.channels or 1),
        # 本轮录音选定的模型（设置页可改；改了下一轮就生效，不用重启程序）
        "TN_LIVE_MODEL": RECORDER.live_model or os.environ.get("TN_LIVE_MODEL") or "base",
        # 语音识别语言：auto = 让子进程自己判定（但会在首个长窗口后锁定），
        # 否则钉死（如 it）—— 见 settings.rs 的 KEY_ASR_LANG 注释
        "TN_LIVE_LANG": RECORDER.asr_lang or "auto",
        # 第二语言（可选）：语言课老师说两种语言时，实时字幕按段落自动切换
        "TN_LIVE_LANG2": RECORDER.asr_lang2 or "none",
        # 「实时字幕频率」档：多久重算一次窗口（TN_LIVE_STEP 是 live_transcribe.py 的既有开关）。
        # ⚠️ 只有在**本轮真的指定了档位**时才写这个环境变量：否则会把外面设的
        #    TN_LIVE_STEP（测试脚本、调试）覆盖成 1.0，让"调档"变得测不了。
        **({"TN_LIVE_STEP": str(RECORDER.live_step)} if RECORDER.live_step else {}),
        # 实时引擎（用户 2026-10-09）：默认 auto = 先试 Vulkan（核显、CPU 占 20% ✅），
        # 起不来自动回退 faster-whisper ✅。可用环境变量 TN_LIVE_ENGINE 强制指定 ✅。
        "TN_LIVE_ENGINE": (os.environ.get("TN_LIVE_ENGINE") or "auto"),
        # 术语提示：**只有"追准"档开**（live_transcribe.py 里记着"提示词被续写"的坑）
        "TN_LIVE_GLOSSARY": "1" if RECORDER.live_glossary else "0",
        "TN_LIVE_TERMS": (RECORDER.initial_prompt or ""),
    }


def start_live_proc():
    """启动实时字幕子进程。失败只记日志，不影响录音。"""
    global LIVE_PROC, _LIVE_Q, _LIVE_FEEDER, _LIVE_READY, _LIVE_GAP_BYTES
    if LIVE_PROC is not None and LIVE_PROC.poll() is None:
        return LIVE_PROC
    try:
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "live_transcribe.py")
        env = dict(os.environ)
        env.update(_live_env())
        LIVE_PROC = subprocess.Popen(
            [sys.executable, "-u", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,  # 直接继承：它的日志会出现在 worker 的 stderr 里
            env=env,
        )
        log(f"实时字幕子进程已启动 pid={LIVE_PROC.pid}")
        proc = LIVE_PROC
        _LIVE_READY = False
        _LIVE_GAP_BYTES = 0
        _LIVE_Q = queue.Queue(maxsize=LIVE_Q_CHUNKS)

        def feeder():
            """唯一的写子进程线程。

            它可能会被塞满的管道阻塞（子进程正在推理时），但那只是**这个线程**
            在等，录音写入线程完全不受影响（回调进队列，队列满就丢）。

            ⚠️ "模型还没加载好"这段音频**不能丢**（早先的写法是直接丢掉并用静音
            补齐时间轴，结果每次录音开头 5–10 秒一个字都出不来 —— 模型加载要
            5 秒左右，正常小模型比 base 慢，看起来就像"实时字幕坏了"）。
            现在的做法：先攒在内存里，就绪后按原顺序补发；只有攒到上限
            （首次下载模型那种极端情况）才丢，丢掉的用等长静音补上，
            保证时间轴和录音文件仍然对齐。
            """
            global _LIVE_GAP_BYTES
            pending: list = []
            pending_bytes = 0
            max_pending = LIVE_Q_CHUNKS * 2
            try:
                while True:
                    q = _LIVE_Q
                    if q is None:
                        break
                    item = q.get()
                    if item is None:
                        break
                    if not _LIVE_READY:
                        pending.append(item)
                        pending_bytes += len(item)
                        # 攒太多（模型还在下载）→ 丢掉最早的，并按静音计入时间轴
                        if len(pending) > max_pending:
                            dropped = pending.pop(0)
                            pending_bytes -= len(dropped)
                            _LIVE_GAP_BYTES += len(dropped)
                        continue
                    if _LIVE_GAP_BYTES:
                        pad, _LIVE_GAP_BYTES = _LIVE_GAP_BYTES, 0
                        if pad % 2:
                            pad += 1
                        try:
                            proc.stdin.write(b"\x00" * pad)
                        except Exception:  # noqa: BLE001
                            break
                    if proc.poll() is not None or proc.stdin is None:
                        break
                    try:
                        for b in pending:
                            proc.stdin.write(b)
                        pending.clear()
                        pending_bytes = 0
                        proc.stdin.write(item)
                    except Exception:  # noqa: BLE001
                        break
            except Exception as e:  # noqa: BLE001
                log(f"实时字幕音频转发结束：{e}")

        _LIVE_FEEDER = threading.Thread(target=feeder, daemon=True)
        _LIVE_FEEDER.start()

        # 转发它的 stdout（JSON 行）到本进程的 emit
        def pump():
            global _LIVE_READY
            try:
                for raw in proc.stdout:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        msg = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    t = msg.get("type")
                    if t == "live_ready":
                        _LIVE_READY = True
                        log("实时字幕就绪（子进程）")
                        emit({"type": "live_ready", "model": msg.get("model")})
                    elif t == "live_segment":
                        emit(msg)
                        # 顺路把这一句丢给翻译子进程（只排队，不等结果）
                        feed_xlate(msg)
                    elif t == "live_partial":
                        # "正在说"的未定稿尾巴：只发给界面显示（不落库、不翻译）
                        emit(msg)
                    elif t == "live_error":
                        log(f"实时字幕错误：{msg.get('message')}")
                        emit({"type": "live_error", "message": msg.get("message")})
            except Exception as e:  # noqa: BLE001
                log(f"实时字幕输出转发结束：{e}")

        # 守护线程：进程退出时自动结束，不需要（也不该）在别处 join
        threading.Thread(target=pump, daemon=True).start()
        return proc
    except Exception as e:  # noqa: BLE001
        log(f"实时字幕子进程启动失败（不影响录音）：{e}")
        LIVE_PROC = None
        return None


def feed_live(pcm: bytes) -> None:
    """把音频交给实时字幕（**入队即返回，绝不等子进程**）。

    为什么要多一个队列：写管道是可能阻塞的（子进程加载模型或正在推理时
    管道会满）。如果直接在录音写入线程里 write，管道一满就会**卡住录音写盘**，
    极端情况（首次下载模型）会让收尾超时、WAV 被截断。
    实时字幕只是显示用的，丢几帧无所谓；录音文件一帧都不能少。
    """
    global _LIVE_GAP_BYTES
    q = _LIVE_Q
    if q is None:
        return
    try:
        q.put_nowait(pcm)
    except queue.Full:
        # 丢掉的是"最新的"这一帧，位置正好在时间轴末端，
        # 之后用等长静音补上即可，后续音频不会整体前移。
        _LIVE_GAP_BYTES += len(pcm)


def xlate_model_installed() -> bool:
    name = os.environ.get("TN_MT_MODEL_DIR") or _xlate_dir_name()
    return os.path.isdir(os.path.join(models_root(), "translate", name))


def _xlate_dir_name():
    """当前选定的翻译模型对应哪个本地目录。

    为什么要按设置解析：实时翻译以前硬编码 NLLB 的目录名，
    用户把翻译模型换成 m2m100 之后这个检查会误报"未安装翻译模型"，
    于是实时中文**整个不启动**（设置项看着生效了、实际没有）。
    """
    alias = (
        (getattr(RECORDER, "mt_model", "") or os.environ.get("TN_MT_MODEL") or "nllb")
        .strip()
        .lower()
    )
    return "m2m100-418M-ct2" if alias.startswith("m2m") else "nllb-200-distilled-600M-ct2"


def start_xlate_proc(log_fn=None):
    """启动中文翻译子进程（只翻实时稿）。

    没装翻译模型就直接不启动 —— 界面上只是没有中文，原文照样出。
    """
    global XLATE_PROC, _XLATE_Q, _XLATE_DROPPED
    if XLATE_PROC is not None and XLATE_PROC.poll() is None:
        return XLATE_PROC
    if not xlate_model_installed():
        if log_fn:
            log_fn("未安装翻译模型：实时字幕只显示原文（选项见 README 的模型准备）")
        return None
    try:
        script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "live_translate.py")
        env = dict(os.environ)
        env["TN_LIVE_MODELS_DIR"] = models_root()
        # 翻译模型：按本轮录音设置传下去（不设的话子进程会用它自己的默认 nllb，
        # 用户改了设置却"实时中文还是老模型"）。见 settings.rs 的 KEY_MT_MODEL。
        env["TN_MT_MODEL"] = (
            getattr(RECORDER, "mt_model", "") or os.environ.get("TN_MT_MODEL") or "nllb"
        )
        # 翻译线程数：NLLB 600M 实测 2 线程 0.99s/句、4 线程 0.75s/句、8 线程 0.67s/句。
        # 取 4：实时转写那边还要 4 个核，别把机器占满（翻译慢一点只是中文晚一点）。
        env.setdefault("TN_MT_THREADS", "4")
        XLATE_PROC = subprocess.Popen(
            [sys.executable, "-u", script],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=None,
            env=env,
            # 翻译进程降优先级：它只是"锦上添花"的中文，绝不能抢实时原文的 CPU。
            # 实测不降优先级时，翻译模型加载/预热那几秒会把实时字幕的滞后从
            # 3 秒顶到 8-14 秒（两者同时抢核）。
            creationflags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0),
        )
        if log_fn:
            log_fn(f"实时翻译子进程已启动 pid={XLATE_PROC.pid}")
        proc = XLATE_PROC
        _XLATE_DROPPED = 0
        _XLATE_Q = queue.Queue(maxsize=64)

        def feeder():
            """唯一的写线程：翻译子进程忙时它会等，但**不影响任何人**。"""
            try:
                while True:
                    q = _XLATE_Q
                    if q is None:
                        break
                    item = q.get()
                    if item is None:
                        break
                    if proc.poll() is not None or proc.stdin is None:
                        break
                    try:
                        proc.stdin.write((json.dumps(item, ensure_ascii=False) + "\n").encode("utf-8"))
                        proc.stdin.flush()
                    except Exception:  # noqa: BLE001
                        break
            except Exception as e:  # noqa: BLE001
                if log_fn:
                    log_fn(f"实时翻译输入转发结束：{e}")

        threading.Thread(target=feeder, daemon=True).start()

        def pump():
            try:
                for raw in proc.stdout:
                    line = raw.decode("utf-8", "replace").strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        msg = json.loads(line)
                    except Exception:  # noqa: BLE001
                        continue
                    t = msg.get("type")
                    if t == "live_translation":
                        emit(msg)
                    elif t == "live_xlate_ready":
                        if log_fn:
                            log_fn("实时翻译就绪（中文译文随字幕一起出）")
                    elif t == "live_xlate_error":
                        if log_fn:
                            log_fn(f"实时翻译不可用：{msg.get('message')}")
                        emit({"type": "live_error", "message": msg.get("message")})
            except Exception as e:  # noqa: BLE001
                if log_fn:
                    log_fn(f"实时翻译输出转发结束：{e}")

        # 守护线程：进程退出时自动结束（stop 时只在有 feeder 句柄的地方 join）
        threading.Thread(target=pump, daemon=True).start()
        return proc
    except Exception as e:  # noqa: BLE001
        if log_fn:
            log_fn(f"实时翻译子进程启动失败（不影响录音与实时原文）：{e}")
        XLATE_PROC = None
        return None


def feed_xlate(seg: dict) -> None:
    """把一条实时字幕丢给翻译子进程。任何异常都吞掉。"""
    global _XLATE_DROPPED
    q = _XLATE_Q
    if q is None:
        return
    text = (seg.get("text") or "").strip()
    if not text:
        return
    try:
        q.put_nowait({"index": seg.get("index"), "text": text, "lang": seg.get("lang") or ""})
    except queue.Full:
        _XLATE_DROPPED += 1
        # 1/20/100 报一次之后，**每 200 句继续报**：只报前三次的话，
        # 翻译子进程彻底卡死（比如模型 OOM）时会变成永远静默 ——
        # 用户只看到"中文不出来了"，日志里一点线索都没有。
        if _XLATE_DROPPED in (1, 20, 100) or _XLATE_DROPPED % 200 == 0:
            log(f"翻译跟不上，已丢弃 {_XLATE_DROPPED} 句译文（原文不受影响）")


def stop_xlate_proc(log_fn=None):
    """关掉实时翻译子进程（最多等 2 秒，然后强杀）。"""
    global XLATE_PROC, _XLATE_Q
    p = XLATE_PROC
    XLATE_PROC = None
    q = _XLATE_Q
    _XLATE_Q = None
    if p is None:
        return
    if q is not None:
        try:
            q.put_nowait(None)
        except queue.Full:
            pass
    try:
        if p.stdin:
            try:
                p.stdin.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            p.wait(timeout=2.0)
        except Exception:
            p.kill()
            if log_fn:
                log_fn("实时翻译子进程正在忙着，已直接结束（不影响录音）")
    except Exception as e:  # noqa: BLE001
        if log_fn:
            log_fn(f"关闭实时翻译子进程时出错（已忽略）：{e}")


def stop_live_proc(log_fn=None):
    """关掉实时字幕子进程。

    先关 stdin（它会自己收尾退出），给一点时间；不听话就直接 kill。
    **这一步不会阻塞录音收尾** —— 最多等 3 秒。
    """
    global LIVE_PROC, _LIVE_Q, _LIVE_READY, _LIVE_GAP_BYTES
    p = LIVE_PROC
    LIVE_PROC = None
    _LIVE_READY = False
    q = _LIVE_Q
    _LIVE_Q = None  # 之后 feed_live 直接丢帧
    if p is None:
        stop_xlate_proc(log_fn)
        return
    if q is not None:
        try:
            q.put_nowait(None)  # 叫停喂音频线程
        except queue.Full:
            pass  # 队列满说明它正卡在写管道上，关 stdin 会把它放出来
    _LIVE_GAP_BYTES = 0
    try:
        if p.stdin:
            try:
                p.stdin.close()
            except Exception:  # noqa: BLE001
                pass
        if _LIVE_FEEDER is not None:
            _LIVE_FEEDER.join(timeout=2.0)
        try:
            p.wait(timeout=3.0)
            if log_fn:
                log_fn("实时字幕子进程已正常退出")
        except Exception:
            # 它多半正卡在一轮推理里（20 秒窗口，单线程要好几秒），
            # 这时直接结束它 —— 实时稿只是显示用的，不影响录音与精校稿。
            p.kill()
            if log_fn:
                log_fn("实时字幕子进程正在推理，已直接结束（不影响录音）")
    except Exception as e:  # noqa: BLE001
        if log_fn:
            log_fn(f"关闭实时字幕子进程时出错（已忽略）：{e}")
    # 翻译子进程一起收尾（它只服务实时稿，录音一停就没用了）
    stop_xlate_proc(log_fn)


class ModelCache:
    """按 (name, model_dir, compute_type) 缓存已加载的模型。"""

    def __init__(self):
        self._models = {}

    def get(self, name, model_dir, compute_type, job_id):
        key = (name, model_dir, compute_type)
        if key in self._models:
            log(f"复用已加载模型 {name}")
            return self._models[key]

        # 换模型前释放旧的，避免两个模型同时占内存
        if self._models:
            log("释放旧模型以腾出内存")
            self._models.clear()
            import gc

            gc.collect()

        # 判断模型是否已在本地。**只有真的要下载时才说"下载"** ——
        # 实测反馈过困惑：模型已缓存时只花几秒读入内存，
        # 但提示写的是"首次会先从网络下载"，用户以为每次都在重下。
        cached = False
        try:
            import glob as _glob

            root = model_dir or models_root()
            repo_dir = f"models--{name.replace('/', '--')}"
            # 下面 WhisperModel(download_root=model_dir) 实际读写的是 <root>/models--*（根目录）；
            # <root>/hub/models--* 是 HF_HOME 的默认缓存位置，老版本 / 手动跑的脚本可能下在那里，也算"已缓存"。
            # 2026-10-18 以前这里只看 hub/，根目录有模型也会提示"正在下载"；整理模型目录时删掉了 hub/ 里重复的那份。
            cached = any(
                os.path.isfile(h) and os.path.getsize(h) > 10_000_000
                for sub in ("", "hub")
                for h in _glob.glob(
                    os.path.join(root, sub, repo_dir, "**", "model.bin"), recursive=True
                )
            )
        except Exception:  # noqa: BLE001
            cached = False

        emit(
            {
                "id": job_id,
                "type": "progress",
                "stage": "loading_model",
                "message": (
                    f"正在加载模型 {name}（本地已缓存，读入内存约需几秒）"
                    if cached
                    else f"正在下载模型 {name}（仅此一次，约 1.6 GB）"
                ),
                "pct": None,
            }
        )
        t0 = time.time()

        threads = int(os.environ.get("TN_ASR_THREADS") or optimal_threads())
        log(f"CPU 线程数 = {threads}")

        # 精校引擎（用户 2026-10-09 要求"纯 CPU 等 20 分钟太久"✅）：
        # **默认走 whisper.cpp + Vulkan**（f16 精度档 ✅，模型已随安装包发货 ✅），
        # 起不来（老机器没有 Vulkan 运行时 ✅）就**自动回退 CT2** ✅ —— 功能不受影响，只是慢一些 ✅。
        # 环境变量 TN_REFINE_ENGINE=ct2 可强制走旧路径 ✅。
        model = None
        try:
            import refine_vulkan

            model = refine_vulkan.build_refine_model(model_dir, "turbo", log=log)
        except Exception as e:  # noqa: BLE001
            log(f"Vulkan 精校装载异常（{type(e).__name__}: {e}）→ 回退 CT2")
        if model is None:
            from faster_whisper import WhisperModel

            # download_root 让模型落在我们指定的目录，而不是用户主目录
            model = WhisperModel(
                name,
                device="cpu",
                compute_type=compute_type,
                cpu_threads=threads,
                download_root=model_dir,
            )
        log(f"模型 {name} 加载完成，用时 {time.time() - t0:.1f}s")
        self._models[key] = model
        return model


MODELS = ModelCache()


def resolve_model_name(name):
    """把简短别名映射到**固定版本**的 HuggingFace 仓库。

    为什么不用 faster-whisper 内置的 "turbo" 别名：
    它当前指向 mobiuslabsgmbh/faster-whisper-large-v3-turbo（社区 fork）。
    这里改用 Dropbox 官方账号发布的转换版，它是从 openai/whisper-large-v3-turbo
    直接 ct2-transformers-converter 转出来的，来源可追溯、下载量大。

    钉死仓库 id 的另一个好处：模型指纹稳定，不会因为上游改名而悄悄换模型。
    """
    aliases = {
        "turbo": "dropbox-dash/faster-whisper-large-v3-turbo",
        "large": "Systran/faster-whisper-large-v3",
        "large-v3": "Systran/faster-whisper-large-v3",
        "small": "Systran/faster-whisper-small",
        "base": "Systran/faster-whisper-base",
    }
    return aliases.get(name, name)


def optimal_threads():
    """挑一个实测最优的 CPU 线程数。

    CTranslate2 默认只用 4 线程。在 8 物理核 / 16 逻辑核的机器上实测
    （14.3 分钟音频，turbo int8）：

        4 线程 → 2.71x 实时
        8 线程 → 2.97x
       12 线程 → 3.04x   ← 最优
       16 线程 → 2.85x   ← 超线程争抢，反而更慢

    所以取「物理核心数 + 50%」并夹在 [4, 12] 区间内。
    """
    try:
        import os

        logical = os.cpu_count() or 8
        # 物理核大约是逻辑核的一半（超线程）
        physical = max(1, logical // 2)
        threads = physical + physical // 2
        return max(4, min(12, threads))
    except Exception:  # noqa: BLE001
        return 8


def transcode_to_wav(src_path: str, job_id="?") -> str:
    """用 PyAV 把任意音视频转成 16kHz 单声道 WAV，返回新文件路径。

    给两种情形用：① "直接解码失败"的兜底（见 handle_transcribe）；
    ② 双语模式（要先自己按段落切，必须拿到 16k 单声道 PCM）。
    转出来的文件放在该媒体同级的 `converted/` 下，方便排查，也避免污染原目录。

    **有缓存**：输出路径只由源文件名决定，所以同一条录音第二次要转码时直接复用。
    为什么必须有：进度提示里本来就写着"之后直接用缓存"，但原来每次都重新解码一遍 ——
    两小时的课白花半分钟到一分钟，双语模式（每次转写都会走这一步）尤其明显。

    写盘改成**先写 `.tmp` 再原子改名**：否则中途被杀会留下半截 wav，
    下次就被当成有效缓存复用（表现为"后半段一个字都没有"）。
    """
    import av

    src = os.path.abspath(src_path)
    out_dir = os.path.join(os.path.dirname(src), "converted")
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(src))[0]
    dst = os.path.join(out_dir, f"{stem}.16k.wav")

    # 缓存命中：源文件没被改过 + 上次是完整写成功的（见下面的原子改名）
    if (
        os.path.isfile(dst)
        and os.path.getsize(dst) > 1024
        and os.path.getmtime(dst) >= os.path.getmtime(src)
    ):
        log(f"复用已转码的音频：{dst}")
        return dst

    tmp = dst + ".tmp"
    container = av.open(src)
    try:
        stream = next((s for s in container.streams if s.type == "audio"), None)
        if stream is None:
            raise RuntimeError("这个文件里没有音轨")

        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        total_sec = float(stream.duration * stream.time_base) if stream.duration else 0.0
        written = 0
        last_pct = -10.0
        with wave.open(tmp, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            for frame in container.decode(stream):
                for f in resampler.resample(frame):
                    data = f.to_ndarray().reshape(-1).astype("int16").tobytes()
                    w.writeframes(data)
                    written += len(data) // 2
                # 每 5% 报一次（转码通常比转写快得多，不需要刷屏）
                if total_sec > 0:
                    pct = min(99.0, written / 16000 / total_sec * 100)
                    if pct - last_pct >= 5.0:
                        last_pct = pct
                        emit({
                            "id": job_id,
                            "type": "progress",
                            "stage": "converting",
                            "message": f"正在转码… {pct:.0f}%（这只是一次性兜底，之后直接用缓存）",
                            "pct": pct,
                        })
        if written == 0:
            raise RuntimeError("转码后没有任何音频数据")
        os.replace(tmp, dst)   # 只有完整写完才会出现 dst，缓存判断才可信
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    finally:
        container.close()
    return dst


def _sys_state() -> str:
    """一句话描述机器状态（可用内存 + CPU 核数）。

    为什么需要（用户 2026-10-08）：有一次 120 秒的音频跑了 **74 分钟**，
    但日志里只有"耗时 4461.5s"这一个数字，看不出是不是别的程序在抢资源 ❌。
    把当时的可用内存写进日志，下次一眼就能判断 ✅。
    """
    try:
        import ctypes

        class _Mem(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        m = _Mem()
        m.dwLength = ctypes.sizeof(_Mem)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
        return (
            f"可用内存 {m.ullAvailPhys / (1024 ** 3):.1f} GB / "
            f"已用 {m.dwMemoryLoad}% / CPU 核数 {os.cpu_count()}"
        )
    except Exception:  # noqa: BLE001
        return "（拿不到机器状态）"

def handle_transcribe(msg):
    job_id = msg.get("id", "?")
    audio = msg.get("audio")
    if not audio:
        emit({"id": job_id, "type": "error", "message": "缺少 audio 字段", "kind": "bad_request"})
        return

    if not os.path.isfile(audio):
        emit(
            {
                "id": job_id,
                "type": "error",
                "message": f"音频文件不存在：{audio}",
                "kind": "file_not_found",
            }
        )
        return

    model_name = resolve_model_name(msg.get("model") or "turbo")
    model_dir = msg.get("model_dir")
    # 术语提示（课程词表）：喂给 whisper 的 initial_prompt，让它把专业词写对。
    # 本地、免费；长度已在 Rust 侧（settings::asr_prompt）限制到约 600 字符。
    initial_prompt = (msg.get("initial_prompt") or "").strip() or None
    compute_type = msg.get("compute_type") or "int8"

    # 语言：auto 交给 whisper 自己判断（课堂意英混说时需要）
    language = msg.get("language") or "auto"
    if language.lower() == "auto":
        language = None
    # 第二语言（可选）：语言课老师说两种语言时用。配了它就走"按段落自动切换"，
    # 段落长度用 45 秒 —— 判定必须跑在足够长的音频上（实测 6 秒窗口连意大利语
    # 都能判成英语 0.63，24 秒以上 base/turbo 结论才一致且稳定）。
    language2 = (msg.get("language2") or "none").strip().lower()
    if language2 in ("", "none") or not language:
        language2 = None

    beam_size = int(msg.get("beam_size") or 5)
    vad_filter = bool(msg.get("vad_filter", True))

    # 只转音频的某一段（2026-09-30 起精校按分块跑，好支持"暂停 → 去上下一节课 → 回来接着跑"）。
    # 单位毫秒；只给 from_ms 就转到结尾。**时间戳统一换算成"整个文件里的绝对位置"**，
    # 所以续跑的分块能直接接在已有段后面，不需要上层再补偏移。
    from_ms = int(msg.get("from_ms") or 0)
    to_ms = int(msg.get("to_ms") or 0)

    try:
        model = MODELS.get(model_name, model_dir, compute_type, job_id)
    except Exception as e:  # noqa: BLE001
        emit(
            {
                "id": job_id,
                "type": "error",
                "message": f"加载模型失败：{e}",
                "kind": "model_load",
                "detail": traceback.format_exc(limit=3),
            }
        )
        return

    emit(
        {
            "id": job_id,
            "type": "progress",
            "stage": "transcribing",
            "message": "正在转写…",
            "pct": 0.0,
        }
    )

    t0 = time.time()

    # ---- 分块范围（2026-09-30）：只转 [from_ms, to_ms) 这一段 ----
    #
    # 为什么要自己解码再切片：whisper 只能吃"整份文件"或"一段 PCM"，
    # 而"续跑"必须从上次停下的位置接着转。切片用 faster_whisper.decode_audio
    # （同一套解码器，采样率与模型一致），切完当 PCM 喂进去，省得再解一次。
    # 时间戳统一加 offset_sec 变成**文件内的绝对时间**，上层直接接在已有段后面。
    range_offset_sec = 0.0
    range_audio = None
    # 整份文件总长（毫秒）：分块时 info.duration 只是**这一块**的长度，
    # 文件分析的总进度条要拿它当分母（2026-10-14 用户报"进度条满一下又归零"）
    file_ms = None
    if from_ms > 0 or to_ms > 0:
        try:
            import faster_whisper

            full = faster_whisper.decode_audio(audio, sampling_rate=WHISPER_RATE)
            file_ms = int(len(full) / WHISPER_RATE * 1000)
            a = max(0, int(WHISPER_RATE * from_ms / 1000))
            b = len(full) if to_ms <= 0 else min(len(full), int(WHISPER_RATE * to_ms / 1000))
            if b <= a:
                # ⚠️ 2026-10-04 修用户报的"录音一直解析失败"：
                # 起点已经落在音频末尾之后 = **这段音频听完了**，不是请求非法。
                # 以前这里报 `分块范围不合法`，而精校（导入的音频拿不到总时长、
                # 靠"连续两块为空"收尾）正好会走到这一步 —— 最后一块一报错，
                # 整条精校就被判失败（实测：56 分钟的 storia.mp3 已转出 747 段，
                # 就因为这最后一下，界面显示"解析失败"）。
                # 现在返回**零段 + 正常完成**：上层据此收尾（done），不再有假失败。
                total_ms_real = int(len(full) / WHISPER_RATE * 1000)
                log(f"范围起点 {from_ms}ms 已在音频末尾（{total_ms_real}ms）之内：视为已听完，返回 0 段")
                emit({
                    "id": job_id, "type": "done",
                    "segments": 0, "language": None, "language_probability": None,
                    "duration_sec": len(full) / WHISPER_RATE,
                    "message": "已到音频末尾",
                })
                return
            range_audio = full[a:b]
            range_offset_sec = a / WHISPER_RATE
            log(f"只转 {from_ms / 1000:.1f}s~{b / WHISPER_RATE:.1f}s（{(b - a) / WHISPER_RATE:.1f}s）")
        except Exception as e:  # noqa: BLE001
            log(f"分块解码失败（{e}），退回转整份")
            raise

    # ---- 配了第二语言（语言课）：按段落自动切换语言 ----
    #
    # 为什么放在这里、且只在配了第二语言时才走：它需要先把音频解成 16k 单声道
    # 才能自己切段（比直接喂路径多一遍解码），所以**不配第二语言时零开销**、
    # 行为与以前完全一致。
    if language2:
        try:
            segs = transcribe_bilingual(
                model,
                range_audio if range_audio is not None else audio,
                language, language2, beam_size, vad_filter, t0, job_id,
                time_offset_sec=range_offset_sec,
                initial_prompt=initial_prompt,
            )
        except Exception as e:  # noqa: BLE001
            log(f"双语分段转写失败（{e}），退回单语言 {language}")
            segs = None
        if segs is not None:
            total_sec = segs["duration"]
            emit({
                "id": job_id,
                "type": "progress",
                "stage": "detected",
                "message": f"双语模式：主 {language} + {language2}（按段落自动切换）",
                "language": language,
                "language_probability": 1.0,
                "duration_sec": total_sec,
                "file_ms": file_ms if file_ms is not None else int(total_sec * 1000),
                "pct": 0.0,
            })
            count = 0
            for st, en, text in segs["segments"]:
                emit({
                    "id": job_id, "type": "segment", "index": count,
                    "start_ms": int(round(st * 1000)), "end_ms": int(round(en * 1000)),
                    "text": text,
                })
                count += 1
            elapsed = time.time() - t0
            log(f"转写完成（双语）：{count} 段，音频 {total_sec:.1f}s，耗时 {elapsed:.1f}s；"
                f"段落语言 {segs['langs']}")
            emit({
                "id": job_id, "type": "done", "segments": count,
                "language": language, "language_probability": 1.0,
                "duration_sec": total_sec, "elapsed_sec": round(elapsed, 2),
                "speed_x": round(total_sec / elapsed, 2) if elapsed > 0 else None,
            })
            return

    try:
        segments_iter, info = model.transcribe(
            # 分块续跑时喂切好的 PCM（时间戳之后统一加 range_offset_sec）
            range_audio if range_audio is not None else audio,
            language=language,
            # 术语提示（课程词表）：本地免费，让专业词/人名按词表写法出
            initial_prompt=initial_prompt,
            beam_size=beam_size,
            vad_filter=vad_filter,
            vad_parameters=dict(min_silence_duration_ms=500),
            condition_on_previous_text=False,
            # 防复读（2026-09-30 用户报"同一句连续重复 11 条"）：
            # 同一个 3-gram 不许原样出现第二次 + 轻微复读惩罚。
            # 实测用户库里的精校稿：某文件 44:10 起连续 11 条 "se è 0"、
            # 另一个文件 43:26 起连续 10 条 "Non c'è" —— 都是解码掉进回路。
            no_repeat_ngram_size=NO_REPEAT_NGRAM,
            repetition_penalty=REPETITION_PENALTY,
        )
    except Exception as e:  # noqa: BLE001
        # ---- 内部兜底：解不开就自己转码一次再试（用户指定"能解的都收"）----
        #
        # 为什么要它：用户拖进来的可能是容器/编码比较刁钻的文件，
        # 直接解码会失败。与其让他去装格式工厂，不如先用 PyAV 转成
        # 16kHz 单声道 WAV 再喂给 whisper —— 这一步对能解开的文件不做，
        # 所以正常路径零开销。
        try:
            log(f"直接解码失败（{e}），尝试内部转码兜底…")
            emit({
                "id": job_id,
                "type": "progress",
                "stage": "converting",
                "message": "这个格式直接解不开，正在内部转码后重试…",
                "pct": 0.0,
            })
            audio = transcode_to_wav(audio, job_id)
            log(f"内部转码完成：{audio}")
            segments_iter, info = model.transcribe(
                audio,
                language=language,
                initial_prompt=initial_prompt,
                beam_size=beam_size,
                vad_filter=vad_filter,
                vad_parameters=dict(min_silence_duration_ms=500),
                condition_on_previous_text=False,
                no_repeat_ngram_size=NO_REPEAT_NGRAM,
                repetition_penalty=REPETITION_PENALTY,
            )
        except Exception as e2:  # noqa: BLE001
            emit(
                {
                    "id": job_id,
                    "type": "error",
                    "message": (
                        f"转写失败：{e2}\n"
                        f"（已尝试内部转码兜底仍不行。请把它转成 mp3 或 wav 再试）"
                    ),
                    "kind": "transcribe",
                    "detail": traceback.format_exc(limit=3),
                }
            )
            return

    total = getattr(info, "duration", 0.0) or 0.0
    if file_ms is None:
        file_ms = int(total * 1000)  # 不分块时这一份就是整个文件
    emit(
        {
            "id": job_id,
            "type": "progress",
            "stage": "detected",
            "message": f"检测到语种 {info.language}（置信度 {info.language_probability:.2f}）",
            "language": info.language,
            "language_probability": info.language_probability,
            "duration_sec": total,
            "file_ms": file_ms,
            "pct": 0.0,
        }
    )

    count = 0
    last_pct_emit = 0.0
    for seg in segments_iter:
        text = (seg.text or "").strip()
        if not text:
            continue
        emit(
            {
                "id": job_id,
                "type": "segment",
                "index": count,
                # 分块续跑：加上"这一段在文件里的起点"，上层才能直接接在已有段后面
                "start_ms": int(round((range_offset_sec + seg.start) * 1000)),
                "end_ms": int(round((range_offset_sec + seg.end) * 1000)),
                "text": text,
            }
        )
        count += 1

        # 每 2% 或每 5 秒报一次进度，避免刷屏
        if total > 0:
            pct = min(99.9, (seg.end / total) * 100.0)
            now = time.time()
            if pct - last_pct_emit >= 2.0 or (now - t0) > 5.0:
                last_pct_emit = pct
                emit(
                    {
                        "id": job_id,
                        "type": "progress",
                        "stage": "transcribing",
                        # pct 是**块内**百分比（total 是这一块的时长）；
                        # abs_end_ms 是**文件内**的绝对位置 —— 分块精校时界面要靠它画进度条
                        # （用户 2026-10-08 报"进度条不会走"：以前只有块跑完才更新一次）。
                        "pct": round(pct, 1),
                        "abs_end_ms": int(round((range_offset_sec + seg.end) * 1000)),
                        "file_ms": file_ms,
                        "segments_done": count,
                    }
                )

    elapsed = time.time() - t0
    log(f"转写完成：{count} 段，音频 {total:.1f}s，耗时 {elapsed:.1f}s")
    # 看门狗（用户 2026-10-08）：这一段慢得离谱就把当时机器状态一起记下来 ——
    # 用户那次"120 秒的音频跑了 74 分钟"就是靠这条才能一眼定性 ✅
    if total > 0 and elapsed / total > 4.0:
        log(
            f"⚠ 这一段异常慢：音频 {total:.1f}s 用了 {elapsed:.1f}s"
            f"（实时率 {elapsed / total:.1f}×，正常约 0.5×）；{_sys_state()}"
        )
    emit(
        {
            "id": job_id,
            "type": "done",
            "segments": count,
            "language": info.language,
            "language_probability": getattr(info, "language_probability", None),
            "duration_sec": total,
            "elapsed_sec": round(elapsed, 2),
            "speed_x": round(total / elapsed, 2) if elapsed > 0 else None,
        }
    )


def transcribe_bilingual(model, audio_path, lang_a, lang_b, beam_size, vad_filter,
                         t0, job_id, time_offset_sec=0.0, initial_prompt=None):
    """语言课：按段落判定该用哪种语言，再分别转写，最后拼成一份稿子。

    **判定只在 {lang_a, lang_b} 里挑**，而且跑在 45 秒的段落上 ——
    实测 6 秒窗口连意大利语都能判成英语 0.63，而 24 秒以上 base/turbo 才结论一致。
    所以"跟着老师换语言"这件事必须按段落做，不能按几秒的窗口做。

    返回 {"segments": [(start, end, text), ...], "duration": 秒, "langs": {语言: 段数}}；
    任何一段失败都跳过它（其余照常出稿），不会让整份转写失败。
    """
    import asr_lang
    import numpy as np

    if isinstance(audio_path, np.ndarray):
        # 分块续跑：上层已经解码并切好 PCM（16k 单声道 float32），直接用，
        # 省掉"再转一次 wav 再读回来"这一趟。
        audio16 = audio_path.astype(np.float32)
        rate = WHISPER_RATE
    else:
        wav = transcode_to_wav(audio_path, job_id)
        with wave.open(wav, "rb") as f:
            rate = f.getframerate()
            pcm = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16)
        audio16 = pcm.astype(np.float32) / 32768.0
    total = len(audio16) / rate

    CHUNK = int(os.environ.get("TN_ASR_CHUNK_SEC", "45") or 45)
    out, langs = [], {}
    pos = 0
    while pos < len(audio16):
        chunk = audio16[pos: pos + CHUNK * rate]
        if len(chunk) < rate:      # 不足 1 秒的尾巴忽略
            break
        try:
            lang, why = asr_lang.pick_language(
                lambda a: model.detect_language(a, language_detection_segments=1),
                chunk, lang_a, lang_b,
            )
            if lang is None:
                lang = lang_a
            segs, _info = model.transcribe(
                chunk, language=lang, initial_prompt=initial_prompt, beam_size=beam_size,
                vad_filter=vad_filter,
                vad_parameters=dict(min_silence_duration_ms=500),
                condition_on_previous_text=False,
                no_repeat_ngram_size=NO_REPEAT_NGRAM,
                repetition_penalty=REPETITION_PENALTY,
            )
            offset = pos / rate
            n = 0
            for s in segs:
                text = (s.text or "").strip()
                if not text:
                    continue
                out.append((time_offset_sec + offset + s.start,
                            time_offset_sec + offset + s.end, text))
                n += 1
            langs[lang] = langs.get(lang, 0) + 1
            log(f"[双语] {offset:.0f}~{offset + len(chunk)/rate:.0f}s → {lang}"
                f"（{why}），{n} 段")
        except Exception as e:  # noqa: BLE001
            log(f"[双语] 第 {pos/rate:.0f}s 起的段落失败（{e}），跳过")
        pos += CHUNK * rate
    return {"segments": out, "duration": total, "langs": langs}


def handle_ping(msg):
    emit({"id": msg.get("id"), "type": "pong", "pid": os.getpid()})


def main():
    emit({"type": "ready", "pid": os.getpid(), "python": sys.version.split()[0]})
    log("worker 已就绪，等待任务")

    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError as e:
            emit({"type": "error", "message": f"JSON 解析失败：{e}", "kind": "bad_json"})
            continue

        cmd = msg.get("cmd")
        if cmd == "ping":
            handle_ping(msg)
        elif cmd == "transcribe":
            handle_transcribe(msg)
        elif cmd == "translate":
            handle_translate(msg)
        elif cmd == "audio_devices":
            handle_audio_devices(msg)
        elif cmd == "record_start":
            handle_record_start(msg)
        elif cmd == "record_stop":
            handle_record_stop(msg)
        elif cmd == "record_pause":
            handle_record_pause(msg)
        elif cmd == "record_resume":
            handle_record_resume(msg)
        elif cmd == "record_cancel":
            handle_record_cancel(msg)
        elif cmd == "record_status":
            handle_record_status(msg)
        elif cmd == "shutdown":
            # 录音中要先把文件收尾，否则 WAV 头没写完
            if RECORDER.active:
                try:
                    RECORDER.stop()
                except Exception:  # noqa: BLE001
                    pass
            # 实时字幕也要一起收掉：先等它停下再释放模型，
            # 否则进程可能在解释器退出阶段段错误
            try:
                stop_live_proc(log)
            except Exception:  # noqa: BLE001
                pass
            log("收到 shutdown，退出")
            emit({"id": msg.get("id"), "type": "bye"})
            # 退出前把两个缓冲都刷干净：实时字幕线程可能刚写过 stderr，
            # 不刷的话最后几行日志会丢，排查问题时会误以为"没走到这里"
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            except Exception as e:  # noqa: BLE001
                # 退出前最后一次 flush 失败通常意味着管道已断 —— 这条日志
                # 本身也可能写不出去，但至少给"日志少了一截"留下解释。
                print(f"[asr] 退出前 flush 失败：{e}", file=sys.stderr, flush=False)
            break
        else:
            emit(
                {
                    "id": msg.get("id"),
                    "type": "error",
                    "message": f"未知命令：{cmd}",
                    "kind": "unknown_command",
                }
            )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as e:  # noqa: BLE001
        emit({"type": "fatal", "message": str(e), "detail": traceback.format_exc()})
        sys.exit(1)
