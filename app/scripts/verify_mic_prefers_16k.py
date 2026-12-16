# -*- coding: utf-8 -*-
"""回归测试：同一支蓝牙耳机的免提通路有 16 kHz / 8 kHz 两条时，必须稳定选 **16 kHz**。

为什么要有它（用户 2026-10-04 发现的现象）：PortAudio 枚举顺序每次可能不一样，
老代码"同优先级先到先得"，于是设置页里的耳机麦克风一会儿是 16 kHz、一会儿是 8 kHz。
8 kHz 会把 4 kHz 以上频段整个丢掉，语音识别明显更差。

这里不依赖真实硬件：把 sounddevice 换成一张**假的设备表**（两种顺序各测一遍），
再看 handle_audio_devices 给出的列表。这样换机器、换耳机都能复跑。
"""
import io
import json
import os
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "runtime"))


class FakeSD:
    """假的 sounddevice：只实现 query_devices / query_hostapis。"""

    def __init__(self, devices, hostapis):
        self._d = devices
        self._h = hostapis

    def query_devices(self, *a, **k):
        return self._d

    def query_hostapis(self, *a, **k):
        return self._h


HOSTAPIS = [{"name": "MME"}, {"name": "Windows DirectSound"},
            {"name": "Windows WASAPI"}, {"name": "Windows WDM-KS"}]


def dev(name, hostapi, ch=1, sr=8000):
    return {"name": name, "hostapi": hostapi, "max_input_channels": ch,
            "default_samplerate": float(sr)}


BT16 = "耳机 (@System32\\drivers\\bthhfenum.sys,#2;%1 Handsfree)"
BT8 = "Input (@System32\\drivers\\bthhfenum.sys,#4;%1 Handsfree)"
MIC = "麦克风阵列 (Senary Audio)"


def run_case(label, devices):
    import asr_worker
    asr_worker.sd = FakeSD(devices, HOSTAPIS)  # 替换掉模块里的 sounddevice 引用
    got = {}
    orig = asr_worker.emit
    asr_worker.emit = lambda obj: got.update(obj)
    try:
        # handle_audio_devices 内部是 `import sounddevice as sd`（局部导入），
        # 所以还得把 sys.modules 里那份也换掉。
        import sys as _s
        _s.modules["sounddevice"] = FakeSD(devices, HOSTAPIS)
        asr_worker.handle_audio_devices({"id": "t"})
    finally:
        asr_worker.emit = orig
        _s.modules.pop("sounddevice", None)
    return got.get("devices", [])


cases = [
    ("16k 先出现", [dev(MIC, 0, 2, 44100), dev(BT16, 3, 1, 16000), dev(BT8, 3, 1, 8000)]),
    ("8k 先出现", [dev(BT8, 3, 1, 8000), dev(MIC, 0, 2, 44100), dev(BT16, 3, 1, 16000)]),
]
fails = []
for label, table in cases:
    out = run_case(label, table)
    bt = [d for d in out if "蓝牙" in d["name"] or "耳机" in d["name"]]
    builtin = [d for d in out if "麦克风阵列" in d["name"]]
    print(f"── {label}：共 {len(out)} 项")
    for d in out:
        print(f"     idx={d['index']:2d} {d['name'][:34]:34s} {d['hostapi']:16s} sr={d['default_samplerate']}")
    if len(bt) != 1:
        print(f"   ❌ 耳机条目应当是 1 条，实得 {len(bt)}")
        fails.append(f"{label}: 耳机条目 {len(bt)} 条")
    elif int(bt[0]["default_samplerate"]) != 16000:
        print(f"   ❌ 应当选 16 kHz，实得 {bt[0]['default_samplerate']}")
        fails.append(f"{label}: 选了 {bt[0]['default_samplerate']} 而不是 16000")
    else:
        print("   ✅ 稳定选中 16 kHz")
    if len(builtin) != 1:
        print(f"   ❌ 内置麦克风应当只有 1 条（去重），实得 {len(builtin)}")
        fails.append(f"{label}: 内置麦 {len(builtin)} 条")

print("\n" + ("通过 ✅" if not fails else f"不通过 ❌：{fails}"))
sys.exit(0 if not fails else 1)
