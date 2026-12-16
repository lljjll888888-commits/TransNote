# -*- coding: utf-8 -*-
"""中文输出规范化：**繁体 → 简体**（用户 2026-10-07 反馈"有时候是繁体中文"）。

为什么要单独一个模块：中文有两个产出路径 ——
  · 批量翻译（`asr_worker.py` 的 handle_translate，给字幕/转写稿用）
  · 实时翻译子进程（`live_translate.py`，边录边出中文）
两处都要用同一套规则，所以放这里各 import 一次，避免"只修了一条路"。

为什么会出现繁体：翻译模型 m2m100 的训练语料中英混合，中文侧繁简都有，
偶尔会吐"這個練習"这种繁体写法。这是模型特性，不是设置问题，
所以在**输出侧**统一转简体最省事（离线、免费、不改模型）。

2026-10-19 从 zhconv 换成 OpenCC（`opencc-python-reimplemented`，Apache-2.0）：
zhconv 是 GPLv2+，不想被它限定整个项目的许可证。用的是 OpenCC 的 `t2s`
（只做繁→简字形转换）而**不是** `tw2sp`：后者会把简体原文里的「程序」改成「进程」。
对比：库里 2997 段真实中文译文，t2s 一段都没改（zhconv 还把「那么」误转成「那幺」）。

没装 OpenCC 时**原样返回**：这一步只是锦上添花，绝不能因为它报错而影响翻译。
"""
from __future__ import annotations

_ZH_PREFIXES = ("zh", "chinese", "中文", "cmn")

# OpenCC 实例要读一遍词典（几十毫秒），每句都新建太浪费；第一次用到时建一个，之后复用
_converter = None


def is_chinese_target(target: str) -> bool:
    """目标语言是不是中文（`zh` / `zh-CN` / `中文` 都算）。"""
    t = (target or "").strip().lower()
    return any(t.startswith(p) for p in _ZH_PREFIXES)


def to_simplified(text: str) -> str:
    """繁体 → 简体。出任何问题都原样返回。"""
    if not text:
        return text
    global _converter
    try:
        if _converter is None:
            from opencc import OpenCC  # 纯 Python，无编译依赖（requirements 里已加）
            _converter = OpenCC("t2s")
        return _converter.convert(text)
    except Exception:  # noqa: BLE001
        return text


def normalize(text: str, target: str) -> str:
    """按目标语言决定要不要转简体（非中文目标语言直接原样返回）。"""
    if not is_chinese_target(target):
        return text
    return to_simplified(text)
