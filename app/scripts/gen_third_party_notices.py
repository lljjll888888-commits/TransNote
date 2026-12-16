# -*- coding: utf-8 -*-
"""生成第三方组件许可声明 `app/runtime/licenses/THIRD-PARTY-NOTICES.txt`。

为什么要有它：安装包里带了几百个开源组件，MIT / BSD / Apache 都要求"随分发附上许可证原文"，
FFmpeg 那一套（x264 / x265 是 GPL）还要求告诉用户去哪拿对应源码。手抄一定会漏，所以从**实际打包的东西**里收：

  · Python 包：runtime\\venv 的 site-packages（扣掉 make-installer.ps1 不打包的那些，名单见 DROPPED_PY）
               → 每个包 dist-info 里的 LICENSE / COPYING / NOTICE 原文
  · Rust 依赖：`cargo metadata`（主程序 + 启动器，Windows x64，只跟普通依赖）→ 每个 crate 目录里的许可证文件
  · 前端依赖：package.json 的 dependencies 往下走 node_modules（devDependencies 不进安装包，不收）
  · 手写条目：whisper.cpp、yt-dlp、QuickJS-ng、FFmpeg 及其编解码库、模型、Python、VC++ 运行库、WebView2、Vulkan
  · GPL / LGPL 标准全文：runtime\\licenses\\texts\\（本地拷来的官方原文，不用联网）

许可证全文**按文本去重**：同一份 MIT 原文后面列出用它的全部组件（版权行不同的算不同文本，不会把别人的版权行丢掉）。

顺带当检查用：发现 GPL / AGPL / 非商用（NC）许可的包会打印出来 —— 新装依赖后跑一次，能第一时间看到。

用法（项目根目录；打包时自动重新生成，生成的文件不进 git）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\gen_third_party_notices.py
"""
from __future__ import annotations

import datetime
import hashlib
import importlib.metadata as md
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

APP = Path(__file__).resolve().parent.parent  # app\
ROOT = APP.parent  # TransNote\
OUT_DIR = APP / "runtime" / "licenses"
OUT = OUT_DIR / "THIRD-PARTY-NOTICES.txt"
TEXTS = OUT_DIR / "texts"

# 与 make-installer.ps1 的 $drop 保持一致：这些不进安装包，所以不列
DROPPED_PY = {
    "torch", "sympy", "cmake", "pip",
    "edge-tts", "aiohttp", "aiohappyeyeballs", "aiosignal", "frozenlist", "multidict", "propcache", "yarl",
}

LICENSE_FILE_RE = re.compile(r"^(licen[cs]e|copying|notice|unlicense|copyright|authors?)([.\-_].*)?$", re.I)
# 许可证里带这些字样的要人看一眼（GPL 传染 / 禁止商用）
RISKY_RE = re.compile(r"\b(A?GPL(?!.*(exception|lgpl))|GNU General Public|NonCommercial|CC-BY-NC)", re.I)


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def read_text(p: Path) -> str:
    try:
        return p.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").strip()
    except OSError:
        return ""


class Collector:
    def __init__(self) -> None:
        self.texts: dict[str, str] = {}  # hash -> text
        self.users: dict[str, list[str]] = {}  # hash -> components
        self.rows: dict[str, list[tuple[str, str, str]]] = {}  # section -> (name, version, license)
        self.risky: list[str] = []

    def add_text(self, component: str, text: str) -> None:
        if not text:
            return
        key = hashlib.sha1(re.sub(r"\s+", " ", text).encode("utf-8")).hexdigest()
        self.texts.setdefault(key, text)
        users = self.users.setdefault(key, [])
        if component not in users:
            users.append(component)

    def add_row(self, section: str, name: str, version: str, lic: str) -> None:
        self.rows.setdefault(section, []).append((name, version, lic or "（未声明，见许可证原文）"))
        if RISKY_RE.search(lic or ""):
            self.risky.append(f"{section}: {name} {version} — {lic}")


def license_files_in(d: Path, recursive: bool = False) -> list[Path]:
    if not d.is_dir():
        return []
    it = d.rglob("*") if recursive else d.iterdir()
    out = [p for p in it if p.is_file() and (recursive or LICENSE_FILE_RE.match(p.name))]
    return sorted(p for p in out if p.suffix.lower() not in (".py", ".pyc", ".rs", ".js", ".ts", ".json"))


