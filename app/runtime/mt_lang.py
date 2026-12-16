# -*- coding: utf-8 -*-
"""翻译的语言码与模型目录：**全项目唯一一份**。

为什么单独一个模块（2026-09 代码审计的收获）
-------------------------------------------
这张 NLLB 的 FLORES-200 语言表原来在**两个文件里各存一份**，而且已经跑偏了：
  * `asr_worker.py` 有 20 种语言（批量翻译用）；
  * `live_translate.py` 只有 11 种，缺 ar/hi/id/ms/nl/pl/ro/th/tr/vi。

而实时翻译取语言码用的是
`NLLB_LANG.get(lang, NLLB_LANG[DEFAULT_SRC])` —— 缺的那 10 种会**静默退回意大利语**，
于是"课程语言＝罗马尼亚语"的老师讲课时，实时中文字幕是按意大利语翻出来的，
既没有报错也没有日志。这类"两份表慢慢跑偏"的坑，只有合成一份才不会重犯。

顺带把"别名 → 本地目录名"也放在这里：以前实时翻译硬编码 NLLB 的目录名，
用户把翻译模型换成 m2m100 之后，实时那条路**照样加载 NLLB**
（设置看着生效、实际没换），分发时的许可问题也因此没被真正解决。
"""

#: 别名 → 本地目录名（位于 <models_root>/translate/<name>）
TRANSLATE_MODELS = {
    # 默认用 NLLB：中文方向术语更准
    "nllb": "nllb-200-distilled-600M-ct2",
    "nllb600": "nllb-200-distilled-600M-ct2",
    # MIT 许可，可商用；快约 3 倍，术语略差
    "m2m100": "m2m100-418M-ct2",
}

DEFAULT_TRANSLATE_MODEL = "nllb"


def resolve_alias(alias):
    """把设置里的别名规整成已知别名（未知一律回落默认）。"""
    a = (alias or "").strip().lower()
    return a if a in TRANSLATE_MODELS else DEFAULT_TRANSLATE_MODEL


def dir_name(alias):
    """别名 → 本地目录名（实时/批量两条路径共用，避免各写一份硬编码）。"""
    return TRANSLATE_MODELS[resolve_alias(alias)]


def is_nllb(alias):
    return resolve_alias(alias).startswith("nllb")


_SP_PROTO_CACHE = {}


def patch_sentencepiece_unicode_paths():
    """让 sentencepiece 能打开含非 ASCII 的路径（失败时改从内存加载）。"""
    try:
        import sentencepiece as spm
    except Exception:
        return

    if getattr(spm.SentencePieceProcessor, "_tn_patched", False):
        return

    orig_load = spm.SentencePieceProcessor.Load
    orig_init = spm.SentencePieceProcessor.__init__

    def _read(path):
        if path not in _SP_PROTO_CACHE:
            with open(path, "rb") as f:
                _SP_PROTO_CACHE[path] = f.read()
        return _SP_PROTO_CACHE[path]

    def load(self, path, *args, **kwargs):
        try:
            return orig_load(self, path, *args, **kwargs)
        except Exception:
            self.LoadFromSerializedProto(_read(path))
            return True

    def init(self, model_file=None, model_proto=None, **kwargs):
        if model_file is not None:
            try:
                return orig_init(self, model_file=model_file, **kwargs)
            except Exception:
                return orig_init(self, model_proto=_read(model_file), **kwargs)
        return orig_init(self, model_file=None, model_proto=model_proto, **kwargs)

    spm.SentencePieceProcessor.Load = load
    spm.SentencePieceProcessor.__init__ = init
    spm.SentencePieceProcessor._tn_patched = True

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
# ---------------------------------------------------------------------------

import queue
import threading
import wave


#: NLLB 的 FLORES-200 语言码（含文字系统后缀）。
#:
#: ⚠️ 这份表要和 Rust 侧 `settings.rs` 的 `TARGET_LANGS` 对齐 ——
#: 界面能选的语言，这里必须都能翻，否则就会静默退回默认源语言。
NLLB_LANG = {
    "zh": "zho_Hans",
    "zh-cn": "zho_Hans",
    "en": "eng_Latn",
    "it": "ita_Latn",
    "es": "spa_Latn",
    "fr": "fra_Latn",
    "de": "deu_Latn",
    "pt": "por_Latn",
    "ro": "ron_Latn",
    "nl": "nld_Latn",
    "pl": "pol_Latn",
    "ru": "rus_Cyrl",
    "tr": "tur_Latn",
    "ar": "arb_Arab",
    "hi": "hin_Deva",
    "id": "ind_Latn",
    "ms": "zsm_Latn",
    "th": "tha_Thai",
    "vi": "vie_Latn",
    "ja": "jpn_Jpan",
    "ko": "kor_Hang",
}

#: M2M-100 用 `__xx__` 形式的语言标记
M2M100_MARKER = "__{}__"
M2M100_LANG = {
    "zh": "zh",
    "zh-cn": "zh",
    "en": "en",
    "it": "it",
    "es": "es",
    "fr": "fr",
    "de": "de",
    "pt": "pt",
    "ro": "ro",
    "nl": "nl",
    "pl": "pl",
    "ru": "ru",
    "tr": "tr",
    "ar": "ar",
    "hi": "hi",
    "id": "id",
    "ms": "ms",
    "th": "th",
    "vi": "vi",
    "ja": "ja",
    "ko": "ko",
}


def parse_langs(csv):
    """把 `"it,en"` 这类配置解析成去重、保序的语言码列表。

    ⚠️ 当前**没有任何调用点**（设置里存的是单个语言码，不是列表）——
    这里保留是为了让代码审计的"死代码扫描"有个明确标注：它是**故意留的接口**，
    不是漏删。真要删的话连这个 docstring 一起删，别留下"半个人"。
    """
    out = []
    for raw in (csv or "").split(","):
        v = raw.strip().lower()
        if v and v not in out and v != "none":
            out.append(v)
    return out
