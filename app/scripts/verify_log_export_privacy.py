# -*- coding: utf-8 -*-
"""检查导出的日志包里**没有** API Key（隐私红线）。"""
import glob
import os
import re
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
db = os.path.join(ROOT, "app", "data", "data.db")
c = sqlite3.connect(db)
row = c.execute("SELECT value FROM schema_meta WHERE key='setting:ai_api_key'").fetchone()
key = (row[0] if row else "") or ""
files = sorted(glob.glob(os.path.join(os.path.expanduser("~"), "Desktop", "TransNote-日志-*.txt")),
               key=os.path.getmtime, reverse=True)
if not files:
    print("没找到日志包")
    sys.exit(2)
f = files[0]
text = open(f, encoding="utf-8", errors="replace").read()
print(f"日志包：{os.path.basename(f)}（{len(text)} 字符）")
ok = True
if key.strip():
    # 整串、以及尾部 8 位都查一遍（日志里如果打码也可能留尾巴）
    for probe, label in ((key.strip(), "完整 Key"), (key.strip()[-8:], "Key 尾部 8 位")):
        n = text.count(probe)
        print(f"   {label}：出现 {n} 次")
        if n:
            ok = False
else:
    print("   （库里没有 API Key，跳过）")
# 顺手看看有没有别的敏感字段
for pat, label in ((r"sk-[A-Za-z0-9]{10,}", "sk- 开头的 key"), (r"setting:ai_api_key", "设置项名")):
    n = len(re.findall(pat, text))
    print(f"   {label}：{n} 处")
    if n and "sk-" in pat:
        ok = False
print("\n" + ("通过 ✅ 不泄漏任何密钥" if ok else "❌ 发现疑似泄漏，必须修"))
sys.exit(0 if ok else 1)
