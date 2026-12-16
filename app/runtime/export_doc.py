"""把**一类**分析产物渲染成复习文档（Markdown / DOCX / PDF）。

设计要点
--------
1. **三种格式共用同一份"文档模型"**（JSON），由 Rust 侧（export.rs::doc_elems）组装后喂进来。
   模型是一串排版元素，**一一对应界面的阅读版式**（AnalysisPanel）：
     title · card（本节概览 / 导读）· toc（本讲结构）· h（小节标题，可带 01 编号 / 条数）· p（正文）
     · callout（提示框：key 重点 / warn 老师强调 / tip 提示 / example 例子）· points（编号要点）· bullets
     · steps · timeline · cards（概念卡）· table · code · questions（思考题）· chapters · glossary · kp（知识点）· qa（答疑）
   2026-10-25 用户：导出要和程序里一样（原来是"一份文件导出全部 + 老排版"），所以元素与界面同名同序。
2. **排版规范（用户 2026-10-25 给的，别自己改数）**：纸张 A4；字号 大标题 32px / 页面标题 24px / 正文标题 18px /
   正文 16px / 辅助说明 14px / 小标签 12px；行高 标题 1.25、正文 1.6；间距只用 8 的倍数（模块之间 32px、内容 16px、
   小间距 8px）；圆角 卡片 12px、小组件 6px，全篇一致。PDF / Word 的单位是 pt，按 1px = 0.75pt 换算（见 PX）。
3. **中文必须能选中**：PDF 用 reportlab + 系统中文字体（子集化嵌入），不做整页截图。
4. **PDF 断行用 CJK 规则**（wordWrap="CJK"）+ 中文禁则（install_cn_line_breaking）：默认规则只在空格处断行 ——
   中文长句会提前换行、没空格的长片段又会被硬劈（用户看到过 "traveli / ng"）。实测 772 次换行：
   标点在行首 0、开头标点在行尾 0、外语单词被劈开 0（补禁则前分别是 41 / 30 / 4）。
5. **失败必须明说**：拿不到中文字体、缺库、写盘失败都返回 ok=false + 具体原因 + 建议，绝不静默产出坏文件。

用法（Rust 侧调用）：
    python export_doc.py --model <模型.json> --out <输出文件> --format md|docx|pdf
输出：一行 JSON —— {"ok":true,"path":"...","bytes":N} 或 {"ok":false,"error":"...","hint":"..."}
"""
import argparse
import json
import os
import re
import sys

# stdout / stderr 一律 UTF-8：成功时打的路径里通常有中文（数据目录可能是中文名），
# 走本地代码页时 Rust 按 UTF-8 读回来就是乱码。Rust 侧也会带 PYTHONUTF8=1。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

# ---------------------------------------------------------------------------
# 中文字体：按优先级找一个能用的（找不到就明确报错，不退回 Helvetica —— 那样中文是一排方块）
# ---------------------------------------------------------------------------
CJK_FONTS = [
    ("微软雅黑", r"C:\Windows\Fonts\msyh.ttc", 0),
    ("黑体", r"C:\Windows\Fonts\simhei.ttf", None),
    ("宋体", r"C:\Windows\Fonts\simsun.ttc", 0),
    ("微软雅黑 Bold", r"C:\Windows\Fonts\msyhbd.ttc", 0),
]
CJK_BOLD = (r"C:\Windows\Fonts\msyhbd.ttc", 0)  # 有就用来画粗体（小标题 / 编号 / 句首小标题）


def find_cjk_font():
    for name, path, idx in CJK_FONTS:
        if os.path.isfile(path):
            return name, path, idx
    return None, None, None


# ---------------------------------------------------------------------------
# 设计规范（用户 2026-10-25）——全部以 px 写，渲染时换算
# ---------------------------------------------------------------------------
PX = 0.75  # 1px = 0.75pt（96dpi）

FS_HERO = 32    # 大标题（讲义标题）
FS_PAGE = 24    # 页面标题（其它类别：录音名）
FS_H = 18       # 正文标题（小节标题）
FS_BODY = 16    # 正文
FS_AUX = 14     # 辅助说明（副标题、表格、卡片说明）
FS_TAG = 12     # 小标签 / 提示（眉题、页脚、标签）
LH_TITLE = 1.25
LH_BODY = 1.6

SP_XS = 8       # 小间距
SP_M = 16       # 内容间距
SP_L = 24       # 模块之间（小）
SP_XL = 32      # 模块之间（大：小节与小节）
R_CARD = 12     # 卡片 / 提示框 / 表格圆角
R_SMALL = 6     # 小组件（编号徽标）圆角

# 颜色：与界面 tokens.css 浅色版一致
BLUE = "#0071e3"
INK = "#1d1d1f"
INK2 = "#5f6368"
HAIR = "#e3e5ea"
SURFACE = "#f7f8fa"
TONES = {"key": "#5b5bd6", "warn": "#e0611a", "tip": "#0b8f84", "example": "#2b8a3e"}
TONE_ICON = {"key": "★", "warn": "！", "tip": "◆", "example": "≈"}
LEVEL_TONE = {"重点": "key", "易错": "warn", "基础": "example"}


