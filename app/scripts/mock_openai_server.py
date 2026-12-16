"""本地假的 OpenAI 兼容服务，用来离线验证「生成 → 解析 → 存库 → 显示 → 点击跳转」。

为什么需要它：真实的章节/术语表/摘要生成需要 API key，而这条链路
（尤其是"时间戳能不能真的跳对位置"）不应该等到拿到 key 才第一次运行。
假服务返回**基于真实转写稿构造**的 JSON，所以存进去的时间戳都是真实锚点，
界面上点击跳转能真正验证。

它只实现 `POST /v1/chat/completions`，返回 OpenAI 形状的响应。

用法：
  python scripts/mock_openai_server.py [端口]
  # 然后在设置里把「接口地址」改成 http://127.0.0.1:<端口>/v1
"""
import json
import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# 从提示词里的 "[MM:SS] 文本" 行抽锚点
CUE_RE = re.compile(r"^\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]\s*(.+)$")

ITALIAN_STOP = {
    "il", "lo", "la", "i", "gli", "le", "un", "uno", "una", "di", "a", "da", "in",
    "con", "su", "per", "tra", "fra", "e", "che", "non", "si", "mi", "ti", "ci",
    "vi", "ne", "ho", "hai", "ha", "abbiamo", "avete", "hanno", "sono", "sei", "è",
    "siamo", "siete", "come", "dove", "quando", "cosa", "chi", "ma", "anche", "più",
    "del", "della", "dei", "delle", "dello", "degli", "al", "alla", "ai", "alle",
    "dal", "dalla", "nel", "nella", "questo", "questa", "quello", "quella", "noi",
    "loro", "lui", "lei", "mio", "tuo", "suo", "state", "bene", "tutti", "tutto",
}


def parse_cues(text: str):
    """返回 [(ms, text), ...]"""
    out = []
    for line in text.splitlines():
        m = CUE_RE.match(line.strip())
        if not m:
            continue
        h_or_m, mm, ss, body = m.group(1), m.group(2), m.group(3), m.group(4)
        if ss is None:
            ms = (int(h_or_m) * 60 + int(mm)) * 1000
        else:
            ms = (int(h_or_m) * 3600 + int(mm) * 60 + int(ss)) * 1000
        out.append((ms, body.strip()))
    return out


