"""验证「导出复习文档」的渲染器（Markdown / DOCX / PDF）三种格式都真的对。

为什么值得单独测：导出是"交付物"——用户会把它打印出来带去自习室。
三种格式各自都可能悄悄坏掉：
  * markdown 的表格被竖线撑破；
  * docx 里中文没设 eastAsia 字体 → Word 打开是乱字体；纸张是美国 Letter → 打印店没法直接出（用户要 A4）；
  * pdf 最危险：**中文可能变成方块或不可选中**（假 PDF 的经典症状），
    所以这里用 pypdf 把文字**抽回来比对** —— 抽得出来才说明是真文字；
  * pdf 断行：逗号跑到行首、左括号留在行尾、外语单词被劈开（2026-10-25 用户导出的文件里都出现过）。

2026-10-25 起导出一次只导一类、模型是一串和界面阅读版式对应的元素（见 export.rs::doc_elems），
这里每种元素都喂一个。不依赖 Rust / 网络 / 真实 API：直接喂一份文档模型 JSON。

用法：
  runtime\\venv\\Scripts\\python.exe scripts\\verify_export.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # app\
PY = sys.executable
EXPORT = os.path.join(ROOT, "runtime", "export_doc.py")
FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)
    return cond


# 每种元素各一个，且刻意放几个容易出问题的字符（竖线、中外混排、连续标点）
MODEL = {
    "title": "文件分析 2026-09-24 18:34 - 精讲",
    "eyebrow": "精讲",
    "meta": "录音：文件分析 2026-09-24 18:34 · 导出时间 2026-09-24 23:40 · 模型 deepseek-flash · 依据 精校转写稿",
    "elems": [
        {"t": "title", "text": "加洛林帝国的行政控制", "sub": "从伯爵领讲到巡查使", "big": True},
        {"t": "card", "label": "导读", "text": "本节课讲加洛林帝国的行政结构，重点在伯爵领与巡查使。"},
        {"t": "toc", "items": ["伯爵领", "巡查使"]},
        {"t": "h", "no": "01", "text": "伯爵领", "count": ""},
        {"t": "p", "text": "核心问题：Carlo Magno（查理曼）为什么把帝国划分为 contee（伯爵领），而不是直接派人管理？"},
        {"t": "callout", "tone": "key", "label": "复习定位", "text": "教材第 31 页", "items": [{"title": "考点", "text": "考试会考伯爵领的职权"}]},
        {"t": "table", "label": "两种态度", "headers": ["对比项", "初始反应", "后来的态度"],
         "rows": [["对改革", "抵触", "接受"], ["管道符", "含 | 竖线", "正常"]], "note": "表格说明"},
        {"t": "steps", "items": [{"title": "划分", "text": "将帝国划分为伯爵领。"}, {"title": "", "text": "任命伯爵并授予职权。"}]},
        {"t": "timeline", "items": [{"time": "800", "title": "加冕", "text": "帝国成立"}]},
        {"t": "h", "no": "02", "text": "巡查使", "count": ""},
        {"t": "callout", "tone": "warn", "label": "注意", "text": "巡查使是中央控制的关键", "items": []},
        {"t": "bullets", "items": [{"title": "missi dominici", "text": "负责巡查"}]},
        {"t": "code", "label": "公式", "text": "伯爵领 = 伯爵 + 辖区", "note": "示意"},
        {"t": "h", "no": "", "text": "核心概念", "count": ""},
        {"t": "cards", "items": [{"term": "comes", "def": "伯爵", "example": "conte di Parigi"}]},
        {"t": "h", "no": "", "text": "思考题", "count": ""},
        {"t": "questions", "items": [{"q": "为什么需要巡查使？", "hint": "想想信息传递", "answer": "为了监督伯爵"}]},
        {"t": "h", "no": "", "text": "回顾要点", "count": ""},
        {"t": "points", "items": [{"title": "伯爵领", "text": "行政单位"}, {"title": "", "text": "要点：巡查使监督伯爵"}]},
        {"t": "chapters", "items": [{"time": "00:03", "title": "加洛林帝国的行政控制流程", "note": "从伯爵领讲起"}]},
        {"t": "glossary", "items": [{"term": "forza di gravità", "zh": "重力", "note": "课上给的解释"}]},
        {"t": "kp", "items": [{"name": "伯爵领", "note": "行政单位", "level": "重点"}, {"name": "巡查使", "note": "", "level": "易错"}]},
        {"t": "qa", "items": [{"point": "Il conte governa la contea.", "explain": "伯爵管理伯爵领。"}]},
    ],
}

MUST_HAVE = [
    "加洛林帝国的行政控制", "从伯爵领讲到巡查使", "导读", "本讲结构", "复习定位", "考试会考伯爵领的职权",
    "抵触", "将帝国划分为伯爵领", "帝国成立", "巡查使是中央控制的关键", "负责巡查", "conte di Parigi",
    "为了监督伯爵", "行政单位", "加洛林帝国的行政控制流程", "forza di gravità", "重力", "Il conte governa la contea",
    "伯爵管理伯爵领",
]


def run(format_, model_path, out_path):
    p = subprocess.run(
        [PY, EXPORT, "--model", model_path, "--out", out_path, "--format", format_],
        capture_output=True, timeout=180,
    )
    out = p.stdout.decode("utf-8", "replace").strip()
    err = p.stderr.decode("utf-8", "replace").strip()
    last = out.splitlines()[-1] if out else ""
    try:
        res = json.loads(last)
    except Exception:
        res = {"ok": False, "error": f"没有返回 JSON（rc={p.returncode}）：{out[-200:]} {err[-200:]}"}
    return res


def line_breaking():
    """PDF 断行禁则：直接用渲染器装的断行规则排同一段中外混排的话，扫一遍宽度"""
    sys.path.insert(0, os.path.join(ROOT, "runtime"))
    import export_doc
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph

    _, path, idx = export_doc.find_cjk_font()
    pdfmetrics.registerFont(TTFont("CJKT", path, **({} if idx is None else {"subfontIndex": idx})))
    export_doc.install_cn_line_breaking()
    texts = [
        "示例段落“La storia della stampa（印刷术的历史）”并不只讲Magonza，还讲Venezia（威尼斯）并最终讲到Manuzio（马努齐奥）。不过Magonza在这个段落里是一个“例外”：它不属于Italia rinascimentale（文艺复兴时期的意大利）的城市。",
        "《Orlando Furioso》初版于1516年；书商带着样书traveling到欧洲各地，其中就包括Ferrara。carattere corsivo和libro tascabile（可以随身带的小开本书）诞生于意大利北部，使用lingua d'uso（日常语言）。",
    ]
    words = set(re.findall(r"[A-Za-z']+", "".join(texts)))
    joins = bad_start = bad_end = split = 0
    for markup in (False, True):  # 纯文字段落和带粗体的段落走 reportlab 两条不同的断行路
        for t in texts:
            src = f"<b>说明：</b>{t}" if markup else t
            for w in range(130, 480, 7):
                p = Paragraph(src, ParagraphStyle("x", fontName="CJKT", fontSize=12, leading=19, wordWrap="CJK"))
                p.wrap(w, 5000)
                ls = ["".join(x if isinstance(x, str) else x.text for x in (ln.words if hasattr(ln, "words") else ln[1]))
                      for ln in p.blPara.lines]
                for a, b in zip(ls, ls[1:]):
                    joins += 1
                    bad_start += b.lstrip()[:1] in export_doc.CN_CANNOT_START
                    bad_end += a.rstrip()[-1:] in export_doc.CN_CANNOT_END
                    m1, m2 = re.search(r"[A-Za-z']+$", a), re.match(r"^[A-Za-z']+", b)
                    split += bool(m1 and m2 and (m1.group() + m2.group()) in words)
    check(joins > 500, f"扫了 {joins} 次换行")
    check(bad_start == 0, f"没有以收尾标点开头的行（，。；：）》”…）：{bad_start}")
    check(bad_end == 0, f"没有以开头标点结尾的行（（《“…）：{bad_end}")
    check(split == 0, f"外语单词没被劈开：{split}")


def main():
    tmp = tempfile.mkdtemp(prefix="tn-export-")
    model_path = os.path.join(tmp, "model.json")
    with open(model_path, "w", encoding="utf-8") as f:
        json.dump(MODEL, f, ensure_ascii=False)

    # ---- md ----
    print("== Markdown ==")
    md = os.path.join(tmp, "out.md")
    r = run("md", model_path, md)
    check(r.get("ok"), f"导出成功（{r.get('error','')}）")
    if r.get("ok"):
        text = open(md, encoding="utf-8").read()
        miss = [s for s in MUST_HAVE if s not in text]
        check(not miss, f"每种元素的内容都在 {miss}")
        check(text.count("\n# ") + text.startswith("# ") == 1, "只有一个一级标题（讲义标题）")
        h2 = [ln for ln in text.splitlines() if ln.startswith("## ")]
        check(len(h2) == sum(1 for e in MODEL["elems"] if e["t"] == "h"), f"每个小节一个二级标题（{len(h2)} 个）")
        check("## 01 伯爵领" in text, "小节标题带 01 编号")
        check("> **★ 复习定位**" in text and "> **！ 注意**" in text, "提示框是引用块 + 语气图标 + 粗体标签")
        check("**核心问题：** Carlo Magno" in text, "句首小标题加粗（同界面）")
        check("\\|" in text, "单元格里的竖线被转义（否则表格会被撑破）")

    # ---- docx ----
    print("\n== DOCX ==")
    docx_path = os.path.join(tmp, "out.docx")
    r = run("docx", model_path, docx_path)
    check(r.get("ok"), f"导出成功（{r.get('error','')}）")
    if r.get("ok"):
        import docx
        import docx.oxml.ns as ns

        d = docx.Document(docx_path)
        joined = "\n".join(p.text for p in d.paragraphs) + "\n" + "\n".join(
            c.text for t in d.tables for row in t.rows for c in row.cells)
        miss = [s for s in MUST_HAVE if s not in joined]
        check(not miss, f"每种元素的内容都在 Word 里 {miss}")
        sec = d.sections[0]
        check(abs(sec.page_width.mm - 210) < 1 and abs(sec.page_height.mm - 297) < 1,
              f"纸张 A4（{sec.page_width.mm:.0f}×{sec.page_height.mm:.0f}mm）")
        rpr = d.styles["Normal"].element.get_or_add_rPr()
        rf = rpr.find(ns.qn("w:rFonts"))
        check(rf is not None and rf.get(ns.qn("w:eastAsia")), "正文字体设了 eastAsia（Word 里不会乱字体）")
        lang = rpr.find(ns.qn("w:lang"))
        check(lang is not None and lang.get(ns.qn("w:eastAsia")) == "zh-CN", "东亚语言是简体中文（Word 才会套中文禁则）")
        ls = d.styles["Normal"].paragraph_format.line_spacing
        check(hasattr(ls, "pt") and abs(ls.pt - 16 * 0.75 * 1.6) < 0.1, f"正文固定行距 16px×1.6（{getattr(ls, 'pt', ls)}pt）")
        check(len(d.tables) >= 5, f"卡片 / 提示框 / 表格都在（{len(d.tables)} 张表）")

    # ---- pdf ----
    print("\n== PDF ==")
    pdf_path = os.path.join(tmp, "out.pdf")
    r = run("pdf", model_path, pdf_path)
    check(r.get("ok"), f"导出成功（{r.get('error','')}）")
    if r.get("ok"):
        import pypdf

        reader = pypdf.PdfReader(pdf_path)
        txt = "\n".join((p.extract_text() or "") for p in reader.pages)
        flat = "".join(txt.split())
        miss = [s for s in MUST_HAVE if "".join(s.split()) not in flat]
        check(not miss, f"每种元素的内容都能从 PDF 里抽出来（不是图片版假 PDF）{miss}")
        check("第1页" in flat, "有页码")
        box = reader.pages[0].mediabox
        check(abs(float(box.width) - 595.3) < 1 and abs(float(box.height) - 841.9) < 1,
              f"纸张 A4（{float(box.width):.0f}×{float(box.height):.0f}pt）")
        size = os.path.getsize(pdf_path)
        check(size < 2 * 1024 * 1024, f"体积合理（{size // 1024} KB，字体做了子集化）")

    print("\n== PDF 中文断行禁则 ==")
    line_breaking()

    # ---- 失败路径必须是可读的 ----
    print("\n== 失败路径 ==")
    bad = run("pdf", os.path.join(tmp, "不存在.json"), os.path.join(tmp, "x.pdf"))
    check(bad.get("ok") is False, "模型文件不存在时返回 ok=false")
    check("读模型文件失败" in (bad.get("error") or ""), "错误信息说明是读文件失败")
    empty = os.path.join(tmp, "empty.json")
    with open(empty, "w", encoding="utf-8") as f:
        json.dump({"title": "x", "elems": []}, f)
    bad = run("md", empty, os.path.join(tmp, "e.md"))
    check(bad.get("ok") is False and "没有可导出的内容" in (bad.get("error") or ""), "没内容时明确报错，不产出空文件")

    print()
    if FAILURES:
        print(f"FAILED（{len(FAILURES)} 项）：")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过：md / docx / pdf 三种格式的内容、纸张、中文断行都正确。")
    print(f"产物留在：{tmp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
