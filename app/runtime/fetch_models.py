# -*- coding: utf-8 -*-
"""模型清单 + 自动下载（全项目唯一一份）。

安装包不带模型（加起来约 2.5 GB），首次启动时从 Hugging Face 下载到 <数据目录>/models。
三处共用：首次启动的下载页（models_cmd.rs 起本脚本）、实时字幕 / 精校（live_models_ggml.ensure_model）、
批量翻译（asr_worker.get_translator）—— 所以中途跳过下载页也没关系，用到时会自己补。

  python fetch_models.py status   --root <models 目录>                 打印一行 JSON：每个模型装没装、多大
  python fetch_models.py download --root <models 目录> [--only a,b]    逐行打印 JSON 进度，全部成功退出码 0

可靠性：
  · 仓库版本（commit）、文件大小、SHA256 全部写死：下到的文件和测试过的完全一样，不对就丢掉重下；
  · 先写 <文件>.partial，校验通过才改名 —— 正式文件名存在 = 完整；中断后再下会接着上次的位置；
  · 每个文件一把跨进程锁：下载页和录音同时要同一个模型时，后来的等前一个下完，不会互相写坏；
  · huggingface.co 连不上（国内常见）自动换 hf-mirror.com；可用环境变量 TN_HF_ENDPOINT 指定别的地址。
    镜像不需要被信任：内容照样按上面的 SHA256 校验。

只用标准库：下载页要在任何重依赖加载之前就能跑。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.request

ENDPOINTS = ["https://huggingface.co", "https://hf-mirror.com"]
CHUNK = 256 * 1024
TIMEOUT = 30  # 秒：连接和每次读数据都算；超过就当断线，换地址接着下
ROUNDS = 4  # 每个地址最多轮几遍

_WHISPER = ("ggerganov/whisper.cpp", "5359861c739e955e79d9a303bcbc70fb988958b1")
_NLLB = ("JustFrederik/nllb-200-distilled-600M-ct2-int8", "302d78f00e6fdb50a1064059df7c392b735e9d05")


def _ggml(name, size, sha):
    return [(f"ggml/{name}", *_WHISPER, name, size, sha)]


def _nllb(files):
    return [(f"translate/nllb-200-distilled-600M-ct2/{n}", *_NLLB, n, size, sha) for n, size, sha in files]


#: 键 → (给用户看的名字, 首次启动要不要下, [(本地相对路径, 仓库, 版本, 远端文件名, 字节数, sha256), …])
#: 每组里**最大的文件放最后**：它在 = 整组齐了（见 installed）。
MODELS = {
    "small": ("实时字幕", True, _ggml(
        "ggml-small-q8_0.bin", 264464607,
        "49c8fb02b65e6049d5fa6c04f81f53b867b5ec9540406812c643f177317f779f")),
    "translate": ("翻译", True, _nllb([
        ("config.json", 159, "0c2f6fa2057c7264d052fb4a62ba3476eeae70487acddfa8e779a53a00cbf44c"),
        ("special_tokens_map.json", 3548, "992bd4ed610d644d6823081937bcc91bb8878dd556cea4ae5327f2480361330e"),
        ("tokenizer_config.json", 564, "d1aa8c3697d3e35674f97b5b7e9c99d22b010f528e80140257d97316be90d044"),
        ("shared_vocabulary.txt", 2568098, "a132a83330f45514c2476eb81d1d69b3c41762264d16ce0a7ea982e5d6c728e5"),
        ("tokenizer.json", 17331176, "e316b82de11d0f951f370943b3c438311629547285129b0b81dadabd01bca665"),
        ("model.bin", 622595991, "ed1beaf75134de7505315a5223162f56acff397eff6b50638a500d3936fe707b"),
    ])),
    "turbo": ("课后精校", True, _ggml(
        "ggml-large-v3-turbo.bin", 1624555275,
        "1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69")),
    "medium": ("实时字幕（更准）", False, _ggml(
        "ggml-medium-q8_0.bin", 823369779,
        "42a1ffcbe4167d224232443396968db4d02d4e8e87e213d3ee2e03095dea6502")),
}


class DownloadError(RuntimeError):
    pass


def _path(root, rel):
    return os.path.join(root, *rel.split("/"))


def installed(key, root):
    """整组在不在。只看最后一个（最大的）文件：它总是最后下完、校验过才改成正式名字。"""
    return os.path.isfile(_path(root, MODELS[key][2][-1][0]))


def total_bytes(key):
    return sum(f[4] for f in MODELS[key][2])


def _done_bytes(key, root):
    """已经在磁盘上的字节数（含没下完的 .partial），下载页一打开就能显示真实进度。"""
    if installed(key, root):
        return total_bytes(key)
    n = 0
    for rel, _repo, _rev, _name, size, _sha in MODELS[key][2]:
        p = _path(root, rel)
        for cand in (p, p + ".partial"):
            if os.path.isfile(cand):
                n += min(os.path.getsize(cand), size)
                break
    return n


def status(root):
    return {
        "models": [
            {"key": k, "label": label, "required": req, "installed": installed(k, root),
             "bytes": total_bytes(k), "done": _done_bytes(k, root)}
            for k, (label, req, _files) in MODELS.items()
        ]
    }


class _Lock:
    """跨进程文件锁（Windows）。持有者进程退出 / 被杀时由系统自动释放，不会留下死锁。"""

    def __init__(self, path):
        self.path, self.fh = path, None

    def __enter__(self):
        self.fh = open(self.path, "a+b")
        try:
            import msvcrt
        except ImportError:
            return self
        while True:
            try:
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                return self
            except OSError:
                time.sleep(0.5)

    def __exit__(self, *_exc):
        self.fh.close()
        try:
            os.remove(self.path)
        except OSError:
            pass


def _endpoints():
    custom = (os.environ.get("TN_HF_ENDPOINT") or "").strip().rstrip("/")
    return [custom] if custom else ENDPOINTS


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while chunk := fh.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _pull(url, part, size, on_bytes):
    """把 url 接着 part 已有的部分往下写，直到 size。断线抛异常，已写的保留。"""
    have = os.path.getsize(part) if os.path.isfile(part) else 0
    if have > size:
        os.remove(part)
        have = 0
    if have == size:
        return
    headers = {"User-Agent": "TransNote"}
    if have:
        headers["Range"] = f"bytes={have}-"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=TIMEOUT) as resp:
        if have and resp.status != 206:  # 服务器不支持续传：从头来
            have = 0
        with open(part, "ab" if have else "wb") as fh:
            while chunk := resp.read(CHUNK):
                fh.write(chunk)
                have += len(chunk)
                on_bytes(have)
                if have > size:
                    break
    if have != size:
        raise DownloadError(f"连接中断（{have}/{size} 字节）")


def _fetch_file(root, item, on_bytes, log):
    rel, repo, rev, name, size, sha = item
    dest = _path(root, rel)
    if os.path.isfile(dest):
        return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".partial"
    with _Lock(dest + ".lock"):
        if os.path.isfile(dest):  # 等锁的时候别的进程已经下好了
            return
        last = None
        for attempt in range(ROUNDS):
            for base in _endpoints():
                try:
                    _pull(f"{base}/{repo}/resolve/{rev}/{name}", part, size, on_bytes)
                    if _sha256(part) != sha:
                        os.remove(part)
                        raise DownloadError("文件校验不一致，已丢弃重下")
                    os.replace(part, dest)
                    return
                except (OSError, DownloadError) as e:  # URLError / 超时都是 OSError
                    last = e
                    log(f"{name}：从 {base} 下载出错（{e}），换个地址接着下")
            time.sleep(min(2 ** attempt, 8))
        raise DownloadError(f"{name} 下载失败：{last}")


def ensure(key, root, log=None, on_progress=None):
    """保证一组模型在本地，缺了就下载。on_progress(已下字节, 总字节)。"""
    log = log or (lambda _m: None)
    if installed(key, root):
        return
    label, _req, files = MODELS[key]
    total = total_bytes(key)
    os.makedirs(root, exist_ok=True)
    need = total - _done_bytes(key, root)
    free = shutil.disk_usage(root).free
    if free < need + 200 * 1024 * 1024:
        raise DownloadError(f"磁盘空间不够：还需要 {need / 1e9:.1f} GB，只剩 {free / 1e9:.1f} GB")
    log(f"开始下载「{label}」模型（{total / 1e6:.0f} MB）")
    before = 0
    for item in files:
        base = before
        _fetch_file(root, item, lambda n: on_progress and on_progress(base + n, total), log)
        before += item[4]
        if on_progress:
            on_progress(before, total)
    log(f"「{label}」模型就绪")


def _emit(**obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["status", "download"])
    ap.add_argument("--root", required=True)
    ap.add_argument("--only", default="", help="逗号分隔的键；不给 = 首次启动要的那几个")
    a = ap.parse_args()
    if a.cmd == "status":
        _emit(**status(a.root))
        return 0

    keys = [k for k in a.only.split(",") if k] or [k for k, m in MODELS.items() if m[1]]
    for key in keys:
        last = [0.0]

        def progress(done, total, key=key, last=last):
            now = time.time()
            if now - last[0] >= 0.3 or done >= total:  # 每秒最多 3 条，别刷爆界面
                last[0] = now
                _emit(type="progress", key=key, done=done, total=total)

        try:
            ensure(key, a.root, log=lambda m: _emit(type="log", message=m), on_progress=progress)
        except (DownloadError, OSError) as e:
            _emit(type="error", key=key, message=str(e))
            return 1
        _emit(type="done", key=key)
    return 0


if __name__ == "__main__":
    sys.exit(main())
