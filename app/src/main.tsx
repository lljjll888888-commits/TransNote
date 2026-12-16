/// <reference types="vite/client" />
// 浏览器预览（非 Tauri）时塞假后端，生产构建不含
if (import.meta.env.DEV) await import("./devMock");
import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
// 样式按下面的顺序加载，顺序不能改（同权重时后加载的赢）：
//   tokens.css     → 视觉 token（颜色/圆角/阴影/模糊/字号/缓动 + 液态玻璃 --lg-* / 精讲 --rd-*），全应用唯一样式来源
//   base.css       → 页面底色 / 壁纸、字体、滚动条、通用控件（按钮、输入框、凹槽切换、玻璃下拉框）
//   shell.css      → 外壳：顶栏 / 侧栏 / 内容区、内容库列表、存储面板、底部录音条、日志栏
//   transcript.css → 字幕页、实时字幕、播放器
//   analysis.css   → 分析页：标签栏、覆盖清单、章节、术语表、阅读版式
//   chat.css       → AI 对话
//   settings.css   → 设置页
//   files.css      → 文件分析页
//   overlays.css   → 弹窗、确认框、右键菜单、提示条
import "./tokens.css";
import "./base.css";
import "./shell.css";
import "./transcript.css";
import "./analysis.css";
import "./chat.css";
import "./settings.css";
import "./files.css";
import "./overlays.css";

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>
);
