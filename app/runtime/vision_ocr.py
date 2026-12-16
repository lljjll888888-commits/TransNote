# -*- coding: utf-8 -*-
"""图片 / 扫描 PDF → 文字：**云端视觉模型**版（用户 2026-10-08 决定的方案）。

为什么走云端（都有实测依据）：
  · 本地 OCR（RapidOCR / Tesseract）读**印刷体**很好（95%+ ✅），但读**手写**是乱码 ❌
    （用户自己那页意大利语手写笔记实测：字符准确率只有 30–50% ❌）；
  · 本地视觉大模型（Qwen2.5-VL-3B）要额外下 3 GB、DDR4 机器上一页 40–80 秒 ⚠️；
  · 而用户**现有的** DeepSeek Key（模型 `deepseek-flash`）**已经支持图片** ✅，
    实测同一页手写：**4.6 秒、几乎逐字正确** ✅，一张图最多按 384 tokens 计费（几分钱）✅。

这个模块只做两件事，都很小：
  1. `render_pages()`：把 PDF 每页渲染成图片（用 pypdfium2 ✅ 宽松许可，可随包分发）；
     图片文件则直接读入。**没有文字层的 PDF** 才需要走这条路（有文字层直接抽文字更准更便宜）。
  2. `ocr_pages()`：把图片交给**OpenAI 兼容**的视觉接口（DeepSeek 就是这种 ✅），
     返回每页的文本。带重试与超时；失败抛出带原因的异常，调用方据此提示用户 ✅。

命令行用法（自己验证/批量转换都行）：
    python vision_ocr.py <文件> [--out 输出.txt] [--max-pages 4]
读 Key 的顺序：环境变量 TN_VISION_KEY → 数据目录里的设置（setting:ai_api_key）。
"""
from __future__ import annotations

import base64
import io
import json
import os
import sqlite3
import sys
import time
import urllib.request

#: 单页渲染的最大宽度（够看清手写，又能把体积压到几十 KB 级别）
MAX_WIDTH = 1600
#: 一页手写大约几百个词，给足输出空间；太小会被截断。
#: ⚠️ **必须留足思考空间**：`deepseek-flash` 是带推理的模型 ✅，
#: `max_tokens` 是**思考 + 正文**的总预算 —— 实测给 4000 时，第 1 页的思考过程
#: 就把预算吃光（`finish_reason=length`、正文空）❌。
#: **但关掉思考之后（见 THINKING_OFF）4000 完全够**（正文 600 多字 ✅）。
MAX_TOKENS = 4000

#: **提示词要短**（用户 2026-10-09 实测）：长提示会让模型"想很久" ❌ ——
#: 同一页实测 **34.3 秒 → 4.2 秒**（思考 tokens 7526 → 221 ✅）。
PROMPT = (
    "把这张笔记图片里的文字转写成文本：保留原语言与标题层级，公式用 LaTeX，只输出结果。"
)

#: **关掉思考过程**（同上实测：4.2 秒 → **2.9 秒** ✅，识别结果几乎一致 ✅）。
#: 通过请求体里的 `thinking: {"type": "disabled"}` 传（DeepSeek 支持 ✅）；
#: 万一将来这个参数不被支持，请求会报错 → 由调用方决定怎么退化（见 ocr_pages）✅。
THINKING_OFF = {"type": "disabled"}


def _default_paths() -> tuple[str, str, str]:
    """返回 (数据目录, base_url, model)。优先用 App 的配置，取不到给 DeepSeek 默认值。"""
    data = os.environ.get("TRANSNOTE_DATA_DIR") or ""
    key = os.environ.get("TN_VISION_KEY") or ""
    base = os.environ.get("TN_VISION_BASE") or ""
    model = os.environ.get("TN_VISION_MODEL") or ""
    db = os.path.join(data, "data.db") if data else ""
    if db and os.path.isfile(db) and not (key and base and model):
        try:
            c = sqlite3.connect(db)

            def g(k: str) -> str:
                r = c.execute("SELECT value FROM schema_meta WHERE key=?", (k,)).fetchone()
                return (r[0] if r else "") or ""

            key = key or g("setting:ai_api_key")
            base = base or g("setting:ai_base_url") or "https://api.deepseek.com/v1"
            model = model or g("setting:ai_model") or "deepseek-flash"
            c.close()
        except Exception:  # noqa: BLE001
            pass
    return data, base or "https://api.deepseek.com/v1", model or "deepseek-flash"


def get_key() -> str:
    key = os.environ.get("TN_VISION_KEY") or ""
    if key:
        return key
    _, _, _ = _default_paths()
    data = os.environ.get("TRANSNOTE_DATA_DIR") or ""
    db = os.path.join(data, "data.db") if data else ""
    if db and os.path.isfile(db):
        try:
            c = sqlite3.connect(db)
            r = c.execute("SELECT value FROM schema_meta WHERE key='setting:ai_api_key'").fetchone()
            c.close()
            return (r[0] if r else "") or ""
        except Exception:  # noqa: BLE001
            return ""
    return ""


def render_pages(path: str, max_pages: int = 0, scale: float = 1.6):
    """把文件变成 [(页码, PIL 图片), ...]。

    · PDF：逐页渲染（**先看有没有文字层**，调用方自己判断要不要走视觉）；
    · 图片（png/jpg/jpeg/webp/bmp/tif）：就是一页。
    """
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        import pypdfium2 as pdfium  # 宽松许可（Apache/BSD），可随包分发 ✅

        doc = pdfium.PdfDocument(path)
        n = len(doc) if max_pages <= 0 else min(max_pages, len(doc))
        out = []
        for i in range(n):
            img = doc[i].render(scale=scale).to_pil()
            out.append((i + 1, img))
        return out
    from PIL import Image

    return [(1, Image.open(path).convert("RGB"))]


