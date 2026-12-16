# -*- coding: utf-8 -*-
"""发布前的泄密检查：要公开的东西里有没有 API Key、令牌、私钥、数据库、录音、个人信息。

  python app\\scripts\\scan_secrets.py --dir <目录或单个文件>   # 安装包内容、安装程序
  python app\\scripts\\scan_secrets.py --git <分支或提交>        # 该分支能到达的**全部历史**，含提交信息

查四类：
  1. 真 Key：从本机 app\\data\\data.db 读出来逐字节比对（没有数据库就跳过，会说明）；
  2. 样子像密钥的：sk- / GitHub / Hugging Face / Google / AWS 令牌、PEM 私钥；
  3. 个人信息：常见邮箱、当前 Windows 用户名，以及私有词表里的词
     （工作区 TransNote-开发资料\\隐私词.txt，每行一个，不进仓库）；
  4. 真实课堂内容：文本文件里有没有和本机数据库的转写 / 译文 / 分析 / 对话连续重合的句子
     （外文连续 7 个词、中文连续 14 个字）。测试样句要自己编，不要从课上抄。

只报告"哪一类、在哪个文件"，**从不打印命中的内容**。有命中就返回 1，make-installer.ps1 和
publish-github.ps1 据此停下。
"""
import argparse
import os
import re
import sqlite3
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(APP)

PATTERNS = {
    "sk- 开头的 API Key": rb"(?<![A-Za-z0-9])sk-(?=[A-Za-z0-9_\-]*\d)[A-Za-z0-9_\-]{24,}",
    "GitHub 令牌": rb"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{36}",
    "Hugging Face 令牌": rb"(?<![A-Za-z0-9])hf_[A-Za-z0-9]{34}(?![A-Za-z0-9])",
    "Google API Key": rb"(?<![A-Za-z0-9])AIza[0-9A-Za-z_\-]{35}(?![A-Za-z0-9_\-])",
    "AWS Key": rb"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![A-Za-z0-9])",
}
PEM = rb"-----BEGIN [A-Z ]*PRIVATE KEY-----\s+[A-Za-z0-9+/=]{40}"
EMAIL = rb"[A-Za-z0-9._%+\-]+@(?:gmail|qq|163|126|outlook|hotmail|icloud)\.com"
BAD_EXT = {".db", ".db-wal", ".db-shm", ".wav", ".m4a", ".mp3", ".mp4", ".webm", ".mkv"}
# 别人写的库里自带示例密钥、作者邮箱和测试音频；这里只查真 Key、用户名和私有词
THIRD_PARTY = re.compile(r"site-packages|[\\/]runtime[\\/]python[\\/]|node_modules|THIRD-PARTY-NOTICES|(yt-dlp|qjs)", re.I)


TEXT_EXT = {".rs", ".ts", ".tsx", ".js", ".mjs", ".py", ".ps1", ".cmd", ".md", ".html", ".css", ".txt", ".yml", ".nsi"}


def phrases(text: str):
    """连续 7 个词 / 连续 14 个汉字；同一个字反复出现的不算。"""
    w = re.findall(r"[a-zà-ÿ]+", text.lower())
    for i in range(len(w) - 6):
        if len(set(w[i : i + 7])) > 3 and len("".join(w[i : i + 7])) >= 20:
            yield " ".join(w[i : i + 7])
    for run in re.findall(r"[\u4e00-\u9fff]{14,}", text):
        for i in range(len(run) - 13):
            if len(set(run[i : i + 14])) > 4:
                yield run[i : i + 14]


def class_phrases() -> set[int]:
    db = os.path.join(APP, "data", "data.db")
    if not os.path.isfile(db):
        return set()
    c = sqlite3.connect("file:" + db.replace("\\", "/") + "?mode=ro", uri=True)
    out: set[int] = set()
    for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        if t == "schema_meta":
            continue
        for col in [x[1] for x in c.execute(f'PRAGMA table_info("{t}")').fetchall()]:
            # 按行读并把相邻行接起来：一句话常被切成两段
            rows = c.execute(f'SELECT "{col}" FROM "{t}" WHERE typeof("{col}")=\'text\'')
            while chunk := rows.fetchmany(2000):
                out.update(hash(p) for p in phrases(re.sub(r'"\w+"\s*:', " ", "\n".join(x[0] for x in chunk))))  # 去掉 JSON 字段名
    print(f"真实课堂内容：{len(out)} 个片段，用来比对")
    return out


