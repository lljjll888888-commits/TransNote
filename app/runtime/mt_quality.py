# -*- coding: utf-8 -*-
"""译文质量闸门：识别"退化输出"，并给出能修住它的解码参数。

问题（用户 2026-09-25 截图）
--------------------------
一句没说完整的意大利语课堂原话（真实课堂内容，原句不写在这里）：

    译文  字母字母字母字母字母字母字母字母字母字母字母字母字母字母…

**不是模型不支持中文**，是解码掉进了复读循环。实测（`scripts/probe_translate_quality.py`
在这台机器上用同一个模型跑）：

| 解码参数 | 同一句的输出 |
|---|---|
| 实时路径现状（beam=1 贪心） | 复读「字母」×85（169 字，耗时 **6.0 秒**） |
| 批量路径现状（beam=3） | 复读「字母」×23（46 字，1.9 秒） |
| beam=5 | **照样复读**（46 字） |
| beam=3 + `no_repeat_ngram_size=3` | 字母是什么意思? ✅ |
| beam=5 + `no_repeat_ngram_size=3` | 我的意思是,字母大小的文字变成了写作 ✅ |

结论：**光加 beam 治不了**，必须禁用重复 n-gram（`no_repeat_ngram_size=3`）。
顺带还更快 —— 复读那几次之所以要 6 秒，正是因为它在一直生成到长上限。

为什么单开一个模块
------------------
实时（`live_translate.py`）和批量（`asr_worker.py`）两条路径都要用同一套判据和参数，
分开写必然慢慢跑偏（这个项目里"两处各写一份然后不一致"已经出现过）。

判据说明：**只看形状，不看语义** —— 我们不评翻译好坏，只拦"同一小段无限重复"
（「字母字母字母…」「，，，，」「哈哈哈哈」）这种一眼假的输出。
误判风险很低：正常中文句子里同一个 2 字片段重复 4 次以上极罕见。

两版判据踩过的坑（都写在这里，别再犯）：
  1. 只看"不同字符数" → 把 188 字的**意大利语长句**判成退化（拉丁字母一共二十几个）；
     修法：加一条"最常见字占比 ≥35%"。
  2. 对 4 个字的短串做循环节判断 → 「等等等等」（eccetera eccetera 的正确译法）
     被判成退化并"修"成了别的意思，比原来更糟；修法：少于 8 字不判循环节。
"""
import re
from collections import Counter

#: 去标点/空白后再判形状（「，，，」主要是标点重复）
_PUNCT = re.compile(r"[\s,，。.、;；:：!！?？…\-—\"'“”‘’()（）\[\]【】]+")

#: 判为"重复单元"的最大长度（汉字 1~4 字，或 1~3 个词的组合）
_MAX_UNIT = 8
#: 至少要重复这么多次才算退化
_MIN_REPEAT = 4


