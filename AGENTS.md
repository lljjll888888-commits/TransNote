# TransNote 开发规则

改这个项目之前先读它，对人和 AI 助手都一样。

## 1. 每次改动都要存成 git 版本

改完就存，没存 = 没做完：

1. 改代码 / 配置 / 脚本 / 文档；
2. 构建：`.\app\scripts\build.ps1`（程序开着也能编，关掉重开就是新版）；
3. 跑 §2 里对应的检查；
4. 保存：`.\app\scripts\git-save.ps1 -Message "<改了什么>"`，或双击 `版本-保存.cmd`，或者直接用 git；
5. 收尾：`.\app\scripts\git-status.ps1` 必须显示"干净"。

提交信息：标题写**做了什么**，正文写**为什么**、**怎么改的**、**怎么验证的**（没验证的也写明）。
不要写 "update" / "fix" 这种看不出内容的话。构建失败或检查不过，不能当成"完成"提交。

## 2. 验证清单（按改动类型选）

| 改动类型 | 必须做的验证 |
|---|---|
| 任何 Rust / 前端改动 | `app\scripts\build.ps1` 成功 |
| 新增 / 改名界面命令 | `app\scripts\audit_ipc.py`（前后端命令名和参数名一致） |
| 分析 / 解析 / 数据库逻辑 | `cargo test --release`（在 `app/src-tauri`） |
| 界面 | 截图看过，浅色深色都看。`npm --prefix app run dev` 用浏览器打开就有演示数据（`src/devMock.ts`）；`?setup=1` 看模型下载页，`?nokey=1` 看没填 Key 的样子 |
| 转写 / 翻译 / 实时字幕 | 真跑一遍（`app\scripts\verify_*.py`） |
| 数据目录 / 路径 / 标识符 | 先写迁移方案，确认老数据仍能读到 |
| 打包 | `make-installer.ps1` → 装到一个新目录 → `verify_package.py --package <安装目录>` |

Python 脚本用 `app\runtime\venv\Scripts\python.exe` 跑。需要真实录音的脚本用环境变量 `TRANSNOTE_TEST_VIDEO` 指定录音编号；测试样句自己编，不要从真实课堂里抄（发布扫描会拦）。不要为了让检查通过而删检查或放宽断言。没验证的要说出来。

## 3. 绝对不能进仓库的东西

1. `app/data/`：里面有 **AI API Key**、录音和模型；
2. `媒体库/`：用户导入的课程音频；
3. 编译产物、venv、模型、whisper 引擎、依赖缓存（都能重新生成或下载）；
4. 本机路径、邮箱、账号等个人信息。

规则在 `.gitignore`。发布前 `scan_secrets.py` 会用本机的真 Key 逐字节比对全部要公开的内容。

---

## 4. 后端文件地图（`app/src-tauri/src/`）

`lib.rs` 只有 `mod` 声明 + `pub use` + `run()`（插件、`.setup(startup::setup)`、命令注册表）。
命名约定：`xxx.rs` 是引擎 / 存储，`xxx_cmd.rs` 是给界面的命令层（`#[tauri::command]`）。**全部平铺在 `src/` 下，不建子文件夹**（`audit_ipc.py` 只扫第一层）。

