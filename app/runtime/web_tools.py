"""AI 对话的联网工具（用户 2026-10-28：对话 AI 接上可联网的工具，免费方案）。

三个工具，都**免费、不用注册、不用 Key**（用户选"三个都接"）：
  search <关键词>          DuckDuckGo 网页搜索（html.duckduckgo.com 的网页版 —— 不是官方开放接口，可能被限流 / 改版失效）
  wiki <语言> <关键词>      维基百科（官方 MediaWiki 接口，稳定；适合查课程里的概念、人物、年代）
  read <网址>              读取一个网页的正文（只认 http / https；拒绝本机和内网地址）

由 Rust（web_tools.rs）在模型发出工具调用时启动；输出**一行 JSON**：
  {"ok": true, "content": "<交给模型读的文字>", "sources": [{"title": "...", "url": "..."}]}
  {"ok": false, "error": "<给模型和用户看的原因>"}

为什么用 Python 标准库：程序自带的 Python 已经有 urllib / html.parser，不用多带依赖；
Rust 侧没有正则 / HTML 解析库，为这一个功能引进来不值。

返回给模型的文字都**截断过**（搜索 5 条、维基每篇 ≤3000 字、网页 ≤8000 字）：
这些字都要算进用户 DeepSeek Key 的输入费用，不截断一次就可能几万字。

测试：环境变量 TN_WEB_FAKE=1 时不联网，返回固定的假结果（verify_chat_web.py 离线验证工具循环用）。
"""
import html
import ipaddress
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

UA_BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
# 维基百科要求 User-Agent 写明是什么程序（Wikimedia User-Agent policy）
UA_WIKI = "TransNote/1.1 (desktop study app; Windows)"
TIMEOUT = 15
MAX_BYTES = 3 * 1024 * 1024
SEARCH_LIMIT = 5
WIKI_CHARS = 3000
PAGE_CHARS = 8000


def out(obj):
    print(json.dumps(obj, ensure_ascii=False))
    return 0 if obj.get("ok") else 1


def fetch(url, data=None, ua=UA_BROWSER, accept="text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8"):
    req = urllib.request.Request(url, data=data, headers={
        "User-Agent": ua, "Accept": accept, "Accept-Language": "zh-CN,zh;q=0.9,it;q=0.8,en;q=0.7",
    })
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        raw = r.read(MAX_BYTES + 1)[:MAX_BYTES]
        ctype = r.headers.get("Content-Type", "")
        charset = r.headers.get_content_charset()
        final_url = r.geturl()
    if not charset:
        m = re.search(rb'<meta[^>]+charset=["\']?([A-Za-z0-9_\-]+)', raw[:4096], re.I)
        charset = m.group(1).decode("ascii", "ignore") if m else "utf-8"
    try:
        text = raw.decode(charset, errors="replace")
    except LookupError:
        text = raw.decode("utf-8", errors="replace")
    return text, ctype, final_url


def cut(s, n):
    s = s.strip()
    return s if len(s) <= n else s[:n].rstrip() + "……（后文已截断）"


# ---------------------------------------------------------------------------
# DuckDuckGo
# ---------------------------------------------------------------------------
class _DDG(HTMLParser):
    """从 html.duckduckgo.com 的结果页里抠出 标题 / 链接 / 摘要（跳过广告）"""

    def __init__(self):
        super().__init__()
        self.results, self._cur, self._grab, self._ad_depth = [], None, None, 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class", "") or ""
        if tag == "div" and "result--ad" in cls:
            self._ad_depth = 1
        if tag == "a" and "result__a" in cls and not self._ad_depth:
            self._cur = {"title": "", "url": self._real_url(a.get("href", "")), "snippet": ""}
            self.results.append(self._cur)
            self._grab = "title"
        elif tag in ("a", "div") and "result__snippet" in cls and self._cur is not None:
            self._grab = "snippet"

    def handle_endtag(self, tag):
        if tag == "a" and self._grab:
            self._grab = None
        if tag == "div" and self._ad_depth:
            self._ad_depth = 0

    def handle_data(self, data):
        if self._grab and self._cur is not None:
            self._cur[self._grab] += data

    @staticmethod
    def _real_url(href):
        # 结果链接是跳转地址 //duckduckgo.com/l/?uddg=<真实网址>&rut=...
        q = urllib.parse.urlparse(html.unescape(href))
        real = urllib.parse.parse_qs(q.query).get("uddg", [""])[0]
        return real or (("https:" + href) if href.startswith("//") else href)