def real_secrets() -> dict[str, bytes]:
    db = os.path.join(APP, "data", "data.db")
    if not os.path.isfile(db):
        print("（没有 app\\data\\data.db，跳过真 Key 比对）")
        return {}
    c = sqlite3.connect("file:" + db.replace("\\", "/") + "?mode=ro", uri=True)
    out = {}
    for k, v in c.execute("SELECT key, value FROM schema_meta"):
        v = str(v or "")
        if re.search(r"key|token|secret|password", k, re.I) and len(v) >= 12 and "hotkey" not in k.lower():
            out[k] = v.encode()
    print(f"真 Key：读到 {len(out)} 个，用来逐字节比对")
    return out


def private_words() -> list[bytes]:
    words = [os.environ.get("USERNAME", "")]
    p = os.path.join(os.path.dirname(REPO), "TransNote-开发资料", "隐私词.txt")
    if os.path.isfile(p):
        words += open(p, encoding="utf-8-sig").read().splitlines()
    return [w.strip().encode() for w in words if len(w.strip()) >= 4]


class Scanner:
    def __init__(self) -> None:
        self.secrets = real_secrets()
        self.words = private_words()
        self.class_text = class_phrases()
        self.hits: set[tuple[str, str]] = set()
        self.count = 0

    def check(self, name: str, data: bytes) -> None:
        self.count += 1
        third = bool(THIRD_PARTY.search(name))
        if os.path.splitext(name)[1].lower() in BAD_EXT and not third:
            self.hits.add(("数据库 / 录音 / 视频文件", name))
        for k, v in self.secrets.items():
            for enc in (v, v.decode().encode("utf-16-le")):
                if enc in data or enc[: len(enc) * 2 // 3] in data:
                    self.hits.add((f"!!! 真 Key（{k}）", name))
        for w in self.words:
            # 二进制里 4 字节的偶然碰撞不算数：要求前后不是字母数字
            if re.search(rb"(?<![A-Za-z0-9])" + re.escape(w) + rb"(?![A-Za-z0-9])", data) or w.decode().encode(
                "utf-16-le"
            ) in data:
                self.hits.add(("个人信息（用户名 / 私有词表）", name))
        if third:
            return
        for label, pat in PATTERNS.items():
            if re.search(pat, data):
                self.hits.add((label, name))
        if re.search(PEM, data):
            self.hits.add(("PEM 私钥", name))
        if re.search(EMAIL, data):
            self.hits.add(("个人邮箱", name))
        if self.class_text and os.path.splitext(name)[1].lower() in TEXT_EXT:
            if any(hash(p) in self.class_text for p in phrases(data.decode("utf-8", "replace"))):
                self.hits.add(("真实课堂内容", name))

    def report(self) -> int:
        print(f"检查了 {self.count} 个文件 / 对象")
        for label, name in sorted(self.hits):
            print(f"  命中  {label}  ←  {name}")
        print("不通过 ❌ 先处理上面这些再发布" if self.hits else "通过 ✅ 没有发现密钥或个人信息")
        return 1 if self.hits else 0


def scan_git(s: Scanner, ref: str, git: str) -> None:
    run = lambda *a, **k: subprocess.run([git, "-C", REPO, *a], capture_output=True, check=True, **k).stdout  # noqa: E731
    names = {}
    for line in run("rev-list", "--objects", ref).decode("utf-8", "replace").splitlines():
        sha, _, name = line.partition(" ")
        names[sha] = name
    blob = run("cat-file", "--batch", input="\n".join(names).encode())
    i = 0
    while i < len(blob):
        end = blob.index(b"\n", i)
        sha, kind, size = blob[i:end].split()
        data = blob[end + 1 : end + 1 + int(size)]
        i = end + 2 + int(size)
        if kind != b"tree":
            s.check(names.get(sha.decode()) or f"提交 {sha.decode()[:8]}", data)


def main() -> int:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--dir")
    g.add_argument("--git")
    ap.add_argument("--git-exe", default="git")
    a = ap.parse_args()
    s = Scanner()
    if a.git:
        scan_git(s, a.git, a.git_exe)
    elif os.path.isfile(a.dir):
        s.check(os.path.basename(a.dir), open(a.dir, "rb").read())
    elif os.path.isdir(a.dir):
        for root, _dirs, files in os.walk(a.dir):
            for f in files:
                p = os.path.join(root, f)
                with open(p, "rb") as fh:
                    s.check(os.path.relpath(p, a.dir), fh.read())
    else:
        print(f"找不到：{a.dir}")
        return 2
    return s.report()


if __name__ == "__main__":
    sys.exit(main())
