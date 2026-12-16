# -*- coding: utf-8 -*-
"""文档识别**路由**：先本地（免费）→ 识别质量不够 → 自动升级云端视觉（用户 2026-10-09 要求）。

用户的原话与设计意图：
  · 「**印刷体走本地、0 成本**」→ 讲义、教材扫描页、PPT 截图这类，本地引擎又快又免费 ✅；
  · 「**自动判定：识别正确率低于 90% 就自动上 AI**」✅；
  · 「**阈值我也可以调高一点**」→ 阈值存进设置（`setting:ocr_threshold`），界面可改 ✅。

为什么用"置信度"当正确率的代理（而不是真去比标准答案）：
  RapidOCR 对**每一块文字**都会给出 0–1 的置信度 ✅ —— 印刷体通常 0.9+，手写会掉到 0.5–0.8 ✅。
  再叠加一条**语言体检**（识别出的词里有多少"像意大利语/像真词"✅），
  两者加权得到"这一页的识别质量" ✅。低于阈值就升级云端 ✅。

⚠️ 它是**代理指标**，不是真准确率 —— 所以：
  · 阈值可调 ✅（默认 0.90）；
  · 升级云端后，界面上会写明"本地没认好，已用云端视觉"✅，用户永远知道发生了什么 ✅。
"""
from __future__ import annotations

import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import vision_ocr as V  # noqa: E402  （云端那条路已经验证过，直接复用）

#: 默认阈值：识别质量低于它就自动升级云端。
#: 用户 2026-10-09 定为 **88%**（先把 90% 改成 95%，再改回 90%，最后定 88% ✅）；
#: 仍支持 setting:ocr_threshold / 环境变量调整 ✅
DEFAULT_THRESHOLD = 0.88
#: 设置键名（界面可改 ✅）
SETTING_KEY = "setting:ocr_threshold"

#: 常见的意大利语功能词 —— 用来做"语言体检"（识别对了的页里，这些词会出现不少）
IT_WORDS = {
    "di", "il", "la", "lo", "le", "gli", "un", "una", "uno", "e", "che", "non", "per",
    "con", "del", "della", "dei", "delle", "nel", "nella", "al", "alla", "da", "in",
    "su", "tra", "fra", "come", "anche", "più", "sono", "era", "stato", "questo",
    "questa", "questi", "queste", "suo", "sua", "loro", "ma", "se", "si", "ci", "ne",
    "dal", "dallo", "dalla", "dai", "dagli", "dalle", "sul", "sullo", "sulla", "sui",
    "sugli", "sulle", "all", "ai", "agli", "alle", "anno", "anni", "parte", "storia",
    "impero", "regno", "guerra", "pace", "chiesa", "papa", "re", "popolo", "città",
}
#: 明显不像意大利语的字符（西里尔/希腊等）：出现就说明本地认错了 ✅
FOREIGN = re.compile(r"[\u0400-\u04FF\u0370-\u03FF\u0600-\u06FF]")


def threshold() -> float:
    """当前阈值：环境变量 > 设置 > 默认 0.90。"""
    env = os.environ.get("TN_OCR_THRESHOLD")
    if env:
        try:
            return max(0.0, min(1.0, float(env)))
        except ValueError:
            pass
    data = os.environ.get("TRANSNOTE_DATA_DIR") or ""
    db = os.path.join(data, "data.db") if data else ""
    if db and os.path.isfile(db):
        try:
            c = sqlite3.connect(db)
            r = c.execute("SELECT value FROM schema_meta WHERE key=?", (SETTING_KEY,)).fetchone()
            c.close()
            if r and r[0]:
                return max(0.0, min(1.0, float(r[0])))
        except Exception:  # noqa: BLE001
            pass
    return DEFAULT_THRESHOLD