def pdf_text_layer(path: str, max_pages: int = 3) -> str:
    """取 PDF 的**文字层**（没有就返回空串）。有文字层时不该走视觉 —— 直接抽更准更便宜。"""
    try:
        from pypdf import PdfReader

        rd = PdfReader(path)
        parts = []
        for pg in rd.pages[:max_pages]:
            parts.append((pg.extract_text() or "").strip())
        return "\n".join(p for p in parts if p)
    except Exception:  # noqa: BLE001
        return ""


def _encode(img) -> str:
    """把图片压成 JPEG base64（长边压到 MAX_WIDTH，控制 token 与上传体积）。"""
    from PIL import Image

    if max(img.size) > MAX_WIDTH:
        r = MAX_WIDTH / max(img.size)
        img = img.resize((max(1, int(img.size[0] * r)), max(1, int(img.size[1] * r))))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=82)
    return base64.b64encode(buf.getvalue()).decode()


def ocr_pages(images, key: str = "", base: str = "", model: str = "",
              timeout: int = 180, retries: int = 2):
    """把 [(页码, 图片)] 交给视觉模型，返回 {页码: 文本}。"""
    if not key:
        _, base, model = _default_paths()
        key = get_key()
    if not base or not model:
        _, base, model = _default_paths()
    if not key:
        raise RuntimeError("没有配置 API Key（设置页里填 AI Key，或设 TN_VISION_KEY）")

    out: dict[int, str] = {}
    for page_no, img in images:
        body = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": PROMPT},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64," + _encode(img)},
                        },
                    ],
                }
            ],
            "max_tokens": MAX_TOKENS,
            # 关掉思考过程（实测把 34 秒/页压到 2.9 秒/页 ✅）
            "thinking": THINKING_OFF,
        }
        data = json.dumps(body).encode()
        last_err = None
        for attempt in range(retries + 1):
            req = urllib.request.Request(
                base.rstrip("/") + "/chat/completions",
                data=data,
                headers={"Content-Type": "application/json",
                         "Authorization": "Bearer " + key},
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    obj = json.loads(resp.read().decode())
                choice = obj["choices"][0]
                text = (choice["message"].get("content") or "").strip()
                finish = choice.get("finish_reason")
                # 思考过程把预算吃光 → 正文是空的（实测踩过 ✅）。
                # 这时**加倍预算重试一次**，而不是把空页当成"这页没内容"返回 ❌。
                if not text and finish == "length" and attempt < retries:
                    bigger = int(body.get("max_tokens", MAX_TOKENS)) * 2
                    body["max_tokens"] = bigger
                    data = json.dumps(body).encode()
                    last_err = (
                        f"第 {page_no} 页思考过程吃满了 {bigger // 2} tokens，"
                        f"已放大到 {bigger} 重试"
                    )
                    time.sleep(1.0)
                    continue
                out[page_no] = text
                last_err = None
                break
            except Exception as e:  # noqa: BLE001
                detail = ""
                try:
                    detail = e.read().decode()[:300]  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001
                    pass
                last_err = f"{type(e).__name__}: {e} {detail}".strip()
                # 兜底：万一服务端不认 thinking 参数（400 之类），去掉它再试一次 ✅
                if "thinking" in body and ("400" in last_err or "thinking" in last_err.lower()):
                    body.pop("thinking", None)
                    data = json.dumps(body).encode()
                    time.sleep(0.5)
                    continue
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
        if last_err:
            raise RuntimeError(f"第 {page_no} 页识别失败：{last_err}")
    return out


def ocr_file(path: str, max_pages: int = 0, key: str = "", base: str = "",
             model: str = "", prefer_text_layer: bool = True):
    """一步到位：文件 → 文字。

    返回 (文本, 说明)：说明里写清"用的是文字层还是视觉、跑了几页"，供界面显示与日志留痕。
    """
    ext = os.path.splitext(path)[1].lower()
    if prefer_text_layer and ext == ".pdf":
        txt = pdf_text_layer(path)
        if len(txt) > 80:
            return txt, "PDF 自带文字层，直接抽取（未调用视觉）"
    pages = render_pages(path, max_pages=max_pages)
    got = ocr_pages(pages, key=key, base=base, model=model)
    body = "\n\n".join(f"--- 第 {p} 页 ---\n{got[p]}" for p in sorted(got))
    return body, f"视觉识别 {len(got)} 页（模型 {model or '默认'}）"


def main(argv: list[str]) -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(argv) < 2:
        print(__doc__)
        return 2
    path = argv[1]
    out = ""
    max_pages = 0
    for i, a in enumerate(argv):
        if a == "--out" and i + 1 < len(argv):
            out = argv[i + 1]
        if a == "--max-pages" and i + 1 < len(argv):
            max_pages = int(argv[i + 1])
    t0 = time.time()
    text, note = ocr_file(path, max_pages=max_pages)
    dt = time.time() - t0
    print(f"[说明] {note}；耗时 {dt:.1f}s；共 {len(text)} 字符")
    print(text)
    if out:
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"[已写入] {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
