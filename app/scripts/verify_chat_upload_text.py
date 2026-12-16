# -*- coding: utf-8 -*-
"""复现并回归「AI 对话上传 txt / md 失败」（用户 2026-09-26 报的第 3 个问题）。

根因（实测）：`chat.rs::extract_file_text()` 起解析器时**没有设** PYTHONUTF8 /
PYTHONIOENCODING（起 asr worker 时是设了的），而解析器用
`json.dumps(..., ensure_ascii=False)` 往 stdout 打中文 ——
Windows 上 Python 的 stdout 默认按本地代码页（中文系统 = cp936/gbk）编码，于是：
  ① 内容里有 GBK 编不出来的字符（emoji、∫、✔…）→ print 抛 UnicodeEncodeError
     → stdout 一行 JSON 都没有 → 上层只看到"解析器没有返回结果"→ 用户看到"上传失败"；
  ② 就算编出来了，Rust 按 UTF-8 读 → 中文变问号（`文本（utf-8-sig）` 成了乱码）。
修法两层：解析器/渲染器自己 `reconfigure(encoding="utf-8")`，
Rust 侧统一走 `chat::python_command()`（带 UTF-8 环境 + 不弹黑窗）。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_chat_upload_text.py
"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
SCRIPT = os.path.join(ROOT, "runtime", "extract_text.py")

FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


def call_like_rust(path, with_utf8=False):
    """完全照 Rust 的调用方式跑一遍，返回 (能否解析出 JSON, kind, note, 错误说明)"""
    env = dict(os.environ)
    # 还原成"应用里那样"：把这一轮调试用的 UTF-8 环境变量去掉
    for k in ("PYTHONUTF8", "PYTHONIOENCODING"):
        env.pop(k, None)
    if with_utf8:
        env["PYTHONUTF8"] = "1"
    p = subprocess.run([PY, SCRIPT, path], capture_output=True, env=env)
    stdout = p.stdout.decode("utf-8", "replace")   # Rust 用的是 from_utf8_lossy
    line = next((l for l in reversed(stdout.splitlines()) if l.lstrip().startswith("{")), None)
    if line is None:
        tail = p.stderr.decode("utf-8", "replace").strip().splitlines()[-1:]
        return False, "", "", (tail[0][:150] if tail else "无输出")
    v = json.loads(line)
    return True, v.get("kind", ""), v.get("note", ""), v.get("error", "")


def main():
    # 自己的输出也必须钉成 UTF-8：这个脚本要打印"乱码后的样子"（含 U+FFFD），
    # 而中文 Windows 的 stdout 默认是 gbk —— 不钉的话脚本自己先 UnicodeEncodeError
    # （第一次跑就是这么挂的，正好证明了这个 bug 的机理）。
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass

    tmp = tempfile.mkdtemp(prefix="tn-chatu-")
    cases = {
        "纯英文.txt": "hello world\nthis is a plain text file\n",
        "中文.txt": "这是老师发的讲义，讲的是牛顿三大定律。\n",
        "笔记.md": "# 意大利语第一课\n\n- 名词的性数\n- 动词变位\n",
        "带表情.md": "# 复习清单 ✅\n\n- 重点：函数定义域 📌\n",
        "公式.md": "公式：∫₀¹ x² dx = 1/3，收敛 ✔\n",
    }
    files = {}
    for name, body in cases.items():
        p = os.path.join(tmp, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        files[name] = p

    print("① 不设 PYTHONUTF8（解析器自己也钉了 UTF-8，所以照样要成功）")
    for name, p in files.items():
        ok, kind, note, err = call_like_rust(p)
        flag = "OK  " if (ok and kind == "text") else "FAIL"
        print(f"  {flag} {name:<12} 解析={'成功' if ok else '**没有返回 JSON**'} "
              f"kind={kind or '-'} note={note or '-'} {('err=' + str(err)[:60]) if err else ''}")
        check(ok and kind == "text", f"{name} 能解析成文本")

    print("\n② 设了 PYTHONUTF8=1（Rust 侧现在也会带）")
    for name, p in files.items():
        ok, kind, note, err = call_like_rust(p, with_utf8=True)
        print(f"      {name:<12} 解析={'成功' if ok else '失败'} kind={kind or '-'} note={note or '-'}")
        check(ok and kind == "text", f"{name} 在 UTF-8 模式下能解析成文本")

    print("\n③ 中文内容不能被弄成乱码（note 里应当有正常中文）")
    ok, kind, note, _ = call_like_rust(files["中文.txt"], with_utf8=True)
    check("文本" in note, f"note 是正常中文（实得：{note!r}）")

    print("\n④ Rust 侧所有调项目 Python 的地方都必须走 python_command（别再手写 Command::new）")
    src_dir = os.path.join(ROOT, "src-tauri", "src")
    offenders = []
    for f in sorted(os.listdir(src_dir)):
        if not f.endswith(".rs"):
            continue
        text = open(os.path.join(src_dir, f), encoding="utf-8").read()
        for i, line in enumerate(text.splitlines(), 1):
            # 跳过注释行：注释里提到 `Command::new(&python)` 是在提醒"别改回去"，不是真调用
            if line.lstrip().startswith("//"):
                continue
            if "Command::new(&py" in line or "Command::new(&python" in line:
                offenders.append(f"{f}:{i}")
    check(not offenders,
          f"没有绕过 python_command 的调用（{offenders or '干净'}）")
    for f, marker in (("chat.rs", "python_command(&py)"), ("export.rs", "crate::chat::python_command(&py)")):
        text = open(os.path.join(src_dir, f), encoding="utf-8").read()
        check(marker in text, f"{f} 用的是 {marker}")

    # ---- ⑤ 真的过一遍 exe（同一个 Rust 函数、同一个进程调用方式）----
    #
    # 前面几节是"照 Rust 的方式"从 Python 复现；这一节是**从装好的 exe 里**跑：
    # `transnote-app.exe --chat-selftest <video_id> <file>` 会走
    # chat::extract_file_text()，正是用户点「上传文件」时走的那段代码。
    # 用临时数据目录，不碰真实数据。
    print("\n⑤ 从 exe 里端到端跑一遍（--chat-selftest，临时数据目录）")
    exe = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")
    if not os.path.isfile(exe):
        print("  （跳过：还没构建出 exe）")
    else:
        for name in ("中文.txt", "带表情.md"):
            data = tempfile.mkdtemp(prefix="tn-chatu-data-")
            env = {**os.environ, "TRANSNOTE_DATA_DIR": data, "PYTHONUTF8": "1"}
            p = subprocess.run(
                [exe, "--chat-selftest", "tn-chatupload", files[name]],
                capture_output=True, env=env, timeout=300,
            )
            out = p.stdout.decode("utf-8", "replace")
            line = next((l for l in out.splitlines() if "上传解析" in l), "")
            print(f"      {name:<10} {line.strip() or out.strip()[:120] or p.stderr.decode('utf-8','replace')[:120]}")
            check("kind=text" in line, f"{name}：exe 里也解析成 text")
            check("解析失败" not in line and "unsupported" not in line,
                  f"{name}：没有报解析失败")
            check("文本（" in line, f"{name}：note 是正常中文（不是乱码）")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败：")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("全部通过（txt / md 都能上传并抽到文本）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
