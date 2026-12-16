"""上课实时字幕（P6 第 1 刀）——**独立进程**实现。

为什么是独立进程而不是 worker 里的一个线程（这是踩过坑之后的结论）
------------------------------------------------------------------
最初把实时转写放在 `asr_worker` 的一个守护线程里，结果：

  * 录音中点「结束录音」，worker **读不到 stop 命令**（主循环被卡住），
    录音一直录下去（实测文件从 14 秒涨到 78 秒），最后无声退出并报
    `Fatal Python error: _enter_buffered_busy ... possibly due to daemon threads`
  * 而不开实时字幕时，同一条路径 0.2 秒就正常返回

根因是 CTranslate2 的原生线程 + GIL 让主线程的 stdin 读取长期拿不到调度权。
线程模型下这个问题很难彻底解决，而它直接影响**用户的完整录音**（唯一底稿）。

所以改成进程隔离：
  * 本文件可以**直接作为程序运行**，从 stdin 读原始 PCM（int16 LE）
  * 自己维护滚动缓冲、跑小模型、把结果以 JSON 行写到 stdout
  * 父进程（asr_worker）只负责转发音频与消息，主循环永远不被阻塞
  * 这个进程崩了/卡了，父进程直接 kill 掉重开，**录音文件毫发无损**

延迟是怎么压下来的（第二轮改动，用户报"说完要等约 10 秒"）
----------------------------------------------------------
1. **只转写"还没提交的那一段尾巴"，不再每轮重转 20 秒窗口**
   旧实现每轮都把最近 20 秒整段转写一遍：音频越说越多，每轮要解码的词也
   越来越多，于是"每轮耗时"一直大于"每轮新增的音频"，字幕就越落越远
   （实测落后可达 20 秒 = 整个窗口）。
   现在每轮只送 `[已提交位置 - 3 秒上下文, 缓冲末尾]`，解码量正比于**新增音频**，
   所以能稳定跟上说话速度。
2. **稳定护栏 1.0 秒**（原来 1.6 秒）：尾巴短了，每轮都会再看一遍，不用等那么久。
3. **步长 1.0 秒**（原来 2 秒）：够 1 秒新音频就开一轮，出字更勤。
4. **未定稿的尾巴也发给界面**（`live_partial`）：用户不用等"确认"就能看到字，
   感知延迟 = 一轮的耗时；确认后的正式行随后出现（灰字 → 正常字）。
5. 模型默认 `small`（实测 base 快一倍但意大利语明显听错，课堂字幕错词比慢几秒更糟）。
   设置页可切 base/tiny 换速度。

实测（30 秒真实意大利语，本机 16 核）：每轮 1.5–4 秒，
"已确认"的那一行滞后约 4–8 秒，"正在说"的灰字约 2–3 秒。

协议（stdin = 纯二进制 PCM，stdout = JSON 行）
--------------------------------------------
  stdin : int16 little-endian PCM，按固定采样率与声道数
  stdout: {"type":"live_ready"} / {"type":"live_segment",...} / {"type":"live_error",...}
  环境变量：
    TN_LIVE_MODELS_DIR  模型下载根目录（必须）
    TN_LIVE_RATE        采样率（默认 44100）
    TN_LIVE_CHANNELS    声道数（默认 1）
    TN_LIVE_MODEL       模型别名（默认 base）
"""

import json
import os
import sys
import threading
import tempfile
import time

import numpy as np

# 语言选择策略（与精校共用同一份，见 asr_lang.py 的模块注释）
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import asr_lang  # noqa: E402
import mt_quality as mt  # noqa: E402  （判"复读回路"用同一份定义，别在两边各写一套）

# ---------------------------------------------------------------------------
# 可调参数
# ---------------------------------------------------------------------------

LIVE_MODEL = os.environ.get("TN_LIVE_MODEL", "base")

#: 实时引擎（用户 2026-10-09 批准换 Vulkan ✅）：
#:   auto（默认）= 先试 Vulkan（核显，CPU 只占 20% ✅），起不来就回退 faster-whisper ✅
#:   vulkan      = 只用 Vulkan（起不来会明确报错并回退 ✅）
#:   faster      = 只用旧的 faster-whisper（CPU 占用高，但最稳 ✅）
#: 默认 **auto**：优先 Vulkan（核显、CPU 占用约 1/5 ✅），起不来或连续不出字就自动回退 ✅。
#: 2026-10-09 端到端验证通过（同一段音频：0 条 → **12 条**字幕 ✅）后设为默认 ✅。
LIVE_ENGINE = (os.environ.get("TN_LIVE_ENGINE") or "auto").strip().lower()

#: 转写时往前多带多少秒"已提交的音频"当上下文。
#: 不带上下文时，尾巴开头那几个词会被听错（解码器没有前文）。
CONTEXT_SEC = float(os.environ.get("TN_LIVE_CONTEXT", "3.0"))

#: 两次转写之间的最小间隔（秒）。越小越"实时"，CPU 占用越高。
STEP_SEC = float(os.environ.get("TN_LIVE_STEP", "1.0"))

#: 至少积累多少秒音频才开始第一轮。给足 2.5 秒：太短时模型没有上下文，
#: 开头几个词会被听错，而一旦提交就改不回来了（实测 "Fratelli" → "Protelli"）。
MIN_FIRST_SEC = float(os.environ.get("TN_LIVE_MIN_FIRST", "2.5"))

#: 内存里保留的音频上限（秒）
BUFFER_SEC = float(os.environ.get("TN_LIVE_BUFFER", "45"))

# ---------------------------------------------------------------------------
# 黑字 / 灰字（用户 2026-10-14）：
#   「黑色的字 = 模型已经根据一句话确认完毕的整体，不会再改变；
#     灰色的字 = 老师还在说、可能随时改口，模型还不能确定。」
#
# 确认规则（LocalAgreement-2，whisper_streaming 的做法）：一个词要在**相邻两轮**
# 的识别结果里都出现在同一位置（公共前缀），才算"确认"。模型还在改口的词两轮会不一样，
# 自然留在灰色里。旧规则是"说完超过 1 秒就提交"——按时间而不是按一致性，改口的词也会被盖章。
#
# 提交单位是**句子**：确认的词先攒着（灰色），等到句末标点 / 明显停顿 / 太长，
# 整句一次变黑、送去翻译。这样译文永远是一句一句的（不会再有四五行的大块），
# 黑字也不会出现"半句话"。
# ---------------------------------------------------------------------------
#: 一句攒到这么多个词后，遇到逗号就断（老师长句不带句号时，别让黑字等太久）
SOFT_SENT_WORDS = int(os.environ.get("TN_LIVE_SOFT_SENT_WORDS", "8"))
#: 句子太长时强制断句：攒了这么多个确认词还没等到句末，就在最后一个逗号处断（没逗号就直接断）
MAX_SENT_WORDS = int(os.environ.get("TN_LIVE_MAX_SENT_WORDS", "16"))
#: 两个确认词之间停顿这么久，视为一句话说完（老师常常不带句号地停下来）
PAUSE_SPLIT_SEC = float(os.environ.get("TN_LIVE_PAUSE_SPLIT", "0.8"))
#: 窗口末尾之前这么久都没有新词（老师停下来了）：把灰色的内容整体定稿
SILENCE_FLUSH_SEC = float(os.environ.get("TN_LIVE_SILENCE_FLUSH", "1.5"))
#: 防卡死：一个词说完已经这么久，两轮仍不一致（模型来回改口），按最新结果确认
FORCE_CONFIRM_SEC = float(os.environ.get("TN_LIVE_FORCE_CONFIRM", "4.0"))
#: 高把握词一轮确认：词里每个 token 的概率都 ≥ 这个值（设 1.01 = 关掉，回到纯"两轮一致"）
FAST_CONFIRM_PROB = float(os.environ.get("TN_LIVE_FAST_PROB", "0.85"))
#: …且这个词已经离开窗口末尾这么多秒（末尾的词最容易被下一轮改）
FAST_CONFIRM_LAG = float(os.environ.get("TN_LIVE_FAST_LAG", "1.0"))
#: 句末标点（含中日文全角）
SENT_END = (".", "?", "!", "…", ";", "。", "？", "！", "；")
#: 字幕里不该出现的"声音描述"：[Musica] (applausi) ♪ —— 模型在音乐 / 噪声上的标注
_NOISE_TAG = __import__("re").compile(r"^[\[\(（【♪*].*[\]\)）】♪*]$|^♪+$")

#: 一轮最多往前推多少秒音频。积压太多时分几轮走，避免一轮卡很久。
MAX_TAIL_SEC = float(os.environ.get("TN_LIVE_MAX_TAIL", "8.0"))

