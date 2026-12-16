# 参与开发

- **报问题**：用 [Issue](https://github.com/lljjll888888-commits/TransNote/issues)，附上「导出日志」生成的文件。Issue 是公开的，日志里有课程标题和文件路径，发之前先看一眼。
- **提代码**：改动较大时先开个 Issue 说一声。一个 PR 只做一件事，说明改了什么、为什么、怎么验证的。
- 代码地图、每种改动要跑哪些检查，见 [AGENTS.md](AGENTS.md)。构建步骤见 [README](README.md#从源码构建)。
- 界面风格：浅灰底、白色圆角卡片、线条图标、一种蓝色。不加渐变、光晕、玻璃模糊和 emoji 图标。
- 不要提交 `app/data/`、`媒体库/`、模型或编译产物。提交前可以跑 `python app\scripts\scan_secrets.py --git HEAD`。
- 提交的代码以 GPL-3.0-or-later 发布。