def mix(hex_color, amount, base="#ffffff"):
    """hex_color 按 amount（0~1）混进 base —— 对应 CSS 的 color-mix(in srgb, tone N%, white)"""
    a = [int(hex_color[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(base[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x * amount + y * (1 - amount)):02x}" for x, y in zip(a, b))


# ---------------------------------------------------------------------------
# 句首"小标题："加粗 —— 与界面 AnalysisPanel.splitLead 同一规则
# ---------------------------------------------------------------------------
_LEAD_RE = re.compile(r"^([^\n]{2,60}?)(：|: )([\s\S]+)$")
_WIDE = re.compile(r"[\u2E80-\u9FFF\uAC00-\uD7AF\uFF00-\uFFEF]")


def split_lead(text):
    """返回 (小标题含冒号, 其余) 或 None。句首不远处的冒号才算；冒号前已经是整句话的不算。"""
    m = _LEAD_RE.match((text or "").strip())
    if not m:
        return None
    lead = m.group(1)
    if re.search(r"[。！？.!?；;]", lead):
        return None
    width = sum(2 if _WIDE.match(ch) else 1 for ch in lead)
    if width > 44 or len(m.group(3).strip()) < 4:
        return None
    return lead + m.group(2).strip(), m.group(3).strip()


# ---------------------------------------------------------------------------
# PDF 中文断行禁则（2026-10-25）
#
# reportlab 的 CJK 断行（paragraph.cjkFragSplit）只带了一份**日文**的"不能放行首"表：
# 中文常用的 ，；：！？》”’ 都不在里面，所以会出现以逗号开头的行；它也完全不管"不能放行尾"，
# 左括号 / 左书名号会孤零零留在行尾。这里照它的算法写一份，补两条：
#   1. 不能放行首：在原表上加中文收尾标点 —— 挤不下时挂在上一行末尾（与原算法同样的"悬挂"处理）；
#   2. 不能放行尾：断点前一个字是开头标点（（《“‘「【）时，把它一起带到下一行。
#   3. 连续的收尾标点（"）。" "”："）一起挂在行尾（原算法只挂一个，第二个会掉到下一行行首）；
#   4. 外语单词超宽时往回找断点一直找到行首（原来只找半行，窄格子里会把长单词劈开）。
# 其余逻辑（拉丁单词整词回退、宽度累加）与 reportlab 5.0.1 原函数一致。
# ---------------------------------------------------------------------------
CN_CANNOT_START = "，；：！？》”’…·）】」』〉、。．,.;:!?)]}"
CN_CANNOT_END = "（《“‘「『【〈([{"


def install_cn_line_breaking():
    from unicodedata import category

    from reportlab.platypus import paragraph as P

    cannot_start = P.ALL_CANNOT_START + CN_CANNOT_START

    def cjk_frag_split(frags, maxWidths, calcBounds, encoding="utf8"):
        U = []
        for f in frags:
            text = f.text
            if isinstance(text, bytes):
                text = text.decode(encoding)
            if text:
                U.extend([P.cjkU(t, f, encoding) for t in text])
            else:
                U.append(P.cjkU(text, f, encoding))
        lines = []
        i = widthUsed = lineStartPos = 0
        maxWidth = maxWidths[0]
        nU = len(U)
        while i < nU:
            u = U[i]
            i += 1
            w = u.width
            if hasattr(w, "normalizedValue"):
                w._normalizer = maxWidth
                w = w.normalizedValue(maxWidth)
            widthUsed += w
            lineBreak = hasattr(u.frag, "lineBreak")
            endLine = (widthUsed > maxWidth + P._FUZZ and widthUsed > 0) or lineBreak
            if endLine:
                extraSpace = maxWidth - widthUsed
                if not lineBreak:
                    if ord(u) < 0x3000:
                        # 拉丁单词中间超宽：往回找空格或汉字，整词挪到下一行
                        limitCheck = lineStartPos
                        for j in range(i - 1, limitCheck, -1):
                            uj = U[j]
                            if uj and category(uj) == "Zs" or ord(uj) >= 0x3000:
                                k = j + 1
                                if k < i:
                                    j = k + 1
                                    extraSpace += sum(U[ii].width for ii in range(j, i))
                                    w = U[k].width
                                    u = U[k]
                                    i = j
                                    break
                    # 不能放行首的字挂在本行末尾；其它字推到下一行
                    if u not in cannot_start and i > lineStartPos + 1:
                        i -= 1
                        extraSpace += w
                    else:
                        for _ in range(2):
                            if i < nU and U[i] in cannot_start:
                                extraSpace -= U[i].width
                                i += 1
                    # 不能放行尾：开头标点跟着下一行走（最多两个，且保证本行至少留一个字）
                    for _ in range(2):
                        if i - 1 > lineStartPos + 1 and U[i - 1] in CN_CANNOT_END:
                            i -= 1
                            extraSpace += U[i].width
                lines.append(P.makeCJKParaLine(U[lineStartPos:i], maxWidth, widthUsed, extraSpace, lineBreak, calcBounds))
                try:
                    maxWidth = maxWidths[len(lines)]
                except IndexError:
                    maxWidth = maxWidths[-1]
                lineStartPos = i
                widthUsed = 0
        if widthUsed > 0:
            lines.append(P.makeCJKParaLine(U[lineStartPos:], maxWidth, widthUsed, maxWidth - widthUsed, False, calcBounds))
        return P.ParaLines(kind=1, lines=lines)

    P.cjkFragSplit = cjk_frag_split
    P.ALL_CANNOT_START = cannot_start

    # 纯文字段落（只有一个片段、没有粗体等标记）走的是 textsplit.wordSplit → dumbSplit，同样补两条
    from reportlab.lib import textsplit as T

    T.ALL_CANNOT_START = cannot_start

    def dumb_split(word, widths, maxWidths):
        if not isinstance(maxWidths, (list, tuple)):
            maxWidths = [maxWidths]
        lines = []
        i = widthUsed = lineStartPos = 0
        maxWidth = maxWidths[0]
        nW = len(word)
        while i < nW:
            w = widths[i]
            c = word[i]
            widthUsed += w
            i += 1
            if widthUsed > maxWidth + T._FUZZ and widthUsed > 0:
                extraSpace = maxWidth - widthUsed
                if ord(c) < 0x3000:
                    limitCheck = lineStartPos
                    for j in range(i - 1, limitCheck, -1):
                        cj = word[j]
                        if category(cj) == "Zs" or ord(cj) >= 0x3000:
                            k = j + 1
                            if k < i:
                                j = k + 1
                                extraSpace += sum(widths[j:i])
                                w = widths[k]
                                c = word[k]
                                i = j
                                break
                if c not in cannot_start and i > lineStartPos + 1:
                    i -= 1
                    extraSpace += w
                else:
                    for _ in range(2):
                        if i < nW and word[i] in cannot_start:
                            extraSpace -= widths[i]
                            i += 1
                for _ in range(2):
                    if i - 1 > lineStartPos + 1 and word[i - 1] in CN_CANNOT_END:
                        i -= 1
                        extraSpace += widths[i]
                lines.append([extraSpace, word[lineStartPos:i].strip()])
                try:
                    maxWidth = maxWidths[len(lines)]
                except IndexError:
                    maxWidth = maxWidths[-1]
                lineStartPos = i
                widthUsed = 0
        if widthUsed > 0:
            lines.append([maxWidth - widthUsed, word[lineStartPos:]])
        return lines

    T.dumbSplit = dumb_split


def first_title(model):
    els = model.get("elems", [])
    return els[0] if els and els[0].get("t") == "title" else None


# ===========================================================================
# Markdown（不支持颜色：提示框用引用块 + 粗体标签表示）
# ===========================================================================

def md_cell(s):
    """表格单元格：竖线会破坏表格结构，换行也要压平"""
    return str(s or "").replace("|", "\\|").replace("\n", " ").strip()


def md_rich(text):
    sp = split_lead(text)
    return f"**{sp[0]}** {sp[1]}" if sp else (text or "")


def md_lead(title, text):
    if title and text:
        return f"**{title}：**{text}"
    return f"**{title}**" if title else md_rich(text)


def render_md(model):
    L = []
    for e in model.get("elems", []):
        t = e.get("t")
        if t == "title":
            L += [f"*{model.get('eyebrow', '')}*", "", f"# {e.get('text', '')}"]
            if e.get("sub"):
                L += ["", e["sub"]]
            if model.get("meta"):
                L += ["", f"<sub>{model['meta']}</sub>"]
            L += ["", "---", ""]
        elif t == "card":
            L += [f"> **{e.get('label', '')}**", ">", f"> {e.get('text', '')}", ""]
        elif t == "toc":
            L.append("**本讲结构**")
            L.append("")
            L += [f"{i}. {x}" for i, x in enumerate(e.get("items", []), 1)]
            L.append("")
        elif t == "h":
            no = f"{e['no']} " if e.get("no") else ""
            cnt = f"（{e['count']}）" if e.get("count") else ""
            L += [f"## {no}{e.get('text', '')}{cnt}", ""]
        elif t == "p":
            L += [md_rich(e.get("text", "")), ""]
        elif t == "callout":
            icon = TONE_ICON.get(e.get("tone"), "★")
            L.append(f"> **{icon} {e.get('label', '')}**")
            if e.get("text"):
                L += [">", f"> {md_rich(e['text'])}"]
            items = e.get("items", [])
            if items:
                L.append(">")
                L += [f"> - {md_lead(it.get('title'), it.get('text'))}" for it in items]
            L.append("")
        elif t == "points":
            L += [f"{i}. {md_lead(it.get('title'), it.get('text'))}" for i, it in enumerate(e.get("items", []), 1)]
            L.append("")
        elif t == "bullets":
            L += [f"- {md_lead(it.get('title'), it.get('text'))}" for it in e.get("items", [])]
            L.append("")
        elif t == "steps":
            for i, it in enumerate(e.get("items", []), 1):
                L.append(f"{i}. {md_lead(it.get('title'), it.get('text'))}")
            L.append("")
        elif t == "timeline":
            for it in e.get("items", []):
                head = " · ".join(x for x in (it.get("time"), it.get("title")) if x)
                L.append(f"- **{head}**" + (f"：{it['text']}" if it.get("text") else ""))
            L.append("")
        elif t == "cards":
            for it in e.get("items", []):
                line = f"- **{it.get('term', '')}**" + (f"：{it['def']}" if it.get("def") else "")
                if it.get("example"):
                    line += f"（例：{it['example']}）"
                L.append(line)
            L.append("")
        elif t == "table":
            if e.get("label"):
                L += [f"*{e['label']}*", ""]
            headers = e.get("headers") or []
            rows = e.get("rows", [])
            n = max([len(headers)] + [len(r) for r in rows])
            hd = headers if headers else [" "] * n
            L.append("| " + " | ".join(md_cell(c) or " " for c in hd) + " |")
            L.append("|" + "|".join([" --- "] * n) + "|")
            for r in rows:
                cells = [md_cell(c) for c in r]
                if cells:
                    cells[0] = f"**{cells[0]}**" if cells[0] else cells[0]
                L.append("| " + " | ".join(cells) + " |")
            if e.get("note"):
                L += ["", f"*{e['note']}*"]
            L.append("")
        elif t == "code":
            if e.get("label"):
                L.append(f"**{e['label']}**")
            L += ["```", e.get("text", ""), "```"]
            if e.get("note"):
                L.append(e["note"])
            L.append("")
        elif t == "questions":
            for i, q in enumerate(e.get("items", []), 1):
                L += [f"**{i}. {q.get('q', '')}**", ""]
                if q.get("hint"):
                    L.append(f"- 思路：{q['hint']}")
                if q.get("answer"):
                    L.append(f"- 参考答案：{q['answer']}")
                L.append("")
        elif t == "chapters":
            for i, it in enumerate(e.get("items", []), 1):
                line = f"{i}. `{it.get('time', '')}` **{it.get('title', '')}**"
                if it.get("note"):
                    line += f" —— {it['note']}"
                L.append(line)
            L.append("")
        elif t == "glossary":
            L += ["| 原词 | 中文 |", "| --- | --- |"]
            for it in e.get("items", []):
                term = f"**{md_cell(it.get('term'))}**"
                if it.get("note"):
                    term += f"<br><sub>{md_cell(it['note'])}</sub>"
                L.append(f"| {term} | {md_cell(it.get('zh'))} |")
            L.append("")
        elif t == "kp":
            items = e.get("items", [])
            L += [kp_summary(items), ""]
            for it in items:
                lv = f"【{it['level']}】" if it.get("level") else ""
                L.append(f"- {lv}**{it.get('name', '')}**" + (f"：{it['note']}" if it.get("note") else ""))
            L.append("")
        elif t == "qa":
            for i, it in enumerate(e.get("items", []), 1):
                L += [f"### 标记 {i}", "", f"> {it.get('point', '')}", "", it.get("explain", ""), ""]
    L.append("")
    return "\n".join(L)


def kp_summary(items):
    counts = [(lv, sum(1 for it in items if it.get("level") == lv)) for lv in ("重点", "易错", "基础")]
    tail = " · ".join(f"{lv} {n}" for lv, n in counts if n)
    return f"共 {len(items)} 个知识点" + (f" · {tail}" if tail else "")


# ===========================================================================
# PDF（reportlab）
# ===========================================================================

def render_pdf(model, out_path, font_path, subfont_index):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER, TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (BaseDocTemplate, CondPageBreak, Frame, KeepTogether, PageTemplate,
                                    Paragraph, Spacer, Table, TableStyle)
    from reportlab.lib.fonts import addMapping

    install_cn_line_breaking()  # 中文断行禁则（见上）

    # 字体：reportlab 会子集化嵌入，PDF 仍然很小。粗体用微软雅黑 Bold（没有就退回常规体，不报错）
    kw = {} if subfont_index is None else {"subfontIndex": subfont_index}
    pdfmetrics.registerFont(TTFont("CJK", font_path, **kw))
    bold = "CJK"
    if os.path.isfile(CJK_BOLD[0]):
        try:
            pdfmetrics.registerFont(TTFont("CJK-B", CJK_BOLD[0], subfontIndex=CJK_BOLD[1]))
            bold = "CJK-B"
        except Exception:  # noqa: BLE001
            bold = "CJK"
    addMapping("CJK", 0, 0, "CJK")
    addMapping("CJK", 1, 0, bold)
    addMapping("CJK", 0, 1, "CJK")
    addMapping("CJK", 1, 1, bold)

    C = colors.HexColor
    pt = lambda px: px * PX  # noqa: E731

    def style(name, size, lh, color=INK, font="CJK", before=0, after=0, **kw2):
        return ParagraphStyle(name, fontName=font, fontSize=pt(size), leading=pt(size) * lh,
                              textColor=C(color), spaceBefore=pt(before), spaceAfter=pt(after),
                              wordWrap="CJK", **kw2)

    st_eyebrow = style("eb", FS_TAG, LH_TITLE, BLUE, bold, after=SP_XS)
    st_hero = style("hero", FS_HERO, LH_TITLE, INK, bold, after=SP_XS)
    st_page = style("page", FS_PAGE, LH_TITLE, INK, bold, after=SP_XS)
    st_sub = style("sub", FS_AUX, LH_BODY, INK2, after=SP_XS)
    st_meta = style("meta", FS_TAG, LH_BODY, INK2)
    st_h = style("h", FS_H, LH_TITLE, INK, bold, before=SP_XL, after=SP_M)
    st_body = style("body", FS_BODY, LH_BODY)
    st_aux = style("aux", FS_AUX, LH_BODY)
    st_aux2 = style("aux2", FS_AUX, LH_BODY, INK2)
    st_tag = style("tag", FS_TAG, LH_BODY, INK2)
    st_label = style("label", FS_AUX, LH_TITLE, INK, bold)
    st_cell = style("cell", FS_AUX, LH_BODY)
    st_cell_b = style("cellb", FS_AUX, LH_BODY, INK, bold)
    st_badge = style("badge", FS_TAG, 1.0, BLUE, bold, alignment=TA_CENTER)
    st_right = style("right", FS_TAG, LH_BODY, INK2, bold, alignment=TA_RIGHT)

    def esc(s):
        return str(s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def rich(text):
        sp = split_lead(text)
        return f"<b>{esc(sp[0])}</b> {esc(sp[1])}" if sp else esc(text)

    def lead(title, text):
        if title and text:
            return f"<b>{esc(title)}：</b>{esc(text)}"
        return f"<b>{esc(title)}</b>" if title else rich(text)

    avail = A4[0] - 40 * mm  # 左右各 20mm（整篇统一）

    def box(flows, bg=None, border=HAIR, bar=None, width=avail, pad=SP_M):
        """卡片 / 提示框：圆角 12px、内边距 16px；bar = 左侧 4px 色条（提示框）"""
        if bar:
            t = Table([["", flows]], colWidths=[pt(4), width - pt(4)])
            cmds = [("BACKGROUND", (0, 0), (0, 0), C(bar)),
                    ("LEFTPADDING", (0, 0), (0, 0), 0), ("RIGHTPADDING", (0, 0), (0, 0), 0),
                    ("LEFTPADDING", (1, 0), (1, 0), pt(pad)), ("RIGHTPADDING", (1, 0), (1, 0), pt(pad)),
                    ("TOPPADDING", (0, 0), (-1, -1), pt(pad)), ("BOTTOMPADDING", (0, 0), (-1, -1), pt(pad))]
            if bg:
                cmds.append(("BACKGROUND", (1, 0), (1, 0), C(bg)))
        else:
            t = Table([[flows]], colWidths=[width])
            cmds = [("LEFTPADDING", (0, 0), (-1, -1), pt(pad)), ("RIGHTPADDING", (0, 0), (-1, -1), pt(pad)),
                    ("TOPPADDING", (0, 0), (-1, -1), pt(pad)), ("BOTTOMPADDING", (0, 0), (-1, -1), pt(pad))]
            if bg:
                cmds.append(("BACKGROUND", (0, 0), (-1, -1), C(bg)))
        if border:
            cmds.append(("BOX", (0, 0), (-1, -1), 0.75, C(border)))
        cmds += [("VALIGN", (0, 0), (-1, -1), "TOP"), ("ROUNDEDCORNERS", [pt(R_CARD)] * 4)]
        t.setStyle(TableStyle(cmds))
        return t

    def badge(text, color=BLUE):
        """编号徽标：小组件圆角 6px"""
        b = Table([[Paragraph(esc(text), ParagraphStyle("bd", parent=st_badge, textColor=C(color)))]],
                  colWidths=[pt(24)], rowHeights=[pt(24)])
        b.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), C(mix(color, 0.12))),
                               ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                               ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                               ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                               ("ROUNDEDCORNERS", [pt(R_SMALL)] * 4)]))
        return b

    def rows_box(rows, widths, sep=True):
        """一组行（编号要点 / 章节 / 知识点）放进一张圆角卡片，行间细线"""
        t = Table(rows, colWidths=widths)
        cmds = [("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), pt(SP_XS)), ("RIGHTPADDING", (0, 0), (-1, -1), pt(SP_XS)),
                ("LEFTPADDING", (0, 0), (0, -1), pt(SP_M)), ("RIGHTPADDING", (-1, 0), (-1, -1), pt(SP_M)),
                ("TOPPADDING", (0, 0), (-1, -1), pt(SP_XS)), ("BOTTOMPADDING", (0, 0), (-1, -1), pt(SP_XS)),
                ("BACKGROUND", (0, 0), (-1, -1), C("#ffffff")),
                ("BOX", (0, 0), (-1, -1), 0.75, C(HAIR)), ("ROUNDEDCORNERS", [pt(R_CARD)] * 4)]
        if sep and len(rows) > 1:
            cmds.append(("LINEBELOW", (0, 0), (-1, -2), 0.5, C(HAIR)))
        t.setStyle(TableStyle(cmds))
        return t

    def grid_table(headers, rows, widths, label=None, note=None):
        """表格：表头浅底加粗、首列加粗（对比项）、细线、圆角 12px"""
        data = []
        if headers:
            data.append([Paragraph(esc(h), st_cell_b) for h in headers])
        for r in rows:
            data.append([Paragraph(esc(v), st_cell_b if i == 0 else st_cell) for i, v in enumerate(r)])
        t = Table(data, colWidths=widths, repeatRows=1 if headers else 0)
        cmds = [("GRID", (0, 0), (-1, -1), 0.5, C(HAIR)), ("BOX", (0, 0), (-1, -1), 0.75, C(HAIR)),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), pt(SP_M)), ("RIGHTPADDING", (0, 0), (-1, -1), pt(SP_M)),
                ("TOPPADDING", (0, 0), (-1, -1), pt(SP_XS)), ("BOTTOMPADDING", (0, 0), (-1, -1), pt(SP_XS)),
                ("BACKGROUND", (0, 0), (0, -1), C("#fafbfc")),
                ("ROUNDEDCORNERS", [pt(R_CARD)] * 4)]
        if headers:
            cmds.append(("BACKGROUND", (0, 0), (-1, 0), C("#f0f2f6")))
        t.setStyle(TableStyle(cmds))
        out = []
        if label:
            out.append(Paragraph(esc(label), ParagraphStyle("cap", parent=st_tag, spaceAfter=pt(SP_XS))))
        out.append(t)
        if note:
            out.append(Paragraph(esc(note), ParagraphStyle("nt", parent=st_tag, spaceBefore=pt(SP_XS))))
        return out

    gap = lambda px=SP_M: Spacer(1, pt(px))  # noqa: E731
    story = []

    for e in model.get("elems", []):
        t = e.get("t")
        if t == "title":
            story.append(Paragraph(esc(model.get("eyebrow", "")), st_eyebrow))
            story.append(Paragraph(esc(e.get("text", "")), st_hero if e.get("big") else st_page))
            if e.get("sub"):
                story.append(Paragraph(esc(e["sub"]), st_sub))
            if model.get("meta"):
                story.append(Paragraph(esc(model["meta"]), st_meta))
            line = Table([[""]], colWidths=[avail], rowHeights=[1])
            line.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.5, C(HAIR))]))
            story += [gap(SP_M), line, gap(SP_L)]
        elif t == "card":
            flows = [Paragraph(f"● {esc(e.get('label', ''))}", st_eyebrow), Paragraph(rich(e.get("text", "")), st_body)]
            story += [box(flows, bg=mix(BLUE, 0.05), border=mix(BLUE, 0.2)), gap()]
        elif t == "toc":
            rows = [[badge(str(i)), Paragraph(esc(x), st_aux)] for i, x in enumerate(e.get("items", []), 1)]
            tb = Table(rows, colWidths=[pt(24 + SP_XS), avail - pt(24 + SP_XS) - pt(SP_M) * 2])
            tb.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                    ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                                    ("BOTTOMPADDING", (0, 0), (-1, -1), pt(SP_XS))]))
            story += [box([Paragraph("本讲结构", st_label), gap(SP_XS), tb], bg=SURFACE), gap()]
        elif t == "h":
            no = f'<font color="{BLUE}">{esc(e["no"])}</font>&nbsp;&nbsp;' if e.get("no") else ""
            cnt = f'&nbsp;&nbsp;<font size="{pt(FS_TAG)}" color="{INK2}">{esc(e["count"])}</font>' if e.get("count") else ""
            # 标题别孤零零留在页底：至少还要留 3 行正文的空间
            story += [CondPageBreak(pt(FS_H + FS_BODY * 4)), Paragraph(f"{no}{esc(e.get('text', ''))}{cnt}", st_h)]
        elif t == "p":
            story += [Paragraph(rich(e.get("text", "")), st_body), gap()]
        elif t == "callout":
            tone = TONES.get(e.get("tone"), TONES["key"])
            icon = TONE_ICON.get(e.get("tone"), "★")
            flows = [Paragraph(f"{icon}&nbsp;&nbsp;{esc(e.get('label', ''))}",
                               ParagraphStyle("ch", parent=st_label, textColor=C(tone), spaceAfter=pt(SP_XS)))]
            if e.get("text"):
                flows.append(Paragraph(rich(e["text"]), st_body))
            for it in e.get("items", []):
                flows.append(Paragraph(lead(it.get("title"), it.get("text")),
                                       ParagraphStyle("cb", parent=st_body, leftIndent=pt(SP_M), bulletIndent=pt(2),
                                                      spaceBefore=pt(SP_XS)),
                                       bulletText="•", ))
            story += [box(flows, bg=mix(tone, 0.07), border=mix(tone, 0.24), bar=tone), gap()]
        elif t == "points":
            rows = []
            for i, it in enumerate(e.get("items", []), 1):
                if it.get("title") and it.get("text"):
                    body = [Paragraph(f"<b>{esc(it['title'])}</b>", st_body), Paragraph(esc(it["text"]), st_aux2)]
                else:
                    body = [Paragraph(lead(it.get("title"), it.get("text")), st_body)]
                rows.append([badge(str(i)), body])
            story += [rows_box(rows, [pt(24 + SP_M + SP_XS), avail - pt(24 + SP_M + SP_XS)]), gap()]
        elif t == "bullets":
            for it in e.get("items", []):
                story.append(Paragraph(lead(it.get("title"), it.get("text")),
                                       ParagraphStyle("bl", parent=st_body, leftIndent=pt(SP_M), bulletIndent=pt(2),
                                                      spaceAfter=pt(SP_XS)), bulletText="•"))
            story.append(gap(SP_XS))
        elif t == "steps":
            for i, it in enumerate(e.get("items", []), 1):
                body = []
                if it.get("title"):
                    body.append(Paragraph(f"<b>{esc(it['title'])}</b>", st_body))
                if it.get("text"):
                    body.append(Paragraph(rich(it["text"]), st_aux if it.get("title") else st_body))
                card = box(body, bg=SURFACE, width=avail - pt(24 + SP_M), pad=SP_M)
                row = Table([[badge(str(i)), card]], colWidths=[pt(24 + SP_M), avail - pt(24 + SP_M)])
                row.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                         ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                         ("TOPPADDING", (0, 0), (0, 0), pt(SP_XS)),
                                         ("TOPPADDING", (1, 0), (1, 0), 0),
                                         ("BOTTOMPADDING", (0, 0), (-1, -1), pt(SP_XS))]))
                story.append(row)
            story.append(gap(SP_XS))
        elif t == "timeline":
            rows = []
            for it in e.get("items", []):
                body = []
                if it.get("title"):
                    body.append(Paragraph(f"<b>{esc(it['title'])}</b>", st_body))
                if it.get("text"):
                    body.append(Paragraph(esc(it["text"]), st_aux2))
                rows.append([Paragraph(f"<b>{esc(it.get('time', ''))}</b>",
                                       ParagraphStyle("tl", parent=st_aux, textColor=C(BLUE))), body])
            tb = Table(rows, colWidths=[pt(96), avail - pt(96)])
            tb.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                    ("LINEBEFORE", (1, 0), (1, -1), 1.5, C(mix(BLUE, 0.35))),
                                    ("LEFTPADDING", (1, 0), (1, -1), pt(SP_M)),
                                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                                    ("BOTTOMPADDING", (0, 0), (-1, -1), pt(SP_XS))]))
            story += [tb, gap()]
        elif t == "cards":
            cells = []
            w = (avail - pt(SP_M)) / 2
            for it in e.get("items", []):
                body = [Paragraph(f"<b>{esc(it.get('term', ''))}</b>",
                                  ParagraphStyle("term", parent=st_body, textColor=C(TONES["key"])))]
                if it.get("def"):
                    body.append(Paragraph(esc(it["def"]), st_aux))
                if it.get("example"):
                    body.append(Paragraph(f"例：{esc(it['example'])}", st_aux2))
                cells.append(box(body, bg=SURFACE, width=w, pad=SP_M))
            grid = [cells[i:i + 2] + [""] * (2 - len(cells[i:i + 2])) for i in range(0, len(cells), 2)]
            tb = Table(grid, colWidths=[w + pt(SP_M) / 2, w + pt(SP_M) / 2])
            tb.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                    ("LEFTPADDING", (0, 0), (0, -1), 0), ("RIGHTPADDING", (0, 0), (0, -1), pt(SP_M) / 2),
                                    ("LEFTPADDING", (1, 0), (1, -1), pt(SP_M) / 2), ("RIGHTPADDING", (1, 0), (1, -1), 0),
                                    ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), pt(SP_M))]))
            story.append(tb)
        elif t == "table":
            headers = e.get("headers") or []
            rows = e.get("rows", [])
            n = max([len(headers)] + [len(r) for r in rows]) or 1
            story += grid_table(headers, rows, [avail / n] * n, e.get("label"), e.get("note"))
            story.append(gap())
        elif t == "code":
            flows = []
            if e.get("label"):
                flows.append(Paragraph(esc(e["label"]), ParagraphStyle("cl", parent=st_label, spaceAfter=pt(SP_XS))))
            flows.append(Paragraph(esc(e.get("text", "")).replace("\n", "<br/>"), st_aux))
            if e.get("note"):
                flows.append(Paragraph(esc(e["note"]), ParagraphStyle("cn", parent=st_aux2, spaceBefore=pt(SP_XS))))
            story += [box(flows, bg="#f3f4f6", border=None), gap()]
        elif t == "questions":
            for i, q in enumerate(e.get("items", []), 1):
                flows = [Paragraph(f"<b>{i}. {esc(q.get('q', ''))}</b>", st_body)]
                if q.get("hint"):
                    flows.append(Paragraph(f'<font color="{BLUE}"><b>思路</b></font>&nbsp;&nbsp;{esc(q["hint"])}',
                                           ParagraphStyle("qh", parent=st_aux, spaceBefore=pt(SP_XS))))
                if q.get("answer"):
                    flows.append(Paragraph(f'<font color="{TONES["example"]}"><b>参考答案</b></font>&nbsp;&nbsp;{esc(q["answer"])}',
                                           ParagraphStyle("qa", parent=st_aux, spaceBefore=pt(SP_XS))))
                story += [KeepTogether(box(flows, bg="#ffffff")), gap(SP_XS)]
            story.append(gap(SP_XS))
        elif t == "chapters":
            rows = []
            for i, it in enumerate(e.get("items", []), 1):
                body = [Paragraph(esc(it.get("title", "")), st_body)]
                if it.get("note"):
                    body.append(Paragraph(esc(it["note"]), st_aux2))
                rows.append([Paragraph(str(i), st_tag),
                             Paragraph(f"<b>{esc(it.get('time', ''))}</b>", ParagraphStyle("ct", parent=st_aux, textColor=C(BLUE))),
                             body])
            story += [rows_box(rows, [pt(SP_M + 24), pt(64), avail - pt(SP_M + 24) - pt(64)]), gap()]
        elif t == "glossary":
            rows = []
            for it in e.get("items", []):
                term = [Paragraph(f"<b>{esc(it.get('term', ''))}</b>", st_cell)]
                if it.get("note"):
                    term.append(Paragraph(esc(it["note"]), st_tag))
                rows.append([term, Paragraph(esc(it.get("zh", "")), st_cell)])
            data = [[Paragraph("原词", st_cell_b), Paragraph("中文", st_cell_b)]] + rows
            tb = Table(data, colWidths=[avail * 0.5, avail * 0.5], repeatRows=1)
            tb.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, C(HAIR)), ("BOX", (0, 0), (-1, -1), 0.75, C(HAIR)),
                                    ("BACKGROUND", (0, 0), (-1, 0), C("#f0f2f6")),
                                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                                    ("LEFTPADDING", (0, 0), (-1, -1), pt(SP_M)),
                                    ("RIGHTPADDING", (0, 0), (-1, -1), pt(SP_M)),
                                    ("TOPPADDING", (0, 0), (-1, -1), pt(SP_XS)), ("BOTTOMPADDING", (0, 0), (-1, -1), pt(SP_XS)),
                                    ("ROUNDEDCORNERS", [pt(R_CARD)] * 4)]))
            story += [tb, gap()]
        elif t == "kp":
            items = e.get("items", [])
            story += [Paragraph(esc(kp_summary(items)), ParagraphStyle("ks", parent=st_aux2, spaceAfter=pt(SP_XS))), gap(SP_XS)]
            rows = []
            for it in items:
                body = [Paragraph(f"<b>{esc(it.get('name', ''))}</b>", st_body)]
                if it.get("note"):
                    body.append(Paragraph(esc(it["note"]), st_aux2))
                lv = it.get("level", "")
                tone = TONES.get(LEVEL_TONE.get(lv, ""), INK2)
                rows.append([body, Paragraph(esc(lv), ParagraphStyle("lv", parent=st_right, textColor=C(tone)))])
            story += [rows_box(rows, [avail - pt(64), pt(64)]), gap()]
        elif t == "qa":
            for i, it in enumerate(e.get("items", []), 1):
                quote = Table([[Paragraph(esc(it.get("point", "")), st_aux2)]], colWidths=[avail - pt(SP_M) * 2])
                quote.setStyle(TableStyle([("LINEBEFORE", (0, 0), (0, -1), 2, C(HAIR)),
                                           ("LEFTPADDING", (0, 0), (-1, -1), pt(SP_M)),
                                           ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
                flows = [Paragraph(f"标记 {i}", st_eyebrow), quote, gap(SP_XS), Paragraph(rich(it.get("explain", "")), st_body)]
                story += [box(flows, bg="#ffffff"), gap()]

    def footer(canv, doc_):
        canv.saveState()
        canv.setFont("CJK", pt(FS_TAG))
        canv.setFillColor(C(INK2))
        canv.drawString(20 * mm, 12 * mm, (model.get("title") or "")[:60])
        canv.drawRightString(A4[0] - 20 * mm, 12 * mm, f"第 {doc_.page} 页")
        canv.restoreState()

    doc = BaseDocTemplate(out_path, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm,
                          topMargin=20 * mm, bottomMargin=22 * mm, title=model.get("title", ""))
    frame = Frame(doc.leftMargin, doc.bottomMargin, doc.width, doc.height, id="n",
                  leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([PageTemplate(id="all", frames=[frame], onPage=footer)])
    doc.build(story)


# ===========================================================================
# DOCX（python-docx）：Word 的表格单元格没有圆角，卡片用"单格表格 + 底色 + 边框"表示
# ===========================================================================

def render_docx(model, out_path, font_name):
    import docx
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor

    pt = lambda px: Pt(px * PX)  # noqa: E731
    rgb = lambda h: RGBColor.from_string(h.lstrip("#").upper())  # noqa: E731

    doc = docx.Document()
    # 纸张 A4（python-docx 默认是美国 Letter，打印店没法直接出）+ 左右 20mm（与 PDF 一致）
    for sec in doc.sections:
        sec.page_width, sec.page_height = Mm(210), Mm(297)
        sec.left_margin = sec.right_margin = Mm(20)
        sec.top_margin, sec.bottom_margin = Mm(20), Mm(22)

    def set_font(run_or_style_font_el, name):
        rpr = run_or_style_font_el.get_or_add_rPr()
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is None:
            rfonts = OxmlElement("w:rFonts")
            rpr.append(rfonts)
        for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
            rfonts.set(qn(attr), name)

    normal = doc.styles["Normal"]
    normal.font.name = font_name
    normal.font.size = pt(FS_BODY)
    normal.font.color.rgb = rgb(INK)
    set_font(normal.element, font_name)
    normal.paragraph_format.line_spacing = Pt(FS_BODY * PX * LH_BODY)  # 固定行距：16px × 1.6
    lang = OxmlElement("w:lang")
    lang.set(qn("w:val"), "en-US")
    lang.set(qn("w:eastAsia"), "zh-CN")
    normal.element.get_or_add_rPr().append(lang)
    normal.paragraph_format.space_after = pt(SP_M)
    normal.paragraph_format.space_before = Pt(0)
    # 标题样式（保留 Word 的"导航窗格"大纲）：字体 / 字号 / 颜色按规范改掉默认的蓝色 Calibri
    for sname, size, before, after in (("Title", FS_HERO, 0, SP_XS), ("Heading 1", FS_PAGE, 0, SP_XS),
                                       ("Heading 2", FS_H, SP_XL, SP_M)):
        stl = doc.styles[sname]
        stl.font.name = font_name
        stl.font.size = pt(size)
        stl.font.bold = True
        stl.font.color.rgb = rgb(INK)
        set_font(stl.element, font_name)
        pf = stl.paragraph_format
        pf.space_before, pf.space_after, pf.line_spacing = pt(before), pt(after), Pt(size * PX * LH_TITLE)
        # Title 样式自带一条下划线边框，去掉
        ppr = stl.element.get_or_add_pPr()
        for b in ppr.findall(qn("w:pBdr")):
            ppr.remove(b)

    def para(container, text="", size=FS_BODY, color=INK, bold=False, after=SP_M, before=0, lh=LH_BODY):
        p = container.add_paragraph()
        pf = p.paragraph_format
        pf.space_after, pf.space_before, pf.line_spacing = pt(after), pt(before), Pt(size * PX * lh)
        if text:
            add(p, text, size, color, bold)
        return p

    def add(p, text, size=FS_BODY, color=INK, bold=False):
        # 固定行距按这一段里最大的字号算：第一段文字定基准，后面更大的字再撑高（标题 1.25 倍、正文 1.6 倍）
        need = size * PX * (LH_TITLE if size >= FS_H else LH_BODY)
        cur = p.paragraph_format.line_spacing
        if getattr(p, "_tn_first", True) or not hasattr(cur, "pt") or cur.pt < need:
            p.paragraph_format.line_spacing = Pt(need)
        p._tn_first = False
        r = p.add_run(text)
        r.font.size = pt(size)
        r.font.color.rgb = rgb(color)
        r.bold = bold
        set_font(r._element, font_name)
        return r

    def add_rich(p, text, size=FS_BODY, color=INK):
        sp = split_lead(text)
        if sp:
            add(p, sp[0] + " ", size, INK, True)
            add(p, sp[1], size, color)
        else:
            add(p, text, size, color)

    def add_lead(p, title, text, size=FS_BODY):
        if title and text:
            add(p, f"{title}：", size, INK, True)
            add(p, text, size)
        elif title:
            add(p, title, size, INK, True)
        else:
            add_rich(p, text, size)

    def shade(cell, fill):
        tcpr = cell._element.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:color"), "auto")
        shd.set(qn("w:fill"), fill.lstrip("#"))
        tcpr.append(shd)

    def borders(cell, color=HAIR, left=None, size=4):
        tcpr = cell._element.get_or_add_tcPr()
        bd = OxmlElement("w:tcBorders")
        for side in ("top", "left", "bottom", "right"):
            el = OxmlElement(f"w:{side}")
            if side == "left" and left:
                el.set(qn("w:val"), "single")
                el.set(qn("w:sz"), "24")  # 3pt ≈ 4px 色条
                el.set(qn("w:color"), left.lstrip("#"))
            elif color:
                el.set(qn("w:val"), "single")
                el.set(qn("w:sz"), str(size))
                el.set(qn("w:color"), color.lstrip("#"))
            else:
                el.set(qn("w:val"), "nil")
            bd.append(el)
        tcpr.append(bd)

    def margins(cell, px=SP_M):
        tcpr = cell._element.get_or_add_tcPr()
        mar = OxmlElement("w:tcMar")
        for side in ("top", "left", "bottom", "right"):
            el = OxmlElement(f"w:{side}")
            el.set(qn("w:w"), str(int(px * PX * 20)))  # twips
            el.set(qn("w:type"), "dxa")
            mar.append(el)
        tcpr.append(mar)

    def box(bg=None, border=HAIR, bar=None):
        """卡片 / 提示框 = 单格表格（底色 + 细边框 + 可选左侧色条 + 16px 内边距）；返回格子"""
        tb = doc.add_table(rows=1, cols=1)
        tb.alignment = WD_TABLE_ALIGNMENT.LEFT
        cell = tb.rows[0].cells[0]
        if bg:
            shade(cell, bg)
        borders(cell, border, left=bar)
        margins(cell)
        cell.paragraphs[0].paragraph_format.space_after = Pt(0)
        return cell

    def cell_first(cell):
        """格子里第一段（表格新建时自带一个空段落，先用它，避免顶部多一行空白）"""
        p = cell.paragraphs[0]
        if p.text == "" and not p.runs:
            return p
        return cell.add_paragraph()

    def after_box():
        sp = para(doc, "", after=SP_XS)
        sp.paragraph_format.line_spacing = Pt(1)

    def grid(headers, rows):
        n = max([len(headers)] + [len(r) for r in rows]) or 1
        tb = doc.add_table(rows=0, cols=n)
        if headers:
            cells = tb.add_row().cells
            for i in range(n):
                p = cell_first(cells[i])
                p.paragraph_format.space_after = Pt(0)
                add(p, str(headers[i] if i < len(headers) else ""), FS_AUX, INK, True)
                shade(cells[i], "#f0f2f6")
        for r in rows:
            cells = tb.add_row().cells
            for i in range(n):
                p = cell_first(cells[i])
                p.paragraph_format.space_after = Pt(0)
                add(p, str(r[i] if i < len(r) else ""), FS_AUX, INK, i == 0)
                if i == 0:
                    shade(cells[i], "#fafbfc")
        for row in tb.rows:
            for c in row.cells:
                borders(c, HAIR)
                margins(c, SP_XS)
        return tb

    for e in model.get("elems", []):
        t = e.get("t")
        if t == "title":
            para(doc, model.get("eyebrow", ""), FS_TAG, BLUE, True, after=SP_XS, lh=LH_TITLE)
            h = doc.add_paragraph(style="Title" if e.get("big") else "Heading 1")
            add(h, e.get("text", ""), FS_HERO if e.get("big") else FS_PAGE, INK, True)
            if e.get("sub"):
                para(doc, e["sub"], FS_AUX, INK2, after=SP_XS)
            if model.get("meta"):
                para(doc, model["meta"], FS_TAG, INK2, after=SP_L)
        elif t == "card":
            cell = box(bg=mix(BLUE, 0.05), border=mix(BLUE, 0.2))
            p = cell_first(cell)
            p.paragraph_format.space_after = pt(SP_XS)
            add(p, f"● {e.get('label', '')}", FS_TAG, BLUE, True)
            p2 = cell.add_paragraph()
            p2.paragraph_format.space_after = Pt(0)
            add_rich(p2, e.get("text", ""))
            after_box()
        elif t == "toc":
            cell = box(bg=SURFACE)
            p = cell_first(cell)
            p.paragraph_format.space_after = pt(SP_XS)
            add(p, "本讲结构", FS_AUX, INK, True)
            for i, x in enumerate(e.get("items", []), 1):
                q = cell.add_paragraph()
                q.paragraph_format.space_after = pt(SP_XS)
                add(q, f"{i}  ", FS_AUX, BLUE, True)
                add(q, x, FS_AUX)
            after_box()
        elif t == "h":
            h = doc.add_paragraph(style="Heading 2")
            if e.get("no"):
                add(h, f"{e['no']}  ", FS_H, BLUE, True)
            add(h, e.get("text", ""), FS_H, INK, True)
            if e.get("count"):
                add(h, f"  {e['count']}", FS_TAG, INK2)
        elif t == "p":
            add_rich(para(doc), e.get("text", ""))
        elif t == "callout":
            tone = TONES.get(e.get("tone"), TONES["key"])
            cell = box(bg=mix(tone, 0.07), border=mix(tone, 0.24), bar=tone)
            p = cell_first(cell)
            p.paragraph_format.space_after = pt(SP_XS)
            add(p, f"{TONE_ICON.get(e.get('tone'), '★')}  {e.get('label', '')}", FS_AUX, tone, True)
            if e.get("text"):
                q = cell.add_paragraph()
                q.paragraph_format.space_after = pt(SP_XS)
                add_rich(q, e["text"])
            for it in e.get("items", []):
                q = cell.add_paragraph()
                q.paragraph_format.space_after = pt(SP_XS)
                q.paragraph_format.left_indent = pt(SP_M)
                q.paragraph_format.first_line_indent = -pt(SP_M)
                add(q, "•  ", FS_BODY, tone)
                add_lead(q, it.get("title"), it.get("text"))
            after_box()
        elif t in ("points", "steps"):
            for i, it in enumerate(e.get("items", []), 1):
                p = para(doc, after=SP_XS)
                p.paragraph_format.left_indent = pt(SP_L + SP_XS)
                p.paragraph_format.first_line_indent = -pt(SP_L + SP_XS)
                add(p, f"{i}\u2003", FS_BODY, BLUE, True)
                if it.get("title") and it.get("text"):
                    add(p, it["title"], FS_BODY, INK, True)
                    add(p, ("\n" if t == "points" else "：") + it["text"], FS_AUX if t == "points" else FS_BODY,
                        INK2 if t == "points" else INK)
                else:
                    add_lead(p, it.get("title"), it.get("text"))
            para(doc, after=0).paragraph_format.line_spacing = Pt(1)
        elif t == "bullets":
            for it in e.get("items", []):
                p = para(doc, after=SP_XS)
                p.paragraph_format.left_indent = pt(SP_M)
                p.paragraph_format.first_line_indent = -pt(SP_M)
                add(p, "•  ", FS_BODY, INK2)
                add_lead(p, it.get("title"), it.get("text"))
        elif t == "timeline":
            for it in e.get("items", []):
                p = para(doc, after=SP_XS)
                add(p, f"{it.get('time', '')}  ", FS_AUX, BLUE, True)
                if it.get("title"):
                    add(p, it["title"], FS_BODY, INK, True)
                if it.get("text"):
                    add(p, ("：" if it.get("title") else "") + it["text"])
        elif t == "cards":
            items = e.get("items", [])
            tb = doc.add_table(rows=(len(items) + 1) // 2, cols=2)
            for i, it in enumerate(items):
                cell = tb.rows[i // 2].cells[i % 2]
                shade(cell, SURFACE)
                borders(cell, HAIR)
                margins(cell, SP_M)
                p = cell_first(cell)
                p.paragraph_format.space_after = pt(SP_XS)
                add(p, it.get("term", ""), FS_BODY, TONES["key"], True)
                if it.get("def"):
                    q = cell.add_paragraph()
                    q.paragraph_format.space_after = pt(SP_XS)
                    add(q, it["def"], FS_AUX)
                if it.get("example"):
                    q = cell.add_paragraph()
                    q.paragraph_format.space_after = Pt(0)
                    add(q, f"例：{it['example']}", FS_AUX, INK2)
            after_box()
        elif t == "table":
            if e.get("label"):
                para(doc, e["label"], FS_TAG, INK2, after=SP_XS)
            grid(e.get("headers") or [], e.get("rows", []))
            if e.get("note"):
                para(doc, e["note"], FS_TAG, INK2, before=SP_XS, after=SP_XS)
            after_box()
        elif t == "code":
            cell = box(bg="#f3f4f6", border=None)
            p = cell_first(cell)
            if e.get("label"):
                p.paragraph_format.space_after = pt(SP_XS)
                add(p, e["label"], FS_AUX, INK, True)
                p = cell.add_paragraph()
            p.paragraph_format.space_after = Pt(0)
            r = add(p, e.get("text", ""), FS_AUX)
            r.font.name = "Consolas"
            if e.get("note"):
                q = cell.add_paragraph()
                q.paragraph_format.space_before = pt(SP_XS)
                q.paragraph_format.space_after = Pt(0)
                add(q, e["note"], FS_AUX, INK2)
            after_box()
        elif t == "questions":
            for i, q in enumerate(e.get("items", []), 1):
                cell = box(bg="#ffffff")
                p = cell_first(cell)
                p.paragraph_format.space_after = pt(SP_XS)
                add(p, f"{i}. {q.get('q', '')}", FS_BODY, INK, True)
                for tag, key, color in (("思路", "hint", BLUE), ("参考答案", "answer", TONES["example"])):
                    if q.get(key):
                        r = cell.add_paragraph()
                        r.paragraph_format.space_after = pt(SP_XS)
                        add(r, f"{tag}  ", FS_AUX, color, True)
                        add(r, q[key], FS_AUX)
                after_box()
        elif t == "chapters":
            for i, it in enumerate(e.get("items", []), 1):
                p = para(doc, after=SP_XS)
                add(p, f"{i}  ", FS_TAG, INK2)
                add(p, f"{it.get('time', '')}  ", FS_AUX, BLUE, True)
                add(p, it.get("title", ""))
                if it.get("note"):
                    add(p, f"\n{it['note']}", FS_AUX, INK2)
        elif t == "glossary":
            items = e.get("items", [])
            tb = grid(["原词", "中文"], [[it.get("term", ""), it.get("zh", "")] for it in items])
            for i, it in enumerate(items, 1):
                if it.get("note"):
                    q = tb.rows[i].cells[0].add_paragraph()
                    q.paragraph_format.space_after = Pt(0)
                    add(q, it["note"], FS_TAG, INK2)
            after_box()
        elif t == "kp":
            items = e.get("items", [])
            para(doc, kp_summary(items), FS_AUX, INK2, after=SP_XS)
            for it in items:
                p = para(doc, after=SP_XS)
                lv = it.get("level", "")
                if lv:
                    add(p, f"{lv}  ", FS_TAG, TONES.get(LEVEL_TONE.get(lv, ""), INK2), True)
                add(p, it.get("name", ""), FS_BODY, INK, True)
                if it.get("note"):
                    add(p, f"\n{it['note']}", FS_AUX, INK2)
        elif t == "qa":
            for i, it in enumerate(e.get("items", []), 1):
                cell = box(bg="#ffffff")
                p = cell_first(cell)
                p.paragraph_format.space_after = pt(SP_XS)
                add(p, f"标记 {i}", FS_TAG, BLUE, True)
                q = cell.add_paragraph()
                q.paragraph_format.space_after = pt(SP_XS)
                q.paragraph_format.left_indent = pt(SP_M)
                add(q, it.get("point", ""), FS_AUX, INK2)
                r = cell.add_paragraph()
                r.paragraph_format.space_after = Pt(0)
                add_rich(r, it.get("explain", ""))
                after_box()
    doc.core_properties.title = model.get("title", "")
    doc.save(out_path)


# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--format", required=True, choices=["md", "docx", "pdf"])
    a = ap.parse_args()

    def fail(err, hint=""):
        print(json.dumps({"ok": False, "error": err, "hint": hint}, ensure_ascii=False))
        return 1

    try:
        with open(a.model, "r", encoding="utf-8") as f:
            model = json.load(f)
    except Exception as e:
        return fail(f"读模型文件失败：{e}")
    if not model.get("elems"):
        return fail("没有可导出的内容")

    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)

    try:
        if a.format == "md":
            with open(a.out, "w", encoding="utf-8", newline="\n") as f:
                f.write(render_md(model))
        elif a.format == "docx":
            try:
                import docx  # noqa: F401
            except ImportError:
                return fail("缺少 python-docx", "运行 app\\scripts\\setup-python.ps1 安装依赖")
            name, path, _idx = find_cjk_font()
            render_docx(model, a.out, name or "Microsoft YaHei")
        else:
            try:
                import reportlab  # noqa: F401
            except ImportError:
                return fail("缺少 reportlab", "运行 app\\scripts\\setup-python.ps1 安装依赖")
            name, path, idx = find_cjk_font()
            if not path:
                return fail(
                    "找不到可用的中文字体（PDF 必须嵌入中文字体，否则中文会变成方块）",
                    "确认系统里有 C:\\Windows\\Fonts\\msyh.ttc（微软雅黑）或 simhei.ttf",
                )
            render_pdf(model, a.out, path, idx)
    except Exception as e:
        import traceback

        return fail(f"渲染失败：{type(e).__name__}: {e}", traceback.format_exc()[-500:])

    size = os.path.getsize(a.out)
    print(json.dumps({"ok": True, "path": a.out, "bytes": size}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