| 想改什么 | 去哪个文件 |
|---|---|
| 数据目录 / 全局路径 / 环境变量 `env_any` / WebView2 目录规则 | `paths.rs` |
| 日志（每日日志、内存环形日志、导出日志包） | `applog.rs` |
| 首次启动的模型下载（起 `runtime/fetch_models.py`、转发进度、暂停） | `models_cmd.rs` |
| 录音 / 媒体文件存哪、怎么找（`record_save_dir`、`find_media_for`） | `media_paths.rs` |
| 存储用量 / 清理 / 打开目录 / `backend_info` / `report_layout` | `storage_cmd.rs` |
| 内容库：文件夹、标记、重命名、删除、字幕读取、历史列表 | `library_cmd.rs` |
| 设置命令、全局快捷键、开机自启 | `settings_cmd.rs`（设置的存取本体在 `settings.rs`） |
| 精校的暂停 / 继续 / 状态 / 重试 | `refine_cmd.rs`（精校引擎在 `refine.rs`） |
| 录音与转写会话（`record_*`、`transcribe_into_session`、重新转写） | `record_cmd.rs`（录音引擎在 `record.rs`） |
| 文件分析导入（拖入 / 选择文件 → 媒体库） | `import_cmd.rs` |
| AI 分析主流程（缓存键、指纹、分块、`generate_analysis_sync`），不直接对界面 | `analysis_flow.rs`（提示词与解析在 `analysis.rs`） |
| AI 分析的界面命令 + 转写完自动章节 / 自动翻译 | `analysis_cmd.rs` |
| AI 对话（记录、上传文件、提问 `chat_ask` → `answer`、导出） | `chat.rs` |
| AI 对话联网工具（工具定义、联网说明、调 `runtime/web_tools.py` 查 DuckDuckGo / 维基百科 / 读网页） | `web_tools.rs`（工具循环在 `chat::answer`，发请求在 `analysis::chat_turn`） |
| 命令行维护 / 测试入口（`--run-analysis`、`--refine-file` 等） | `cli.rs`（`run()` 开头调 `cli::dispatch()`） |
| 启动收尾（建目录、asset 白名单、恢复快捷键 / 自启、精校状态降级、后台去重） | `startup.rs`（**启动顺序一行都不能变**） |
| 主线程卡顿诊断（默认关；`TRANSNOTE_UI_DIAG=1` 才开，写 `work/logs/uidiag-日期.log`） | `ui_diag.rs`（setup 末尾调 `start_if_enabled`） |

分层（只允许上层调下层）：`*_cmd` / `cli` / `startup` → `analysis_flow` / `media_paths` / `applog` / `paths` → 引擎模块。
唯一互相调用的是 `record_cmd` ↔ `refine_cmd`。别的文件经 `crate::` 用到 lib.rs 的只有 9 个名字（`app_paths` `try_app_paths` `busy_flag` `env_any`
`open_daily_log` `record_save_dir` `record_session_dir` `auto_chapters_after_transcribe` `auto_translate_after_transcribe`），都在 lib.rs 里 `pub use`。

新增界面命令的写法：在对应 `*_cmd.rs` 里 `#[tauri::command] pub async fn …`，在 `lib.rs` 注册表里写 `模块::命令名`（照 `chat::chat_get`），
**不要** `use` 命令函数（会撞 E0255）；跑 `audit_ipc.py` 确认前后端命令名一致。

---

## 5. 前端样式文件地图（`app/src/*.css`）

共 9 个文件，**每个选择器只在一个文件里定义**。
加载顺序写在 `main.tsx`，**不能改**（同权重时后加载的赢）：

| 加载顺序 | 文件 | 放什么 |
|---|---|---|
| 1 | `tokens.css` | 全部设计变量（颜色 / 圆角 / 阴影 / 字号 / 缓动 + `--lg-*` / `--rd-*` / `--sel` / `--zh` / `--st-*`），含深色下的变量覆盖 |
| 2 | `base.css` | 页面底色、字体、滚动条、通用控件（按钮 / 输入框 / 凹槽切换 `.seg` `.lang-switch` `.tab-track` / 开关 / 下拉框 `.gsel`） |
| 3 | `shell.css` | 外壳：窗口布局、顶栏与窗口按钮、侧栏（内容库 / 文件夹 / 课程 / 存储管理与设置入口）、内容区、存储管理页、底部录音条、日志栏、首页空状态 |
| 4 | `transcript.css` | 字幕页（标题行、控件行、标记栏、字幕卡片）、实时字幕、播放器 |
| 5 | `analysis.css` | 分析页：标签栏、覆盖清单、章节、术语表、阅读版式（摘要 / 精讲 / 知识点 / 答疑） |
| 6 | `chat.css` | AI 对话 |
| 7 | `settings.css` | 设置页（`verify_settings_rows.py` 读它的显示规则） |
| 8 | `files.css` | 文件分析页 |
| 9 | `overlays.css` | 弹窗、确认框、右键菜单、提示条、模型下载页 |

