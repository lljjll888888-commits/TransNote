"""把用户上传的文件抽成"能给 AI 看的文本"（录音 AI 对话用）。

设计要点：
  * **不设类型限制**，但解析不了必须**明说**（`ok=false` + 具体原因 + 建议），绝不静默失败；
  * 文本类：直接读（UTF-8 → GBK 兜底），过长按字符截断并说明；
  * PDF / Word / Excel：用 pypdf / python-docx / openpyxl 抽文本；
  * 图片：抽不出文本，返回 `kind=image`，由 Rust 侧以"图片消息"形式交给模型；
  * 其它（zip / 音视频 / 二进制）：给出明确提示。

用法（Rust 侧一个一个调用，避免常驻进程被大文件拖住）：
    python extract_text.py <文件路径> [--max-chars 60000]
输出：一行 JSON —— {"ok":true,"kind":"text|image|empty","text":"...","chars":N,"note":"..."}
                   或 {"ok":false,"kind":"unsupported","error":"...","hint":"..."}
"""
import argparse
import json
import os
import sys

# ---------------------------------------------------------------------------
# stdout / stderr 一律 UTF-8（**必须**，别删）
#
# 为什么：本脚本往 stdout 打的是 `json.dumps(..., ensure_ascii=False)` —— 里面有中文。
# Windows 上 Python 的 stdout 默认按本地代码页（中文系统 = cp936/gbk）编码，于是：
#   * 文件里有 GBK 编不出来的字符（emoji、∫、✔…）→ print 抛 UnicodeEncodeError
#     → stdout 一行 JSON 都没有 → 调用方只看到"解析器没有返回结果"；
#   * 就算编出来了，Rust 按 UTF-8 读 → 中文变问号。
# 用户 2026-09-26 报的「AI 对话上传 txt / md 都失败」就是这个。
# Rust 侧现在也会带 PYTHONUTF8=1（见 chat.rs::python_command），
# 但这里再钉一次：手工/脚本单独跑这个文件时同样不能出问题。
# 复现与回归：app\scripts\verify_chat_upload_text.py
# ---------------------------------------------------------------------------
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001  （不是 TTY / 老解释器都可能不支持）
        pass

TEXT_EXT = {
    ".txt", ".md", ".markdown", ".rst", ".log", ".csv", ".tsv", ".json", ".jsonl", ".yaml",
    ".yml", ".toml", ".ini", ".cfg", ".conf", ".xml", ".html", ".htm", ".css", ".js", ".jsx",
    ".ts", ".tsx", ".py", ".rs", ".java", ".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rb",
    ".php", ".sh", ".ps1", ".bat", ".cmd", ".sql", ".tex", ".bib", ".srt", ".vtt", ".ass",
    ".m", ".r", ".jl", ".swift", ".kt", ".scala", ".lua", ".pl", ".vue", ".svelte", ".env",
}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
MEDIA_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".wma", ".amr",
             ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".ts"}
ARCHIVE_EXT = {".zip", ".rar", ".7z", ".tar", ".gz", ".xz", ".bz2"}
PPT_EXT = {".ppt", ".pptx"}


def read_text(path):
    """按 UTF-8 读，失败退回 GBK/GB18030（中文 Windows 的老文件常见）。"""
    # 用 with：不然句柄靠 GC 关，Windows 上会一直占着这个文件
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8(replace)"


def extract_pdf(path, max_chars):
    import pypdf
    reader = pypdf.PdfReader(path)
    pages = len(reader.pages)
    parts, used = [], 0
    for i, page in enumerate(reader.pages, 1):
        try:
            t = page.extract_text() or ""
        except Exception as e:  # 单页坏了不影响整份
            t = f"[第 {i} 页解析失败：{e}]"
        if not t.strip():
            continue
        parts.append(f"--- 第 {i} 页 ---\n{t.strip()}")
        used += len(t)
        if used >= max_chars:
            parts.append(f"[已截断：仅取前 {i}/{pages} 页]")
            break
    text = "\n\n".join(parts)
    if not text.strip():
        return None, None, (
            f"这份 PDF 共 {pages} 页，但抽不出文字（很可能是扫描件/纯图片版）。"
            "建议：先做 OCR，或把关键页截图后作为图片上传。"
        )
    return text, f"PDF {pages} 页", None


def extract_docx(path, max_chars):
    import docx
    d = docx.Document(path)
    paras = [p.text.strip() for p in d.paragraphs if p.text and p.text.strip()]
    # 表格里的字也要（学习资料常把重点放表格）
    for ti, table in enumerate(d.tables, 1):
        rows = []
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells]
            if any(cells):
                rows.append(" | ".join(cells))
        if rows:
            paras.append(f"[表 {ti}]\n" + "\n".join(rows))
    text = "\n".join(paras)
    if not text.strip():
        return None, None, "这份 Word 文档里没有文字内容（可能是纯图片/空文档）。"
    return text, f"Word {len(paras)} 段", None