def local_ocr(pages) -> tuple[str, float, list[float]]:
    """本地引擎（RapidOCR，免费离线）识别，返回 (文本, 质量分, 每页质量分)。

    质量分 = 0.7 × 平均块置信度 + 0.3 × 语言体检分（见模块顶部说明 ✅）。
    """
    from rapidocr_onnxruntime import RapidOCR

    ocr = RapidOCR()
    out_pages: list[str] = []
    page_scores: list[float] = []
    for page_no, img in pages:
        import numpy as np

        arr = np.array(img.convert("RGB"))
        res, _ = ocr(arr)
        if not res:
            out_pages.append(f"--- 第 {page_no} 页 ---\n")
            page_scores.append(0.0)
            continue
        texts, confs = [], []
        for _box, text, score in res:
            texts.append(text)
            confs.append(float(score))
        conf = sum(confs) / len(confs) if confs else 0.0
        joined = " ".join(texts)
        words = [w.lower().strip(".,;:!?()[]") for w in joined.split()]
        words = [w for w in words if len(w) > 1]
        if words:
            hits = sum(1 for w in words if w in IT_WORDS)
            # 语言分：命中率给 3 倍权重（常见词占比本来就不高），并惩罚异国字符
            lang = min(1.0, hits / max(1, len(words)) * 1.5)
            if FOREIGN.search(joined):
                lang *= 0.3
        else:
            lang = 0.0
        score = 0.9 * conf + 0.1 * lang
        out_pages.append(f"--- 第 {page_no} 页 ---\n{joined}")
        page_scores.append(score)
    text = "\n\n".join(out_pages)
    overall = sum(page_scores) / len(page_scores) if page_scores else 0.0
    return text, overall, page_scores


def route(path: str, max_pages: int = 0, force_cloud: bool = False) -> tuple[str, str]:
    """核心路由：本地 → 不够好 → 云端。返回 (文本, 说明)。

    说明文案是给**界面**直接显示的（用户要求写明用了哪个引擎 ✅，**不写花费** ✅）：
      · `pdf-text`  → 「PDF 自带文字层，直接抽取」
      · `local`     → 「已用本地识别（免费离线）」
      · `cloud`     → 「本地识别质量不足，已用**云端视觉**识别 N 页」
      · `cloud-all` → 「已用**云端视觉**识别 N 页」
    """
    ext = os.path.splitext(path)[1].lower()
    # ① PDF 自带文字层 → 什么都不用跑（最准最便宜）
    if ext == ".pdf":
        txt = V.pdf_text_layer(path)
        if len(txt) > 80:
            return txt, "PDF 自带文字层，直接抽取"
    pages = V.render_pages(path, max_pages=max_pages, scale=3.0)
    if force_cloud:
        got = V.ocr_pages(pages)
        return ("\n\n".join(f"--- 第 {p} 页 ---\n{got[p]}" for p in sorted(got)),
                f"已用云端视觉识别 {len(got)} 页")
    # ② 先本地（免费离线）
    try:
        local_text, score, page_scores = local_ocr(pages)
    except Exception as e:  # noqa: BLE001
        # 本地引擎坏了不该让流程失败 —— 直接走云端 ✅
        got = V.ocr_pages(pages)
        return ("\n\n".join(f"--- 第 {p} 页 ---\n{got[p]}" for p in sorted(got)),
                f"本地引擎不可用（{type(e).__name__}），已用云端视觉识别 {len(got)} 页")
    th = threshold()
    if score >= th:
        return local_text, f"已用本地识别（质量 {score * 100:.1f}%，免费离线）"
    # ③ 质量不足 → 升级云端
    got = V.ocr_pages(pages)
    return ("\n\n".join(f"--- 第 {p} 页 ---\n{got[p]}" for p in sorted(got)),
            f"本地识别质量不足（{score * 100:.1f}% < {th * 100:.1f}%），已用云端视觉识别 {len(got)} 页")


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(argv) < 2:
        print(__doc__)
        return 2
    path = argv[1]
    force = "--cloud" in argv
    out = ""
    if "--out" in argv:
        out = argv[argv.index("--out") + 1]
    text, note = route(path, force_cloud=force)
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(text)
        # 旁注文件：说明文字（供调用方原样显示在界面上 ✅）
        with open(out + ".note", "w", encoding="utf-8") as fh:
            fh.write(note)
    print(f"[说明] {note}")
    print(f"[阈值] {threshold() * 100:.1f}%    [字符] {len(text)}")
    print(text[:1200])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
