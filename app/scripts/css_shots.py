# -*- coding: utf-8 -*-
"""样式整理的"安全网"：把界面各个页面 × 各种状态截一遍，整理前后逐像素对比。

为什么要它（2026-10-16 样式合并方案）：
样式改坏了**编译器不报错、测试也不报红**，只会在某个页面、某个状态下悄悄变样。
所以整理前先截一套"基线"，每改一步再截一套，逐像素比；有一个像素不同就要说清楚为什么。

截图走开发预览（devMock 假数据）+ 无头 Edge：不碰真程序、不动用户的屏幕。
`?shot=1` 会关掉所有动画 / 过渡并把时钟钉死，保证同一页面每次截出来一模一样。

用法（在 TransNote 目录下；先 `npm --prefix app run dev` 起开发预览，或让脚本自己起）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\css_shots.py capture <输出目录> [--only 关键字] [--start-dev]
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\css_shots.py compare <基线目录> <新目录> [--diff <差异图目录>]
截基线一定加 --stable（每张截到连续两次相同为止，排除无头浏览器偶发的半拍渲染）。
compare 会对不一致的图自动重截 3 次排除抖动；退出码：0 = 全部逐像素相同；1 = 有真差异（列出差了多少像素、范围，差异图标红）。
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.stdout.reconfigure(encoding="utf-8")
HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.dirname(HERE)
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
BASE_URL = "http://localhost:1420/"

AN = "open=1&click=.seg~5"          # 打开第 1 条录音 → 「分析」视图
TAB = "&click=.analysis-head%20.tab~"  # 分析页第 N 个标签
SET = "click=.settings-sidebar-entry&click=.nav-item~"  # 设置页第 N 个分类

# (名字, URL 参数)。名字会进文件名；新增页面 / 状态就往这里加一行
STATES = [
    ("home", ""),                                        # 没打开内容时的首页
    ("text", "open=1"),                                  # 字幕页
    ("live", "open=1&live=1"),                           # 录音中：黑字 / 灰字实时字幕
    ("player", "open=1&click=.seg~4"),                   # 播放器视图（未下载）
    ("an-chapters", AN),
    ("an-glossary", AN + TAB + "2"),
    ("an-summary", AN + TAB + "3"),
    ("an-structure", AN + TAB + "4"),                    # 精讲讲义（全部块类型）
    ("an-structure-old", AN + TAB + "4&click=.analysis-tools%20.lang-switch%20.seg~2"),  # 旧版精讲 + 升级提示
    ("an-qa", AN + TAB + "5"),
    ("an-concepts", AN + TAB + "6"),
    ("an-chat", AN + TAB + "7"),
    ("an-coverage-open", "open=1&missing=chapters@orig&click=.seg~5"),  # 覆盖清单展开（有缺项）
    ("an-empty", "open=1&fresh=1&click=.seg~5" + TAB + "4"),           # 还没生成时的空状态
    ("files", "click=.topbar%20button~1"),               # 文件分析页
    ("settings-mic", SET + "1"),
    ("settings-rec", SET + "2"),
    ("settings-lang", SET + "3"),
    ("settings-ai", SET + "4"),
    ("settings-startup", SET + "5"),
    ("settings-look", SET + "6"),
    ("settings-audio", SET + "7"),
    ("dropdown-open", SET + "3&click=.gsel~1"),          # 玻璃下拉框展开
    ("storage", "click=.storage-entry"),                 # 存储管理页（2026-12-04 换装第 6 步从侧栏浮层搬成独立页面）
]
# 每个状态在这几种外观下各截一张
VARIANTS = [
    ("light", "theme=light", (1440, 1000)),
    ("dark", "theme=dark", (1440, 1000)),
    ("narrow", "theme=light", (1000, 760)),              # 窄窗口：看布局会不会挤坏
]
# 需要滚动的长页面：再用 4200 高的窗口各截一张浅色 / 深色，把首屏以下的内容也纳入对比。
# （灵敏度测试踩到的：精讲页第一个提示框在首屏以下，深色下改了它的颜色，1440×1000 的图里根本看不见。）
TALL_STATES = {"text", "storage", "an-chapters", "an-glossary", "an-summary", "an-structure", "an-structure-old",
               "an-qa", "an-concepts", "an-chat", "files", "settings-mic", "settings-rec", "settings-lang",
               "settings-ai", "settings-startup", "settings-look", "settings-audio"}
TALL_VARIANTS = [
    ("tall-light", "theme=light", (1440, 4200)),
    ("tall-dark", "theme=dark", (1440, 4200)),
]


def dev_up():
    try:
        urllib.request.urlopen(BASE_URL, timeout=2)
        return True
    except Exception:
        return False


def ensure_dev(start_dev):
    """开发预览没在跑就（按需）起一个；返回要在结束时收掉的进程"""
    if dev_up():
        return None
    if not start_dev:
        raise SystemExit("开发预览没在跑（http://localhost:1420）。先 `npm --prefix app run dev`，或加 --start-dev")
    proc = subprocess.Popen("npm --prefix \"%s\" run dev" % APP, shell=True,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        time.sleep(1)
        if dev_up():
            return proc
    raise SystemExit("开发预览 60 秒没起来")


def all_keys():
    """[(文件名键, URL, 宽, 高)]"""
    out = []
    for name, q in STATES:
        for vname, vq, (w, h) in VARIANTS + (TALL_VARIANTS if name in TALL_STATES else []):
            url = BASE_URL + "?shot=1&" + "&".join(x for x in (q, vq) if x)
            out.append((f"{name}--{vname}", url, w, h))
    return out


def shoot(url, w, h, path, prof):
    """截一张。每张图一个独立的浏览器档案：共用档案时，上一个 Edge 还没退干净，
    下一个会卡在档案锁上（实测卡死 90 秒）。超时 / 失败重试一次。"""
    if os.path.exists(path):
        os.remove(path)
    for _attempt in range(2):
        pdir = tempfile.mkdtemp(prefix="p-", dir=prof)
        p = subprocess.Popen([EDGE, "--headless=new", "--hide-scrollbars", "--disable-gpu",
                              "--no-first-run", "--disable-extensions",
                              "--force-device-scale-factor=1", f"--user-data-dir={pdir}",
                              f"--window-size={w},{h}", "--virtual-time-budget=6000",
                              f"--screenshot={path}", url],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            p.wait(timeout=45)
        except subprocess.TimeoutExpired:
            pass
        # 不管成没成功，都把这一组 Edge 进程（含子进程）收拾掉
        subprocess.run(f"taskkill /PID {p.pid} /T /F", shell=True, capture_output=True)
        if os.path.exists(path):
            return True
    return False


def pixels(path):
    from PIL import Image
    return Image.open(path).convert("RGB")


def same_image(p1, p2):
    from PIL import ImageChops
    a, b = pixels(p1), pixels(p2)
    return a.size == b.size and ImageChops.difference(a, b).getbbox() is None


def capture(out_dir, only, start_dev, stable):
    """stable=True（截基线时用）：每张截到**连续两次逐像素相同**为止（最多 5 次）。
    实测无头 Edge 偶尔有一次渲染慢半拍（同一状态连截 4 次，第 1 次某个按钮的字差零点几个像素），
    基线要是正好截到那一次，之后每次对比都会误报。"""
    proc = ensure_dev(start_dev)
    os.makedirs(out_dir, exist_ok=True)
    prof = tempfile.mkdtemp(prefix="tn-shots-")
    n = 0
    t0 = time.time()
    try:
        for key, url, w, h in all_keys():
            if only and only not in key:
                continue
            path = os.path.abspath(os.path.join(out_dir, key + ".png"))
            ok = shoot(url, w, h, path, prof)
            note = ""
            if ok and stable:
                tmp = path + ".again.png"
                for _ in range(4):
                    if not shoot(url, w, h, tmp, prof):
                        break
                    if same_image(path, tmp):
                        break
                    os.replace(tmp, path)
                    note = "（有抖动，已截到稳定为止）"
                else:
                    note = "（⚠ 5 次都不稳定，这个状态不适合逐像素比）"
                if os.path.exists(tmp):
                    os.remove(tmp)
            n += ok
            print(f"  {'✓' if ok else '✗ 没截到'} {key}{note}")
    finally:
        shutil.rmtree(prof, ignore_errors=True)
        if proc:
            subprocess.run(f"taskkill /PID {proc.pid} /T /F", shell=True, capture_output=True)
    print(f"共 {n} 张 → {os.path.abspath(out_dir)}（{time.time() - t0:.0f} 秒）")


def diff_one(base_p, new_p):
    """返回 (相同?, 说明, 差异掩膜)"""
    from PIL import ImageChops
    a, b = pixels(base_p), pixels(new_p)
    if a.size != b.size:
        return False, f"尺寸不同 {a.size} → {b.size}", None
    d = ImageChops.difference(a, b)
    box = d.getbbox()
    if not box:
        return True, "", None
    # 任意一个颜色通道有变化就算不同。⚠ 不能先转灰度：差 1 个色阶的颜色转灰度会四舍五入成 0
    # （灵敏度测试踩到的：深色下图标颜色 #15161b → #15161c，范围找到了、像素数却报 0、差异图也没标红）
    r, g, b_ = d.split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b_).point(lambda v: 255 if v else 0)
    px = mask.histogram()[255]
    return False, f"{px} 个像素不同，范围 x{box[0]}–{box[2]} y{box[1]}–{box[3]}", mask


def compare(base, new, diff_dir, recheck, start_dev=False):
    """recheck=True：不一致的图自动重截最多 3 次（覆盖新目录里的那张），任何一次与基线逐像素相同 → 算抖动。
    真正改坏的地方每次都不一样，所以不会被重截"洗掉"。"""
    from PIL import Image

    keys = {k: (u, w, h) for k, u, w, h in all_keys()}
    names = sorted(f for f in os.listdir(base) if f.endswith(".png"))
    if diff_dir:
        os.makedirs(diff_dir, exist_ok=True)
    proc = ensure_dev(start_dev) if recheck else None
    prof = tempfile.mkdtemp(prefix="tn-shots-")
    bad, flaky = 0, 0
    try:
        for f in names:
            p2 = os.path.join(new, f)
            if not os.path.exists(p2):
                print(f"  ✗ {f}：新目录里没有这张")
                bad += 1
                continue
            ok, msg, mask = diff_one(os.path.join(base, f), p2)
            if not ok and recheck and f[:-4] in keys:
                u, w, h = keys[f[:-4]]
                for _ in range(3):
                    shoot(u, w, h, p2, prof)
                    ok2, _m, _k = diff_one(os.path.join(base, f), p2)
                    if ok2:
                        ok = True
                        flaky += 1
                        print(f"  ~ {f}：第一次有差异（{msg}），重截后与基线一致 → 抖动，不算")
                        break
            if ok:
                continue
            bad += 1
            print(f"  ✗ {f}：{msg}")
            if diff_dir and mask is not None:
                # 新图变暗 + 不同的像素标红，一眼看出改了哪里
                b = pixels(p2)
                dim = b.point(lambda v: v // 3)
                red = Image.new("RGB", b.size, (255, 40, 40))
                Image.composite(red, dim, mask).save(os.path.join(diff_dir, f))
    finally:
        shutil.rmtree(prof, ignore_errors=True)
        if proc:
            subprocess.run(f"taskkill /PID {proc.pid} /T /F", shell=True, capture_output=True)
    extra = sorted(set(f for f in os.listdir(new) if f.endswith(".png")) - set(names))
    for f in extra:
        print(f"  ? {f}：基线里没有（新加的状态？）")
    print(f"比对 {len(names)} 张：{len(names) - bad} 张逐像素相同（其中 {flaky} 张是重截后一致的抖动），{bad} 张有差异")
    return 1 if bad else 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("capture")
    c.add_argument("out")
    c.add_argument("--only", default="")
    c.add_argument("--start-dev", action="store_true")
    c.add_argument("--stable", action="store_true", help="截基线用：每张截到连续两次相同为止")
    m = sub.add_parser("compare")
    m.add_argument("base")
    m.add_argument("new")
    m.add_argument("--diff", default="")
    m.add_argument("--no-recheck", action="store_true", help="不重截（默认会对不一致的图重截 3 次排除抖动）")
    m.add_argument("--start-dev", action="store_true")
    sub.add_parser("urls", help="把全部状态的 URL 打成 JSON（css_coverage.mjs 用）")
    a = ap.parse_args()
    if a.cmd == "urls":
        import json
        print(json.dumps([{"key": k, "url": u, "w": w, "h": h} for k, u, w, h in all_keys()], ensure_ascii=False))
        return 0
    if a.cmd == "capture":
        capture(a.out, a.only, a.start_dev, a.stable)
        return 0
    return compare(a.base, a.new, a.diff, not a.no_recheck, a.start_dev)


if __name__ == "__main__":
    sys.exit(main())
