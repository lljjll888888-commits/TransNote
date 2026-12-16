# -*- coding: utf-8 -*-
"""端到端验证「AI 对话联网」的工具循环（用户 2026-10-28：对话 AI 接上可联网的工具，免费方案，默认开）。

全程离线、不花钱：
  * 本文件自带一个假的 OpenAI 兼容服务（记下收到的每个请求，按提问里的关键词决定怎么回）；
  * 联网工具用假数据（TN_WEB_FAKE=1，见 runtime/web_tools.py），不连 DuckDuckGo / 维基百科；
  * 起真 exe（`--chat-ask`，与界面同一个 chat::answer），临时数据目录。

四个场景：
  A. 开联网：模型先要查维基百科 → 程序替它查、把结果塞回去 → 模型作答；
     查请求里带了 tools、本轮联网说明插在提问前；第二次请求原样带回 tool_calls + reasoning_content + 工具结果；
     最终回答末尾有「本次联网」和「联网来源」链接。
  B. 关联网（TN_CHAT_WEB=0）：只发一次请求、不带 tools、没有联网说明。
  C. 模型一直要查：最多 3 轮工具，第 4 次请求 tool_choice=none 逼它作答，不会死循环。
  D. 工具失败（模型要读本机地址，被拒绝）：回答前写明"联网没有成功，只根据课堂资料回答"。

用法：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_chat_web.py
"""
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")
VIDEO = "tn-verify-chat-web"
FAILURES = []
REQUESTS = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)
    return cond


def last_user(msgs):
    for m in reversed(msgs):
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            return m["content"]
    return ""