def tool_search(query):
    if os.environ.get("TN_WEB_FAKE") == "1":
        return {"ok": True, "content": f"[1] 假结果：{query}\n网址：https://example.org/a\n摘要：这是离线测试用的假搜索结果。",
                "sources": [{"title": f"假结果：{query}", "url": "https://example.org/a"}]}
    body = urllib.parse.urlencode({"q": query, "kl": "wt-wt"}).encode()
    page, _, _ = fetch("https://html.duckduckgo.com/html/", data=body)
    p = _DDG()
    p.feed(page)
    res = [r for r in p.results if r["url"].startswith("http")][:SEARCH_LIMIT]
    if not res:
        if "anomaly" in page.lower() or "captcha" in page.lower():
            return {"ok": False, "error": "DuckDuckGo 暂时限制了访问（请求太频繁），过一会儿再试"}
        return {"ok": True, "content": f"没有搜到和「{query}」相关的网页。", "sources": []}
    lines = []
    for i, r in enumerate(res, 1):
        lines.append(f"[{i}] {' '.join(r['title'].split())}\n网址：{r['url']}\n摘要：{' '.join(r['snippet'].split())}")
    return {"ok": True, "content": "\n\n".join(lines),
            "sources": [{"title": " ".join(r["title"].split()), "url": r["url"]} for r in res]}


# ---------------------------------------------------------------------------
# 维基百科
# ---------------------------------------------------------------------------
def tool_wiki(lang, query):
    lang = (lang or "zh").strip().lower()
    if not re.fullmatch(r"[a-z]{2,3}(-[a-z]+)?", lang):
        lang = "zh"
    if os.environ.get("TN_WEB_FAKE") == "1":
        url = f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(query)}"
        return {"ok": True, "content": f"《{query}》（{lang} 维基百科，假数据）：离线测试用的条目正文。",
                "sources": [{"title": f"{query} - 维基百科", "url": url}]}
    api = f"https://{lang}.wikipedia.org/w/api.php"
    q = urllib.parse.urlencode({"action": "query", "list": "search", "srsearch": query, "srlimit": 2,
                                "format": "json", "utf8": 1})
    data = json.loads(fetch(f"{api}?{q}", ua=UA_WIKI, accept="application/json")[0])
    hits = [h["title"] for h in data.get("query", {}).get("search", [])]
    if not hits:
        return {"ok": True, "content": f"{lang} 维基百科里没有找到「{query}」。可以换个语言（比如 it / en / zh）或换个说法再查。",
                "sources": []}
    parts, sources = [], []
    for t in hits:
        q2 = urllib.parse.urlencode({"action": "query", "prop": "extracts", "explaintext": 1, "redirects": 1,
                                     "titles": t, "format": "json", "utf8": 1})
        pages = json.loads(fetch(f"{api}?{q2}", ua=UA_WIKI, accept="application/json")[0]).get("query", {}).get("pages", {})
        for pg in pages.values():
            title = pg.get("title", t)
            text = pg.get("extract") or ""
            if not text.strip():
                continue
            url = f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(title.replace(' ', '_'))}"
            parts.append(f"《{title}》（{lang} 维基百科）\n网址：{url}\n{cut(text, WIKI_CHARS)}")
            sources.append({"title": f"{title} - 维基百科", "url": url})
    if not parts:
        return {"ok": True, "content": f"{lang} 维基百科里「{query}」相关条目没有正文。", "sources": []}
    return {"ok": True, "content": "\n\n".join(parts), "sources": sources}


