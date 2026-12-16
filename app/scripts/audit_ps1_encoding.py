# -*- coding: utf-8 -*-
"""自检：app/scripts 下的 .ps1 编码是否安全（这个坑踩过三次，值得一条自动检查）。

规则：
  * PowerShell 5.1 读**不带 BOM** 的 .ps1 时按 ANSI 代码页解码 →
    只要脚本里有中文，就会把字符串引号撑坏，报
    "字符串缺少终止符" / "The string is missing the terminator"，脚本直接跑不起来；
  * 所以每个 .ps1 必须满足其一：**纯 ASCII**，或者 **UTF-8 带 BOM**。
  * 另一个容易踩的地方：给文件加过 BOM 之后，**任何一次编辑都可能把 BOM 弄丢**
    （编辑器按 UTF-8 无 BOM 重写），所以这条检查要放进每次改脚本之后。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\audit_ps1_encoding.py
"""
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
SCRIPTS = os.path.join(ROOT, "scripts")
EXTRA_DIRS = [os.path.dirname(ROOT)]  # 仓库根（根目录的 .ps1 若有也要查）

BOM = b"\xef\xbb\xbf"


def main():
    bad = []
    risky_but_works = []
    checked = 0
    targets = []
    for d in [SCRIPTS] + EXTRA_DIRS:
        if os.path.isdir(d):
            for f in sorted(os.listdir(d)):
                if f.lower().endswith(".ps1"):
                    targets.append(os.path.join(d, f))

    for p in targets:
        checked += 1
        raw = open(p, "rb").read()
        has_bom = raw.startswith(BOM)
        body = raw[3:] if has_bom else raw
        try:
            text = body.decode("utf-8")
            utf8_readable = True
        except UnicodeDecodeError:
            text = body.decode("utf-8", "replace")
            utf8_readable = False
        if not utf8_readable:
            bad.append((p, "不是合法 UTF-8 文本（脚本应当存成 UTF-8）"))
            continue
        if not any(ord(ch) > 127 for ch in text):
            continue  # 纯 ASCII，安全
        if has_bom:
            continue  # 带 BOM，安全
        # 没 BOM 又有非 ASCII：真正的风险是"出现在代码里"（字符串/here-string）。
        # 只出现在 # 注释里的，在 GBK 机器上通常侥幸能跑 —— 单独列成"低风险"，
        # 不当作失败（否则这个检查一上线就有 11 条噪音，没人会看）。
        code_non_ascii = []
        for i, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            # 粗略去掉行尾注释（够用：项目脚本里没有把 # 放进字符串的情况）
            code = line.split("#", 1)[0]
            if any(ord(ch) > 127 for ch in code):
                code_non_ascii.append(i)
        if code_non_ascii:
            bad.append((p, f"代码里有中文但没 BOM（行 {code_non_ascii[:4]}）→ 会解析失败"))
        else:
            risky_but_works.append(os.path.relpath(p))

    print(f"检查了 {checked} 个 .ps1")
    for p, why in bad:
        print(f"  ❌ {os.path.relpath(p)}：{why}")
    if risky_but_works:
        print(f"  ⚠️ {len(risky_but_works)} 个脚本只在**注释**里有中文且没 BOM"
              f"（本机能跑，换代码页可能炸）：")
        for r in risky_but_works[:12]:
            print(f"       {r}")
    if bad:
        print("\n修法：把文件另存为 UTF-8 with BOM（或把代码里的中文改成英文）。")
        return 1
    print("全部安全 ✅（没有'代码里有中文又没 BOM'的脚本）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