# ---------------------------------------------------------------------------- Python
def collect_python(c: Collector) -> None:
    seen = set()
    for d in sorted(md.distributions(), key=lambda x: norm(x.metadata["Name"] or "")):
        name = d.metadata["Name"] or "?"
        key = norm(name)
        if key in seen or key in DROPPED_PY:
            continue
        seen.add(key)
        meta = d.metadata
        lic = meta.get("License-Expression") or ""
        if not lic:
            raw = (meta.get("License") or "").strip()
            lic = raw if raw and len(raw) < 80 and "\n" not in raw else ""
        if not lic:
            cls = [x.split("::")[-1].strip() for x in (meta.get_all("Classifier") or []) if x.startswith("License ::")]
            lic = " / ".join(cls)
        comp = f"{name} {d.version}（Python）"
        c.add_row("Python 包", name, d.version, lic)
        info = Path(str(d._path))  # dist-info 目录
        files = license_files_in(info / "licenses", recursive=True) + license_files_in(info)
        for f in files:
            c.add_text(comp, read_text(f))


# ---------------------------------------------------------------------------- Rust
def collect_rust(c: Collector) -> None:
    env = dict(os.environ)
    env["PATH"] = str(Path.home() / ".cargo" / "bin") + os.pathsep + env.get("PATH", "")
    for manifest in (APP / "src-tauri" / "Cargo.toml", ROOT / "launcher" / "Cargo.toml"):
        p = subprocess.run(
            ["cargo", "metadata", "--format-version", "1", "--locked", "--manifest-path", str(manifest),
             "--filter-platform", "x86_64-pc-windows-msvc"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
        )
        if p.returncode != 0:
            sys.exit(f"cargo metadata 失败（{manifest}）：{p.stderr[-500:]}")
        meta = json.loads(p.stdout)
        pkgs = {x["id"]: x for x in meta["packages"]}
        nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
        root = meta["resolve"]["root"]
        # 只跟普通依赖（kind 为 null）：build-dependencies / dev-dependencies 不会编进 exe
        todo, reach = [root], set()
        while todo:
            nid = todo.pop()
            if nid in reach:
                continue
            reach.add(nid)
            for dep in nodes[nid]["deps"]:
                if any(k.get("kind") is None for k in dep["dep_kinds"]):
                    todo.append(dep["pkg"])
        for nid in sorted(reach, key=lambda i: pkgs[i]["name"]):
            pk = pkgs[nid]
            if pk.get("source") is None:  # 自己的 crate（transnote-app / 启动器）
                continue
            name, ver = pk["name"], pk["version"]
            if any(r[0] == name and r[1] == ver for r in c.rows.get("Rust crate", [])):
                continue
            c.add_row("Rust crate", name, ver, pk.get("license") or "")
            comp = f"{name} {ver}（Rust）"
            crate_dir = Path(pk["manifest_path"]).parent
            files = license_files_in(crate_dir)
            if pk.get("license_file"):
                files.append(crate_dir / pk["license_file"])
            for f in files:
                c.add_text(comp, read_text(f))


# ---------------------------------------------------------------------------- 前端
def collect_npm(c: Collector) -> None:
    nm = APP / "node_modules"
    pkg = json.loads((APP / "package.json").read_text(encoding="utf-8"))
    todo, seen = list(pkg.get("dependencies", {})), set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        d = nm / name
        pj = d / "package.json"
        if not pj.is_file():
            continue
        info = json.loads(pj.read_text(encoding="utf-8"))
        lic = info.get("license") or ""
        if isinstance(lic, dict):
            lic = lic.get("type", "")
        c.add_row("前端（npm）", name, info.get("version", "?"), lic)
        for f in license_files_in(d):
            c.add_text(f"{name} {info.get('version', '?')}（npm）", read_text(f))
        todo += list((info.get("dependencies") or {}).keys())


# ---------------------------------------------------------------------------- 手写条目
def ffmpeg_info() -> tuple[str, str]:
    try:
        import av
        import av._core as core

        return str(av.ffmpeg_version_info), core.library_meta["libavcodec"]["configuration"]
    except Exception as e:  # noqa: BLE001
        return f"?（读取失败：{e}）", "?"


def manual_section() -> str:
    ffver, ffconf = ffmpeg_info()
    try:
        avver = md.version("av")
    except md.PackageNotFoundError:
        avver = "?"
    return f"""\
一、不在包管理器里、需要单独说明的组件
------------------------------------------------------------
· whisper.cpp / ggml（语音识别引擎，runtime\\whisper\\）— MIT License，Copyright (c) 2023-2024 The ggml authors。
    https://github.com/ggml-org/whisper.cpp
· Whisper 语音模型（OpenAI；ggml 转换版；不随安装包附带，首次启动时由用户从 Hugging Face 下载）— MIT License，Copyright (c) 2022 OpenAI。https://github.com/openai/whisper
· NLLB-200-distilled-600M 翻译模型（Meta；CTranslate2 转换版；不随安装包附带，首次启动时由用户从 Hugging Face 下载）
    — CC-BY-NC-4.0，**不得用于商业用途**。https://huggingface.co/facebook/nllb-200-distilled-600M
· Silero VAD 模型（随 faster-whisper 附带）— MIT License。https://github.com/snakers4/silero-vad
· yt-dlp（yt-dlp.exe）— The Unlicense（公有领域）。https://github.com/yt-dlp/yt-dlp
    yt-dlp.exe 是 PyInstaller 打包的单文件程序，内含 Python 及其依赖库，它们的许可证见
    https://github.com/yt-dlp/yt-dlp/blob/master/THIRD_PARTY_LICENSES.txt
· QuickJS-ng（qjs.exe，yt-dlp 的脚本引擎）— MIT License。https://github.com/quickjs-ng/quickjs
· Python 3.12（runtime\\python\\）— PSF License Agreement，全文见 runtime\\python\\LICENSE.txt。
· Microsoft Visual C++ 运行库（vcruntime140*.dll / msvcp140*.dll / vcomp140.dll）— 按微软 Visual Studio
    许可条款中"可再分发代码"的规定随程序附带。
· Microsoft Edge WebView2 运行库 — 由 Windows 系统提供，按微软的 WebView2 运行库许可使用，本软件不附带。
· Vulkan Loader（runtime\\whisper\\vulkan-1.dll）— Apache License 2.0，Copyright (c) Khronos Group / LunarG。
    https://github.com/KhronosGroup/Vulkan-Loader

二、FFmpeg 及其编解码库（随 PyAV {avver} 附带，位于 runtime\\python\\Lib\\site-packages\\av.libs\\）
------------------------------------------------------------
本软件用 PyAV（BSD-3-Clause）调用 FFmpeg {ffver} 来**解码**音频和视频。这份 FFmpeg 是 PyAV 官方构建
（https://github.com/PyAV-Org/pyav-ffmpeg），以动态链接库形式附带，未作任何修改。构建参数：
    {ffconf}

其中各库的许可证：
  · FFmpeg 本体（avcodec / avformat / avutil / avfilter / avdevice / swresample / swscale）— LGPL-3.0-or-later
  · libx264（x264 0.165）— GPL-2.0-or-later    · libx265（x265 4.2）— GPL-2.0-or-later
  · libmp3lame（LAME）— LGPL-2.0-or-later       · libiconv 1.19 — LGPL-2.1-or-later
  · dav1d — BSD-2-Clause    · libopus — BSD-3-Clause    · libvpx — BSD-3-Clause    · libwebp / sharpyuv — BSD-3-Clause
  · SVT-AV1 — BSD-3-Clause-Clear    · opencore-amr — Apache-2.0    · libvpl — MIT    · zlib — zlib License
  · libgcc / libstdc++（MinGW-w64 GCC 运行库）— GPL-3.0-or-later 附 GCC Runtime Library Exception 3.1
  · winpthreads — MIT / BSD

因为 x264 / x265 是 GPL 许可，这一组 FFmpeg 库整体按 **GNU GPL**（第 2 版或更新版本）向你提供。
本软件只用它们解码，从不调用 x264 / x265 编码。你可以在许可证允许的范围内自由使用、修改、替换这些库
（例如换成你自己编译的同版本 FFmpeg 动态库）。GPL-2.0 / GPL-3.0 / LGPL-2.1 / LGPL-3.0 与
GCC Runtime Library Exception 的全文附在本文件末尾。

【对应源码】
上述 GPL / LGPL 组件（FFmpeg {ffver}、x264、x265、LAME、libiconv、GCC 运行库）的对应源码从下列上游地址公开获取。
自你取得本软件之日起至少三年内，如果某个地址失效，可以在 https://github.com/lljjll888888-commits/TransNote/issues
提出，作者会提供对应源码：
  · FFmpeg：https://ffmpeg.org/releases/                  · x264：https://code.videolan.org/videolan/x264
  · x265：https://bitbucket.org/multicoreware/x265_git     · PyAV / 构建脚本：https://github.com/PyAV-Org/PyAV 、
    https://github.com/PyAV-Org/pyav-ffmpeg               · LAME：https://lame.sourceforge.io/
  · libiconv：https://www.gnu.org/software/libiconv/       · GCC：https://gcc.gnu.org/
"""


# ---------------------------------------------------------------------------- 输出
def main() -> int:
    c = Collector()
    collect_python(c)
    collect_rust(c)
    collect_npm(c)

    std = {
        "GNU General Public License v2.0": TEXTS / "GPL-2.0.txt",
        "GNU General Public License v3.0": TEXTS / "GPL-3.0.txt",
        "GNU Lesser General Public License v2.1": TEXTS / "LGPL-2.1.txt",
        "GNU Lesser General Public License v3.0": TEXTS / "LGPL-3.0.txt",
        "GCC Runtime Library Exception 3.1": TEXTS / "GCC-RUNTIME-LIBRARY-EXCEPTION-3.1.txt",
    }
    for title, p in std.items():
        if not p.is_file():
            sys.exit(f"缺少标准许可证原文：{p}")

    lines: list[str] = []
    w = lines.append
    w("TransNote 第三方组件许可声明（THIRD-PARTY-NOTICES）")
    w("=" * 60)
    w(f"生成日期：{datetime.date.today().isoformat()}（由 app/scripts/gen_third_party_notices.py 从实际打包的组件生成）")
    w("")
    w("TransNote 以 GNU GPL v3 或更新版本发布，源代码：https://github.com/lljjll888888-commits/TransNote 。")
    w("它使用了下列开源组件，每个组件按它自己的许可证授权；这里附上组件清单和许可证原文。")
    w("")
    w(manual_section())
    n = 3
    for section in ("Python 包", "Rust crate", "前端（npm）"):
        rows = c.rows.get(section, [])
        w(f"{'三四五'[n - 3]}、{section}（{len(rows)} 个）")
        w("-" * 60)
        width = max((len(r[0]) for r in rows), default=10)
        for name, ver, lic in rows:
            w(f"  {name.ljust(width)}  {ver:<14}  {lic}")
        w("")
        n += 1
    w("六、许可证原文")
    w("-" * 60)
    w("同一份文本只出现一次，开头列出使用它的组件。没有单独列出原文的组件，许可证见上面清单里写明的标准许可证。")
    w("")
    for key, text in c.texts.items():
        users = c.users[key]
        w("=" * 60)
        w("适用于：" + "、".join(users))
        w("=" * 60)
        w(text)
        w("")
    for title, p in std.items():
        w("=" * 60)
        w(f"{title}（适用于上面第二部分 FFmpeg 及其编解码库）")
        w("=" * 60)
        w(read_text(p))
        w("")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8-sig", newline="\r\n")
    total = sum(len(v) for v in c.rows.values())
    print(f"已生成 {OUT}（{OUT.stat().st_size // 1024} KB）：{total} 个组件，{len(c.texts)} 份去重后的许可证原文")
    for s, v in c.rows.items():
        print(f"  {s}：{len(v)} 个")
    if c.risky:
        print("\n⚠ 下列组件的许可证要人看一眼（GPL / 非商用）：")
        for r in c.risky:
            print("  " + r)
    else:
        print("\n未发现 GPL / 非商用许可的包（FFmpeg 那一组在手写条目里单独说明）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