#: 单轮窗口的硬上限（秒）。窗口是"已提交位置往前 CONTEXT + 往后 MAX_TAIL"，
#: 如果长时间没有可提交内容（例如一段纯音乐/静音），窗口会一直被往后推；
#: 超过这个长度就整体前移（丢掉的那段本来也没有词）。
MAX_WINDOW_SEC = float(os.environ.get("TN_LIVE_MAX_WINDOW", "25.0"))

# ---------------------------------------------------------------------------
# 防复读 / 防幻觉（2026-09-29：用户报「实时翻译没法用」之后加的）
#
# 现场证据（用户贴的实时稿 + 我们在他那条录音上复现）：
#     00:08  「아, 진짜. 아, 진짜. …」韩语，同一句复读 11 遍
#     00:23  「A kicsit kérlek, hogy a …」匈牙利语，复读 22 遍
#   同一段音频的 turbo 精校稿却是正确的意大利语（"Grazie a tutti."）。
#   即：**实时滑窗在短窗/安静片段上会"自信地"编出一段外语并复读**，
#   而这段假文本又被实时翻译忠实地译成中文 —— 于是整条实时链路报废。
#
# 四道闸门（都可单独关掉做对照，见 scripts/bench_live_quality.py）：
#   ① 禁止复读 n-gram（最有效、且**不增加**耗时的一招）
#   ② 温度梯队：解码结果退化时自动升温度重试（whisper 官方机制，
#      只在"看着就不对"的窗口上多花时间）
#   ③ 静音闸门：整窗几乎没有声音时**根本不推理**（幻觉正是在静音上编出来的，
#      顺便还能省下这一轮的 CPU）
#   ④ 结果过滤：真出现复读回路就整段丢掉，不提交、不翻译
# ---------------------------------------------------------------------------

#: ① 禁止同一个 n-gram 重复出现。3 = 同一段 3 个词不许原样来第二次。
LIVE_NGRAM = int(os.environ.get("TN_LIVE_NGRAM", "3"))
#: 轻微复读惩罚（1.1：再高会把正常内容也砍掉，实测见 mt_quality 的说明）
LIVE_REP_PENALTY = float(os.environ.get("TN_LIVE_REP_PENALTY", "1.1"))
#: ② 温度梯队。设 TN_LIVE_TEMP_FALLBACK=0 回到单温度（做对照用）。
LIVE_TEMPS = (
    [0.0, 0.4, 0.8]
    if os.environ.get("TN_LIVE_TEMP_FALLBACK", "1") not in ("0", "false", "False")
    else 0.0
)
#: ③ 静音闸门：整窗峰值低于这个值就不推理（int16 量纲；正常说话峰值几千以上）
LIVE_MIN_PEAK = float(os.environ.get("TN_LIVE_MIN_PEAK", "160"))
#: ③b 语音量闸门：VAD 量出来"像人说话"的时长低于这么多秒就不提交
LIVE_MIN_SPEECH = float(os.environ.get("TN_LIVE_MIN_SPEECH", "1.0"))
#: ④ auto 模式下锁定语言前，需要**最近几次有效判定**里有几次一致
#: （2026-09-29：一次判定太容易被一个幻觉窗口带偏 —— 现场意大利语课锁成了俄语/韩语）。
LOCK_CONFIRM = int(os.environ.get("TN_LIVE_LOCK_CONFIRM", "2"))
#: 参与语言判定的窗口，至少要"像人说话"这么多秒（比提交闸门更严）
LOCK_MIN_SPEECH = float(os.environ.get("TN_LIVE_LOCK_SPEECH", "2.0"))
        #: 语言投票只看最近这么多次有效判定（小窗口：3 次就够，避免开场噪声长期影响）
LOCK_WINDOW = int(os.environ.get("TN_LIVE_LOCK_WINDOW", "3"))
#: **没有锁定语言**时，自动检测的置信度低于这个值就**不提交这一段**。
#: 实测（probe_live_hallucination.py）：意大利语课的窗口被"自信地"判成韩语 0.19、
#: 葡萄牙语 0.17，然后就吐出韩语/葡语句子 —— 这种窗口宁可先不出字，
#: 等一个说清楚的窗口把语言定下来。一旦锁定，这个闸门自然失效（language 被钉死）。
LIVE_MIN_LANG_PROB = float(os.environ.get("TN_LIVE_MIN_LANG_PROB", "0.5"))

#: 只保留最近这么多个已提交词用于对齐（够用即可，避免每轮遍历全部历史）
KEEP_COMMITTED = 40

