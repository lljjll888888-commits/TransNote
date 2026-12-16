"""静态核对：前端 invoke 的命令名与参数名，是否与后端 Tauri 命令一致。

为什么值得做：Tauri 的命令名写错 → 运行时报 "command not found"；
参数名不匹配 → 报缺参数。两者都不会在编译期暴露，而且分散在十几个调用点，
靠人工看很容易漏。这里做一次机械核对。

用法：
  python scripts/audit_ipc.py
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
TAURI_SRC = os.path.join(ROOT, "src-tauri", "src")
LIB = os.path.join(TAURI_SRC, "lib.rs")
#: 审计范围 = src-tauri/src 下**所有** .rs。
#: 命令可以定义在任意模块里（例如录音 AI 对话在 chat.rs），只扫 lib.rs 会误报"命令不存在"。
RS_FILES = sorted(
    os.path.join(TAURI_SRC, f) for f in os.listdir(TAURI_SRC) if f.endswith(".rs")
)

# ---- 1. 后端：命令名 → 参数名列表 ----
lib = "\n".join(open(f, encoding="utf-8").read() for f in RS_FILES)

# #[tauri::command] ... fn name(args) -> ...
cmd_re = re.compile(
    r"#\[tauri::command\]\s*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)\s*\(([^)]*)\)",
    re.S,
)
commands = {}
for m in cmd_re.finditer(lib):
    name, params = m.group(1), m.group(2)
    names = []
    for p in params.split(","):
        p = p.strip()
        if not p or p.startswith("//"):
            continue
        # 取参数名（`app: AppHandle` → app；`db_path: &Path` → db_path）
        pm = re.match(r"(\w+)\s*:", p)
        if pm:
            names.append(pm.group(1))
    commands[name] = names

# 注册表里的命令（防止"写了函数但忘了注册"）
reg = re.search(r"generate_handler!\[(.*?)\]\)", lib, re.S)
registered = set()
if reg:
    # 先把注册表里的 `// 注释` 去掉再做分割：否则"注释紧跟命令名"的那一项会变成
    # "// 说明\n name" 这种片段，`^\w+$` 匹配不上 → 报一条**假**的"未注册"
    # （2026-10-01 给 license_status 加了行前注释就踩到，白跑一轮排查）。
    reg_body = re.sub(r"//[^\n]*", "", reg.group(1))
    for c in reg_body.split(","):
        c = c.strip().rstrip(",")
        # 允许两种写法：`name`（裸名字）与 `module::name`（定义在别的模块里，
        # 例如 chat::chat_ask）—— 只认裸名字会把模块化的命令误判成"未注册"。
        c = c.split("::")[-1]
        if re.match(r"^\w+$", c):
            registered.add(c)

# ---- 2. 前端：invoke("cmd", {...}) ----
#
# 注意事项（第一版这里报了 27 条假问题）：
#   1. Tauri 2 的 JS 侧约定是 **camelCase**，后端是 snake_case，框架会自动转换。
#      所以比较前必须把两侧都归一化成 snake_case。
#   2. 实参对象里允许**简写属性**（`{ videoId }` 而不是 `{ videoId: videoId }`），
#      正则 `(\w+)\s*:` 会漏掉它们。
#   3. 实参对象里可能有**嵌套对象/数组**（例如 `{ kind: {a:1} }`），
#      用 `[^}]*` 截取会在第一个 `}` 处断掉。
# 所以这里用括号配对来取实参文本，并把每个顶层 key 都收进来。
def camel_to_snake(s: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", s).lower()


def top_level_keys(args_text: str):
    """取实参对象的顶层 key（支持简写、嵌套、字符串里的花括号）

    ⚠️ `args_text` 是**花括号内部**的内容（不含最外层 {}），
    所以顶层分隔符是"深度回到 0"处的逗号。第一版误以为它包含外层花括号，
    导致所有 key 都被丢弃、报出 11 条假问题。
    """
    keys = []
    depth = 0
    in_str = None
    buf = ""
    chunks = []
    i = 0
    while i < len(args_text):
        ch = args_text[i]
        if in_str:
            if ch == "\\":
                buf += args_text[i : i + 2]
                i += 2
                continue
            if ch == in_str:
                in_str = None
            buf += ch
            i += 1
            continue
        if ch in "\"'`":
            in_str = ch
            buf += ch
            i += 1
            continue
        if ch in "{[(":
            depth += 1
            buf += ch
            i += 1
            continue
        if ch in "}])":
            depth -= 1
            buf += ch
            i += 1
            continue
        if ch == "," and depth == 0:
            chunks.append(buf)
            buf = ""
            i += 1
            continue
        buf += ch
        i += 1
    if buf.strip():
        chunks.append(buf)

    for c in chunks:
        c = c.strip()
        if not c:
            continue
        m = re.match(r"([A-Za-z_$][\w$]*)\s*:", c)
        if m:
            keys.append(m.group(1))
            continue
        m2 = re.match(r"^([A-Za-z_$][\w$]*)$", c)
        if m2:
            keys.append(m2.group(1))
    return keys


def extract_args(text: str, start: int):
    """取 `invoke("cmd", { ... })` 里那个参数对象；没有第二参就返回 ""。

    ⚠️ 只看命令名之后**紧跟**的字符：`)` = 无参数，`,` = 后面应当接 `{`。
    不能在整个后续文本里找第一个 `{` —— 那会把后面的模板字符串当成参数对象：
    实测 `invoke("open_media_dir").catch((e) => onLog(`打开目录失败：${e}`))`
    被解析成"传了一个参数 e"，报成致命错误（纯属自己骗自己）。
    """
    i = start
    while i < len(text) and text[i].isspace():
        i += 1
    if i >= len(text) or text[i] != ",":
        return ""
    i += 1
    while i < len(text) and text[i].isspace():
        i += 1
    if i >= len(text) or text[i] != "{":
        return ""
    obj_start = i
    depth = 0
    in_str = None
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "\\":
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in "\"'`":
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[obj_start + 1 : i]
        i += 1
    return ""


calls = []
for f in sorted(os.listdir(SRC)):
    # `.ts` 也要扫：不扫就漏掉非组件模块里的 invoke —— 实测漏过
    # analysisJobs.ts 的 invoke("generate_analysis")（命令名写错也报不出来）。
    if not f.endswith((".ts", ".tsx")):
        continue
    text = open(os.path.join(SRC, f), encoding="utf-8").read()
    for m in re.finditer(r'invoke(?:<[^>]*>)?\(\s*"([a-z_]+)"', text, re.S):
        cmd = m.group(1)
        args = extract_args(text, m.end())
        keys = [camel_to_snake(k) for k in top_level_keys(args)]
        line = text[: m.start()].count("\n") + 1
        calls.append((f, line, cmd, keys))

def main():
    print(f"后端命令: {len(commands)} 个（注册 {len(registered)} 个）")
    print(f"前端调用: {len(calls)} 处")
    print()

    fails = []

    # 写了但没注册
    for name in sorted(commands):
        if registered and name not in registered:
            fails.append(f"[未注册] 后端有 {name} 但 generate_handler! 里没有")

    # 前端调用 must 存在于后端
    for f, line, cmd, keys in calls:
        if cmd not in commands:
            fails.append(f"[命令不存在] {f}:{line} invoke(\"{cmd}\")")
            continue
        backend = commands[cmd]
        # app: AppHandle 由 Tauri 注入，前端不用传
        injected = {"app", "app_handle", "window", "state"}
        expect = [p for p in backend if p not in injected]
        missing = [p for p in expect if p not in keys]
        extra = [k for k in keys if k not in expect and k not in injected]
        if missing:
            fails.append(f"[缺参数] {f}:{line} {cmd}() 少了 {missing}（后端要 {expect}）")
        if extra:
            fails.append(f"[多参数] {f}:{line} {cmd}() 传了后端没有的 {extra}（后端要 {expect}）")

    print("=" * 66)
    if fails:
        print(f"发现问题 {len(fails)} 条：")
        for x in fails:
            print("  - " + x)
        return 1
    print("通过 ✅ 前端命令名与参数名均与后端一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())
