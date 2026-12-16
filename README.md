# TransNote

课堂录音 → 实时字幕 → 转成文字 → 翻译成中文 → 整理成笔记。Windows 桌面程序，转写和翻译都在你自己的电脑上跑，免费，没有账号，录音不上传。

[![Release](https://img.shields.io/github/v/release/lljjll888888-commits/TransNote?label=%E4%B8%8B%E8%BD%BD)](https://github.com/lljjll888888-commits/TransNote/releases/latest)
[![License](https://img.shields.io/badge/license-GPL--3.0-blue)](LICENSE)

[English](#english)

![字幕页：上面一行原文，下面一行中文译文](docs/images/transcript.jpg)

最初是给在意大利上课的中国学生写的：老师讲意大利语或英语，边听边看中文字幕，课后再拿到一份整理好的讲义。其他语言的课也能用。

## 能做什么

- **上课录音**：边录边出字幕和中文译文，可以用全局快捷键开始 / 结束。
- **课后精校**：下课后用更大的模型把整节课重新转写一遍，可以暂停，关掉程序也能接着跑。
- **导入文件**：mp3、wav、m4a、mp4、mkv 等音频和视频，拖进来就转写、翻译。也支持视频网页链接，有自带字幕就直接用（请只下载你有权下载的内容）。
- **双语对照**：原文和译文逐句对照；没听懂的句子可以打星，之后让 AI 集中讲一遍。
- **AI 整理（可选）**：章节、术语表、摘要、精讲、知识点、答疑、对话，能导出 `.md` / `.docx` / `.pdf`。需要你自己的 API Key，支持 DeepSeek 和其他兼容 OpenAI 接口的服务。不填 Key 不影响其他功能。

<details>
<summary>更多截图</summary>

![AI 精讲](docs/images/analysis.jpg)
![深色主题](docs/images/dark.jpg)

</details>

## 安装

1. 到 [Releases](https://github.com/lljjll888888-commits/TransNote/releases/latest) 下载 **`TransNote-Setup.exe`**，双击安装。建议装到 `D:\TransNote` 这样的位置，**不要装到 `Program Files`**：录音和模型都存在安装目录里，那里不让写。
2. 第一次打开会自动从 Hugging Face 下载语音和翻译模型，约 **2.4 GB**。可以暂停，断了会接着下；连不上 Hugging Face 时自动换 hf-mirror.com。下完以后断网也能用。

安装程序没有数字签名，Windows 会提示「已保护你的电脑」，点「更多信息 → 仍要运行」。

**系统要求**：Windows 10 / 11 64 位，5 GB 以上空余空间。有支持 Vulkan 的显卡会快很多，没有就用 CPU。

更新时直接运行新的 `TransNote-Setup.exe`，不用先卸载，录音、笔记和模型都会保留。

## 数据和隐私

- 录音、文字、笔记、设置和 API Key 都只存在安装目录的 `TransNote\app\data` 和 `TransNote\媒体库` 里。程序不收集任何数据。
- 会联网的只有这几件事：首次下载模型；你粘贴视频链接时；你开启 AI 功能时，课程文字会发给**你自己选的** AI 服务商；AI 对话里的联网搜索（可关）。
- 录课前请先确认老师和学校允许。

## 用到的模型

| 用途 | 模型 | 大小 | 许可证 |
|---|---|---|---|
| 实时字幕 | Whisper small（ggml q8） | 264 MB | MIT |
| 课后精校 | Whisper large-v3-turbo（ggml） | 1.62 GB | MIT |
| 翻译 | NLLB-200-distilled-600M（CTranslate2 int8） | 642 MB | **CC-BY-NC-4.0，不能商用** |

翻译模型原来用 MIT 许可的 M2M100，开源后换成了 NLLB：用 20 句课堂句子（意 / 英 → 中）测，术语译对的比例从 66% 升到 81%，单句从 0.50 秒变成 0.84 秒。要商用的话必须换回 M2M100，见 [`convert_translate_model.py`](app/runtime/convert_translate_model.py)。

## 已知限制

- 只有 Windows 版，界面只有中文。
- 只能录麦克风，不能录电脑自己播放的声音。
- 机器翻译遇到小语种的专业词会出错。可以在「设置 → AI 分析 → 课程词表」里写上正确写法。

## 从源码构建

需要 Windows、[Rust](https://rustup.rs)（含 MSVC 生成工具）、Node.js 20+、Python 3.12。

```powershell
git clone https://github.com/lljjll888888-commits/TransNote
cd TransNote
powershell -ExecutionPolicy Bypass -File app\scripts\setup-binaries.ps1   # yt-dlp、QuickJS、whisper.cpp 引擎、启动器
powershell -ExecutionPolicy Bypass -File app\scripts\setup-python.ps1     # Python 依赖（app\runtime\venv）
npm --prefix app ci
powershell -ExecutionPolicy Bypass -File app\scripts\build.ps1            # 编译；启动器 TransNote.exe 会放在仓库的上一级目录
```

只改界面的话，`npm --prefix app run dev` 然后用浏览器打开 `http://localhost:1420`，会用演示数据显示界面，不需要 Rust 和 Python。
打安装包用 `app\scripts\make-installer.ps1`。

```
app/src          界面（React + TypeScript）
app/src-tauri    后端（Rust + Tauri 2）：录音会话、数据库、AI 分析、下载
app/runtime      Python：转写、翻译、文档解析与导出、模型下载
app/scripts      构建、打包、各种自检脚本
launcher         启动器（双击的那个 TransNote.exe）
```

每个文件管什么、改完要跑哪些检查，见 [AGENTS.md](AGENTS.md)。

## 参与

发现问题或者有想法，欢迎[提 Issue](https://github.com/lljjll888888-commits/TransNote/issues)；改代码前看一下 [CONTRIBUTING.md](CONTRIBUTING.md)。这是我的第一个 vibe coding 作品，代码和注释基本由 AI 写成。

## 许可证

[GPL-3.0-or-later](LICENSE)。安装包里带的第三方组件各按自己的许可证发布，清单和原文在安装目录的 `THIRD-PARTY-NOTICES.txt` 里。

主要依赖：[Tauri](https://tauri.app)、[whisper.cpp](https://github.com/ggml-org/whisper.cpp)、[faster-whisper](https://github.com/SYSTRAN/faster-whisper)、[CTranslate2](https://github.com/OpenNMT/CTranslate2)、[NLLB](https://huggingface.co/facebook/nllb-200-distilled-600M)、[PyAV](https://github.com/PyAV-Org/PyAV) / FFmpeg、[yt-dlp](https://github.com/yt-dlp/yt-dlp)、[QuickJS-ng](https://github.com/quickjs-ng/quickjs)。

---

## English

TransNote is a Windows desktop app that records lectures, shows live captions, transcribes them, and translates them into Chinese. Speech recognition and translation run entirely on your own PC; there is no account and recordings are never uploaded. It was written for Chinese students attending lectures in Italian or English. The interface is Chinese only.

- **Install**: get `TransNote-Setup.exe` from [Releases](https://github.com/lljjll888888-commits/TransNote/releases/latest). On first start it downloads about 2.4 GB of models from Hugging Face. Do not install into `Program Files`: recordings are kept in the install folder.
- **Optional AI notes** (chapters, glossary, summary, lecture notes, Q&A) need your own API key for DeepSeek or another OpenAI-compatible service.
- **License**: GPL-3.0-or-later. The translation model (NLLB-200) is CC-BY-NC-4.0, so the default setup is for non-commercial use only.