#: 实时转写的 CPU 线程数。录音期间机器基本闲着（只采集麦克风），所以多给几个线程
#: 换延迟；但小机器上不能把核心全占了（还要喂音频/写盘），所以按核数自适应：
#: 16 核 → 4，8 核 → 2，4 核 → 2。可用 TN_LIVE_THREADS 覆盖。
LIVE_THREADS = int(
    os.environ.get("TN_LIVE_THREADS")
    or max(2, min(4, (os.cpu_count() or 4) // 4))
)

#: 打开后每轮打印窗口/对齐/提交的诊断信息（排查"一个字都不出"时用）
DEBUG = os.environ.get("TN_LIVE_DEBUG", "0") == "1"

#: 是否把"已提交的末尾"当 initial_prompt 送给模型。
#: 默认关闭 —— 实测开启后 small 会在句中窗口上续写提示词，导致什么都提交不出来。
USE_PROMPT = os.environ.get("TN_LIVE_PROMPT", "0") == "1"

#: 是否把**课程词表**当 initial_prompt 送给模型（用户 2026-10-04 的"术语提示"）。
#:
#: 只在设置页的「实时字幕频率 = 追准」档打开（worker 通过 TN_LIVE_GLOSSARY=1 传进来）。
#: 为什么默认关：上面那条坑（提示词被当成正文续写）同样适用 —— 词表比"已提交的末尾"
#: 更不像连续语音，风险小一些，但仍要在真实录音上确认"提交条数没有掉"才敢默认开。
USE_GLOSSARY = os.environ.get("TN_LIVE_GLOSSARY", "0") == "1"
#: 课程词表内容（TN_LIVE_TERMS）。空 = 没配词表。
GLOSSARY_TERMS = (os.environ.get("TN_LIVE_TERMS") or "").strip()

# ---------------------------------------------------------------------------
# 语言：这是实时字幕准确率**最大的一个开关**（用户 2026-09 报"明明是意大利语，
# 识别出来却有英语、西班牙语和阿拉伯语"）。
#
# 原因：原来每轮都传 language=None，等于**每个窗口重新猜一次语言**。
# 实时窗口只有几秒、用的又是最小的 base 模型，猜错的概率很高；
# 猜错之后整段文字就变成另一种语言（真机现场：同一节意大利语课的实时稿里
# 混进了日语、俄语、西班牙语碎片）。而同一段音频用 turbo 精校出来是完美意大利语
# —— 说明音频没问题，是"逐窗猜语言"这个做法有问题。
#
# 现在的策略：
#   1. TN_LIVE_LANG 指定了语言（设置页「课程语言」）→ 全程钉死，一次都不猜；
#   2. auto → 仍然让模型判断，但**首个足够长且足够确信的窗口会锁定结果**，
#      之后整场都用它。这样既不用用户配置，也不会逐窗翻来覆去。
# ---------------------------------------------------------------------------
LIVE_LANG = (os.environ.get("TN_LIVE_LANG") or "auto").strip().lower()
#: 第二语言（可选）：语言课老师说两种语言时用。判定只在 {主语言, 第二语言} 里挑。
LIVE_LANG2 = (os.environ.get("TN_LIVE_LANG2") or "none").strip().lower()
if LIVE_LANG2 in ("", "none", LIVE_LANG):
    LIVE_LANG2 = ""

#: 判定语言用的音频长度（秒）。
#:
#: ⚠️ 这个值有实测依据，别改小：6 秒窗口连**意大利语**都能判成英语 0.63
#: （base 模型的检测头在短音频上基本是噪声）；而放大到 24 秒之后，
#: base 与 turbo **都**稳定给出 it 0.94~0.99。所以判定必须跑在足够长的音频上。
DETECT_SEC = float(os.environ.get("TN_LIVE_DETECT_SEC", "24"))

#: auto 模式下，窗口至少要这么长才允许锁定语言（太短的窗口判定不可信）
LOCK_MIN_SEC = float(os.environ.get("TN_LIVE_LOCK_SEC", "6.0"))
#: auto 模式下，判定置信度至少要这么高才锁定
LOCK_MIN_PROB = float(os.environ.get("TN_LIVE_LOCK_PROB", "0.6"))
#: 实时转写的 beam size。
#:
#: ⚠️ 2026-09-25 实测把这个从 3 改成 **1**（原来是"3 更准"的想当然，实测正好相反）。
#: 用真实课堂音频（informatica.mp3，0~120s，参照稿是 turbo 精校的 212 词）逐窗对比：
#:
#:   base beam=1 → 198 词，WER 79.7%，1.07s/窗口
#:   base beam=3 → 302 词，WER 118.9%，1.32s/窗口
#:   base beam=5 → 301 词，WER 125.0%，1.27s/窗口
#:   tiny beam=1 → 205 词，WER 87.3%
#:   tiny beam=3 → 346 词，WER 141.0%
#:
#: 原因和翻译那边的复读一模一样：**短窗口 + beam 搜索会掉进复读循环**。
#: tiny beam=3 的真实输出："e dai che lo mi faccio? e dai che lo mi faccio? e dai che lo mi faccio?"
#: —— 多出来的 140 个词全是幻觉插入，所以 WER 反而更高、还慢 20%。
#: 结论：实时窗口一律贪心（beam=1）。要更准请换更大的模型（见 bench_live_tradeoff.py）。
LIVE_BEAM = int(os.environ.get("TN_LIVE_BEAM", "1"))

WHISPER_RATE = 16000


def _log(*args):
    print("[live]", *args, file=sys.stderr, flush=True)


def _out(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _is_cjk(ch: str) -> bool:
    """\u8bcd\u4e0e\u8bcd\u4e4b\u95f4\u4e0d\u5199\u7a7a\u683c\u7684\u6587\u5b57\uff1a\u6c49\u5b57\u3001\u5e73/\u7247\u5047\u540d\u3001\u4e2d\u65e5\u6587\u6807\u70b9\u3001\u5168\u89d2\u7b26\u53f7\uff08\u97e9\u6587\u6709\u7a7a\u683c\uff0c\u4e0d\u5728\u5185\uff09\u3002

    2026-10-14 \u8865\u4e0a\u5047\u540d\u4e0e\u5168\u89d2\u6807\u70b9\uff1a\u539f\u6765\u53ea\u8ba4\u6c49\u5b57\uff0c\u65e5\u8bed\u7684\u5047\u540d\u4e4b\u95f4\u4f1a\u88ab\u63d2\u8fdb\u7a7a\u683c\uff08\u300c\u3053\u306e \u6388\u696d \u3067\u306f\u300d\uff09\u3002
    """
    return ("\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf" or "\u3040" <= ch <= "\u30ff"
            or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef")


def _units(word: str) -> float:
    """\u65ad\u53e5\u7528\u7684"\u7b49\u6548\u8bcd\u6570"\uff1a\u4e2d\u65e5\u6587\u6309\u7ea6 2 \u4e2a\u5b57 = 1 \u4e2a\u8bcd\u6298\u7b97\uff08\u5b83\u4eec\u4e00\u4e2a token \u624d\u4e00\u4e24\u4e2a\u5b57\uff09\u3002"""
    n = sum(1 for c in word if _is_cjk(c) and c.isalnum())
    return n / 2.0 if n else 1.0


def _join(words) -> str:
    out = ""
    for w in words:
        if not out:
            out = w
        elif _is_cjk(w[0]) or _is_cjk(out[-1]):
            out += w
        else:
            out += " " + w
    return out


def _norm(w: str) -> str:
    """比较用归一化：压平标点与大小写差异。

    流式两次结果几乎不可能逐字节相同（标点/大小写/撇号都会抖），
    用"完全一致"当判据太严。
    """
    w = w.strip().lower()
    return "".join(ch for ch in w if ch.isalnum() or _is_cjk(ch))


#: 对齐兜底时最多回看多少个已提交词
RESYNC_TAIL = 6


def _resync(committed_norm, words_norm, j):
    """前缀抖动时的对齐兜底 —— 避免"整段重发"。

    small 模型在窗口边界上会反复改口（实测同一处先出 Protelidaton
    又出 Protelidon），这时"公共前缀"长度会掉到 0，于是整窗内容被当成
    新内容重发一遍，用户就看到字幕重复。

    做法：拿已提交内容的**尾部几个词**去窗口里重新定位，找到就把
    对齐点挪到那之后。找不到就退回原来的 j（保守：宁可重发也不丢字）。
    """
    n_c = len(committed_norm)
    n_w = len(words_norm)
    if n_c == 0 or n_w == 0 or j >= n_c or j >= n_w:
        return j
    for take in range(min(RESYNC_TAIL, n_c - j), 0, -1):
        tail = committed_norm[n_c - take:]
        if not all(tail):
            continue
        for k in range(j, n_w - take + 1):
            if words_norm[k:k + take] == tail:
                return k + take
    return j


def resample_linear(x: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """线性插值重采样（不引 scipy：本项目要"拷走就能跑"）。

    whisper 本来就把音频当 16 kHz 梅尔谱处理，线性插值对语音足够。
    """
    if src_rate == dst_rate or x.size == 0:
        return x
    n_out = int(round(x.size * dst_rate / src_rate))
    if n_out <= 0:
        return np.zeros(0, dtype=np.float32)
    idx = np.linspace(0.0, x.size - 1.0, n_out, dtype=np.float64)
    i0 = np.floor(idx).astype(np.int64)
    i1 = np.minimum(i0 + 1, x.size - 1)
    frac = (idx - i0).astype(np.float32)
    return (x[i0] * (1.0 - frac) + x[i1] * frac).astype(np.float32)


def resample_av(pcm_int16: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """用 PyAV（libswresample）把 int16 PCM 重采样到目标采样率。

    ⚠️ 为什么不能用线性插值直接抽点
    ------------------------------
    录音设备给的是 44.1kHz / 48kHz，而 whisper 要 16kHz。线性插值**没有抗混叠
    滤波**，等于把高频（齿音、s 音）折回可听频段，实测单词被听错
    （`Fratelli Dalton` → `Protelli dal ton`、甚至整句变德语法语）。
    主转写链路用 faster-whisper 的 decode_audio（内部也是 libswresample），
    这里用同一个库，质量才对得上。
    """
    try:
        import av

        frame = av.AudioFrame.from_ndarray(
            np.ascontiguousarray(pcm_int16.reshape(1, -1)), format="s16", layout="mono"
        )
        frame.sample_rate = int(src_rate)
        res = av.AudioResampler(format="s16", layout="mono", rate=int(dst_rate))
        out = []
        for f in res.resample(frame):
            # ⚠️ 必须用 to_ndarray()：`bytes(plane)` 会把**整块缓冲区**（含对齐填充）
            #    一起给出来，实测每帧多出 48 个垃圾采样 → 音频里全是咔哒声，
            #    识别结果直接乱掉（踩过一次，别再改回去）。
            out.append(f.to_ndarray().reshape(-1).astype(np.int16))
        for f in res.resample(None):  # 冲刷滤波器尾部
            # ⚠️ 必须用 to_ndarray()：`bytes(plane)` 会把**整块缓冲区**（含对齐填充）
            #    一起给出来，实测每帧多出 48 个垃圾采样 → 音频里全是咔哒声，
            #    识别结果直接乱掉（踩过一次，别再改回去）。
            out.append(f.to_ndarray().reshape(-1).astype(np.int16))
        if not out:
            return np.zeros(0, dtype=np.float32)
        return (np.concatenate(out).astype(np.float32) / 32768.0).reshape(-1)
    except Exception as e:  # noqa: BLE001
        _log(f"libswresample 不可用（回退线性插值）：{e}")
        return resample_linear(
            pcm_int16.astype(np.float32) / 32768.0, src_rate, dst_rate
        )


class LiveTranscriber:
    def __init__(self, model_dir: str, rate: int, channels: int, compute_type="int8"):
        self.model_dir = model_dir
        self.rate = rate
        self.channels = channels
        self.compute_type = compute_type
        self.model_name = LIVE_MODEL
        self._lock = threading.Lock()
        self._buf = np.zeros(0, dtype=np.int16)
        #: 最近若干个已提交词（只留尾部，用于对齐）
        self._committed_tail: list = []
        #: 已经提交到哪个音频位置（绝对毫秒）
        self._committed_end_ms = 0
        #: 已经"看过"到哪个位置（绝对毫秒）。
        #: 必须与"已提交"分开：如果只按已提交位置推窗口，那么在一段
        #: 没有词的音频（纯音乐、长时间静音）里会**死锁** —— 窗口末尾永远
        #: 停在同一个地方，词永远落在护栏之外，于是一个字都不出（实测 0 段）。
        self._scan_end_ms = 0
        #: 上一轮发出去的"正在说"尾巴（一样就不重复发）
        self._last_partial = ""
        #: 上一轮识别出、但还没确认的词（下一轮拿来做"两轮一致"比较）：[(绝对开始秒, 绝对结束秒, 词)]
        self._prev_hyp: list = []
        #: 已确认、但还没凑成一整句的词（显示为灰色，凑成句后整句变黑）
        self._pending: list = []
        #: 最近一轮识别出的语言（停顿定稿 / 录音结束定稿时用）
        self._last_lang = "" if (not LIVE_LANG or LIVE_LANG == "auto") else LIVE_LANG
        self._last_run_sec = 0.0
        self._idle_rounds = 0
        self._emitted = 0
        self._model = None
        self._vulkan = None          # 常驻 Vulkan 引擎（惰性启动 ✅）
        self._vulkan_failed = False  # 失败过就不再试（本次会话回退 ✅）
        self._round_seq = 0          # 轮次号（给窗口临时文件起名 ✅）
        self._stop = threading.Event()
        self._busy = False
        #: 缓冲里第 0 个采样对应的绝对时间（秒），用于时间戳换算
        self._buf_offset = 0.0
        #: 锁定的识别语言（None = 还没锁，每轮让模型判断；见 LIVE_LANG 注释）
        self._lang = None if (not LIVE_LANG or LIVE_LANG == "auto") else LIVE_LANG
        #: 主语言（配了第二语言时用它做基准；"auto" 时为空）
        self._lang_normalized = "" if (not LIVE_LANG or LIVE_LANG == "auto") else LIVE_LANG
        #: 第二语言（空 = 没配）
        self._lang2 = LIVE_LANG2
        #: 上次切到的语言（只在变化时打日志，避免刷屏）
        self._last_pick = ""
        #: 语言锁定的"投票记录"（见 _maybe_lock_lang 的 2026-09-29 加固）
        self._lock_votes = []
        #: 被闸门拦下的轮数（静音 / 语音太少 / 语言没定 / 复读回路），用于日志与排错
        self._silent_rounds = 0
        self._speech_rounds = 0
        self._unsure_rounds = 0
        self._loop_rounds = 0
        if self._lang:
            _log(f"识别语言已钉死为 {self._lang}"
                 + (f"，第二语言 {self._lang2}（按段落自动切换）" if self._lang2 else "（设置页「课程语言」）"))
        else:
            # 用户 2026-09-29：实时稿出现韩语/俄语/葡语复读，根因之一就是自动判定
            # 在短窗口上乱猜。把「可以钉死」这件事明确说出来（很多人不知道有这个设置）。
            _log("识别语言：自动（每窗自己判断）。**设置页把「课程语言」指定成上课语言"
                 "（例如意大利语）会明显更准、更少幻觉**")

    # ---------- 语言 ----------

    def _lang_for_window(self):
        """这一轮传给 whisper 的 language 参数。

        三种情况：
          1. 设置页选了具体语言、没配第二语言 → 全程钉死（最稳）；
          2. 配了第二语言 → 用**最近 DETECT_SEC 秒**的音频做一次受限判定，
             在 {主, 次} 里挑一个（英语课里老师换语言时能跟着切）；
          3. 设置页选"自动" → 让模型自己判断，但首个够长够确信的判定会被锁定
             （见 `_maybe_lock_lang`）。
        """
        if self._lang2 and self._lang_normalized:
            return self._lang_from_recent_audio()
        return self._lang

    def _lang_from_recent_audio(self):
        """按最近一段音频在 {主, 次} 里挑语言。

        为什么用"最近 24 秒"而不是当前这几秒的窗口：短窗口判定不可靠（实测意语都能
        判成英语 0.63），而 24 秒时 base 与 turbo 结论一致且稳定。
        判定失败/拿不到音频时一律回退主语言 —— 宁可不变，也不要乱跳。
        """
        try:
            import numpy as _np

            with self._lock:
                tail = self._buf[-int(DETECT_SEC * self.rate * self.channels):]
            if tail.size == 0:
                return self._lang_normalized
            mono = tail if self.channels == 1 else tail.reshape(-1, self.channels).mean(axis=1).astype(_np.int16)
            # ⚠️ 判定要的是 16 kHz：以前直接把录音设备的 44.1/48 kHz 原样喂进去（2026-10-15 修），
            #    等于把语速放慢近 3 倍再判断，判定结果不可信
            audio = (resample_av(mono, self.rate, WHISPER_RATE) if self.rate != WHISPER_RATE
                     else mono.astype(_np.float32) / 32768.0)
            vk = self._ensure_vulkan()
            if vk is not None:
                # 显卡引擎有"只判断语言"的接口（约 0.8 秒）；不必为此再加载 CPU 模型
                self._round_seq += 1
                detect = lambda a: self._with_window_wav(a, vk.detect_language)  # noqa: E731
            else:
                model = self.load_model()
                detect = lambda a: model.detect_language(a, language_detection_segments=1)  # noqa: E731
            lang, why = asr_lang.pick_language(detect, audio, self._lang_normalized, self._lang2)
            if lang != self._last_pick:
                _log(f"识别语言切到 {lang}（{why}）")
                self._last_pick = lang
            return lang
        except Exception as e:  # noqa: BLE001
            # 只在第一次记日志的话，判定**后来**彻底坏掉会完全静默（界面表现是
            # "语言再也不切换了"，日志里什么都没有）。改成：类型变化就再记一次。
            kind = e.__class__.__name__
            if self._last_pick != f"fail:{kind}":
                _log(f"语言判定失败（{kind}: {e}），用主语言 {self._lang_normalized}")
                self._last_pick = f"fail:{kind}"
            return self._lang_normalized

    def _maybe_lock_lang(self, detected: str, window_sec: float, prob: float,
                         speech_sec: float | None = None) -> None:
        """auto 模式下，用"够长、够确信、且**反复出现**"的判定锁定整场语言。

        为什么要锁定而不是每轮都用最新的判定：实时窗口很短，
        小模型的逐窗判定会在几种语言之间跳（真机现场：意大利语课的实时稿里
        混进日语、俄语、西班牙语）。锁一次、之后一直用，比"每轮都听模型的"稳得多。

        ⚠️ 2026-09-29 加固（用户报「实时翻译没法用」）：**一次判定不足以锁定**。
        现场证据：意大利语课的实时稿开头是韩语/俄语复读 —— 那些是幻觉窗口
        （安静片段上编出来的），它们的 language_probability 还不低（0.67~0.71），
        于是整场被锁成了外语，后面每一句都按外语解 → 整条链路报废。
        现在的规则（三道都要满足）：
          1. 窗口足够长且置信度够（老规则）；
          2. 这个窗口**真的有人在说话**（VAD 时长 ≥ LOCK_MIN_SPEECH）——
             安静窗口的判定一律不参与投票；
          3. 最近 LOCK_WINDOW 次有效判定里，同一语言出现 ≥ LOCK_CONFIRM 次。
        """
        if self._lang or not detected:
            return
        if window_sec < LOCK_MIN_SEC or prob < LOCK_MIN_PROB:
            return
        if speech_sec is not None and speech_sec < LOCK_MIN_SPEECH:
            return   # 安静/噪声窗口的判定不投票（幻觉就是从这里来的）
        self._lock_votes.append(detected)
        del self._lock_votes[:-LOCK_WINDOW]
        hits = self._lock_votes.count(detected)
        if hits < LOCK_CONFIRM:
            _log(f"语言判定 {detected}（{prob:.2f}）目前 {hits}/{LOCK_CONFIRM} 票，先不锁定")
            return
        self._lang = detected
        _log(f"识别语言锁定为 {detected}（窗口 {window_sec:.1f}s，置信度 {prob:.2f}，"
             f"最近 {len(self._lock_votes)} 次判定里命中 {hits} 次）")

    # ---------- 音频 ----------

    def feed(self, pcm: bytes) -> None:
        if not pcm:
            return
        arr = np.frombuffer(pcm, dtype=np.int16)
        with self._lock:
            self._buf = np.concatenate([self._buf, arr])
            limit = int(BUFFER_SEC * self.rate * self.channels)
            if self._buf.size > limit:
                dropped = self._buf.size - limit
                self._buf = self._buf[-limit:]
                self._buf_offset += (dropped / self.channels) / self.rate

    # ---------- 模型 ----------

    def load_model(self):
        if self._model is not None:
            return self._model
        from faster_whisper import WhisperModel

        name = self.model_name
        aliases = {
            "turbo": "dropbox-dash/faster-whisper-large-v3-turbo",
            "large": "Systran/faster-whisper-large-v3",
            "large-v3": "Systran/faster-whisper-large-v3",
            "small": "Systran/faster-whisper-small",
            "medium": "Systran/faster-whisper-medium",
            "base": "Systran/faster-whisper-base",
            "tiny": "Systran/faster-whisper-tiny",
        }
        name = aliases.get(name, name)
        threads = LIVE_THREADS
        _log(f"加载实时字幕模型 {name}（线程 {threads}）")
        t0 = time.time()
        try:
            self._model = WhisperModel(
                name,
                device="cpu",
                compute_type=self.compute_type,
                cpu_threads=threads,
                download_root=self.model_dir,
            )
        except Exception as e:  # noqa: BLE001
            # 2026-10-15 起安装包不再带 CPU 版 medium（只带显卡版，省 1.46 GB）：
            # 没有 Vulkan 的电脑选了 medium → 本地没有、又没网下载时，退回包里一定有的 small，
            # 而不是让实时字幕整个起不来。
            fallback = aliases["small"]
            if name == fallback:
                raise
            _log(f"模型 {name} 加载失败（{type(e).__name__}: {e}）→ 改用 small（包里自带）")
            name = fallback
            self.model_name = "small"
            self._model = WhisperModel(
                name,
                device="cpu",
                compute_type=self.compute_type,
                cpu_threads=threads,
                download_root=self.model_dir,
            )
        _log(f"模型就绪，用时 {time.time() - t0:.1f}s")
        return self._model

    # ---------- 一轮 ----------

    # ------------------------------------------------------------------
    # 实时引擎：Vulkan（核显，CPU 占用低 ✅）优先，失败回退 faster-whisper ✅
    # ------------------------------------------------------------------
    def _ensure_vulkan(self):
        """惰性启动常驻 whisper-server；失败过一次就不再试（本次录音内回退）✅。"""
        if self._vulkan is not None or self._vulkan_failed:
            return self._vulkan
        if LIVE_ENGINE == "faster":
            return None
        try:
            import live_vulkan

            runtime = os.path.dirname(os.path.abspath(__file__))
            vk = live_vulkan.VulkanLive(
                LIVE_MODEL, self.model_dir, runtime, log=_log
            )
            vk.start()
            self._vulkan = vk
            _log(f"实时引擎：Vulkan（{LIVE_MODEL}）✅ —— 推理走核显，CPU 让给录音")
        except Exception as e:  # noqa: BLE001
            self._vulkan_failed = True
            _log(f"Vulkan 实时引擎不可用（{type(e).__name__}: {e}）→ 回退 faster-whisper"
                 f"（功能不受影响，只是 CPU 占用高一些）")
        return self._vulkan

    def _window_wav(self, audio16) -> str:
        """把当前窗口写成 16k 单声道 wav（常驻服务只能接收文件 ✅）。"""
        import wave

        import numpy as np

        p = os.path.join(
            tempfile.gettempdir(), f"tn-live-{os.getpid()}-{self._round_seq}.wav"
        )
        data = np.clip(audio16, -1.0, 1.0)
        with wave.open(p, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes((data * 32767.0).astype("<i2").tobytes())
        return p

    def _with_window_wav(self, audio16, fn):
        """写临时 wav → 交给 fn(路径) → **用完就删**。

        2026-10-15 查出：原来每轮写一个 tn-live-<pid>-<轮次>.wav 却从不删，
        用户电脑的临时目录里 5 天堆了 3342 个、约 2 GB 的课堂音频碎片。
        """
        p = self._window_wav(audio16)
        try:
            return fn(p)
        finally:
            try:
                os.remove(p)
            except OSError:
                pass

    def _transcribe_vulkan(self, audio16, lang):
        """用 Vulkan 引擎转写一个窗口，返回与 faster-whisper 同形的 (segments, info) ✅。"""
        # 没锁定语言（课程语言 = 自动）就交给引擎判断 —— 以前这里写死 `lang or "it"`，
        # 自动模式下的英语 / 日语课在显卡路径上全被按意大利语识别（2026-10-15 修）
        segs = self._with_window_wav(audio16, lambda p: self._vulkan.transcribe(p, language=lang or ""))
        det_lang, det_prob = self._vulkan.last_lang

        class _Word:
            __slots__ = ("word", "start", "end", "probability")

            def __init__(self, w, a, b, p=None):
                self.word, self.start, self.end, self.probability = w, a, b, p

        class _Seg:
            """与 faster-whisper 的 segment 同形 —— **必须带 `.words`** ✅。

            为什么：实时链路**不是按段对齐的，是按词对齐的** ✅ ——
            下游会遍历 `seg.words` 拿每个词的时间戳做"两轮一致才确认 + 按句提交"，
            没有 `.words` 就会判成"暂无新内容"、一个字都不提交 ❌（实测踩过 ✅）。
            词级时间戳来自 whisper-server 的 verbose_json（token 拼成词，见
            live_vulkan.merge_tokens）；万一服务没给 token，才按**词长比例**切段时长兜底。
            """
            __slots__ = ("start", "end", "text", "words")

            def __init__(self, a, b, c, toks_ts=None):
                self.start, self.end, self.text = a, b, c
                if toks_ts:
                    self.words = [_Word(w, s, e, p) for w, s, e, p in toks_ts]
                    return
                toks = (c or "").split()
                words = []
                if toks:
                    total = sum(len(x) for x in toks) or len(toks)
                    cur = a
                    span = max(0.0, b - a)
                    for tok in toks:
                        share = span * (len(tok) / total)
                        words.append(_Word(tok, cur, cur + share))
                        cur += share
                self.words = words

        class _Info:
            # 指定了语言 → 引擎回报的就是它 + 1.0；自动模式 → 引擎自己判断出的语言与把握度，
            # 下游的"语言闸门 / 锁定语言"据此工作（把握度低的窗口先不出字，够稳才锁定）。
            duration_after_vad = None   # 没量 → 下游的"语音量闸门"自动跳过（人声过滤另有一道）

            def __init__(self, lang_code, prob):
                self.language = lang_code or ""
                self.language_probability = prob

        return [_Seg(*s) for s in segs], _Info(det_lang or lang or "", det_prob if det_lang else 1.0)

    def run_once(self) -> None:
        if self._busy:
            return
        # ⚠️ 先**只看长度**决定要不要跑，最后才复制缓冲。
        # 原来一进门就 `self._buf.copy()`：主循环每 0.2 秒问一次"有活干吗"，
        # 绝大多数回答是"还没到时候"，而每次都白复制了最多 45 秒的 PCM
        # （48k 单声道 ≈ 4.3 MB）。判断只需两三个整数，不必动音频。
        with self._lock:
            total_frames = self._buf.size // max(1, self.channels)
            buf_offset = self._buf_offset
        if total_frames == 0 or self.rate <= 0:
            return
        duration = total_frames / self.rate
        need = MIN_FIRST_SEC if self._emitted == 0 else STEP_SEC
        # ⚠️ 2026-09-25 加的后半句：**buffer 里还有没看过的音频时，即使没等到新的 1 秒也要跑**。
        #
        # 为什么：原来只看"缓冲又长了 1 秒"才跑一轮。一旦机器跟不上（选了 small/medium、
        # 或后台在转写别的录音），缓冲会涨到上限然后**不再变长**（旧的被丢掉），
        # 而没看过的部分还在缓冲里 —— 于是再也没有"新增长度"，主循环空转、
        # 屏幕上永远停在最后一次出稿的位置（实测：只出到 27 秒就再也不出字，且不报错）。
        # 加上这个条件后，"欠账"会被继续处理，而不是静默卡死。
        buf_end_ms = int((buf_offset + duration) * 1000)
        behind = self._scan_end_ms < buf_end_ms - 500
        if duration - self._last_run_sec < need and not behind:
            return

        with self._lock:
            # 决定要跑了才复制：feed() 在另一个线程里改缓冲，拿一份一致的快照最稳
            buf = self._buf.copy()
            buf_offset = self._buf_offset
        self._busy = True
        self._last_run_sec = duration
        try:
            self._transcribe(buf, buf_offset, duration)
        finally:
            self._busy = False

    def _transcribe(self, buf, buf_offset, duration) -> None:
        _ = duration
        total_frames = buf.size // max(1, self.channels)
        buf_end_abs = buf_offset + total_frames / self.rate

        # ---- 只取"已提交位置往前 CONTEXT_SEC"到"缓冲末尾"这一段 ----
        committed_sec = self._committed_end_ms / 1000.0
        scan_sec = self._scan_end_ms / 1000.0
        # ⚠️ 试过把起点锚在"正在成形的这句话开头"（whisper_streaming 的做法）：实测更差 ——
        # whisper.cpp 的 token 时间戳在长窗口里会漂，已确认的词被重新切分后时间落到确认位置之后，
        # 时间过滤拦不住 → 重复又出现，延迟中位 8.7s。所以保持"已确认位置往前 CONTEXT_SEC"。
        start_abs = max(buf_offset, committed_sec - CONTEXT_SEC)
        # 窗口末尾：这一轮最多比上一轮"看过的地方"再往前 MAX_TAIL_SEC
        end_abs = min(buf_end_abs, max(scan_sec, committed_sec) + MAX_TAIL_SEC)
        # ⚠️ 2026-09-25：缓冲把"还没看过的音频"挤掉了（窗口起点跑到终点后面）→ **重新对齐**。
        #
        # 什么时候会发生：机器跟不上实时（选了 small/medium、或多任务抢占 CPU）时，
        # 45 秒缓冲会一路滑动、把尚未提交的音频丢掉。这时 start_abs 会大于 end_abs，
        # 窗口取不出来，后面每一轮都一样 → 字幕**从此再不出一个字**（而且不报错，
        # 看上去像"字幕功能坏了"）。实测就是卡在 27 秒处一动不动。
        # 处理：承认这段丢了（录音文件本身一帧没少，只是实时字幕漏了），
        # 把已提交/已扫描位置对齐到缓冲起点，继续往后干活。
        if start_abs > end_abs - 0.5:
            lost = max(0.0, buf_offset - committed_sec)
            self._scan_end_ms = max(self._scan_end_ms, int(buf_offset * 1000))
            self._committed_end_ms = max(self._committed_end_ms, int(buf_offset * 1000))
            _log(
                f"实时字幕落后太多，缓冲已滑过未提交部分（约 {lost:.1f}s 未出稿，"
                f"不影响录音与课后转写），已重新对齐到 {buf_offset:.1f}s 继续"
            )
            self._bump_idle()
            return
        # 纯音乐/长静音时窗口会一路变长：超过上限就整体前移（那段本来没有词）
        if end_abs - start_abs > MAX_WINDOW_SEC:
            start_abs = end_abs - MAX_WINDOW_SEC
        start_frame = max(0, int((start_abs - buf_offset) * self.rate))
        end_frame = min(total_frames, int((end_abs - buf_offset) * self.rate))
        if end_frame - start_frame < int(0.4 * self.rate):
            self._bump_idle()
            return

        window = buf[start_frame * self.channels: end_frame * self.channels]
        window_start_abs = buf_offset + start_frame / self.rate
        window_end_abs = buf_offset + end_frame / self.rate
        # 这一轮看过的地方（无论有没有提交），下一轮从这里继续往前
        self._scan_end_ms = max(self._scan_end_ms, int(window_end_abs * 1000))

        mono_i16 = window if self.channels == 1 else (
            window.reshape(-1, self.channels).mean(axis=1).astype(np.int16)
        )
        if self.rate == WHISPER_RATE:
            audio16 = (mono_i16.astype(np.float32) / 32768.0).reshape(-1)
        else:
            audio16 = resample_av(mono_i16, self.rate, WHISPER_RATE)

        # ---- ③ 静音闸门：整窗几乎没有声音就别推理 ----
        # 用户现场那两段假稿（韩语/匈牙利语复读）就出在"课上还没人说话"的片段上：
        # whisper 在静音上会**凭空编**一段话，而且编得很自信。
        # 这一闸门顺带省掉这些窗口的推理时间（帮实时"跟得上"）。
        peak = float(np.abs(mono_i16).max()) if mono_i16.size else 0.0
        if peak < LIVE_MIN_PEAK:
            self._silent_rounds += 1
            if self._silent_rounds in (1, 50) or self._silent_rounds % 200 == 0:
                _log(f"这一窗几乎没有声音（峰值 {peak:.0f}），跳过推理"
                     f"（已跳过 {self._silent_rounds} 次）")
            self._on_quiet(window_end_abs)   # 老师停下来了：灰字整体定稿
            return
        self._silent_rounds = 0

        # —— 引擎选择（用户 2026-10-09）：Vulkan（核显）优先，失败本会话回退 faster-whisper ✅ ——
        self._t_round = time.time()   # 调试日志用：这一轮推理花了多久
        vk = self._ensure_vulkan()
        if vk is not None:
            try:
                self._round_seq += 1
                segments, info = self._transcribe_vulkan(audio16, self._lang_for_window())
            except Exception as e:  # noqa: BLE001
                self._vulkan_failed = True
                self._vulkan = None
                _log(f"Vulkan 这一窗失败（{type(e).__name__}: {e}）→ 本次录音回退 faster-whisper")
                vk = None
        if vk is None:
            self._round_seq += 1
            # load_model()：Vulkan 能用时启动阶段不再预载 CPU 模型（省 3–5 秒），回退时才现加载
            segments, info = self.load_model().transcribe(
            audio16,
            language=self._lang_for_window(),
            # ⚠️ initial_prompt（把已提交的末尾当前文提示）实测会**反噬**：
            #    small 模型在"从句子中间切进来"的窗口上会把提示词当成正文续写，
            #    结果整段词都落在已提交位置之前 → 一个字也提交不出来（实测 30 秒 0 段）。
            #    所以默认关闭，需要时用 TN_LIVE_PROMPT=1 打开。
            #
            # 课程词表（TN_LIVE_GLOSSARY=1，只由"追准"档打开）单独走一条：
            # 词表是**术语清单**、不像连续句子，被续写的风险比"已提交的末尾"小，
            # 而且它带来的收益（专业词写法）正是用户要的。两者都开时词表在前、尾句在后。
            initial_prompt=(
                ("、".join([GLOSSARY_TERMS] + ([" ".join(self._committed_tail[-12:])] if USE_PROMPT else []))
                 if (USE_GLOSSARY and GLOSSARY_TERMS) else
                 ((" ".join(self._committed_tail[-12:]) or None) if USE_PROMPT else None))
                or None
            ),
            beam_size=LIVE_BEAM,
            best_of=1,
            # ① 禁止复读 n-gram + 轻微复读惩罚：直接掐死"同一句来 11 遍"那种回路。
            #    （2026-09-29 之前这两项都没设，temperature 又被写死 0.0，
            #      等于把 whisper 自带的防复读机制全关了 —— 这就是现场那种稿子的来源。）
            no_repeat_ngram_size=LIVE_NGRAM,
            repetition_penalty=LIVE_REP_PENALTY,
            # ② 温度梯队：解码退化（压缩比爆表 / 平均对数概率过低）时自动升温度重试
            temperature=LIVE_TEMPS,
            condition_on_previous_text=False,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 300},
            word_timestamps=True,   # 用词切分，时间戳才准
        )
        lang = getattr(info, "language", None) or ""
        # ---- ③b 语音量闸门：这一窗里"真正说了话"的部分太短就别提交 ----
        # 与峰值闸门互补：峰值只说明"有响动"（键盘声、翻书、音乐都算），
        # 而 VAD 量出来的是"有多少秒像人说话"。低于 1 秒的窗口，
        # whisper 最容易凭空编（幻觉正是在这种窗口上产生的）。
        # 不提交也不会丢字：下一轮的窗口从"已提交位置"开始取，同一段话会带着
        # 更多上下文再解一次（窗口起点不是由"已扫描位置"决定的）。
        speech_sec = getattr(info, "duration_after_vad", None)
        if speech_sec is not None and speech_sec < LIVE_MIN_SPEECH:
            self._speech_rounds += 1
            if self._speech_rounds in (1, 50) or self._speech_rounds % 200 == 0:
                _log(f"这一窗只有 {speech_sec:.1f}s 像人说话，先不提交"
                     f"（已跳过 {self._speech_rounds} 次）")
            self._on_quiet(window_end_abs)
            return
        words = []
        for s in segments:
            for w in getattr(s, "words", None) or []:
                t = (w.word or "").strip()
                # [Musica] / (applausi) 这类声音标注不是字幕（用户那节课开头就是一串 [Musica]）
                if t and not _NOISE_TAG.match(t):
                    # 第 4 项：模型对这个词的把握度（0–1；拿不到为 None），"高把握词一轮确认"要用
                    words.append((w.start, w.end, t, getattr(w, "probability", None)))
        # ---- ③d 人声闸门（只有 Vulkan 路需要）：落在"不像人说话"的音频上的词丢掉 ----
        # faster-whisper 路自带 vad_filter（模型只听得到人声段）；whisper-server 没有，
        # 会在课堂噪声 / 音乐上编词（2026-10-14 实测：说话在 19.4 秒结束，之后的噪声里
        # 编出 "arrivato"、"piacere"）。用同一个 Silero VAD 量出人声段，词与人声段不沾边就丢。
        if speech_sec is None and words:
            spans = self._speech_spans(audio16)
            if spans is not None:
                words = [w for w in words
                         if any(w[0] < b + 0.2 and w[1] > a - 0.2 for a, b in spans)]
        if not words:
            self._on_quiet(window_end_abs)
            return

        # ---- ③c 语言不确定就别提交（只在"还没锁定语言"时生效）----
        # 现场证据：同一个意大利语窗口，自动判定给出 ko p=0.19 / pt p=0.17，
        # 文本就是韩语/葡语 —— 与其把这种句子当成"实时字幕"发出去（还会被翻译成
        # 莫名其妙的中文），不如先不出字，等一个说得清楚的窗口。
        # 锁定之后 `_lang_for_window()` 会钉死语言，faster-whisper 给出 1.00，这个闸门
        # 自然不再拦（所以不会影响课堂中途的稳定性）。
        lang_prob = float(getattr(info, "language_probability", 0.0) or 0.0)
        if not self._lang and lang_prob < LIVE_MIN_LANG_PROB:
            self._unsure_rounds += 1
            if self._unsure_rounds in (1, 50) or self._unsure_rounds % 200 == 0:
                _log(f"语言还没定（判定 {lang} 只有 {lang_prob:.2f}），这一窗先不出字"
                     f"（已跳过 {self._unsure_rounds} 次；可在设置页指定「课程语言」直接钉死）")
            self._bump_idle()
            return

        # ---- ④ 结果过滤：整窗是"复读回路"就丢掉 ----
        # 判据复用 mt_quality（翻译那边判"源文自己就是复读"用的同一条），
        # 这样"什么算复读"全项目只有一份定义。
        raw_text = " ".join(w[2] for w in words).strip()
        is_loop, why = mt.looks_like_source_loop(raw_text)
        if is_loop and len(raw_text) >= 8:
            self._loop_rounds += 1
            if self._loop_rounds <= 5 or self._loop_rounds % 50 == 0:
                _log(f"这一窗是复读回路（{why}），整段丢弃、不翻译：{raw_text[:60]}")
            self._bump_idle()
            return

        # auto 模式下尝试锁定语言（见 LIVE_LANG 的注释）。
        # ⚠️ 必须在"这一窗不是复读回路"之后才允许参与锁定：
        #    用户现场就是被一个幻觉窗口把整场语言锁成了韩语。
        self._maybe_lock_lang(lang, float(len(audio16)) / WHISPER_RATE,
                              float(getattr(info, "language_probability", 0.0) or 0.0),
                              speech_sec)

        self._last_lang = lang or self._last_lang

        # ---- 句尾标点"后补"：词被确认时模型可能还没决定这里是句末 ----
        # （高把握词一轮就确认，`amore` 先盖章、下一轮模型才写成 `amore.`；确认过的词不再更新，
        #   句末就判断不到，只能等停顿 / 字数上限 —— 实测黑字因此慢了 1.6 秒。）
        # 只补句末标点、不改字：在本窗里找时间上重叠、字面相同的那个词，它带了句末标点就补上。
        if self._pending:
            pa, pb, pt = self._pending[-1]
            if not pt.rstrip("\"'»”’)）」』").endswith(SENT_END):
                for ws, we, wt, _wp in words:
                    a, b = window_start_abs + ws, window_start_abs + we
                    if (a < pb + 0.3 and b > pa - 0.3 and _norm(wt) == _norm(pt)
                            and wt.rstrip("\"'»”’)）」』").endswith(SENT_END)):
                        self._pending[-1] = (pa, pb, wt)
                        break

        # ---- 去掉已确认的部分（窗口带着 3 秒上文）：文字对齐 + 时间，双保险 ----
        norm_committed = [_norm(w) for w in self._committed_tail]
        words_norm = [_norm(w[2]) for w in words]
        n = min(len(norm_committed), len(words_norm))
        j = 0
        while j < n and words_norm[j] == norm_committed[j]:
            j += 1
        j = _resync(norm_committed, words_norm, j)
        # ⚠️ 统一用**绝对时间**：window 里的词时间是"相对本段开头"的，已确认位置是绝对的
        #    （混用实测会"把新音频当旧音频跳过"，30 秒音频只出到 10 秒）。
        floor_sec = self._committed_end_ms / 1000.0
        hyp = []
        hyp_p = []   # 与 hyp 一一对应的把握度
        for w_start, w_end, w_text, w_p in words[j:]:
            a = window_start_abs + w_start
            b = window_start_abs + (w_end if w_end is not None else w_start)
            if b <= floor_sec + 0.05:      # 落在已确认位置之前 = 上文，不是新内容
                continue
            if _norm(w_text):
                # 一个新词不可能在已确认的上一个词说完之前就开始：时间戳在噪声 / 窗口边界上会漂，
                # 夹一下保证字幕时间单调（实测出现过 19.3s 之后又来一条 19.1s）
                hyp.append((max(a, floor_sec), b, w_text))
                hyp_p.append(w_p)

        # ---- 两轮一致才确认（LocalAgreement-2）----
        prev = self._prev_hyp
        k = 0
        while k < len(hyp) and k < len(prev) and _norm(hyp[k][2]) == _norm(prev[k][2]):
            k += 1
        # 高把握词不必等第二轮：模型很有把握（每个 token 都 ≥ FAST_CONFIRM_PROB）、且已经离开窗口
        # 末尾 FAST_CONFIRM_LAG 秒（末尾的词最容易被下一轮改掉）的，接着上面的一致前缀直接确认。
        # 必须"接着前缀"：中间夹一个没把握的词就停，保证黑字永远是从前往后连续确认的。
        while (k < len(hyp) and hyp_p[k] is not None and hyp_p[k] >= FAST_CONFIRM_PROB
               and hyp[k][1] <= window_end_abs - FAST_CONFIRM_LAG):
            k += 1
        # 防卡死：已经说完很久、却还在两轮之间来回改口的词，按本轮结果确认
        while k < len(hyp) and hyp[k][1] < window_end_abs - FORCE_CONFIRM_SEC:
            k += 1
        confirmed = hyp[:k]
        self._prev_hyp = hyp[k:]
        if confirmed:
            self._idle_rounds = 0
            self._pending.extend(confirmed)
            self._committed_tail = (self._committed_tail + [t for _, _, t in confirmed])[-KEEP_COMMITTED:]
            self._committed_end_ms = max(self._committed_end_ms, int(round(confirmed[-1][1] * 1000)))
        if DEBUG:
            _log(f"[调试] 窗口 {window_start_abs:.1f}-{window_end_abs:.1f}s 推理 {time.time() - self._t_round:.2f}s "
                 f"词 {len(words)} 对齐点 {j} 确认到 {floor_sec:.1f}s 本轮新词 {len(hyp)} 上轮 {len(prev)} "
                 f"一致 {k} 待成句 {len(self._pending)} | 本轮：{_join([w for _, _, w in hyp])[:60]} "
                 f"| 上轮：{_join([w for _, _, w in prev])[:60]}")

        # ---- 按句提交：凑成整句的变黑 + 送翻译；老师停下来了就把剩下的也定稿 ----
        quiet = (bool(self._pending) and not self._prev_hyp
                 and window_end_abs - self._pending[-1][1] >= SILENCE_FLUSH_SEC)
        self._emit_sentences(lang, flush_all=quiet)
        # 灰字 = 已确认但还没成句的 + 还没确认的（每轮刷新；黑字先发，灰字后发，界面不会重复）
        self._emit_gray(lang)
        if not confirmed:
            self._bump_idle()

    # ---------- 黑字 / 灰字 ----------

    def _emit_sentences(self, lang: str, flush_all: bool = False) -> None:
        """把 `_pending` 里已经凑成整句的部分发成 live_segment（黑字，会被翻译）。

        断句：句末标点 → 一句；两个词之间停顿 ≥ PAUSE_SPLIT_SEC → 一句；
        攒到 MAX_SENT_WORDS 个词还没断 → 在最后一个逗号处断（没有就直接断），
        保证译文永远是一句一句的、不会再出现四五行的大块。
        """
        p = self._pending
        start = 0
        i = 0
        units = 0.0   # 本句已攒的"等效词数"（中日文按字数折算，见 _units）
        while i < len(p):
            t = p[i][2].rstrip("\"'»”’)）」』")
            units += _units(p[i][2])
            end_here = t.endswith(SENT_END)
            if not end_here and i + 1 < len(p) and p[i + 1][0] - p[i][1] >= PAUSE_SPLIT_SEC:
                end_here = True
            if not end_here and units >= SOFT_SENT_WORDS and t.endswith((",", ":", "，", "：", "、")):
                end_here = True
            if not end_here and units >= MAX_SENT_WORDS:
                for c in range(i, start + 6, -1):     # 逗号前至少留 7 个词，免得断出碎片
                    if p[c][2].endswith((",", ":", "，", "：", "、")):
                        i = c
                        break
                end_here = True
            if end_here:
                self._emit_segment(p[start:i + 1], lang)
                start = i + 1
                units = 0.0
            i += 1
        if flush_all and start < len(p):
            self._emit_segment(p[start:], lang)
            start = len(p)
        self._pending = p[start:]

    def _emit_segment(self, words: list, lang: str) -> None:
        text = _join([w for _, _, w in words]).strip()
        if not text:
            return
        self._emitted += 1
        _out({
            "type": "live_segment",
            "index": self._emitted - 1,
            "start_ms": int(round(words[0][0] * 1000)),
            "end_ms": int(round(words[-1][1] * 1000)),
            "lang": lang or self._last_lang,
            "text": text,
            "live": True,
        })

    def _emit_gray(self, lang: str) -> None:
        gray = self._pending + self._prev_hyp
        self._emit_partial(_join([w for _, _, w in gray]).strip(),
                           int(round(gray[0][0] * 1000)) if gray else self._committed_end_ms,
                           lang or self._last_lang,
                           int(round(gray[-1][1] * 1000)) if gray else self._committed_end_ms)

    def _on_quiet(self, now_abs: float) -> None:
        """这一窗没有可用的新词（安静 / 只有噪声）：老师停下来了 → 灰字整体定稿成黑字。"""
        if self._prev_hyp and now_abs - self._prev_hyp[-1][1] >= SILENCE_FLUSH_SEC:
            # 停下来了：上一轮的识别就是最终结果（不会再有"下一轮"来跟它比对）
            self._pending.extend(self._prev_hyp)
            self._committed_tail = (self._committed_tail + [t for _, _, t in self._prev_hyp])[-KEEP_COMMITTED:]
            self._committed_end_ms = max(self._committed_end_ms, int(round(self._prev_hyp[-1][1] * 1000)))
            self._prev_hyp = []
        if self._pending and not self._prev_hyp and now_abs - self._pending[-1][1] >= SILENCE_FLUSH_SEC:
            self._emit_sentences(self._last_lang, flush_all=True)
            self._emit_gray(self._last_lang)
        self._bump_idle()

    def _speech_spans(self, audio16):
        """本窗里"像人说话"的时间段 [(开始秒, 结束秒)]（相对窗口开头）；VAD 不可用时返回 None（不过滤）。"""
        try:
            from faster_whisper.vad import VadOptions, get_speech_timestamps

            ts = get_speech_timestamps(
                audio16, VadOptions(min_silence_duration_ms=300, speech_pad_ms=100))
            return [(t["start"] / WHISPER_RATE, t["end"] / WHISPER_RATE) for t in ts]
        except Exception as e:  # noqa: BLE001
            if not getattr(self, "_vad_warned", False):
                self._vad_warned = True
                _log(f"人声检测不可用（{type(e).__name__}: {e}），这一路不做噪声过滤")
            return None

    def prepare(self) -> None:
        """开始收音频之前把引擎准备好（生产入口 main() 与离线验证脚本共用这一份）。

        ⚠️ 2026-10-14（用户报"点录音到出字要 30 秒"）：以前**无条件**先加载 CPU 版
        faster-whisper（实测 3–5 秒），等第一窗音频来了才去起 Vulkan —— 两段串行，
        而 Vulkan 能用时 CPU 模型根本用不上。现在 Vulkan 优先：起来了就不预载 CPU 模型
        （回退或"第二语言"判定要用时 load_model() 现加载）。失败抛异常（main 转成 live_error）。
        """
        if LIVE_ENGINE != "faster" and self._ensure_vulkan() is not None:
            return
        self.load_model()

    def close(self) -> None:
        """释放引擎（Vulkan 常驻服务）。被 kill 时由作业对象兜底，见 live_vulkan._bind_to_me。"""
        if self._vulkan is not None:
            self._vulkan.stop()
            self._vulkan = None

    def finish(self) -> None:
        """录音结束：还在灰色里的内容全部定稿（不然最后一句永远到不了课后稿与译文）。"""
        if self._prev_hyp:
            self._pending.extend(self._prev_hyp)
            self._prev_hyp = []
        if self._pending:
            self._emit_sentences(self._last_lang, flush_all=True)
            self._emit_gray(self._last_lang)

    def _emit_partial(self, text: str, start_ms: int, lang: str, end_ms: int | None = None) -> None:
        """把灰字（还没成句 / 还没确认的部分）发给界面（只显示，不提交、不翻译）。

        为什么需要：确认要等两轮一致、成句要等句末，模型一轮也要约 1 秒，
        所以**确定的**那一行天然要滞后几秒。用户看到的"卡顿"很大一部分来自这里。
        把未定稿的尾巴也发出去（界面用灰字显示），感知延迟就降到"一轮的时间"。
        """
        if text == self._last_partial:
            return
        self._last_partial = text
        _out({
            "type": "live_partial",
            "start_ms": start_ms,
            # 灰字最后一个词说完的时刻：衡量"最新的话多久出现在屏幕上"用它
            # （start_ms 是这句开头，整句成形期间一直不变，拿它算延迟会随句子变长而虚高）
            "end_ms": end_ms if end_ms is not None else start_ms,
            "text": text,
            "lang": lang,
            "live": True,
        })

    def _bump_idle(self):
        self._idle_rounds += 1
        if self._idle_rounds in (10, 40, 120):
            _log(
                f"暂无新内容（连续 {self._idle_rounds} 轮）："
                f"已提交到 {self._committed_end_ms / 1000:.1f}s"
            )


def main() -> int:
    model_dir = os.environ.get("TN_LIVE_MODELS_DIR") or ""
    if not model_dir:
        _out({"type": "live_error", "message": "缺少 TN_LIVE_MODELS_DIR"})
        return 2
    rate = int(os.environ.get("TN_LIVE_RATE") or 44100)
    channels = int(os.environ.get("TN_LIVE_CHANNELS") or 1)

    tr = LiveTranscriber(model_dir, rate, channels)

    # 先把引擎准备好，再告诉父进程"可以喂音频了"
    try:
        tr.prepare()
    except Exception as e:  # noqa: BLE001
        _out({"type": "live_error", "message": f"模型加载失败：{e}"})
        return 3

    _out({"type": "live_ready", "model": LIVE_MODEL, "rate": rate})
    _log("就绪，开始接收音频")

    def reader():
        """从 stdin 读原始 PCM。父进程关闭 stdin 时退出。"""
        stdin = sys.stdin.buffer
        while True:
            chunk = stdin.read(1 << 16)
            if not chunk:
                break
            tr.feed(chunk)
        tr._stop.set()

    threading.Thread(target=reader, daemon=True).start()

    # 主循环只做推理（这里是本进程的"主线程"，不承担任何协议读取职责）
    #
    # 轮询间隔**保持 0.2s**（审计时试过 0.05s，量下来不划算，已改回）：
    # 一轮什么时候跑，其实由 `run_once` 里的 `behind`（缓冲又多了 0.5 秒没看过的音频）
    # 主导，而不是这个 sleep —— 加快轮询最多让出发早 0.15 秒，
    # 代价却是每轮都要重采样的那 3 秒上文（实测 22ms）跑得更勤。
    # 想动实时延迟，该动的是 STEP_SEC / behind 的阈值（那是另一个话题，
    # D9 已用真实课堂音频定过案）。
    while not tr._stop.is_set():
        try:
            tr.run_once()
        except Exception as e:  # noqa: BLE001
            _log(f"转写异常（跳过）：{e}")
        time.sleep(0.2)

    # 录音结束：最后那句还在灰色里 → 定稿（父进程关 stdin 后还会读完我们的输出）
    try:
        tr.finish()
    except Exception as e:  # noqa: BLE001
        _log(f"收尾定稿失败（跳过）：{e}")
    tr.close()   # 正常退出时主动关；被 kill 时由作业对象兜底（见 live_vulkan._bind_to_me）
    _log("音频结束，退出")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
