# -*- coding: utf-8 -*-
"""实时字幕（Vulkan 版）用的 **GGML 模型**：档位映射 + 自动下载（用户 2026-10-09 定）。

**为什么需要这个模块**：whisper.cpp（Vulkan 版）用的模型文件是 **GGML 格式** ✅，
和 faster-whisper（CT2 格式）**不通用** ⚠️ —— 换成 Vulkan 之后，模型得按 GGML 重新准备 ✅。

**档位（用户 2026-10-09 明确）**：
  · **tiny / base 直接排除** ❌（精度太差，不用考虑 ✅）
  · 实时可选：**small / medium / turbo** ✅
  · 精校仍走 faster-whisper 且**锁死 turbo** ✅（与本模块无关 ✅）

**精度档（用户 2026-10-09 定）**：**small / medium 用 q8_0** ✅（与 f16 一致率 96%，
体积小一半 ✅）；**turbo 用 f16** ✅（最准档，用户明确要求 ✅）。
"""
from __future__ import annotations

import os
import sys

import fetch_models as FM

#: 允许的档位 → GGML 文件名（q8_0）；**tiny/base 已被用户排除，不在表里** ✅
LIVE_GGML = {
    "small": "ggml-small-q8_0.bin",
    "medium": "ggml-medium-q8_0.bin",
    "turbo": "ggml-large-v3-turbo.bin",   # 用户 2026-10-09：turbo 用 f16（最准档）✅
}

#: 给界面/日志用的中文名
LABELS = {"small": "small（快）", "medium": "medium（较准）", "turbo": "turbo（最准、最大）"}


def model_path(alias: str, models_root: str) -> str:
    """返回该档位 GGML 模型应放的位置（不保证存在 ✅）。"""
    return os.path.join(models_root, "ggml", LIVE_GGML[alias])


def ensure_model(alias: str, models_root: str, log=None) -> str:
    """确保模型在本地；缺了就下载 ✅。返回文件路径。

    传进来的档位不在表里（例如 tiny/base）→ 明确报错，而不是"悄悄降级" ✅。
    """
    alias = (alias or "").strip().lower()
    if alias == "large":
        alias = "turbo"
    if alias not in LIVE_GGML:
        raise ValueError(
            f"实时字幕不支持档位 {alias!r}（用户已排除 tiny/base ✅；"
            f"可选：{'/'.join(LIVE_GGML)}）"
        )
    FM.ensure(alias, models_root, log=log)
    return model_path(alias, models_root)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = os.environ.get("TN_LIVE_MODELS_DIR") or os.path.join(
        os.environ.get("TRANSNOTE_DATA_DIR", "."), "models")
    alias = sys.argv[1] if len(sys.argv) > 1 else "small"
    print("可选档位：", ", ".join(f"{k}（{v}）" for k, v in LIVE_GGML.items()))
    print("模型位置：", ensure_model(alias, root, log=print))
