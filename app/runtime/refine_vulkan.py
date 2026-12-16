# -*- coding: utf-8 -*-
"""精校换 Vulkan：一个"长得和 faster-whisper 一样"的 whisper.cpp 模型对象（用户 2026-10-09 要求）。

**为什么**：用户明确说"**纯 CPU 等 20 分钟太久了**" ✅。实测：
  · CT2 int8（现在的精校）同一段 2 分钟切片 **59.4 秒** ⚠️
  · whisper.cpp **f16（精度最高档）同一段 28.3 秒（含起服务）** ✅ → **约 2.1×** 提速 ✅

**⚠️ 为什么不用 `whisper-server`（踩过的坑 ✅）**：实测它的 `verbose_json` 响应里
**段级时间戳全是 0** ❌（120 秒音频只回 1 段 `0.0–0.0` ✅）—— 精校要按 `start/end` 落库，
时间戳全 0 就废了 ❌。改用 **`whisper-cli -oj`**（JSON 输出 ✅），它带真实的
`offsets: {from, to}`（毫秒 ✅）✅。代价是每次调用重载模型（约 2–3 秒 ✅），
对"整节课精校"这种批量任务可以忽略 ✅。

**为什么做成"同形对象"**：精校那套代码（`asr_worker.handle_transcribe`）会调
`model.transcribe(audio, language=..., beam_size=..., ...)` 并遍历返回的 segments ✅；
只要这里返回**一样的形状**（`seg.start / seg.end / seg.text` + `info.language` ✅），
上层**一行都不用改** ✅ —— 进度、`refine_done_ms`、暂停/继续、落库全部原样复用 ✅。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
#: 全精度档（用户要"精度最高的模型" ✅）；别名与 GGML 文件的映射见 live_models_ggml ✅
DEFAULT_ALIAS = "turbo"


def cli_exe(runtime_dir: str = "") -> str:
    env = os.environ.get("TN_WHISPER_CLI")
    if env and os.path.isfile(env):
        return env
    base = runtime_dir or os.path.dirname(os.path.abspath(__file__))
    cand = os.path.join(base, "whisper", "whisper-cli.exe")
    return cand if os.path.isfile(cand) else ""


class _Seg:
    """与 faster-whisper 的 segment 同形（精校只用到 start/end/text ✅）。"""

    __slots__ = ("start", "end", "text", "words")

    def __init__(self, start: float, end: float, text: str):
        self.start, self.end, self.text = start, end, text
        self.words = []


class _Info:
    def __init__(self, language: str):
        self.language = language
        self.language_probability = 1.0      # 语言是明确指定的 ✅
        self.duration_after_vad = None       # 没量 → 上层"语音量闸门"自动跳过 ✅


def _hhmmss_to_sec(s: str) -> float:
    """把 `00:01:23,456` 转成秒 ✅。"""
    try:
        h, m, rest = s.split(":")
        sec, ms = rest.replace(".", ",").split(",")
        return int(h) * 3600 + int(m) * 60 + int(sec) + int(ms) / 1000.0
    except Exception:  # noqa: BLE001
        return 0.0


class VulkanWhisperModel:
    """精校用的 whisper.cpp（Vulkan）模型，接口与 faster_whisper.WhisperModel 兼容 ✅。"""

    def __init__(self, alias: str = DEFAULT_ALIAS, models_root: str = "",
                 runtime_dir: str = "", threads: int = 0, log=None):
        import live_vulkan

        self.alias = (alias or DEFAULT_ALIAS).strip().lower()
        self.models_root = models_root
        self.runtime_dir = runtime_dir or os.path.dirname(os.path.abspath(__file__))
        # 没有显卡时整段都在 CPU 上跑：线程数跟着核数走（原来写死 12，4 核电脑会互相抢）
        self.threads = threads or live_vulkan.default_threads()
        #: 判断语言用的常驻服务（双语课才用到，第一次需要时才启动；close() 时关掉）
        self._detector = None
        self.log = log or (lambda _m: None)
        self.cli = ""
        self.model = ""
        self._wav = ""
        self._started = False

    def start(self, timeout: float = 120.0) -> None:
        import live_models_ggml as LM

        self.cli = cli_exe(self.runtime_dir)
        if not self.cli:
            raise RuntimeError("找不到 whisper-cli.exe（运行时目录里没有它）")
        self.model = LM.ensure_model(self.alias, self.models_root, log=self.log)
        # ⚠️ wav 要写在**模型所在目录**里：whisper.cpp 的参数解析扛不住"空格 + 中文"的路径 ❌，
        # 所以做法是——工作目录 = 模型目录 ✅、`-m` 与 `-f` 都只传**纯文件名** ✅（cwd 不经命令行解析 ✅）。
        self._wav = os.path.join(os.path.dirname(self.model), f"tn-refine-vk-{os.getpid()}.wav")
        self._started = True
        self.log(f"精校引擎就绪：whisper.cpp（Vulkan）+ {os.path.basename(self.model)} ✅")

    def close(self) -> None:
        self._started = False
        if self._detector is not None:
            try:
                self._detector.stop()
            except Exception:  # noqa: BLE001
                pass
            self._detector = None
        for p in (self._wav, self._wav + ".json"):
            if p and os.path.isfile(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

    # ---- 与 faster-whisper 对齐的那部分 ----
    def transcribe(self, audio, language: str | None = None, **_kw):
        if not self._started:
            self.start()
        self._write_wav(audio, self._wav)
        # 没指定语言（课程语言 = 自动）→ 让 whisper.cpp 自己判断。
        # ⚠️ 2026-10-15 修：以前写死 `language or "it"`，自动模式下的英语 / 日语课被按意大利语精校。
        lang = (language or "").strip().lower() or "auto"
        of = self._wav[:-4] + "-out"
        # 参数与"整节课对比"时同款：beam 5 + 不接上文（-mc 0）✅
        cmd = [
            self.cli, "-m", os.path.basename(self.model), "-f", os.path.basename(self._wav),
            "-l", lang, "-t", str(self.threads), "-bs", "5", "-mc", "0",
            "-oj", "-of", os.path.basename(of), "-np",
        ]
        # ⚠️ 中文/空格路径：whisper.cpp 的参数解析会把这种路径切碎 ❌
        # → 把**工作目录切到临时目录**、只传文件名 ✅（cwd 不经命令行解析 ✅）
        workdir = os.path.dirname(self.model)   # ← 见 start() 里的说明 ✅
        out = subprocess.run(cmd, cwd=workdir, capture_output=True,
                             creationflags=CREATE_NO_WINDOW, timeout=7200)
        # wav 用完就删（下一块会重新写）。以前只在 close() 里删，而 worker 一直复用这个对象、从不 close，
        # 进程被结束时 wav 就留在模型目录里 —— 2026-10-18 整理工作区时清出 6 个 tn-refine-vk-*.wav。
        try:
            os.remove(self._wav)
        except OSError:
            pass
        if out.returncode != 0:
            err = (out.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            raise RuntimeError(f"whisper-cli 失败（{out.returncode}）：{err[-1] if err else '未知'}")
        json_path = of + ".json"
        with open(json_path, encoding="utf-8") as fh:
            obj = json.load(fh)
        if lang == "auto":
            # whisper-cli 的 JSON 里 result.language 是它判断出的语言代码
            lang = str((obj.get("result") or {}).get("language") or "") or "auto"
        segs = []
        for item in obj.get("transcription") or []:
            text = (item.get("text") or "").strip()
            if not text:
                continue
            off = item.get("offsets") or {}
            if "from" in off and "to" in off:
                a, b = float(off["from"]) / 1000.0, float(off["to"]) / 1000.0
            else:
                ts = item.get("timestamps") or {}
                a, b = _hhmmss_to_sec(ts.get("from", "")), _hhmmss_to_sec(ts.get("to", ""))
            segs.append(_Seg(a, b, text))
        try:
            os.remove(json_path)
        except OSError:
            pass
        return iter(segs), _Info(lang)

    def detect_language(self, audio, **_kw) -> dict:
        """只判断语言：返回 {语言代码: 概率}（与 faster-whisper 的 detect_language 用法兼容，asr_lang 认这种形状）。

        2026-10-15：双语课按段落判语言靠它。以前这个对象没有这个方法 → 每段都"判定失败、用主语言"，
        显卡路径上的双语课悄悄退成了单语言。whisper-cli 每次都要重载模型，所以起一个常驻服务来判断
        （约 0.8 秒一段），精校结束时关掉。
        """
        import live_vulkan

        if self._detector is None:
            # 用 small 判断：45 秒的段落上 small 与 turbo 结论一致（asr_lang 的实测依据），
            # 实测 turbo 判一次要 4 秒（显卡）/ 22 秒（纯 CPU），small 不到 1 秒（显卡）
            det = live_vulkan.VulkanLive("small", self.models_root, self.runtime_dir,
                                         threads=self.threads, log=self.log)
            det.start()
            self._detector = det
        p = os.path.join(os.path.dirname(self.model), f"tn-refine-dl-{os.getpid()}.wav")
        self._write_wav(audio, p)
        try:
            return self._detector.detect_language(p)
        finally:
            try:
                os.remove(p)
            except OSError:
                pass

    # ---- 内部 ----
    def _write_wav(self, audio, path: str) -> None:
        import numpy as np

        if isinstance(audio, (str, os.PathLike)):
            with open(audio, "rb") as src, open(path, "wb") as dst:
                dst.write(src.read())
            return
        data = np.asarray(audio)
        if data.dtype == np.int16:
            frames = data.astype("<i2").tobytes()
        else:
            frames = (np.clip(data, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(frames)


def build_refine_model(models_root: str, alias: str = DEFAULT_ALIAS, log=None,
                       runtime_dir: str = ""):
    """按环境变量决定精校用哪个引擎 ✅：默认先用 Vulkan，起不来返回 None（上层回退 CT2 ✅）。

    环境变量：`TN_REFINE_ENGINE` = `vulkan`（默认）/ `ct2`（强制旧路径 ✅）
    """
    choice = (os.environ.get("TN_REFINE_ENGINE") or "vulkan").strip().lower()
    if choice == "ct2":
        return None
    try:
        m = VulkanWhisperModel(alias=alias, models_root=models_root,
                               runtime_dir=runtime_dir, log=log)
        m.start()
        return m
    except Exception as e:  # noqa: BLE001
        (log or (lambda _m: None))(
            f"Vulkan 精校不可用（{type(e).__name__}: {e}）→ 回退 CT2（CPU，慢一些但一定能跑）✅")
        return None


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = os.environ.get("TN_LIVE_MODELS_DIR") or os.path.join(
        os.environ.get("TRANSNOTE_DATA_DIR", "."), "models")
    wav = sys.argv[1] if len(sys.argv) > 1 else r"D:\vulkan-exp\slice120.wav"
    m = build_refine_model(root, DEFAULT_ALIAS, log=print)
    if m is None:
        print("   （回退了，没建起来）")
        sys.exit(1)
    t0 = time.time()
    segs, info = m.transcribe(wav, language="it")
    segs = list(segs)
    dt = time.time() - t0
    chars = sum(len(s.text) for s in segs)
    print(f"   {len(segs)} 段 / {chars} 字 / 耗时 {dt:.1f}s / 语种 {info.language}")
    print("   前 3 段时间戳：", [(round(s.start, 1), round(s.end, 1)) for s in segs[:3]])
    if segs:
        print(f"   末段结束 {segs[-1].end:.1f}s（音频 120 秒 → 时间戳必须递增 ✅）")
    m.close()