# ---------------------------------------------------------------------------
# 读网页
# ---------------------------------------------------------------------------
class _Text(HTMLParser):
    """网页 → 正文。跳过脚本 / 样式和导航、页眉页脚、侧栏、表单（菜单字很多、却没用，还要算进 Key 的费用）；
    有 <main> / <article> 时优先只取它里面的字（大多数新闻、博客、维基都有）。"""
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "head",
            "nav", "header", "footer", "aside", "form", "menu", "button"}
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "blockquote", "pre"}
    MAIN = {"main", "article"}

    def __init__(self):
        super().__init__()
        self.out, self.main_out, self.skip, self.main, self.title, self._in_title = [], [], 0, 0, "", False

    def _emit(self, s):
        self.out.append(s)
        if self.main:
            self.main_out.append(s)

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        if tag in self.MAIN:
            self.main += 1
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK and not self.skip:
            self._emit("\n")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag in self.BLOCK and not self.skip:
            self._emit("\n")
        if tag in self.MAIN and self.main:
            self.main -= 1

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self.skip:
            self._emit(data)

    def text(self):
        main = "".join(self.main_out)
        return main if len(main.strip()) >= 300 else "".join(self.out)


def _public_host(url):
    """只读公网网页：本机 / 内网 / 保留地址一律拒绝（防止网页内容诱导程序去读你电脑上的服务）"""
    host = urllib.parse.urlparse(url).hostname or ""
    if not host or host == "localhost" or host.endswith(".local"):
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return True  # 解析失败交给真正的请求去报错
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            return False
    return True


def tool_read(url):
    url = (url or "").strip()
    if not re.match(r"^https?://", url, re.I):
        return {"ok": False, "error": "只能读取 http / https 开头的网址"}
    if not _public_host(url):
        return {"ok": False, "error": "不能读取本机或内网地址"}
    if os.environ.get("TN_WEB_FAKE") == "1":
        return {"ok": True, "content": f"网页 {url} 的正文（假数据）。", "sources": [{"title": url, "url": url}]}
    page, ctype, final = fetch(url)
    if "html" not in ctype and "text" not in ctype:
        return {"ok": False, "error": f"这个网址不是网页（{ctype or '未知类型'}），读不了"}
    p = _Text()
    p.feed(page)
    text = html.unescape(p.text())
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    title = " ".join(html.unescape(p.title).split()) or final
    if len(text) < 40:
        return {"ok": False, "error": "这个网页几乎没有可读的正文（可能要登录，或内容是脚本动态生成的）"}
    return {"ok": True, "content": f"《{title}》\n网址：{final}\n{cut(text, PAGE_CHARS)}",
            "sources": [{"title": title, "url": final}]}


def main(argv):
    if len(argv) < 2:
        return out({"ok": False, "error": "用法：web_tools.py search <关键词> | wiki <语言> <关键词> | read <网址>"})
    cmd = argv[1]
    try:
        if cmd == "search" and len(argv) >= 3:
            return out(tool_search(" ".join(argv[2:])))
        if cmd == "wiki" and len(argv) >= 4:
            return out(tool_wiki(argv[2], " ".join(argv[3:])))
        if cmd == "read" and len(argv) >= 3:
            return out(tool_read(argv[2]))
        return out({"ok": False, "error": f"不认识的工具调用：{' '.join(argv[1:])[:80]}"})
    except urllib.error.HTTPError as e:
        return out({"ok": False, "error": f"网站返回 {e.code}（{e.reason}）"})
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as e:
        reason = getattr(e, "reason", e)
        if "CERTIFICATE" in str(reason).upper():
            # 网站自己的证书链不完整 / 过期（浏览器会自动补，Python 不会）。不为此关掉校验：读到的内容可能被篡改
            return out({"ok": False, "error": "这个网站的安全证书有问题，读不了（换一个来源，或用 search / wiki）"})
        return out({"ok": False, "error": f"连不上网站（{reason}）—— 检查网络；DuckDuckGo / 维基百科在中国大陆访问不了"})
    except Exception as e:  # noqa: BLE001
        return out({"ok": False, "error": f"联网工具出错：{type(e).__name__}: {e}"})


if __name__ == "__main__":
    sys.exit(main(sys.argv))
