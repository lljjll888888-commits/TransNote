import { useCallback, useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { fmtBytes } from "./format";
import MiniMarkdown from "./MiniMarkdown";
import {
  onAskDone,
  onRecord,
  pendingAsk,
  publishRecord,
  runAsk,
  subscribe as subscribeAsk,
  type PendingAsk,
} from "./chatJobs";

/**
 * 「录音 AI 对话」面板（分析页第 5 个标签，用户 2026-09 要求）。
 *
 * 三条硬规矩（都是用户指定的）：
 *  1. **一一对应**：一条录音只有一份对话，打开就是延续（后端 load_or_create 保证）；
 *  2. **永久保存**：落在 <数据目录>\ChatRecords\<video_id>\，关页面/重启都不丢；
 *  3. **不得编造**：回答只能依据"本录音的分析内容 + 上传的文件"，
 *     引用其它录音的对话时只能引用确实存在的（提示词里写死，见 chat.rs）。
 *
 * 本组件只负责界面：消息流、上传列表、输入框、导出。所有落盘都在 Rust 侧。
 */

interface UploadedFile {
  name: string;
  stored: string;
  size: number;
  kind: string; // text | image | unsupported
  note: string;
  chars: number;
  added_at: string;
}

interface ChatMessage {
  role: string;
  content: string;
  at: string;
  files?: string[];
  error?: boolean;
}

interface ChatRecord {
  video_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  messages: ChatMessage[];
  files: UploadedFile[];
}

interface OtherChat {
  video_id: string;
  title: string;
  updated_at: string;
  message_count: number;
  file_count: number;
}

interface Props {
  videoId: string;
  onLog: (msg: string, kind?: "err" | "ok") => void;
  aiReady: boolean;
  onOpenSettings: () => void;
}

/** 附件大小：空值显示「—」；超过 1 GB 走 GB（原来这份自己抄了一遍、还漏了 GB 分支） */
const humanSize = (n: number) => fmtBytes(n, "—");

export default function ChatPanel({ videoId, onLog, aiReady, onOpenSettings }: Props) {
  const [rec, setRec] = useState<ChatRecord | null>(null);
  const [others, setOthers] = useState<OtherChat[]>([]);
  const [input, setInput] = useState("");
  /**
   * 这条录音正在问的那一问：记在**模块级**仓库里（chatJobs.ts），不在本面板的 state 里。
   * 用户 2026-12-12："发了消息模型在思考，一换页面对话就消失"—— 面板换页面就被拆掉重建，
   * 原来记在面板里的"刚发出的问题 / 正在思考"随之丢失，输入框也解锁了。
   * 这里用 useState + 订阅（不用 useSyncExternalStore）：问完时"清掉正在问"和"写入新记录"
   * 是同一轮里的两次 setState，React 合并成一次渲染，不会闪一下。
   */
  const [pend, setPend] = useState<PendingAsk | undefined>(() => pendingAsk(videoId));
  const busy = pend !== undefined;
  const [err, setErr] = useState("");
  /** 「联网」开关（2026-10-28 用户：默认开；放在输入栏左边、上传旁边，不用跑去设置里找）。存进设置库，下次打开还是上次的选择 */
  const [web, setWeb] = useState(true);
  /** 资料（上传的文件）折叠条是否展开：默认收起，不挤占对话的可视区 */
  const [filesOpen, setFilesOpen] = useState(false);
  const listRef = useRef<HTMLDivElement>(null);
  const taRef = useRef<HTMLTextAreaElement>(null);

  // 输入框随内容自动长高（最多约 8 行，之后内部滚动）
  useEffect(() => {
    const ta = taRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 200)}px`;
  }, [input]);

  /**
   * 记录的版本号：每次用新记录刷新界面都 +1。
   * 为什么：面板刚打开时的那次读盘（还没有新的一问一答）可能比"刚问完"的结果**晚回来**，
   * 不挡住就会把刚出来的回答又盖掉。读盘回来时版本号变了 = 这期间已经有更新的记录，丢弃这次结果。
   */
  const recSeq = useRef(0);
  const showRecord = useCallback((r: ChatRecord) => {
    recSeq.current += 1;
    setRec(r);
  }, []);

  /** 读对话（含其它录音的对话索引，用于"跨对话可见"提示） */
  const load = useCallback(async () => {
    const seq = (recSeq.current += 1);
    try {
      const r = await invoke<{ record: ChatRecord; others: OtherChat[]; root: string }>(
        "chat_get",
        { videoId }
      );
      setOthers(r.others ?? []); // 其它录音的对话索引和这条记录新旧无关，照常更新
      if (recSeq.current !== seq) return; // 读盘期间记录已经更新过（比如刚问完）：以那次为准
      setRec(r.record);
      setErr("");
    } catch (e) {
      setErr(String(e));
    }
  }, [videoId]);

  useEffect(() => {
    void load();
  }, [load]);

  // 跟着仓库里"这条录音正在问什么"走（订阅前先同步一次：订阅之前可能刚好问完）
  useEffect(() => {
    const sync = () => setPend(pendingAsk(videoId));
    sync();
    return subscribeAsk(sync);
  }, [videoId]);

  // 问完了 → 当前显示的这个面板直接用后端返回的整份记录刷新。
  // 发起提问的可能是已经拆掉的旧面板（换过页面），所以结果走仓库的通知，不靠发起者自己写。
  useEffect(
    () =>
      onAskDone((vid, outcome) => {
        if (vid !== videoId) return;
        if (outcome.ok) {
          const r = outcome.value as { record?: ChatRecord; ok?: boolean; error?: string } | null;
          if (r?.record) showRecord(r.record);
          else void load();
          setErr(r?.ok === false && r.error ? r.error : "");
        } else {
          setErr(outcome.error);
          void load(); // 失败也重新拉一次，保证界面与落盘一致
        }
      }),
    [videoId, load, showRecord]
  );

  // 上传 / 移除附件完成 → 同样交给当前显示的面板（发起的面板可能已经因为换页面拆掉了）
  useEffect(
    () =>
      onRecord((vid, record) => {
        if (vid === videoId && record) showRecord(record as ChatRecord);
      }),
    [videoId, showRecord]
  );

  useEffect(() => {
    invoke<{ chatWeb?: boolean }>("get_settings")
      .then((s) => setWeb(s.chatWeb !== false))
      .catch(() => undefined);
  }, []);

  const toggleWeb = async () => {
    const next = !web;
    setWeb(next);
    try {
      await invoke("set_setting", { key: "chatWeb", value: next ? "true" : "false" });
    } catch (e) {
      setWeb(!next);
      onLog(`切换联网失败：${e}`, "err");
    }
  };

  // 新消息进来滚到底
  useEffect(() => {
    const el = listRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [rec?.messages.length, busy]);

  /** 上传文件（多选） */
  const upload = async () => {
    try {
      const picked = await invoke<string[]>("pick_files", { title: "选择要交给 AI 查看的文件" });
      if (!picked || picked.length === 0) return;
      for (const p of picked) {
        try {
          const r = await invoke<{ record: ChatRecord }>("chat_upload", { videoId, path: p });
          publishRecord(videoId, r.record); // 经仓库交给当前面板（识别扫描件要几十秒，这期间可能换过页面）
        } catch (e) {
          onLog(`上传失败：${e}`, "err");
        }
      }
      onLog(`已上传 ${picked.length} 个文件到这条录音的对话里`, "ok");
      setFilesOpen(true); // 刚传完展开一下，让人看到它进去了
    } catch (e) {
      onLog(`选择文件失败：${e}`, "err");
    }
  };

  const removeFile = async (stored: string, name: string) => {
    try {
      const r = await invoke<{ record: ChatRecord }>("chat_delete_file", { videoId, stored });
      publishRecord(videoId, r.record);
      onLog(`已移除上传文件「${name}」`, "ok");
    } catch (e) {
      onLog(`移除失败：${e}`, "err");
    }
  };

  /**
   * 提问（一问一答都写进同一份记录）。
   * 这一问登记在仓库里：界面上的问题和「正在思考」都从仓库来；结果由上面的 onAskDone 订阅写进界面 ——
   * 中途换过页面（本面板已经拆掉）也一样。这里只管发出去，失败时记一笔日志。
   */
  const ask = async () => {
    const q = input.trim();
    if (!q || pendingAsk(videoId)) return;
    if (!aiReady) {
      setErr("还没有配置 AI。请到「设置 → AI 分析」填 API Key 并打开开关。");
      return;
    }
    setInput("");
    setErr("");
    try {
      await runAsk(invoke, videoId, q, web);
    } catch (e) {
      onLog(`提问失败：${e}`, "err");
    }
  };

  /** 导出（只有 md / txt；文件名 = 录音名，位置由用户选） */
  const exportAs = async (format: "md" | "txt") => {
    try {
      const dest = await invoke<string>("chat_export", { videoId, format });
      if (dest) onLog(`已导出对话：${dest}`, "ok");
    } catch (e) {
      onLog(`导出失败：${e}`, "err");
    }
  };

  const files = rec?.files ?? [];

  return (
    <div className="chat">
      {/* 顶部：只留标题 + 导出（上传挪到输入框里，用户 2026-10-15："上传按键在导出那里很别扭"） */}
      <div className="chat-bar">
        <div className="chat-title">
          AI 对话
          {/* 跨对话记忆压成一个小标记（原来占一整条，悬停看是哪几条） */}
          {others.length > 0 && (
            <span
              className="chat-mem-chip"
              title={
                "AI 还能看到另外这些录音的历史对话摘要：\n" +
                others.map((o) => `· ${o.title}（${o.message_count} 条）`).join("\n")
              }
            >
              跨对话记忆 · {others.length} 条录音
            </span>
          )}
        </div>
        <div className="chat-actions">
          <button className="ghost small" onClick={() => exportAs("md")} title="导出为 Markdown（文件名＝录音名）">
            导出 .md
          </button>
          <button className="ghost small" onClick={() => exportAs("txt")} title="导出为纯文本（文件名＝录音名）">
            导出 .txt
          </button>
        </div>
      </div>

      {err && <div className="analysis-err">{err}</div>}

      {/* 消息流 */}
      <div className="chat-list" ref={listRef}>
        {rec && rec.messages.length === 0 && !pend && (
          <div className="analysis-empty">
            还没有对话。可以问这条录音的任何内容，例如：
            <br />
            「这节课讲了哪几个重点？」「第 12 分钟左右那个概念是什么意思？」「把步骤整理成清单」
            <br />
            也可以先点左下角的「＋」上传文件——比如老师发的讲义 PDF，再结合录音一起问。
            <br />
            「联网搜索」开着时，课堂里没讲到的背景知识，AI 会去网上查（DuckDuckGo / 维基百科），回答末尾附来源链接。
          </div>
        )}
        {rec?.messages.map((m, i) => (
          <div key={i} className={`chat-msg ${m.role === "user" ? "me" : "ai"} ${m.error ? "err" : ""}`}>
            <div className="chat-who">
              {m.role === "user" ? "我" : "AI 助教"}
              <span className="chat-at">{m.at}</span>
            </div>
            <div className="chat-text">
              {m.role === "user" || m.error ? m.content : <MiniMarkdown text={m.content} />}
            </div>
          </div>
        ))}
        {/* 正在问的这一问：从仓库来（换过页面也还在）；问完由后端记录里的同一条接替 */}
        {pend && (
          <>
            <div className="chat-msg me">
              <div className="chat-who">
                我<span className="chat-at">{pend.at}</span>
              </div>
              <div className="chat-text">{pend.question}</div>
            </div>
            <div className="chat-msg ai">
              <div className="chat-who">AI 助教</div>
              <div className="chat-text">
                {pend.web ? "正在思考，需要时会联网查资料…" : "正在根据这条录音的资料思考…"}
              </div>
            </div>
          </>
        )}
      </div>

      {/* 输入区 = 一整块圆角玻璃（用户 2026-10-15：原来输入框压在一块直角白底上，边缘错位；
          上传的文件常驻顶部、挤掉大半可视区）。现在：资料收进这里的折叠条，上传按钮在输入框左下。 */}
      <div className="chat-composer">
        {files.length > 0 && (
          <div className={`chat-attach ${filesOpen ? "open" : ""}`}>
            <button
              type="button"
              className="chat-attach-toggle"
              onClick={() => setFilesOpen((v) => !v)}
              title="这些文件 AI 每次回答都会参考（删掉就不再参考）"
            >
              <span aria-hidden="true">📎</span> 资料 {files.length}
              <span className="chat-attach-caret" aria-hidden="true" />
            </button>
            {filesOpen && (
              <div className="chat-attach-list">
                {files.map((f) => (
                  <span
                    key={f.stored}
                    className={`chat-file ${f.kind === "unsupported" ? "bad" : ""}`}
                    title={`${f.name}\n${humanSize(f.size)}${f.chars ? ` · ${f.chars} 字` : ""}${f.note ? `\n${f.note}` : ""}`}
                  >
                    <span className="chat-file-name">
                      {f.kind === "image" ? "🖼" : f.kind === "unsupported" ? "⚠" : "📄"} {f.name}
                    </span>
                    <button
                      type="button"
                      className="chat-file-x"
                      onClick={() => removeFile(f.stored, f.name)}
                      disabled={busy}
                      title={busy ? "AI 正在回答，答完再移除" : "移除（AI 之后不再参考它）"}
                      aria-label={`移除 ${f.name}`}
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>
        )}
        <textarea
          ref={taRef}
          value={input}
          placeholder="就这条录音提问…（Enter 发送，Shift+Enter 换行）"
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void ask();
            }
          }}
          disabled={busy}
          rows={1}
        />
        <div className="chat-composer-bar">
          {/* 输入栏左下：＋（上传文件）和「联网搜索」（用户 2026-10-28：照 Claude 输入栏，＋ 当上传、联网只写字不要图标） */}
          <button
            type="button"
            className="chat-tool icon"
            onClick={upload}
            disabled={busy}
            aria-label="上传文件"
            title={
              // 思考期间不让传 / 删附件：这一问的资料在发出时就定了，中途传的这一问也用不上，容易误会
              busy ? "AI 正在回答，答完再上传" : "上传文件给 AI 参考（PDF / Word / Excel / 文本 / 图片…）"
            }
          >
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3v10M3 8h10" /></svg>
          </button>
          <button
            type="button"
            className={`chat-tool ${web ? "on" : ""}`}
            onClick={toggleWeb}
            aria-pressed={web}
            title={
              web
                ? "联网搜索已开：课堂资料里没有的，AI 会去 DuckDuckGo / 维基百科查，回答附来源（会多花一点 API 费用）。点一下关掉"
                : "联网搜索已关：只根据这条录音和上传的文件回答。点一下打开"
            }
          >
            联网搜索
          </button>
          <span className="chat-composer-hint">
            {pend ? (pend.web ? "AI 正在思考，需要时会联网查资料…" : "AI 正在根据这条录音的资料思考…") : ""}
          </span>
          <button
            type="button"
            className="chat-send"
            onClick={ask}
            disabled={busy || !input.trim()}
            title="发送（Enter）"
            aria-label="发送"
          >
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 13V3.5M3.8 7.6 8 3.4l4.2 4.2" /></svg>
          </button>
        </div>
      </div>

      <div className="chat-foot">
        {!aiReady && (
          <>
            还没有配置 AI 分析。
            <button className="link" onClick={onOpenSettings}>
              去设置
            </button>
            （转写、播放、历史对话都不受影响）
          </>
        )}
        
      </div>
    </div>
  );
}
