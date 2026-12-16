# -*- coding: utf-8 -*-
"""设置页自检：分类显示规则、面板归属、新设置项前后端对得上。

为什么需要它（都是这个项目**真踩过**的坑）
----------------------------------------
1. 设置页按 `data-cat` + `data-pane` 决定"只显示当前分类"。以前新增分类忘了在
   `settings.css`（原 styles.css）里登记显示规则 → **那一页永远空白**（日志里什么都没有，看着像软件坏了）。
2. 前端 `Settings` 类型里的字段（`aiThinking` / `asrLang` / `asrLang2`）必须和
   Rust 快照里的名字一致，否则"设置项看着有、点了没反应"。

静态检查（不启动程序、不需要截图），比"看代码觉得对"靠谱，也比截图稳定。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_settings_rows.py
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
VIEW = os.path.join(ROOT, "src", "SettingsView.tsx")
CSS = os.path.join(ROOT, "src", "settings.css")  # 2026-10-17 样式合并第 7 步：设置页显示规则从 styles.css 搬到这里
RUST = os.path.join(ROOT, "src-tauri", "src", "settings.rs")

FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


def read(p):
    with open(p, encoding="utf-8", errors="replace") as f:
        return f.read()


def main():
    view = read(VIEW)
    css = read(CSS)
    rust = read(RUST)

    print("① 设置分类：CATS 里的每一项都要有显示规则（否则那一页空白）")
    m = re.search(r"const CATS = \[(.*?)\]\s*as const;", view, re.S)
    check(m is not None, "能解析出 CATS 列表")
    cats = re.findall(r'id:\s*"([^"]+)"', m.group(1)) if m else []
    panes_in_css = set(re.findall(r'\[data-cat="([^"]+)"\]\s*\[data-pane="([^"]+)"\]', css))
    print(f"    CATS：{cats}")
    for c in cats:
        check((c, c) in panes_in_css, f'settings.css 里有 [data-cat="{c}"] [data-pane="{c}"] 显示规则')

    print("\n② 面板归属：每个 data-pane 都必须属于某个分类（否则谁也看不到它）")
    # 只看**字面量**：自检代码里有 `.settings-section[data-pane="${cat}"]` 这种模板串，
    # 它不是分类名（第一版就把它当成分类名，报了一条假失败）
    panes = {p for p in re.findall(r'data-pane="([^"]+)"', view) if "$" not in p and "{" not in p}
    for p in sorted(panes):
        check(p in cats, f'data-pane="{p}" 在 CATS 里')

    print("\n③ 新设置项：前端字段名必须在 Rust 快照里真的存在（否则点了没反应）")
    settings_iface = re.search(r"interface Settings \{(.*?)\n\}", view, re.S)
    check(settings_iface is not None, "能解析出前端 Settings 类型")
    fields = set(re.findall(r"^\s*([a-zA-Z][\w]*)\??:", settings_iface.group(1), re.M)) if settings_iface else set()
    # Rust 侧快照用 `"asrLang": ...` 这种 JSON 键名
    rust_keys = set(re.findall(r'"([a-zA-Z][\w]*)"\s*:', rust))
    for name in ("aiThinking", "thinkingLevels", "asrLang", "asrLang2"):
        check(name in fields, f"前端 Settings 里有 {name}")
        check(name in rust_keys, f"Rust settings.rs 快照里有 {name}")

    print("\n④ 行与开关项：界面上真的有这三行，而且在**正确的分类**里")
    # 行 → 应该属于哪个分类。写死在这里是**故意的**：改分类时这条会立刻失败，
    # 提醒改的人"这一行换了地方"，而不是等用户找不到设置项。
    # （2026-09 实测：课程语言/第二语言 属于「录音」分类，不在「转写与翻译」——
    #   它们管的是"识别"，翻译那一页只管译文；写检查脚本时我一开始也记错了。）
    want = {"课程语言": "rec", "第二语言": "rec", "思考档位": "ai"}
    blocks = re.findall(
        r'<div className="settings-section" data-pane="([^"]+)">(.*?)(?=<div className="settings-section"|\Z)',
        view,
        re.S,
    )
    where = {}
    for pane, body in blocks:
        for label in want:
            if f">{label}" in body or f"\n            {label}\n" in body:
                where.setdefault(label, pane)
    for label, pane in want.items():
        got = where.get(label)
        check(got == pane, f"「{label}」在 data-pane={got}（期望 {pane}）")

    print("\n⑤ 不许出现字面量 Markdown（设置页不渲染 Markdown，会原样显示 **）")
    # 只看**真正的界面文本**：以 `*` 或 `//` 开头的是注释行，不算。
    # 为什么要这一条：原正则写成"`>` 后面出现 `**` 就算"，于是注释里
    # `应用到 <html>**` 这种写法会被误报成"界面上有字面量 **"（2026-09-26 实际踩到，
    # 白排查半天）。注释不是用户看到的东西，不该算。
    # 2026-10-20 加严：原规则要求 `**` 和 `>` 在同一行，JSX 文字换行续写时就漏了
    # （「课程词表」那一行写**正确写法**原样显示在界面上，这条检查却报"干净"）。
    # 改成：先把注释（/* … */、{/* … */}、行尾 //）整段抹掉、保留行号，剩下的任何 `**` 都算。
    def strip_comments(src):
        src = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), src, flags=re.S)
        return re.sub(r"(^|\s)//.*$", r"\1", src, flags=re.M)

    stray = [
        f"{os.path.basename(p)}:{i+1}"
        for p in [VIEW]
        for i, line in enumerate(strip_comments(read(p)).splitlines())
        if "**" in line
    ]
    check(not stray, f"SettingsView.tsx 里没有字面量 **（{stray or '干净'}）")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败：")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("全部通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
