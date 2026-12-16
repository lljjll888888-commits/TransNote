"""端到端验证「导出复习文档」：Rust 组装模型 → Python 渲染 → 文件真的能用。

为什么要有这一个（`verify_export.py` 已经测过渲染器了）：
渲染器那种测法是"直接喂一份我手写的模型 JSON"，它能证明排版对，
**但不能证明 Rust 侧真的把数据分析成了那个形状** —— 字段名写错、时间戳没格式化、
原文版没带上，这些只有走真链路才看得见。所以这里：
  1. 造一个临时数据目录，直接写入四类分析产物（含一份原文版）；
  2. 起真 exe（`--export-analysis <格式> <id> <输出> <类别> [orig]`，与界面按钮同一个 render_to）；
  3. 把产物读回来逐条核对内容。

2026-10-25 起导出**一次只导一类**（界面当前标签 + 内容版本）：这里逐类导出，
并专门核对"摘要的文件里没有精讲的内容"（用户原话：摘要和精讲是合并的，把它们分开）。

用法：
  runtime\\venv\\Scripts\\python.exe scripts\\verify_export_chain.py
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # app\
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")
FAILURES = []
VIDEO = "tn-verify-export"

# 直接写进 analyses 表的内容（形状与程序自己存的一致）
CHAPTERS = [
    {"start_ms": 3000, "title": "加洛林帝国的行政控制流程", "note": "从伯爵领讲起"},
    {"start_ms": 1035000, "title": "巡查使与中央控制", "note": None},
]
GLOSSARY = [
    {"term": "comes", "zh": "伯爵", "start_ms": 12400, "note": "课上给的解释"},
    {"term": "missi dominici", "zh": "巡查使", "start_ms": 600000, "note": None},
]
SUMMARY = {
    "overview": "本节课讲加洛林帝国的行政结构，重点在伯爵领与巡查使。",
    "points": [{"text": "帝国被划分为伯爵领", "refs_ms": [3000]}],
    "emphasis": [{"text": "考试会考伯爵领的职权", "refs_ms": [1035000]}],
}
STRUCTURE = {
    "flows": [{"title": "行政控制流程",
               "steps": [{"text": "将帝国划分为伯爵领。", "refs_ms": [3000]}]}],
    "comparisons": [{"title": "两种态度的变化", "left_title": "初始反应", "right_title": "后来的态度",
                     "rows": [{"aspect": "对改革", "left": "抵触", "right": "接受"}], "refs_ms": [3000]}],
    "highlights": [{"text": "巡查使是中央控制的关键", "refs_ms": [600000]}],
}
# 原文版只放章节，用来验证"原文版分组"确实被带进文档
CHAPTERS_ORIG = [{"start_ms": 3000, "title": "L'impero carolingio", "note": None}]
# 精讲 v2（讲义，2026-10-15）：放在原文版里 —— 同一份文档里新旧两种精讲都要能导出
LESSON_ORIG = {
    "title": "Contee e controllo centrale",
    "subtitle": "Come Carlo Magno governava l'impero",
    "intro": "La lezione spiega le contee e i missi dominici.",
    "sections": [{"heading": "Contee e missi dominici", "refs_ms": [1035000], "blocks": [
        {"type": "para", "text": "Carlo Magno divise l'impero in contee."},
        {"type": "timeline", "items": [{"time": "800", "title": "Incoronazione di Carlo Magno", "text": "Nasce l'impero"}]},
        {"type": "table", "headers": ["Voce", "Conte", "Missus"], "rows": [["Ruolo", "governa la contea", "controlla i conti"]]},
        {"type": "callout", "tone": "warn", "label": "Attenzione", "text": "Il conte non è un vassallo qualsiasi"},
        {"type": "steps", "items": [{"title": "Ispezione", "text": "i missi visitano le contee"}]},
    ]}],
    "key_concepts": [{"term": "comes", "def": "funzionario regio", "refs_ms": [12400]}],
    "questions": [{"q": "Perché servivano i missi?", "hint": "Pensa al controllo", "answer": "Per sorvegliare i conti"}],
    "recap": [{"title": "Contee", "text": "unità amministrative", "refs_ms": [3000]}],
}

# 每一类导出后必须出现的内容（以及**不能**出现的别类内容）
EXPECT = {
    "chapters": ["加洛林帝国的行政控制流程", "巡查使与中央控制", "17:15"],
    "glossary": ["comes", "伯爵", "missi dominici", "巡查使", "课上给的解释"],
    "summary": ["本节课讲加洛林帝国的行政结构", "帝国被划分为伯爵领", "考试会考伯爵领的职权", "本节概览", "老师强调 / 可能考到"],
    "structure": ["行政控制流程", "将帝国划分为伯爵领。", "两种态度的变化", "抵触", "巡查使是中央控制的关键"],
}
MUST_LESSON = ["Contee e controllo centrale", "Carlo Magno divise l'impero in contee",
               "Incoronazione di Carlo Magno", "controlla i conti", "Il conte non è un vassallo qualsiasi",
               "i missi visitano le contee", "funzionario regio", "Perché servivano i missi",
               "Per sorvegliare i conti", "unità amministrative"]


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)
    return cond


def seed(data_dir):
    """建库 + 写一条录音与四类分析产物（含一份原文版）"""
    os.makedirs(data_dir, exist_ok=True)
    db = os.path.join(data_dir, "data.db")
    # 先让程序自己建表（跑一次注定失败的导出即可，schema 会被初始化）
    env = dict(os.environ)
    env["TRANSNOTE_DATA_DIR"] = data_dir
    subprocess.run([EXE, "--export-analysis", "md", "bootstrap", os.path.join(data_dir, "x.md")],
                   capture_output=True, env=env, timeout=120)

    c = sqlite3.connect(db)
    c.execute(
        "INSERT OR REPLACE INTO videometa"
        "(video_id,title,webpage_url,cue_count,has_transcript,transcript_segs,"
        " transcript_lang,created_at,updated_at) VALUES (?,?,?,?,1,?,?,?,?)",
        (VIDEO, "文件分析 2026-09-24 18:34", f"local://{VIDEO}", 3, 3, "it",
         "2026-09-24 18:34:00", "2026-09-24 18:34:00"),
    )
    for i, t in enumerate(["prima", "seconda", "terza"]):
        c.execute(
            "INSERT OR REPLACE INTO transcript_segments"
            "(video_id,seg_index,start_ms,end_ms,text,source) VALUES (?,?,?,?,?,'refined')",
            (VIDEO, i, i * 15000, i * 15000 + 14000, t),
        )
    rows = [
        ("chapters", "chapters", CHAPTERS),
        ("glossary", "glossary", GLOSSARY),
        ("summary", "summary", SUMMARY),
        ("structure", "structure", STRUCTURE),
        ("chapters@orig", "chapters", CHAPTERS_ORIG),
        ("structure@orig", "structure", LESSON_ORIG),
    ]
    for kind, _label, payload in rows:
        c.execute(
            "INSERT OR REPLACE INTO analyses"
            "(video_id,kind,payload,model,created_at,based_on,cache_key) "
            "VALUES (?,?,?,?,?,?,?)",
            (VIDEO, kind, json.dumps(payload, ensure_ascii=False), "deepseek-flash",
             "2026-09-24 18:40:00", "refined", "v2|test"),
        )
    c.commit()
    c.close()


def run(fmt, out, kind="", orig=False):
    env = dict(os.environ)
    env["TRANSNOTE_DATA_DIR"] = DATA
    args = [EXE, "--export-analysis", fmt, VIDEO, out] + ([kind] if kind else []) + (["orig"] if orig else [])
    p = subprocess.run(args, capture_output=True, env=env, timeout=300)
    return (p.returncode,
            p.stdout.decode("utf-8", "replace"),
            p.stderr.decode("utf-8", "replace"))


# 每一类只在自己的产物里出现的整句（用来查"有没有混进别的类别"）。
# 不能拿"伯爵""巡查使"这种短词查 —— 它们本来就同时出现在章节标题、摘要原文里，会误报。
UNIQUE = {
    "chapters": ["巡查使与中央控制"],
    "glossary": ["课上给的解释"],
    "summary": ["本节课讲加洛林帝国的行政结构", "考试会考伯爵领的职权"],
    "structure": ["两种态度的变化", "巡查使是中央控制的关键"],
}


def others(kind):
    """别的类别独有的整句 —— 导出 kind 时一条都不该出现"""
    return [s for k, v in UNIQUE.items() if k != kind for s in v]


def main():
    global DATA
    if not os.path.isfile(EXE):
        print(f"找不到 exe：{EXE}；先跑 app\\scripts\\build.ps1")
        return 2
    DATA = os.path.join(tempfile.gettempdir(), "transnote-verify-export")
    if os.path.isdir(DATA):
        shutil.rmtree(DATA, ignore_errors=True)
    os.makedirs(DATA)
    print(f"临时数据目录：{DATA}")
    seed(DATA)

    # ---- 逐类 Markdown：内容对、而且只有这一类 ----
    print("\n== 逐类导出 Markdown（一次只导一类）==")
    for kind, must in EXPECT.items():
        md = os.path.join(DATA, f"{kind}.md")
        code, out, err = run("md", md, kind)
        if not check(code == 0, f"{kind}：导出成功（exit={code}）{err.strip()[:120]}"):
            continue
        text = open(md, encoding="utf-8").read()
        miss = [s for s in must if s not in text]
        check(not miss, f"{kind}：该有的内容都在 {miss}")
        leak = [s for s in others(kind) if s in text]
        check(not leak, f"{kind}：没有混进别的类别 {leak}")
        check("1035000" not in text, f"{kind}：不出现原始毫秒数")
        check("录音：文件分析 2026-09-24 18:34" in text and "deepseek-flash" in text and "依据 精校转写稿" in text,
              f"{kind}：眉题下写了录音名 / 模型 / 依据哪版转写")
    summary = open(os.path.join(DATA, "summary.md"), encoding="utf-8").read()
    check("17:15" not in summary and "00:03" not in summary, "摘要不带时间点（界面也不显示）")
    check("*摘要*" in summary and "# 文件分析 2026-09-24 18:34" in summary, "摘要：眉题「摘要」+ 标题＝录音名")
    check("| 原词 | 中文 |" in open(os.path.join(DATA, "glossary.md"), encoding="utf-8").read(), "术语表是表格")
    st = open(os.path.join(DATA, "structure.md"), encoding="utf-8").read()
    check("流程 · 行政控制流程" in st and "| 对比项 | 初始反应 | 后来的态度 |" in st, "旧版精讲：流程 + 三列对照表（同界面）")

    # ---- 原文版 ----
    print("\n== 原文版（内容版本 = 原文）==")
    md = os.path.join(DATA, "structure-orig.md")
    code, out, err = run("md", md, "structure", orig=True)
    check(code == 0, f"精讲（原文）导出成功（exit={code}）{err.strip()[:120]}")
    if code == 0:
        text = open(md, encoding="utf-8").read()
        miss = [s for s in MUST_LESSON if s not in text]
        check(not miss, f"讲义（精讲 v2）各类元素都在 {miss}")
        check("*精讲（原文）*" in text, "眉题是「精讲（原文）」")
        check("# Contee e controllo centrale" in text, "讲义有自己的大标题")
        check("## 01 Contee e missi dominici" in text, "小节标题带 01 编号、不带时间点")
        check("巡查使是中央控制的关键" not in text, "原文版里没有混进中文版")
    code, out, err = run("md", os.path.join(DATA, "chapters-orig.md"), "chapters", orig=True)
    check(code == 0 and "L'impero carolingio" in open(os.path.join(DATA, "chapters-orig.md"), encoding="utf-8").read(),
          "章节（原文）单独导出")
    code, out, err = run("md", os.path.join(DATA, "glossary-orig.md"), "glossary", orig=True)
    check(code == 0 and "missi dominici" in open(os.path.join(DATA, "glossary-orig.md"), encoding="utf-8").read(),
          "术语表没有原文版：要原文时导出的就是唯一那一版")

    # ---- DOCX ----
    print("\n== 端到端 DOCX（精讲原文 = 讲义）==")
    docx_path = os.path.join(DATA, "structure-orig.docx")
    code, out, err = run("docx", docx_path, "structure", orig=True)
    check(code == 0, f"导出成功（exit={code}）{err.strip()[:120]}")
    if code == 0:
        import docx

        d = docx.Document(docx_path)
        joined = "\n".join(p.text for p in d.paragraphs) + "\n" + "\n".join(
            c.text for t in d.tables for row in t.rows for c in row.cells)
        miss = [s for s in MUST_LESSON if s not in joined]
        check(not miss, f"讲义内容都在 Word 文档里 {miss}")
        check(abs(d.sections[0].page_width.mm - 210) < 1, "Word 纸张是 A4")

    # ---- PDF ----
    print("\n== 端到端 PDF（摘要）==")
    pdf = os.path.join(DATA, "summary.pdf")
    code, out, err = run("pdf", pdf, "summary")
    check(code == 0, f"导出成功（exit={code}）{err.strip()[:120]}")
    if code == 0:
        import pypdf

        reader = pypdf.PdfReader(pdf)
        flat = "".join("".join((p.extract_text() or "") for p in reader.pages).split())
        check(all("".join(s.split()) in flat for s in EXPECT["summary"]), "摘要内容都在 PDF 里（真文字，不是图片）")
        check(not any("".join(s.split()) in flat for s in others("summary")), "PDF 里也没有别的类别")

    # ---- 失败路径 ----
    print("\n== 失败路径 ==")
    code, out, err = run("md", os.path.join(DATA, "kp.md"), "concepts")
    check(code != 0 and "还没有生成" in err, f"没生成的类别：失败并说明（{err.strip()[:60]}）")
    code, out, err = run("md", os.path.join(DATA, "x.md"))
    check(code != 0 and "导出哪一类" in err, f"没写类别：失败并说明（{err.strip()[:60]}）")
    c = sqlite3.connect(os.path.join(DATA, "data.db"))
    c.execute("DELETE FROM analyses WHERE video_id=?", (VIDEO,))
    c.commit()
    c.close()
    code, out, err = run("md", os.path.join(DATA, "empty.md"), "summary")
    check(code != 0 and "还没有生成" in err, f"分析被删光后：失败并说明（{err.strip()[:60]}）")

    print()
    if FAILURES:
        print(f"FAILED（{len(FAILURES)} 项）：")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过：逐类导出（Rust 组装 → Python 渲染）三种格式都正确，且每份只有一类。")
    print(f"产物留在：{DATA}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
