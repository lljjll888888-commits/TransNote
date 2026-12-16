# -*- coding: utf-8 -*-
"""端到端：把翻译任务**真的发给 asr_worker 进程**，断言坏句不再产出复读译文。

为什么不能只跑 verify_translate_quality.py：
  那个脚本是直接调 CTranslate2 —— 参数对不对它能管，但**接线**（worker 的批量循环、
  重试分支、返回结构、写不写空串）它管不着。这次改的恰恰是 worker 里的那段，
  所以必须走真实协议跑一遍：启动 asr_worker.py → 发 {"cmd":"translate"} → 读回 translated。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_translate_worker.py
"""
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")
MODELS = os.path.join(ROOT, "data", "models")
sys.path.insert(0, os.path.join(ROOT, "runtime"))
from mt_quality import is_degenerate  # noqa: E402

FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


#: 断句片段（编的）+ 实测会退化的句子 + 正常句子（回归）
TEXTS = [
    "lettura intendo quella che ha un ritmo lento veloce che diventa la lettura",
    "Squidward come va la caccia",
    "prendiamo 1 1 0 1",
    "il dominio della funzione è l insieme dei numeri reali",
    "buongiorno a tutti",
    "la forza di gravità è una forza fondamentale della natura",
]


def main():
    if not os.path.isdir(os.path.join(MODELS, "translate", "nllb-200-distilled-600M-ct2")):
        print("翻译模型不在（先跑 runtime/convert_translate_model.py）")
        return 2

    env = dict(os.environ)
    env["TN_LIVE_MODELS_DIR"] = MODELS
    env["TN_MODELS_DIR"] = MODELS
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"

    print("启动 asr_worker（真实协议）…")
    p = subprocess.Popen(
        [PY, WORKER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        cwd=os.path.join(ROOT, "runtime"),
    )

    def send(obj):
        p.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        p.stdin.flush()

    def read_until(kind, timeout=300):
        """读到指定 type 的消息（跳过 progress / ready / 日志）"""
        t0 = time.time()
        while time.time() - t0 < timeout:
            line = p.stdout.readline()
            if not line:
                raise RuntimeError("worker 提前退出（stdout 关闭）")
            line = line.strip()
            if not line.startswith("{"):
                continue
            m = json.loads(line)
            if m.get("type") == kind:
                return m
        raise TimeoutError(f"等 {kind} 超时")

    try:
        ready = read_until("ready", timeout=60)
        check(ready.get("type") == "ready", f"worker 就绪（python {ready.get('python')}）")

        t0 = time.time()
        send({"cmd": "translate", "id": "t1", "texts": TEXTS, "source": "it", "target": "zh"})
        res = read_until("translated", timeout=600)
        dt = time.time() - t0
        outs = res.get("texts") or []

        print(f"\n翻译返回 {len(outs)} 条，用时 {dt:.1f}s")
        for src, zh in zip(TEXTS, outs):
            bad, why = is_degenerate(zh)
            print(f"· {src[:52]}")
            print(f"    → {zh}   {'❌退化（' + why + '）' if bad else ''}")

        print()
        check(len(outs) == len(TEXTS), f"段数一一对应（{len(outs)}/{len(TEXTS)}）")
        for i, (src, zh) in enumerate(zip(TEXTS, outs)):
            bad, why = is_degenerate(zh)
            check(not bad, f"第 {i + 1} 条不是退化译文（{why or 'ok'}）")
        # 前三条是修复目标：必须有译文（不能因为兜底就全丢掉）
        for i in range(3):
            check(
                bool((outs[i] or "").strip()),
                f"第 {i + 1} 条（坏句）仍然给出了译文，没有被丢弃",
            )
        # 正常句子必须译成中文
        for i in range(3, len(TEXTS)):
            zh = outs[i] or ""
            check(
                any("\u4e00" <= ch <= "\u9fff" for ch in zh),
                f"第 {i + 1} 条（正常句）译成中文：{zh[:24]}",
            )
        check(dt < 120, f"整批耗时可控（{dt:.1f}s < 120s）")
    finally:
        try:
            send({"cmd": "shutdown"})
        except Exception:  # noqa: BLE001
            pass
        try:
            p.wait(timeout=30)
        except Exception:  # noqa: BLE001
            p.kill()
        err = p.stderr.read() if p.stderr else ""
        for line in (err or "").splitlines():
            if "退化" in line or "翻译完成" in line:
                print("  | " + line.strip())

    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败：")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("全部通过（真实 worker 协议）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