def is_degenerate(text: str):
    """返回 (是否退化, 原因)。

    两类判据：
      1. **字符种类太少**：长度 ≥12 而不同字符 ≤ max(4, 长度/8)，
         **并且出现最多的那个字占了 35% 以上**（例如「字母字母…」「这是个小小小小…」）；
      2. **最短循环节重复 ≥4 次**，例如「哈哈哈哈」「好的好的好的好的」。

    ⚠️ 第 1 条为什么必须加"最常见字占比"：
    第一版只看"不同字符数"，结果把**长意大利语句子**判成了退化 ——
    拉丁字母一共就那么二十几个，188 字的句子只有 23 种字符，正好踩线。
    教训：判据要抓"复读"这个**形状**，不能只看字符种数；中文目标语言下
    复读的特征是"某个字占了一大半"。
    """
    s = (text or "").strip()
    if not s:
        return False, ""
    core = _PUNCT.sub("", s)
    if len(core) >= 12:
        uniq = len(set(core))
        top = Counter(core).most_common(1)[0][1]
        if uniq <= max(4, len(core) // 8) and top >= len(core) * 0.35:
            return True, f"只有 {uniq} 种字符、最常见的一个占 {top * 100 // len(core)}%"
    # 全标点或几乎是标点（模型有时只吐逗号）
    if len(s) >= 12 and len(core) <= max(1, len(s) // 10):
        return True, "几乎全是标点"
    body = core if len(core) >= 8 else s
    n = len(body)
    # ⚠️ 少于 8 个字**不做**循环节判断：实测「等等等等」（4 字，eccetera eccetera
    # 的正确译法）会被判成退化，然后被"修"成别的意思 —— 比原来更糟。
    if n < 8:
        return False, ""
    for unit_len in range(1, min(_MAX_UNIT, n // _MIN_REPEAT) + 1):
        unit = body[:unit_len]
        reps = n // unit_len
        if reps >= _MIN_REPEAT and unit * reps == body[: unit_len * reps]:
            return True, f"「{unit}」重复 {reps} 次"
    return False, ""


def looks_like_source_loop(text: str):
    """源文自己是不是"复读"（ASR 幻觉回路 / 老师真的在重复）。

    与 `is_degenerate` 的区别：这里判**输入**，阈值可以松一点 ——
    因为用途只是"别把忠实翻译当成模型坏了"（宁可放过，不要误修）：
      · 同一循环节重复 ≥4 次；或
      · 一个 ≥4 字的片段原样重复 ≥2 次（例如 "eccetera eccetera"、"no no no"）。
    返回 (是否, 原因)。
    """
    bad, why = is_degenerate(text)
    if bad:
        return True, why
    core = _PUNCT.sub("", text or "")
    n = len(core)
    if n >= 12:
        for unit_len in range(4, min(12, n // 2) + 1):
            unit = core[:unit_len]
            if unit * 2 == core[: unit_len * 2] and core == unit * (n // unit_len):
                return True, f"「{unit}」重复 {n // unit_len} 次"
    return False, ""


# ---------------------------------------------------------------------------
# "没坏但可疑"的信号（用于挑出还值得再看一眼的译文）
# ---------------------------------------------------------------------------
_CJK = re.compile(r"[\u4e00-\u9fff]")


def cjk_len(text: str) -> int:
    return len(_CJK.findall(text or ""))


def weak_signals(src: str, zh: str):
    """译文"不像坏透、但明显不对味"的信号，返回原因列表（空=没有可疑）。

    与 `is_degenerate` 的分工：退化是**一眼假**（复读），这里管的是
    "译文过短/过长/没有中文/轻微复读"这些**还需要看一眼**的情况 ——
    用户 2026-09 要求"只重译碎片/长句那些"，就得先把它们挑出来。
    注意：这些信号只用来**挑候选**，改不改还要过"保守替换闸门"
    （新译文不能比旧的更长太多），否则会出现"修一句坏一句"。
    """
    out = []
    s = (src or "").strip()
    z = (zh or "").strip()
    if not z:
        return ["空译文"]
    zl, sl = cjk_len(z), len(s)
    if zl == 0:
        out.append("译文里没有中文")
    elif sl >= 25 and zl <= max(4, int(sl * 0.12)):
        out.append(f"译文过短（{zl} 个汉字 / 原文 {sl} 字符）")
    core = _PUNCT.sub("", z)
    n = len(core)
    if zl >= 10 and sl >= 20 and zl > sl * 1.6:
        out.append(f"译文过长（{zl} 个汉字 / 原文 {sl} 字符）")
    # 亚阈值复读：同一个 2~4 字片段连续出现 3 次（还没到"退化"但已经不对味）
    for u in (2, 3, 4):
        if n >= u * 3:
            for i in range(0, n - u * 3 + 1):
                if core[i : i + u] * 3 == core[i : i + u * 3]:
                    out.append(f"轻微复读「{core[i : i + u]}」")
                    return out
    return out


# ---------------------------------------------------------------------------
# 解码参数
# ---------------------------------------------------------------------------
#: 修住复读的**必需项**：禁止同一个 3-gram 出现两次
NO_REPEAT = 3

#: 实时路径：宁可快。beam=3 + 禁复读；实测正常句子 0.3~0.9 秒（2 线程）
LIVE_OPTS = dict(beam_size=3, no_repeat_ngram_size=NO_REPEAT, max_batch_size=1)

#: 批量（整篇）路径：慢一点没关系，beam=5 更顺
BATCH_OPTS = dict(beam_size=5, no_repeat_ngram_size=NO_REPEAT, max_batch_size=16)

#: 重试用的"更狠"参数：轻微复读惩罚（1.15 —— 实测 1.2 以上会把正常内容也砍掉）
RETRY_OPTS = dict(beam_size=1, no_repeat_ngram_size=2, repetition_penalty=1.15)


def max_decoding_length(n_src_tokens: int) -> int:
    """给解码长度一个上限：输入越长允许越长，但有天花板。

    为什么要有：万一还是掉进某种复读（判据没覆盖的形状），
    上限能保证它最多跑这么久，而不是像实测那样生成 169 个字、卡 6 秒。
    中文比意大利语用的 token 少，1.6 倍已经宽松。
    """
    return max(24, min(320, int(n_src_tokens * 1.6) + 16))


#: 按逗号/分号切开（长句兜底用）
_CLAUSE = re.compile(r"[,;:，；：]")


def translate_with_fallback(call, text, primary=None, retry=None):
    """三层兜底，返回第一个"不退化且有内容"的译文；全都不行返回 ""。

    `call(text, opts) -> str`：由调用方提供的解码函数（实时/批量各自的参数与环境不同）。

    三层依次是：
      1. 主参数（禁重复 3-gram）—— 绝大多数情况第一层就好了；
      2. 更狠的参数（beam=1 + 禁重复 2-gram + 轻微复读惩罚）；
      3. **按逗号切成分句分别翻译再拼起来** —— 治"长句整体翻就复读"。
         实测有两句 188/229 字的长句，前两层都复读，切成 5~6 个分句后每句都正常。
    三层都坏才返回空串（调用方据此"不写坏数据"）。
    """
    primary = primary or BATCH_OPTS
    retry = retry or RETRY_OPTS
    for opts in (primary, retry):
        out = (call(text, opts) or "").strip()
        if out and not is_degenerate(out)[0]:
            return out

    clauses = [c.strip() for c in _CLAUSE.split(text or "") if len(c.strip()) >= 2]
    if len(clauses) > 1:
        parts = []
        for c in clauses:
            got = ""
            for opts in (primary, retry):
                got = (call(c, opts) or "").strip()
                if got and not is_degenerate(got)[0]:
                    break
                got = ""
            parts.append(got)
        joined = "，".join(p for p in parts if p)
        if joined and not is_degenerate(joined)[0]:
            return joined
    return ""