def extract_xlsx(path, max_chars):
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    parts = []
    # 先取表数再 close：关闭之后再读 sheetnames 依赖 openpyxl 的内部实现
    # （旧版本会抛异常，异常会被上层笼统当成"解析失败"，好文件也报错）
    n_sheets = len(wb.sheetnames)
    for ws in wb.worksheets:
        rows = []
        used = 0  # 累计字符数：不要每行重算 sum(len(r) for r in rows)（那是 O(n^2)）
        for row in ws.iter_rows(values_only=True):
            cells = ["" if c is None else str(c) for c in row]
            if any(c.strip() for c in cells):
                line = " | ".join(cells).rstrip(" |")
                rows.append(line)
                used += len(line)
            if used > max_chars:
                rows.append("[该表已截断]")
                break
        if rows:
            parts.append(f"[工作表：{ws.title}]\n" + "\n".join(rows))
    wb.close()
    text = "\n\n".join(parts)
    if not text.strip():
        return None, None, "这个 Excel 里没有可读的单元格内容。"
    return text, f"Excel {n_sheets} 个工作表", None


def extract_pptx(path, max_chars):
    """ppt/pptx：只做最小支持（文本框文字），失败就给明确提示。"""
    import zipfile
    import re
    out = []
    with zipfile.ZipFile(path) as z:
        slides = sorted(n for n in z.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n))
        for n in slides:
            xml = z.read(n).decode("utf-8", errors="ignore")
            texts = re.findall(r"<a:t>(.*?)</a:t>", xml, re.S)
            body = " ".join(t.strip() for t in texts if t.strip())
            if body:
                out.append(f"--- {os.path.basename(n)} ---\n{body}")
    text = "\n\n".join(out)
    if not text.strip():
        return None, None, "这份演示文稿里没有文字（可能是纯图片版）。"
    return text, f"PPT {len(out)} 页有文字", None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--max-chars", type=int, default=60000)
    args = ap.parse_args()

    path = os.path.abspath(args.path)
    ext = os.path.splitext(path)[1].lower()
    name = os.path.basename(path)

    if not os.path.isfile(path):
        print(json.dumps({"ok": False, "kind": "missing",
                          "error": f"文件不存在：{path}"}, ensure_ascii=False))
        return 1

    size = os.path.getsize(path)
    try:
        if ext in IMAGE_EXT:
            print(json.dumps({"ok": True, "kind": "image", "text": "", "chars": 0,
                              "note": f"图片（{size/1024:.0f} KB），将作为图片交给模型查看"},
                             ensure_ascii=False))
            return 0

        if ext in TEXT_EXT:
            text, enc = read_text(path)
            note = f"文本（{enc}）"
            if len(text) > args.max_chars:
                text = text[: args.max_chars] + f"\n\n[已截断：原文件 {len(text)} 字符]"
                note += "，已截断"
            print(json.dumps({"ok": True, "kind": "text", "text": text,
                              "chars": len(text), "note": note}, ensure_ascii=False))
            return 0

        if ext == ".pdf":
            text, note, err = extract_pdf(path, args.max_chars)
        elif ext in (".docx",):
            text, note, err = extract_docx(path, args.max_chars)
        elif ext in (".xlsx", ".xlsm"):
            text, note, err = extract_xlsx(path, args.max_chars)
        elif ext in PPT_EXT:
            if ext == ".ppt":
                text, note, err = None, None, "老版 .ppt 解析不了，请另存为 .pptx 再上传。"
            else:
                text, note, err = extract_pptx(path, args.max_chars)
        elif ext in MEDIA_EXT:
            text, note, err = None, None, (
                "音视频文件：AI 对话只读文字与图片。要问这段内容，"
                "可以用「文件分析」把它转写后再对话。"
            )
        elif ext in ARCHIVE_EXT:
            text, note, err = None, None, "压缩包：请先解压，把里面的文档单独上传。"
        else:
            text, note, err = None, None, (
                f"暂不认识这种格式（{ext or '无扩展名'}）。"
                "可解析：PDF、Word(.docx)、Excel(.xlsx)、PPT(.pptx)、"
                "文本/代码/字幕/CSV/JSON 等，以及图片。"
            )
    except ImportError as e:
        print(json.dumps({"ok": False, "kind": "unsupported",
                          "error": f"缺少解析库：{e}",
                          "hint": "在项目 Python 里执行 pip install pypdf python-docx openpyxl"},
                         ensure_ascii=False))
        return 1
    except Exception as e:  # 解析库自己抛错也要说清楚
        print(json.dumps({"ok": False, "kind": "unsupported",
                          "error": f"解析失败：{type(e).__name__}: {e}",
                          "hint": "文件可能损坏或加密；也可以截图后作为图片上传"},
                         ensure_ascii=False))
        return 1

    if err or not text:
        print(json.dumps({"ok": False, "kind": "unsupported", "error": err or "解析不出内容",
                          "hint": "可以截图后作为图片上传，或先转成文本/txt"}, ensure_ascii=False))
        return 1
    if len(text) > args.max_chars:
        text = text[: args.max_chars] + f"\n\n[已截断：原文件 {len(text)} 字符]"
        note = (note or "") + "，已截断"
    print(json.dumps({"ok": True, "kind": "text", "text": text, "chars": len(text),
                      "note": note or ""}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