界面风格：浅灰底 + 白色圆角卡片 + 线条图标（`Icon.tsx`）+ 一种蓝色。
**不要**加渐变底、光晕、玻璃模糊（`backdrop-filter`）、彩色阴影、emoji 图标。

改样式的规矩：深色（`html[data-theme="dark"] …`）的规则**跟着它修饰的元素放在同一个文件里、紧挨着**；
不要为了"盖住"某条规则再加一条更强的；新颜色 / 圆角 / 阴影先去 `tokens.css` 找变量。
改完用 `app/scripts/css_shots.py`（126 张逐像素截图对比）证明没有意外变化；找死规则用 `app/scripts/css_coverage.mjs`。

---

## 6. Python 运行时（`app/runtime/`）

| 文件 | 做什么 |
|---|---|
| `asr_worker.py` | 常驻子进程：批量转写、翻译、录音设备，和 Rust 走一行一个 JSON |
| `live_transcribe.py` / `live_translate.py` / `live_vulkan.py` | 实时字幕 / 实时翻译 / whisper.cpp 引擎（Vulkan） |
| `refine_vulkan.py` | 课后精校 |
| `fetch_models.py` | **模型清单唯一来源**：仓库、固定的提交号、大小、SHA256；断点续传、换镜像、校验。只用标准库 |
| `mt_lang.py` / `mt_quality.py` / `zh_norm.py` | 语言码与翻译模型目录 / 坏译文判定 / 繁转简 |
| `extract_text.py` / `doc_ocr.py` / `vision_ocr.py` | 上传资料取文字（文档 / 本地识别 / 云端识别） |
| `export_doc.py` | 导出 docx / pdf |
| `web_tools.py` | AI 对话的联网工具 |

换模型：改 `fetch_models.py` 的 `MODELS`（提交号和 SHA256 一起改），翻译模型还要改 `mt_lang.py` 和 `settings.rs` 的 `mt_model_dir`。

## 7. 发布新版本

1. 版本号 +1：`app/src-tauri/Cargo.toml`、`launcher/Cargo.toml`、`tauri.conf.json`、`app/package.json`、`package-lock.json`（两处）、两个 `Cargo.lock` 里本项目那一条；在 `CHANGELOG.md` 写清楚改了什么；
2. `make-installer.ps1` 打出 `TransNote-Setup.exe`，按 §2 装一遍验证；
3. 提交，打标签 `vX.Y.Z`，`snapshot-release.ps1 -Name "vX.Y.Z"` 存一份能直接跑的程序；
4. `publish-github.ps1 -MessageFile <说明文件>` 推到 GitHub：公开仓库是单独的历史，**不要直接 `git push` 本地的 main**；
5. 在 GitHub 建 Release，附上 `TransNote-Setup.exe` 和 `whisper-engine-win64.zip`（源码构建时 `setup-binaries.ps1` 会从最新 Release 下载后者，**每个 Release 都要带**）。

安装程序的升级逻辑在 `nsis/installer.nsi`：不先卸载、直接覆盖，录音和模型都保留。改它之前先读那里的注释。

## 8. 给 AI 助手

- 每轮结束前跑 `git-status.ps1`，把保存到的提交号告诉用户。
- 用户说"保存这个版本"：提交 → 打标签 → 存可运行快照，一起做完。
- 会碰用户数据 / 路径 / 标识符的改动，先给方案等确认。
- 界面改动先复述你理解的页面结构，确认后再改，改完给截图。
