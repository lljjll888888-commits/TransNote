"""识别语言的选择策略（实时字幕与事后精校**共用**这一份）。

为什么单独一个模块：语言选择是这个项目里"准确率影响最大、也最容易做错"的一段逻辑，
实时字幕（`live_transcribe.py`）与精校（`asr_worker.handle_transcribe`）必须用同一套规则，
否则同一个语言设置在两处表现不一致，用户根本没法判断该怪谁。

背景（用户 2026-09 连续两次报的问题）
------------------------------------
1. 一节意大利语课，实时字幕里混进英语/西班牙语/阿拉伯语 —— 因为每轮都传
   `language=None`，**每个几秒的窗口重新猜一次语言**。实测同一个 6 秒窗口：
   `en 0.51 / ko 0.10 / it 0.0095` —— 意大利语被猜成英语，而 `it` 连前 10 都进不去。
2. 用户随即提出：**语言课本来就是两种语言混着讲**（英语课老师会用学生的母语解释），
   钉死一种语言会把另一半说成外语腔调。

所以策略是：
* **只允许用户声明的语言**（主语言 + 可选的第二语言）—— 罗马尼亚语/日语那种误判
  直接被排除在外，这是"不再出现阿拉伯语碎片"的根本保证；
* **默认用主语言**。只有第二语言**明显压过**主语言时才切过去 —— 因为实测
  "判错"也能拿到 0.5 左右的分数（意语窗口给 en 0.51、罗语 0.53），
  门槛必须高，否则语言课之外的所有课都会被误切；
* 门槛可调（`TN_ASR_SWITCH_MIN` / `TN_ASR_SWITCH_RATIO`），因为"多高才算明显"
  跟课程、口音、麦克风都有关系，写死一个数不负责任。
"""

import os

#: 切到第二语言所需的最低置信度。低于它就继续用主语言。
SWITCH_MIN = float(os.environ.get("TN_ASR_SWITCH_MIN", "0.7"))
#: 第二语言还要至少是主语言的这个倍数，才算"明显压过"
SWITCH_RATIO = float(os.environ.get("TN_ASR_SWITCH_RATIO", "1.5"))


def _probs(detected):
    """把 detect_language 的返回值归一化成 {lang: prob}。

    faster-whisper 的 `detect_language()` 是个生成器，依次产出
    `(最佳语言, 它的概率, [(语言, 概率), ...])`；但不同版本/不同调用方式
    可能只给其中的一部分，所以这里三种形状都认。
    """
    if detected is None:
        return {}
    if isinstance(detected, dict):
        return {k: float(v) for k, v in detected.items()}
    if isinstance(detected, (list, tuple)):
        items = list(detected)
        # 形状一：[(lang, prob), ...]
        if items and isinstance(items[0], (list, tuple)) and len(items[0]) == 2:
            return {str(k): float(v) for k, v in items}
        # 形状二：(best, prob, all_pairs)
        if len(items) >= 3 and isinstance(items[2], (list, tuple)):
            return {str(k): float(v) for k, v in items[2]}
        # 形状三：(best, prob)
        if len(items) >= 2 and isinstance(items[0], str):
            return {items[0]: float(items[1])}
    return {}


def pick_language(detect, audio, primary, secondary=None):
    """决定这一块音频该用哪种语言识别。

    参数
    ----
    detect   : 可调用，`detect(audio) -> 概率信息`（由调用方绑定到具体模型，
               便于单测时换成桩）
    audio    : 这一块的音频（float32, 16kHz）
    primary  : 主语言（"auto" 表示让模型自己定，见下）
    secondary: 第二语言，可为 None

    返回 `(language, 说明)`；language 为 None 表示"不指定，让模型自己判断"。
    """
    if not primary or primary == "auto":
        # 主语言是"自动"时不做受限判定：没有可信的集合可限制。
        # （实时字幕那边另有"锁定首次判定"的机制，见 live_transcribe）
        return None, "自动"
    if not secondary or secondary == primary:
        return primary, f"主语言 {primary}"

    try:
        p = _probs(detect(audio))
    except Exception as e:  # noqa: BLE001
        return primary, f"判定失败({e.__class__.__name__})，用主语言 {primary}"

    pm = p.get(primary, 0.0)
    ps = p.get(secondary, 0.0)
    if ps >= SWITCH_MIN and ps > pm * SWITCH_RATIO:
        return secondary, f"第二语言 {secondary} 明显占优（{ps:.2f} vs 主 {pm:.2f}）"
    return primary, f"主语言 {primary}（{pm:.2f} vs 次 {ps:.2f}）"

