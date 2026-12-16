#!/usr/bin/env python3
"""
音频设备探测：列出麦克风与 WASAPI 系统回环设备。

用来确认：
  1. PortAudio 能不能枚举到 WASAPI 设备
  2. 有没有可用的「扬声器回环」（loopback）—— 这是录课堂/录系统声音的关键

用法：
    runtime\\venv\\Scripts\\python.exe runtime\\probe_audio.py
"""

import os
import sys

os.environ.setdefault("PYTHONUTF8", "1")

try:
    import sounddevice as sd
except ImportError:
    print("sounddevice 未安装。运行： pip install sounddevice")
    sys.exit(1)


def main():
    print("=" * 78)
    print(f"PortAudio: {sd.get_portaudio_version()[1]}")
    print("=" * 78)

    try:
        apis = sd.query_hostapis()
    except Exception as e:  # noqa: BLE001
        print(f"查询 hostapi 失败: {e}")
        return 1

    print("\n可用 hostapi：")
    for i, a in enumerate(apis):
        # 注意：sounddevice 的字段是 'devices'（索引列表），不是 'device_count'
        n = len(a.get("devices", []))
        print(f"  [{i}] {a['name']:<22} 设备数={n}")

    wasapi_idx = None
    for i, a in enumerate(apis):
        if "wasapi" in a["name"].lower():
            wasapi_idx = i
            break

    print(f"\nWASAPI hostapi index: {wasapi_idx}")

    devices = sd.query_devices()
    print(f"\n共 {len(devices)} 个设备：\n")

    inputs = []
    outputs = []
    loopbacks = []

    for i, d in enumerate(devices):
        api = apis[d["hostapi"]]["name"] if d["hostapi"] < len(apis) else "?"
        name = d["name"]
        is_wasapi = "wasapi" in api.lower()
        # WASAPI 的回环设备名字里通常带 [Loopback]
        is_loop = is_wasapi and "loopback" in name.lower()

        line = (
            f"  [{i:>3}] {api:<18} in={d['max_input_channels']:<2} "
            f"out={d['max_output_channels']:<2} {name}"
        )
        print(line)

        if d["max_input_channels"] > 0:
            inputs.append((i, api, name, is_loop))
            if is_loop:
                loopbacks.append((i, name))

    print("\n" + "=" * 78)
    print("结论")
    print("=" * 78)
    print(f"  输入设备（麦克风等）: {len(inputs)} 个")
    print(f"  WASAPI 回环设备     : {len(loopbacks)} 个")

    if loopbacks:
        print("\n  可用的系统声音回环（用于录课堂/录电脑播放的声音）：")
        for i, n in loopbacks:
            print(f"    [{i}] {n}")
    else:
        print("\n  ⚠️ 没有找到回环设备。")
        print("     PortAudio 的 WASAPI 回环依赖 Windows 10 2004+。")
        print("     退路：用麦克风对着扬声器录（质量差），或用 VB-Cable 之类的虚拟声卡。")

    print("\n  默认设备：")
    try:
        di, do = sd.default.device
        print(f"    输入 [{di}] {devices[di]['name'] if di is not None and di >= 0 else '(无)'}")
        print(f"    输出 [{do}] {devices[do]['name'] if do is not None and do >= 0 else '(无)'}")
    except Exception as e:  # noqa: BLE001
        print(f"    (读取失败: {e})")

    return 0


if __name__ == "__main__":
    sys.exit(main())
