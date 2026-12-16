import { Fragment, type ReactNode } from "react";
import { invoke } from "@tauri-apps/api/core";

/**
 * AI 回答里的轻量 Markdown（用户 2026-10-15 截图：回答里满是 `**首选**` 这种原样星号）。
 *
 * 只认模型最常用的几样：标题（#）、无序 / 有序列表、**粗体**、`代码`、空行分段、[链接](https://…)。
 * 链接（2026-10-28 对话联网的「联网来源」）：只认 http / https，点了交给后端 open_external_url 用浏览器打开 ——
 * 不让 webview 自己跳转（会把整个程序窗口换成那个网页）。
 * 直接拼 React 元素，**不用 innerHTML**（模型输出不可信，不能当 HTML 塞进页面）。
 * 认不出的写法原样显示，绝不吞字。
 */
export default function MiniMarkdown({ text }: { text: string }) {
  const blocks: ReactNode[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  let para: string[] = [];

  const flushPara = () => {
    if (para.length) {
      blocks.push(
        <p key={blocks.length}>
          {para.map((l, i) => (
            <Fragment key={i}>
              {i > 0 && <br />}
              {inline(l)}
            </Fragment>
          ))}
        </p>
      );
      para = [];
    }
  };
  const flushList = () => {
    if (list) {
      const items = list.items.map((it, i) => <li key={i}>{inline(it)}</li>);
      blocks.push(list.ordered ? <ol key={blocks.length}>{items}</ol> : <ul key={blocks.length}>{items}</ul>);
      list = null;
    }
  };

  for (const raw of text.replace(/\r\n/g, "\n").split("\n")) {
    const line = raw.trimEnd();
    const h = /^(#{1,4})\s+(.*)$/.exec(line);
    const ul = /^\s*[-*•]\s+(.*)$/.exec(line);
    const ol = /^\s*\d+[.)、]\s+(.*)$/.exec(line);
    if (!line.trim()) {
      flushPara();
      flushList();
    } else if (h) {
      flushPara();
      flushList();
      blocks.push(<div key={blocks.length} className="md-h">{inline(h[2])}</div>);
    } else if (ul || ol) {
      flushPara();
      const ordered = !!ol && !ul;
      if (list && list.ordered !== ordered) flushList();
      if (!list) list = { ordered, items: [] };
      list.items.push((ul ?? ol)![1]);
    } else {
      flushList();
      para.push(line);
    }
  }
  flushPara();
  flushList();
  return <div className="md">{blocks}</div>;
}

/** 行内：**粗体**、`代码`、[链接](http…)（不配对的星号 / 反引号 / 方括号原样保留） */
function inline(s: string): ReactNode {
  const parts = s.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\))/g);
  return parts.map((p, i) => {
    const link = /^\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)$/.exec(p);
    if (link) {
      return (
        <a
          key={i}
          className="md-link"
          href={link[2]}
          title={link[2]}
          onClick={(e) => {
            e.preventDefault();
            void invoke("open_external_url", { url: link[2] }).catch(() => undefined);
          }}
        >
          {link[1]}
        </a>
      );
    }
    if (p.length > 4 && p.startsWith("**") && p.endsWith("**")) return <strong key={i}>{p.slice(2, -2)}</strong>;
    if (p.length > 2 && p.startsWith("`") && p.endsWith("`")) return <code key={i}>{p.slice(1, -1)}</code>;
    return <Fragment key={i}>{p}</Fragment>;
  });
}