def pick_words(cues, limit=25):
    """挑出"像术语"的外语词：长度 >=5、不在停用词里、出现 >=1 次"""
    freq = {}
    for _ms, t in cues:
        for w in re.findall(r"[A-Za-zÀ-ÿ']{5,}", t):
            lw = w.lower()
            if lw in ITALIAN_STOP:
                continue
            freq[lw] = freq.get(lw, 0) + 1
    ranked = sorted(freq.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    return ranked


def build_chapters(cues):
    """每 ~6 条切一个章节，标题取该窗口里最长的一个词（够像真章节标题）"""
    if not cues:
        return {"chapters": []}
    step = max(3, len(cues) // 6)
    chapters = []
    for i in range(0, len(cues), step):
        win = cues[i:i + step]
        words = [w for _m, t in win for w in re.findall(r"[A-Za-zÀ-ÿ']{4,}", t)]
        title = max(words, key=len) if words else f"段落 {i // step + 1}"
        chapters.append({
            "start_ms": win[0][0],
            "title": f"[模拟] {title}",
            "note": win[0][1][:40],
        })
    return {"chapters": chapters}


def build_glossary(cues):
    terms = []
    for w, n in pick_words(cues):
        # 找到首次出现的时间点
        first = None
        for ms, t in cues:
            if w in t.lower():
                first = ms
                break
        terms.append({"term": w, "zh": f"[译]{w}", "start_ms": first, "note": f"出现 {n} 次"})
    return {"terms": terms}


def build_summary_points(cues, limit=8):
    out = []
    step = max(1, len(cues) // limit)
    for i in range(0, len(cues), step):
        ms, t = cues[i]
        out.append({"text": f"[模拟要点] {t[:36]}", "refs_ms": [ms]})
    return out[:limit]


def build_merge_from_partials(user: str):
    """合并阶段的输入是"分段的要点"，形如 `- [00:12] 要点文字`。

    注意：这里**不能**再用 parse_cues —— 那不是 cue 行，而是上一轮的要点，
    且时间戳用 [MM:SS] 或 [H:MM:SS] 包裹。抽错了就会返回空要点，
    看起来像"摘要链路坏了"，其实只是假服务写错了。
    """
    pts = []
    for m in re.finditer(r"-\s*\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s*(.+)", user):
        clock, text = m.group(1), m.group(2).strip()
        parts = clock.split(":")
        if len(parts) == 2:
            ms = (int(parts[0]) * 60 + int(parts[1])) * 1000
        else:
            ms = (int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])) * 1000
        pts.append({"text": text[:60], "refs_ms": [ms]})
    return pts


def prompt_of(msgs):
    """把整条消息数组渲染成一个可比较的字符串（用于算前缀重合度）。

    为什么要渲染**全部**消息、而不是取第一条 user：
    多轮对话的前缀重合度取决于"历史是否被逐字重放"，
    只看第一条 user 的话，两轮永远一样，测了等于没测。

    图片按 data URL 的**真实长度**计入：它 base64 之后是几百万字符，
    是整条提示词里最贵的一块，压掉它的长度就等于把这个测试测废了。
    """
    parts = []
    image_chars = 0
    for m in msgs:
        c = m.get("content")
        if isinstance(c, list):
            buf = []
            for p in c:
                if p.get("type") == "text":
                    buf.append(p.get("text", ""))
                else:
                    url = (p.get("image_url") or {}).get("url", "")
                    image_chars += len(url)
                    buf.append("[image_url]" + url)
            c = "".join(buf)
        parts.append(f"<{m.get('role')}>{c}</{m.get('role')}>")
    return "\n".join(parts), image_chars


class Handler(BaseHTTPRequestHandler):
    # 上一次请求的完整提示词（system + user），用来算前缀重合度。
    # 放在类属性上而不是实例属性：ThreadingHTTPServer 每个请求都会新建 handler。
    prev_prompt = None

    def log_message(self, fmt, *args):  # 静音默认日志
        pass

    def do_POST(self):
        try:
            self._do_post()
        except Exception as e:  # 假服务自己出错时要说清楚，否则客户端只看到 EOF
            import traceback

            print(f"[mock][error] {e}\n{traceback.format_exc()}", flush=True)
            try:
                self._send(500, {"error": {"message": f"mock failed: {e}"}})
            except Exception:
                pass

    def _do_post(self):
        # 可选的人为延迟：用来观察界面在"生成中"那几秒的样子（进度提示、禁用态等）。
        #   MOCK_DELAY_SEC=1.5 → 每个请求都慢 1.5 秒（默认 0，跟真服务比已经很快了）
        delay = float(os.environ.get("MOCK_DELAY_SEC") or 0)
        if delay > 0:
            import time as _t
            _t.sleep(delay)
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode("utf-8", "replace")
        try:
            req = json.loads(raw)
        except Exception:
            self._send(400, {"error": {"message": "bad json"}})
            return

        msgs = req.get("messages") or []
        # 只看**纯文本**消息：图片消息的 content 是数组，拿它去 splitlines 会炸。
        # 而且 2026-09 起图片固定在 system 之后，正好是第一条 user，必须跳过它。
        def text_of(role):
            for m in msgs:
                if m.get("role") == role and isinstance(m.get("content"), str):
                    return m["content"]
            return ""

        system = text_of("system")
        user = text_of("user")
        cues = parse_cues(user)

        # 用「任务：…」那一行来判别阶段，比关键字包含更准。
        # 2026-09 提示词重排后，任务指令**在 user 的末尾**（数据在前、任务在后），
        # system 只剩逐字节固定的铁律 —— 所以两个地方都要找。
        task = ""
        for src in (user, system):
            for line in src.splitlines():
                if "任务：" in line:
                    task = line.split("任务：", 1)[1].strip()
                    break
            if task:
                break

        if "合并" in task:
            stage = "merge"
        elif "切分成有意义" in task:
            stage = "chapters"
        elif "抽出" in task and "术语" in task:
            stage = "glossary"
        elif "请提取这一段" in task:
            stage = "summary_chunk"
        elif "整节课的摘要" in task:
            # 2026-10-15：一般长度的课摘要整节一次出（"合并"阶段的任务里也有这几个字，所以排在"合并"之后）
            stage = "summary_whole"
        elif "精讲" in task:
            # ⚠️ 必须排在"答疑"之前：2026-10-15 的讲义提示词里有「没听这节课（或没听懂）的同学」，
            # 按"没听懂"判会被误认成答疑（第一次就是这么错的）
            stage = "structure"
        elif "学生自己标记" in task or "没听懂" in task:
            stage = "qa"
        elif "知识点" in task:
            stage = "concepts"
        else:
            stage = "unknown"
        # 先渲染整条提示词：后面既要用它算前缀重合度，也要知道这张图占了多少字符
        full, image_chars = prompt_of(msgs)

        print(f"[mock] stage={stage} user_cues={len(cues)} task={task[:34]}", flush=True)
        # 答疑：把"收到几处标记"打出来 —— 这是"只发标记段、不整篇发"这条省钱承诺的硬证据
        if stage == "qa":
            marks = [ln for ln in user.splitlines() if ln.startswith("【标记】")]
            print(
                f"[mock] qa_marks={len(marks)} user_chars={len(user)}",
                flush=True,
            )
            # 需要核对"到底发了哪几段"时把 user 原文落到文件（自检脚本会用它断言
            # "没标记的段落根本没发出去"）。平时不写，避免平白产生文件。
            dump = os.environ.get("TN_MOCK_USER_DUMP")
            if dump:
                with open(dump, "a", encoding="utf-8") as f:
                    f.write(f"--- stage={stage} ---\n{user}\n")
        # 消息结构：图片必须**只发一次且放在最后**（用户 2026-09 定的策略）
        print(
            f"[mock] n_msgs={len(msgs)} "
            f"image_msgs={sum(1 for m in msgs if isinstance(m.get('content'), list))} "
            f"img_at={next((i for i, m in enumerate(msgs) if isinstance(m.get('content'), list)), -1)} "
            f"image_chars={image_chars} "
            f"last_role={msgs[-1].get('role') if msgs else '-'}",
            flush=True,
        )
        # 把"思考档位 / 输出上限"打出来：这两个参数是 2026-09 加的，
        # 没有真 Key 也要能验证它们真的被发出去了、值对不对。
        print(
            f"[mock] model={req.get('model')} reasoning_effort={req.get('reasoning_effort')} "
            f"thinking={req.get('thinking')} max_tokens={req.get('max_tokens')} "
            f"temperature={req.get('temperature')}",
            flush=True,
        )

        # ---- 前缀重合度：验证"前缀缓存到底能不能命中"的唯一硬证据 ----
        #
        # DeepSeek 的缓存只认前缀，所以真正要测的不是"发了什么参数"，
        # 而是**两次请求从第 0 个 token 起有多少是逐字节相同的**。
        # 这里把整条消息数组渲染成字符串，和上一次的算最长公共前缀。
        # 提示词重排前这个数字会小得可怜（system 一开头就不一样），
        # 重排后应当≥整份转写稿的长度；多轮对话里应当≈上一次的全部长度。
        if Handler.prev_prompt is not None:
            prev = Handler.prev_prompt
            common = 0
            for a, b in zip(prev, full):
                if a != b:
                    break
                common += 1
            print(
                f"[mock] prefix_common={common} prev_len={len(prev)} cur_len={len(full)} "
                f"image_chars={image_chars}",
                flush=True,
            )
        Handler.prev_prompt = full


        if stage == "chapters":
            payload = build_chapters(cues)
        elif stage == "glossary":
            payload = build_glossary(cues)
        elif stage == "structure":
            # 故意返回**中途断掉的嵌套 JSON**：2026-09 真机上精讲/术语表就是这么报
            # "模型没有返回可解析的 JSON" 的。用它来验证"截断可修补"这条修复真的生效。
            payload = None
        elif stage == "merge":
            pts = build_merge_from_partials(user)
            if not pts:
                pts = build_summary_points(cues, 8)
            payload = {
                "overview": "[模拟] 这是整节课的概述（由本地假服务生成，用于验证链路）。",
                "points": pts,
                "emphasis": [
                    {"text": "[模拟] 老师强调过的内容", "refs_ms": [pts[0]["refs_ms"][0]] if pts and pts[0]["refs_ms"] else []}
                ],
            }
        elif stage == "summary_chunk":
            pts = build_summary_points(cues, 4)
            payload = {"overview": f"[模拟] 分段概述（{len(cues)} 段）", "points": pts}
        elif stage == "summary_whole":
            pts = build_summary_points(cues, 8)
            payload = {
                "overview": f"[模拟] 整节课一次出的摘要（{len(cues)} 段）",
                "points": pts,
                "emphasis": [
                    {"text": "[模拟] 老师强调过的内容", "refs_ms": [pts[0]["refs_ms"][0]] if pts and pts[0]["refs_ms"] else []}
                ],
            }
        elif stage == "qa":
            # 答疑：把用户标记的那几句原样回一个"讲解"，用来验证解析/存库/显示链路。
            # 时间戳从 "【标记】[MM:SS] 文本" 里取，保证是**真实锚点**（能点回原文）。
            items = []
            for line in user.splitlines():
                if not line.startswith("【标记】"):
                    continue
                body = line[len("【标记】"):].strip()
                m = re.match(r"\[(\d{1,2}):(\d{2})(?::(\d{2}))?\]\s*(.+)$", body)
                if not m:
                    continue
                h_or_m, mm, ss, txt = m.group(1), m.group(2), m.group(3), m.group(4)
                ms = (
                    (int(h_or_m) * 60 + int(mm)) * 1000
                    if ss is None
                    else (int(h_or_m) * 3600 + int(mm) * 60 + int(ss)) * 1000
                )
                items.append(
                    {
                        "point": txt.strip(),
                        "explain": f"[模拟] 这句在讲「{txt.strip()[:18]}…」，先记住它的关键词。",
                        "refs_ms": [ms],
                    }
                )
            payload = {"items": items, "advice": "[模拟] 这几处集中说明基础概念还不牢，建议先复习术语表。"}
        elif stage == "concepts":
            words = pick_words(cues, 10)
            payload = {
                "items": [
                    {"name": w, "note": f"[模拟] {w} 是这节课的关键词", "level": "重点", "refs_ms": [ms]}
                    for w, _n in words
                    for ms in [next((m for m, t in cues if w in t.lower()), cues[0][0] if cues else 0)]
                ]
            }
        else:
            payload = {"chapters": []}

        if payload is None:
            # 精讲：返回一段**断在中间的嵌套 JSON**（缺所有闭括号、断在字符串中间），
            # 形状取自真实故障现场。2026-10-15 起精讲是讲义格式（sections → blocks → items），
            # 嵌套比原来的 flows → steps 还深一层：{ [ { [ { [ { "…
            body = (
                '{"title":"加洛林帝国的行政控制流程","sections":[{"heading":"伯爵领与巡查使",'
                '"refs_ms":[0],"blocks":[{"type":"steps","items":[{"title":"将帝国划分为伯爵领。",'
                '"text":"伯爵代表国王管理地方'
            )
        elif "MAGICGARBAGE" in user:
            # 专门用来验证"解析不了时把模型原文落盘"这条诊断路径：
            # 返回一段**根本救不回来**的内容，看错误信息里有没有给出原文文件路径。
            body = "这不是 JSON，我偏要用散文回答：这节课讲了加洛林帝国。"
        else:
            body = json.dumps(payload, ensure_ascii=False)
        # 造一个"部分命中"的 usage：真实 DeepSeek 会回 prompt_cache_hit_tokens /
        # prompt_cache_miss_tokens，这里按 7:3 模拟，用来验证程序端的
        # "命中率解析 → 日志 → 成本行"这条链路真的通。
        prompt_tokens = max(1, len(user) // 4)
        hit = prompt_tokens * 7 // 10
        self._send(200, {
            "id": "mock-1",
            "object": "chat.completion",
            "model": req.get("model", "mock"),
            "choices": [{
                "index": 0,
                "message": {"role": "assistant", "content": body},
                "finish_reason": "stop",
            }],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": len(body) // 4,
                "prompt_cache_hit_tokens": hit,
                "prompt_cache_miss_tokens": prompt_tokens - hit,
            },
        })

    def _send(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 18321
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"mock OpenAI server on http://127.0.0.1:{port}/v1", flush=True)
    print("把设置里的「接口地址」改成上面这个，key 随便填（不校验）", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