class Mock(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8"))
        REQUESTS.append(body)
        msgs = body.get("messages", [])
        q = last_user(msgs)
        has_tool_result = any(m.get("role") == "tool" for m in msgs)
        forced_answer = body.get("tool_choice") == "none" or "tools" not in body
        if forced_answer or (has_tool_result and "循环" not in q):
            msg = {"role": "assistant", "content": "纳什是美国数学家 [维基百科](https://zh.wikipedia.org/wiki/x)。"}
        elif "本机" in q:
            msg = {"role": "assistant", "content": "", "tool_calls": [{"id": "call_r", "type": "function", "function": {
                "name": "read_url", "arguments": json.dumps({"url": "http://127.0.0.1:9/"})}}]}
        else:
            n = sum(1 for m in msgs if m.get("role") == "tool")
            msg = {"role": "assistant", "content": "", "reasoning_content": f"先查一下（第 {n + 1} 次）",
                   "tool_calls": [{"id": f"call_{n}", "type": "function", "function": {
                       "name": "wikipedia", "arguments": json.dumps({"query": "约翰·纳什", "lang": "zh"}, ensure_ascii=False)}}]}
        resp = {"choices": [{"message": msg, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 100}}
        data = json.dumps(resp, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def ask(data, question, web):
    REQUESTS.clear()
    env = dict(os.environ, TRANSNOTE_DATA_DIR=data, TN_WEB_FAKE="1", TN_CHAT_WEB="1" if web else "0")
    p = subprocess.run([EXE, "--chat-ask", VIDEO, question], capture_output=True, env=env, timeout=300)
    rec = json.load(open(os.path.join(data, "ChatRecords", VIDEO, "chat.json"), encoding="utf-8")) \
        if os.path.exists(os.path.join(data, "ChatRecords", VIDEO, "chat.json")) else {}
    ans = (rec.get("messages") or [{}])[-1].get("content", "")
    return p.returncode, p.stdout.decode("utf-8", "replace") + p.stderr.decode("utf-8", "replace"), ans


def main():
    if not os.path.isfile(EXE):
        print(f"找不到 exe：{EXE}；先跑 build.ps1")
        return 2
    tmp = tempfile.mkdtemp(prefix="tn-chatweb-")
    data = os.path.join(tmp, "data")
    os.makedirs(data)
    port = free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", port), Mock)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        # 先让程序建库，再写 AI 设置（指向假服务）
        subprocess.run([EXE, "--chat-ask", VIDEO, "x"], capture_output=True,
                       env=dict(os.environ, TRANSNOTE_DATA_DIR=data), timeout=120)
        c = sqlite3.connect(os.path.join(data, "data.db"))
        for k, v in {"setting:ai_enabled": "true", "setting:ai_api_key": "test-key-not-real",
                     "setting:ai_base_url": f"http://127.0.0.1:{port}/v1", "setting:ai_model": "deepseek-flash"}.items():
            c.execute("INSERT INTO schema_meta (key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
        c.commit()
        c.close()
        chat_dir = os.path.join(data, "ChatRecords")
        shutil.rmtree(chat_dir, ignore_errors=True)

        print("== A. 开联网：查维基百科 → 作答 ==")
        code, log, ans = ask(data, "纳什是谁？", True)
        check(code == 0, f"exe 成功（exit={code}）{log.strip()[-160:] if code else ''}")
        check(len(REQUESTS) == 2, f"一共发了 2 次请求（实得 {len(REQUESTS)}）")
        if len(REQUESTS) == 2:
            r1, r2 = REQUESTS
            check([t["function"]["name"] for t in r1.get("tools", [])] == ["web_search", "wikipedia", "read_url"],
                  "第 1 次请求带了三个工具")
            check(r1.get("tool_choice") == "auto", "第 1 次 tool_choice=auto")
            m1 = r1["messages"]
            gi = next((i for i, m in enumerate(m1) if m.get("role") == "system" and "本轮可以联网" in str(m.get("content"))), -1)
            check(gi > 0 and m1[gi + 1].get("content") == "纳什是谁？", "联网说明插在本轮提问紧前面（不动第一条系统提示）")
            check(m1[0].get("role") == "system" and "本轮可以联网" not in m1[0]["content"], "第一条系统提示没被改（前缀缓存照常命中）")
            m2 = r2["messages"]
            asst = [m for m in m2 if m.get("role") == "assistant" and m.get("tool_calls")]
            check(len(asst) == 1 and asst[0].get("reasoning_content"), "第 2 次请求原样带回 tool_calls 和 reasoning_content")
            tool = [m for m in m2 if m.get("role") == "tool"]
            check(len(tool) == 1 and tool[0].get("tool_call_id") == "call_0" and "约翰·纳什" in tool[0].get("content", ""),
                  "第 2 次请求带了工具结果（对得上 tool_call_id）")
        check("纳什是美国数学家" in ans, "回答正文落进对话记录")
        check("🔎 本次联网：查维基百科（zh）「约翰·纳什」" in ans, "回答末尾写了本次联网做了什么")
        check("**联网来源**" in ans and "](https://zh.wikipedia.org/wiki/" in ans, "回答末尾附了来源链接")
        check("[web] 查维基百科" in log, "日志里记了联网动作")

        print("\n== B. 关联网：一次请求、不带工具 ==")
        code, log, ans = ask(data, "这节课讲了什么？", False)
        check(code == 0, f"exe 成功（exit={code}）")
        check(len(REQUESTS) == 1 and "tools" not in REQUESTS[0], f"只发 1 次、不带 tools（实得 {len(REQUESTS)} 次）")
        check(not any("本轮可以联网" in str(m.get("content")) for m in REQUESTS[0]["messages"]) if REQUESTS else False,
              "没有联网说明")
        check("联网" not in ans, "回答里没有联网的痕迹")

        print("\n== C. 模型一直要查：最多 3 轮，第 4 次逼它作答 ==")
        code, log, ans = ask(data, "循环测试：一直查", True)
        check(code == 0, f"exe 成功（exit={code}）")
        check(len(REQUESTS) == 4, f"一共 4 次请求（3 轮工具 + 1 次作答，实得 {len(REQUESTS)}）")
        if len(REQUESTS) == 4:
            check([r.get("tool_choice") for r in REQUESTS] == ["auto", "auto", "auto", "none"], "最后一次 tool_choice=none")
            check(sum(1 for m in REQUESTS[3]["messages"] if m.get("role") == "tool") == 3, "最后一次带着 3 条工具结果")
        check("纳什是美国数学家" in ans, "最终还是给出了回答")

        print("\n== D. 工具失败（读本机地址被拒）==")
        code, log, ans = ask(data, "读一下本机那个网页", True)
        check(code == 0, f"exe 成功（exit={code}）")
        check(ans.startswith("> 联网没有成功（不能读取本机或内网地址）"), f"回答开头写明联网失败：{ans[:40]}")
        tool = [m for r in REQUESTS for m in r["messages"] if m.get("role") == "tool"]
        check(tool and "工具失败" in tool[0].get("content", ""), "失败原因也交给了模型")
    finally:
        srv.shutdown()

    print()
    if FAILURES:
        print(f"FAILED（{len(FAILURES)} 项）：")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过：对话联网的工具循环（查 → 塞回 → 作答 / 关闭 / 上限 / 失败）都对。")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
