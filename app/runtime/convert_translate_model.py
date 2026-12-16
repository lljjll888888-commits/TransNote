#!/usr/bin/env python3
"""
把上游模型转成 CTranslate2 格式（本项目本地使用）。

⚠️ 模型必须放在**纯 ASCII 路径**下：sentencepiece 的 C++ 层无法处理含中文的
路径，会抛 `RuntimeError: NOT_FOUND: "...": Illegal byte sequence`。
项目路径含中文（D:\\课程\\...），所以统一放应用数据目录。

普通用户不需要它：程序默认直接下载转换好的 NLLB（fetch_models.py）。
要换成 M2M100（MIT，可商用）或自己转换时才用：
  1. 仓库 id 与 revision 写死，模型指纹可复现
  2. 许可清晰（见下表）

支持的模型
----------
  nllb600   facebook/nllb-200-distilled-600M   CC-BY-NC-4.0   约 600 MB
  m2m100    facebook/m2m100_418M               MIT            约 470 MB
  opus-it-en Helsinki-NLP/opus-mt-it-en        CC-BY-4.0      约 70 MB

用法
----
  runtime\\venv\\Scripts\\python.exe runtime\\convert_translate_model.py [nllb600|m2m100|opus-it-en] [--force]

不带参数时转换默认模型（nllb600）。
"""

import os
import subprocess
import sys
import time

os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")


def resolve_models_root():
    env = os.environ.get("TN_MODELS_DIR")
    if env:
        return env
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(local, "local.transnote.desktop", "models")


MODELS_ROOT = resolve_models_root()

# key -> (上游仓库, revision, 许可, 输出目录名, 需要拷贝的 tokenizer 文件)
MODELS = {
    "nllb600": {
        "repo": "facebook/nllb-200-distilled-600M",
        "revision": "f8d333a098d19b4fd9a8b18f94170487ad3f821d",
        "license": "CC-BY-NC-4.0",
        "out": "nllb-200-distilled-600M-ct2",
        "files": [
            "tokenizer.json",
            "tokenizer_config.json",
            "special_tokens_map.json",
            "sentencepiece.bpe.model",
        ],
    },
    "m2m100": {
        "repo": "facebook/m2m100_418M",
        "revision": "55c2e61bbf05dfb8d7abccdc3fae6fc8512fd636",
        "license": "MIT",
        "out": "m2m100-418M-ct2",
        # M2M100 没有 tokenizer.json，用 SentencePiece + vocab.json
        "files": [
            "sentencepiece.bpe.model",
            "vocab.json",
            "special_tokens_map.json",
            "tokenizer_config.json",
        ],
    },
    "opus-it-en": {
        "repo": "Helsinki-NLP/opus-mt-it-en",
        "revision": "0000000000000000000000000000000000000000",  # main
        "license": "CC-BY-4.0",
        "out": "opus-mt-it-en-ct2",
        "files": ["source.spm", "target.spm", "vocab.json"],
    },
}

DEFAULT_MODEL = "nllb600"

# 商业版保护（2026-10-01）：NLLB-200 是 CC-BY-NC-4.0（禁止商用）。
# 卖出去的版本不能"提供一条把 NLLB 下下来的通道"，所以带 TN_COMMERCIAL=1 时
# 直接拒绝转 NLLB，只允许 m2m100（MIT）。自用不加这个环境变量，照旧。
if os.environ.get("TN_COMMERCIAL") and DEFAULT_MODEL == "nllb600":
    DEFAULT_MODEL = "m2m100"


def log(*a):
    print(*a, flush=True)


def find_converter():
    exe = "ct2-transformers-converter.exe" if os.name == "nt" else "ct2-transformers-converter"
    candidate = os.path.join(os.path.dirname(sys.executable), exe)
    return candidate if os.path.isfile(candidate) else exe


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    force = "--force" in sys.argv

    key = args[0] if args else DEFAULT_MODEL
    if key not in MODELS:
        log(f"未知模型 '{key}'。可选：{', '.join(MODELS)}")
        return 2

    spec = MODELS[key]
    target_dir = os.path.join(MODELS_ROOT, "translate", spec["out"])

    log("=" * 70)
    log(f"TransNote —— 翻译模型转换：{key}")
    log("=" * 70)
    log(f"上游      : {spec['repo']}")
    log(f"revision  : {spec['revision']}")
    log(f"许可      : {spec['license']}")
    log(f"输出      : {target_dir}")
    log(f"量化      : int8")
    log("")

    if os.path.isfile(os.path.join(target_dir, "model.bin")) and not force:
        log("模型已存在，跳过。想强制重转请加 --force")
        return 0

    os.makedirs(os.path.dirname(target_dir), exist_ok=True)

    cmd = [
        find_converter(),
        "--model", spec["repo"],
        "--output_dir", target_dir,
        "--quantization", "int8",
        "--copy_files", *spec["files"],
        "--force",
    ]
    # revision 只在给了具体值时传（opus 用 main）
    if not spec["revision"].startswith("0000"):
        cmd += ["--revision", spec["revision"]]

    log("开始转换（首次需下载 PyTorch 权重，可能 3-15 分钟）…")
    log("")
    t0 = time.time()
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        log("")
        log(f"[失败] 转换器退出码 {rc}")
        return rc

    log("")
    log(f"转换完成，用时 {time.time() - t0:.1f}s")

    needed = ["model.bin", "config.json"]
    missing = [f for f in needed if not os.path.isfile(os.path.join(target_dir, f))]

    total = 0
    log("")
    log("产物：")
    for f in sorted(os.listdir(target_dir)):
        p = os.path.join(target_dir, f)
        if os.path.isfile(p):
            size = os.path.getsize(p)
            total += size
            log(f"  {f:34} {size/1048576:8.2f} MB")
    log(f"  {'-' * 46}")
    log(f"  总计 {total/1048576:.1f} MB")

    if missing:
        log("")
        log(f"[警告] 缺少：{', '.join(missing)}")
        return 1

    log("")
    log(f"✓ 模型就绪：{target_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
