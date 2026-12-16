# -*- coding: utf-8 -*-
"""验证「中文输出统一转简体」真的生效（用户 2026-10-07：有时候是繁体）。

做法：直接问 worker 翻译两句真实课堂意大利语（其中一句是老师骂人的俚语，
翻译质量本来就差），检查：
  ① 能正常出译文；
  ② 译文里**没有繁体字**（用一份常见繁体字检查表）；
  ③ zh_norm 模块本身对繁体样本有效。
"""
import json
import os
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")
sys.path.insert(0, os.path.join(ROOT, "runtime"))

# 常见繁体字（够了：出现任何一个就说明没转干净）
TRAD = "這個練習發們覺對時間應該樣為與後從沒發現問題學會圖書館電腦軟體網路"

print("① zh_norm 模块本身：")
import zh_norm  # noqa: E402

sample = "這個練習是他發明的，讓我們一起學習，發現問題後從圖書館借電腦。"
out = zh_norm.to_simplified(sample)
print("   繁体输入：", sample)
print("   转换输出：", out)
bad = [c for c in out if c in TRAD]
print("   残留繁体字：", bad or "无 ✅")
print("   非中文目标语言不受影响：", zh_norm.normalize("This is English", "en") == "This is English")

print("\n② 真模型翻译（it→zh）：")
env = dict(os.environ)
env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
            "TRANSNOTE_DATA_DIR": os.path.join(ROOT, "data")})
# 和程序一致：Rust 侧（asr.rs）给 worker 传 TN_MODELS_DIR=data\models；没设时 worker 会去 runtime\models 找、报"模型不存在"
env.setdefault("TN_MODELS_DIR", os.path.join(ROOT, "data", "models"))
req = {
    "id": "1", "cmd": "translate",
    "texts": ["Domani facciamo un esercizio simile a questo.",
              "Aprite il libro a pagina trenta e leggete il testo."],
    "source": "it", "target": "zh", "model": "nllb", "batch_size": 8,
}
p = subprocess.run([PY, WORKER], input=json.dumps(req) + "\n", capture_output=True,
                   text=True, encoding="utf-8", errors="replace", env=env, timeout=1200)
got = None
for line in (p.stdout or "").splitlines():
    line = line.strip()
    if not line.startswith("{"):
        continue
    try:
        obj = json.loads(line)
    except Exception:  # noqa: BLE001
        continue
    if obj.get("type") == "translated":
        got = obj
    elif obj.get("type") == "error":
        print("   ❌ 报错：", obj.get("message"))
        sys.exit(1)
if got is None:
    print("   ❌ 没拿到译文；stderr 尾部：", (p.stderr or "")[-300:])
    sys.exit(1)
ok = True
for t in got.get("texts", []):
    bad = [c for c in t if c in TRAD]
    print(f"   译文：{t}")
    print(f"        残留繁体字：{bad or '无 ✅'}")
    if bad:
        ok = False
print("\n" + ("通过 ✅" if ok else "不通过 ❌"))
sys.exit(0 if ok else 1)
