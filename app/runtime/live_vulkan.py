# -*- coding: utf-8 -*-
"""实时字幕的 **Vulkan 后端**：常驻 `whisper-server` + 每个滑窗一次 HTTP 转写。

为什么要有它（用户 2026-10-09 批准的方案）：
  · 实时字幕现在跑 faster-whisper（CPU），**系统 CPU 占用 87%** ❌，录音时抢资源 ✅；
  · 换成 whisper.cpp + Vulkan（核显）实测：**每窗口 1.07 s、CPU 只占 20.7%** ✅✓；
  · 但**不能每次调用 `whisper-cli`** —— 那样每次都要重新加载模型（实测 2.42 s vs 1.07 s ❌），
    所以要开一个**常驻服务**（whisper.cpp 自带的 `whisper-server`），模型**只加载一次** ✅。

职责（俗称"保姆" ✅）：
  1. 确保 GGML 模型在本地（缺了就下 ✅，见 `live_models_ggml`）；
  2. 起服务（随机端口、隐藏窗口、指定模型与线程数）；
  3. 轮询到它就绪（超时则报错，让上层回退到 faster-whisper ✅）；
  4. `transcribe(wav)`：把一个音频窗口 POST 给 `/inference`，返回文本；
  5. `stop()`：关掉服务，释放内存 ✅。

自测（命令行）：
    python live_vulkan.py <音频文件> [模型别名]
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live_models_ggml as LM  # noqa: E402

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _bind_to_me(proc: subprocess.Popen) -> None:
    """让 whisper-server 跟着**本进程**一起退出（Windows 作业对象，KILL_ON_JOB_CLOSE）。

    为什么（2026-10-14 实测）：实时字幕进程退出时从没关过它 —— 每录一次课就留下一个
    孤儿 whisper-server（显存 / 内存 ~900MB），用户当天 12:01 那节课的服务 6 小时后还在。
    父进程（asr_worker）在收尾时可能直接 kill 掉实时字幕进程，Python 的 finally 不会执行，
    所以光靠"退出时 stop()"不够：作业句柄由本进程持有，进程无论怎么死，系统都会清掉服务。
    失败只记日志（最坏退回旧行为），绝不影响出字。
    """
    if os.name != "nt" or proc is None:
        return
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]

        class _Basic(ctypes.Structure):
            _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                        ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", wintypes.DWORD),
                        ("f", ctypes.c_size_t), ("g", wintypes.DWORD), ("h", wintypes.DWORD)]

        class _Ext(ctypes.Structure):
            _fields_ = [("Basic", _Basic), ("Io", ctypes.c_uint64 * 6),
                        ("m1", ctypes.c_size_t), ("m2", ctypes.c_size_t),
                        ("m3", ctypes.c_size_t), ("m4", ctypes.c_size_t)]

        job = k32.CreateJobObjectW(None, None)
        info = _Ext()
        info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        h = k32.OpenProcess(0x0001 | 0x0100, False, proc.pid)  # PROCESS_TERMINATE | SET_QUOTA
        ok = k32.AssignProcessToJobObject(job, h)
        k32.CloseHandle(h)
        if not ok:
            raise OSError(ctypes.get_last_error())
        _JOBS.append(job)  # 句柄留着不关：活到本进程结束
    except Exception as e:  # noqa: BLE001
        print(f"[live] 绑定 whisper-server 生命周期失败（{e}），退出时只能靠 stop()", file=sys.stderr)


_JOBS: list = []


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def default_threads() -> int:
    """推理线程数：用满核数（最多 12）。"""
    return max(2, min(os.cpu_count() or 4, 12))


def server_exe(runtime_dir: str = "") -> str:
    """找 whisper-server.exe：环境变量优先，其次运行时目录 ✅。"""
    env = os.environ.get("TN_WHISPER_SERVER")
    if env and os.path.isfile(env):
        return env
    base = runtime_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)))
    cand = os.path.join(base, "whisper", "whisper-server.exe")
    return cand if os.path.isfile(cand) else ""


class VulkanLive:
    """常驻 whisper-server 的封装（上下文管理器，退出时自动关服务 ✅）。"""

    def __init__(self, alias: str, models_root: str, runtime_dir: str = "",
                 threads: int = 0, log=None):
        self.alias = (alias or "small").strip().lower()
        self.models_root = models_root
        self.runtime_dir = runtime_dir
        # 线程数跟着机器走（原来写死 12）：没有显卡时整套推理都在 CPU 上（见 _bind_to_me 旁的
        # 2026-10-15 说明），4 核的老电脑开 12 线程只会互相抢；有显卡时这个数影响很小。
        self.threads = threads or default_threads()
        self.log = log or (lambda _m: None)
        self.proc: subprocess.Popen | None = None
        self.port = 0
        self.model = ""
        #: 上一次 transcribe 时引擎自己判断出的语言 (代码, 把握度)；指定了语言时就是它本身 + 1.0
        self.last_lang: tuple[str, float] = ("", 0.0)

    # ---- 生命周期 ----
    def start(self, timeout: float = 90.0) -> None:
        exe = server_exe(self.runtime_dir)
        if not exe:
            raise RuntimeError("找不到 whisper-server.exe（运行时目录里没有它）")
        self.model = LM.ensure_model(self.alias, self.models_root, log=self.log)
        self.port = _free_port()
        # ⚠️ 模型路径里可能**同时有空格和中文**（本项目就是 `D:\my files\课程\…` ❌），
        # whisper.cpp 的参数解析会把这种路径**切碎**（实测报 `unknown argument: harnes\…` ✅）。
        # 解法：把**工作目录切到模型所在目录**、只传**文件名** —— 工作目录是 CreateProcess
        # 的独立参数，不经过命令行解析，所以中文/空格都不再有问题 ✅。
        model_dir = os.path.dirname(self.model)
        cmd = [
            exe,
            "-m", os.path.basename(self.model),
            "--host", "127.0.0.1",
            "--port", str(self.port),
            "-t", str(self.threads),
        ]
        self.log(f"启动实时引擎（Vulkan）：{os.path.basename(exe)} + "
                 f"{os.path.basename(self.model)}，端口 {self.port}")
        self.proc = subprocess.Popen(
            cmd,
            cwd=model_dir,                      # ← 见上：绕开中文/空格路径 ✅
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
        _bind_to_me(self.proc)   # 本进程一退（哪怕被 kill），服务跟着退，不再留孤儿
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.proc.poll() is not None:
                raise RuntimeError(f"实时引擎启动后立刻退出（码 {self.proc.returncode}）")
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{self.port}/", timeout=2) as resp:
                    if resp.status < 500:
                        self.log(f"实时引擎就绪，用时 {time.time() - t0:.1f} 秒 ✅")
                        return
            except Exception:  # noqa: BLE001
                time.sleep(0.4)
        raise RuntimeError(f"实时引擎 {timeout:.0f} 秒内没就绪")

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                self.proc.kill()
            self.log("实时引擎已停止（释放内存）")
        self.proc = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_exc):
        self.stop()

    # ---- 转写 ----
    def _post(self, wav_path: str, fields: dict, timeout: float) -> dict:
        if not self.proc or self.proc.poll() is not None:
            raise RuntimeError("实时引擎没在跑")
        with open(wav_path, "rb") as fh:
            audio = fh.read()
        boundary = "----tn" + uuid.uuid4().hex
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
            for k, v in fields.items()
        ]
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
            f'filename="w.wav"\r\nContent-Type: audio/wav\r\n\r\n'.encode()
        )
        parts.append(audio)
        parts.append(f"\r\n--{boundary}--\r\n".encode())
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/inference",
            data=b"".join(parts),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    def detect_language(self, wav_path: str, timeout: float = 60.0) -> dict:
        """只判断语言、不转写（约 0.8 秒）：返回 {语言代码: 概率}，与 asr_lang 要的形状一致。

        2026-10-15：双语课（第二语言）的判定以前只能靠 CPU 版 faster-whisper 的 detect_language，
        显卡路径的模型对象没有这个方法 → 每一段都"判定失败、用主语言"，双语课悄悄退成单语言。
        """
        obj = self._post(wav_path, {"language": "auto", "detect_language": "true",
                                    "response_format": "verbose_json"}, timeout)
        lp = obj.get("language_probabilities") or {}
        return {str(k): float(v) for k, v in lp.items()} if isinstance(lp, dict) else {}

    def transcribe(self, wav_path: str, language: str = "", timeout: float = 60.0) -> list:
        """把一个音频窗口发给常驻服务，返回 [(开始, 结束, 文本, 词表)]。

        language 为空 / "auto" → 引擎自己判断（结果记在 self.last_lang）。
        ⚠️ 2026-10-15 修：以前空语言一律当 "it"（作者自己上意大利语课时写死的默认值），
        课程语言设"自动"的英语 / 日语课在显卡路径上全被按意大利语识别。
        """
        lang = (language or "").strip().lower() or "auto"
        fields = {
            # ⚠️ 必须是 verbose_json：实时链路靠**词级时间戳**判断"哪些词已经提交过"。
            # （2026-10-14 修：这一行以前被写进了上一行注释的末尾 —— 注释里出现了字面的 `\n`，
            #  于是根本没发，服务返回默认 json：只有一整段 text、没有时间戳，下游把所有时间戳当 0 →
            #  已提交位置永远停在 0 → 同一句被反复提交、四五行的超长块、开头有音乐时要等 25 秒才出字。）
            "response_format": "verbose_json",
            # ⚠️ 别加 audio_ctx（按窗口长度缩小编码器上下文）：2026-10-14 实测单窗快 40%，
            #    但**词级时间戳会坏**（出现 start > end），实时链路靠时间戳区分新旧词。
            "language": lang,
            "beam_size": "1",
            "temperature": "0",
        }
        obj = self._post(wav_path, fields, timeout)
        if lang == "auto":
            lp = obj.get("language_probabilities") or {}
            if isinstance(lp, dict) and lp:
                code, p = max(lp.items(), key=lambda kv: kv[1])
                self.last_lang = (str(code), float(p))
            else:
                self.last_lang = ("", 0.0)
        else:
            self.last_lang = (lang, 1.0)
        out = []
        for seg in obj.get("segments") or []:
            text = (seg.get("text") or "").strip()
            if text:
                out.append((float(seg.get("start") or 0.0), float(seg.get("end") or 0.0), text,
                            merge_tokens(seg.get("words") or [])))
        if not out:
            whole = (obj.get("text") or "").strip()
            if whole:
                out.append((0.0, 0.0, whole, []))
        return out


def _has_cjk(s: str) -> bool:
    """含汉字 / 平假名 / 片假名（这些文字词与词之间不写空格）。韩文有空格，不算。"""
    return any("一" <= c <= "鿿" or "぀" <= c <= "ヿ" or "㐀" <= c <= "䶿"
               for c in s)


def _is_punct(s: str) -> bool:
    s = s.strip()
    return bool(s) and all(not c.isalnum() for c in s)


def merge_tokens(tokens: list) -> list:
    """把 whisper.cpp 的**子词 token**（verbose_json 的 `words`）拼成真正的词。

    whisper.cpp 给的是 BPE token：`" Fr"` `"atell"` `"i"` `"!"` —— 以空格开头的 token
    开启一个新词，其余（子词、标点）接在前一个词后面。每个词的时间 = 首 token 开始到末 token
    结束，置信度取各 token 的最小值（一个词里有一块没把握，整个词就没把握）。
    `[_BEG_]`、`[_TT_123]` 这类特殊 token 丢掉。
    返回 [(词, 开始秒, 结束秒, 置信度), ...]，时间相对本窗口开头。
    """
    words: list = []
    for t in tokens:
        raw = t.get("word") or ""
        if not raw.strip() or raw.strip().startswith("[_"):
            continue
        a = float(t.get("start") or 0.0)
        b = float(t.get("end") or a)
        p = float(t.get("probability") if t.get("probability") is not None else 1.0)
        # ⚠️ 中文 / 日文词之间**没有空格**：按"空格开新词"会把整段拼成一个"巨型词"
        # （2026-10-14 实测：日语 11.5 秒三句话 → 1 个词），下游的"两轮一致"与断句全部失效。
        # 所以含汉字 / 假名的 token 自己就是一个单位（纯标点仍然粘在前一个词上）。
        cjk = _has_cjk(raw)
        if raw.startswith(" ") or not words or (cjk and not _is_punct(raw)) or _has_cjk(words[-1][0]):
            if words and _is_punct(raw):
                w = words[-1]
                w[0] += raw.strip()
                w[2] = max(w[2], b)
                continue
            words.append([raw.strip(), a, b, p])
        else:
            w = words[-1]
            w[0] += raw
            w[2] = max(w[2], b)
            w[3] = min(w[3], p)
    return [tuple(w) for w in words]


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(argv) < 2:
        print(__doc__)
        return 2
    wav = argv[1]
    alias = argv[2] if len(argv) > 2 else "small"
    root = os.environ.get("TN_LIVE_MODELS_DIR") or os.path.join(
        os.environ.get("TRANSNOTE_DATA_DIR", "."), "models")
    runtime = os.environ.get("TRANSNOTE_RUNTIME_DIR") or os.path.dirname(os.path.abspath(__file__))
    with VulkanLive(alias, root, runtime, log=lambda m: print("  " + m)) as vk:
        # 连跑 4 次，看"摊销后"的每窗口耗时（模型只加载一次 ✅）
        times, text = [], ""
        for _ in range(4):
            t0 = time.time()
            segs = vk.transcribe(wav)
            text = " ".join(s[2] for s in segs)
            times.append(time.time() - t0)
        print(f"  每窗口：最快 {min(times):.2f}s / 平均 {sum(times) / len(times):.2f}s")
        print(f"  文本：{text[:120]!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
