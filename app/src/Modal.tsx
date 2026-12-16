import { useEffect, useRef } from "react";
import { createPortal } from "react-dom";
import { invoke } from "@tauri-apps/api/core";

/**
 * 全应用**唯一**的模态对话框外壳（用户 2026-09：删除确认与新建文件夹必须用同一套）。
 *
 * 为什么用 Portal 渲染到 body（与右键菜单同一个根因）：
 *   遮罩虽然写着 `position: fixed; inset: 0`，但它原先渲染在侧栏的 React 子树里，
 *   而液态玻璃给 `.sidebar` 加了 `backdrop-filter` —— 那会让元素成为 fixed 后代的
 *   **包含块**并创建层叠上下文，于是"全屏遮罩 + 居中"实际变成了"在侧栏那 300px 里
 *   居中"。渲染到 body 之后才是真正的窗口级遮罩与居中。
 *
 * 交互约定（用户指定）：
 *   · 遮罩覆盖整个窗口，存在时主界面不可点、不可滚、不可聚焦；
 *   · **点遮罩不关闭**；
 *   · Enter = 确定，Esc = 取消；
 *   · 打开期间**临时停用全局快捷键**（否则在输入框里打字可能触发录音快捷键）。
 */
export interface ModalProps {
  title?: string;
  body: string;
  detail?: string;
  /** 危险操作：确定键用红色（语义色不同，其余完全一致） */
  danger?: boolean;
  /**
   * 视觉级别 1/2/3（逐级加重）。
   *
   * 以前这里没有它，Modal 内部按 `danger` 自己拼 `level-1` / `level-3`，
   * 于是三级删除确认的**第 2 级和第 1 级长得一模一样**（`styles.css` 里
   * `.level-2` 的样式永远用不上）。现在由 ConfirmDialog 把级别传下来。
   */
  level?: 1 | 2 | 3;
  confirmText?: string;
  cancelText?: string;
  /** 输入框配置（新建/重命名用）；不传就是纯确认框 */
  input?: {
    value: string;
    onChange: (v: string) => void;
    placeholder?: string;
    /** 输入框上方的说明（如「新文件夹名称」） */
    label?: string;
    maxLength?: number;
  };
  /** 输入相关的问题（空名称 / 同名）——显示在输入框下方，并禁用确定键 */
  inputError?: string;
  confirmDisabled?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}

export default function Modal({
  title,
  body,
  detail,
  danger,
  level,
  confirmText = "确定",
  cancelText = "取消",
  input,
  inputError,
  confirmDisabled,
  onConfirm,
  onCancel,
}: ModalProps) {
  const boxRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  /** 输入法组合输入中（拼音等）：期间不把 DOM 值同步回上层，避免顶字 */
  const composingRef = useRef(false);

  /** 打开期间停用全局快捷键；关闭时恢复（best-effort，失败不影响对话框） */
  useEffect(() => {
    void invoke("suspend_hotkey", { suspend: true }).catch(() => undefined);
    return () => {
      void invoke("suspend_hotkey", { suspend: false }).catch(() => undefined);
    };
  }, []);

  /**
   * 只在**挂载时**聚焦并全选一次（用户要求"进入时自动聚焦"；改名时全选便于直接覆盖）。
   *
   * ⚠️ 这里必须是空依赖数组（只跑一次）。之前依赖的是 `input` 这个**对象 prop**，
   * 而调用方每次渲染都新建对象字面量 → effect 每次渲染都重跑 → 每敲一个字就
   * `.select()` 一次，表现为"输入框内容被反复整体选中/蓝色高亮"，继续输入就把
   * 已输入内容整体替换掉（用户 2026-09 报告的逐字输入 Bug）。
   * 全选只应该在**打开对话框那一刻**发生一次。
   */
  useEffect(() => {
    const el = inputRef.current;
    if (!el) return;
    el.focus();
    if (el.value) el.select();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /** 键盘：Enter 确定 / Esc 取消；并把 Tab 困在对话框内（主界面不可聚焦） */
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        onCancel();
        return;
      }
      if (e.key === "Enter") {
        // 输入法组字中不触发（避免拼音回车误确认）
        if (e.isComposing) return;
        e.preventDefault();
        e.stopPropagation();
        if (!confirmDisabled) {
          // 以 DOM 实际值为准（组合输入中直接回车也不会丢字）
          const live = inputRef.current?.value ?? input?.value ?? "";
          if (input) input.onChange(live);
          onConfirm();
        }
        return;
      }
      if (e.key === "Tab") {
        const nodes = boxRef.current?.querySelectorAll<HTMLElement>(
          'button:not(:disabled), input, textarea, [tabindex]:not([tabindex="-1"])'
        );
        if (!nodes || nodes.length === 0) return;
        const list = Array.from(nodes);
        const first = list[0];
        const last = list[list.length - 1];
        if (e.shiftKey && document.activeElement === first) {
          e.preventDefault();
          last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
          e.preventDefault();
          first.focus();
        }
      }
    };
    window.addEventListener("keydown", onKey, true);
    return () => window.removeEventListener("keydown", onKey, true);
  }, [confirmDisabled, onCancel, onConfirm]);

  return createPortal(
    <div
      className="modal-overlay"
      // 点遮罩**不关闭**（用户明确要求）；这一层已经吃掉所有点击，主界面自然不可点
      onMouseDown={(e) => e.stopPropagation()}
    >
      <div
        ref={boxRef}
        className={`modal-box ${danger ? "danger" : ""} level-${level ?? (danger ? 3 : 1)}`}
        role="dialog"
        aria-modal="true"
      >
        {title && <div className="modal-title">{title}</div>}
        <div className="modal-body">{body}</div>
        {detail && <div className="modal-detail">{detail}</div>}
        {input && (
          <div className="modal-input">
            {input.label && <div className="modal-input-label">{input.label}</div>}
            {/* 非受控输入（用户 2026-09 的输入法 Bug 根因修复）：
                之前是受控写法（value={input.value} + 每次按键回写 state），而调用方在
                每次按键都会重算校验 → 组合输入（拼音候选）期间 React 用 state 覆盖了
                DOM 值，于是"输入第二个字符把上一个顶掉"。
                现在 DOM 是唯一事实来源：不绑 value、不做回写；组合期间完全不通知上层，
                组合结束（compositionend）再同步一次，校验/trim 都在那之后发生。 */}
            <input
              ref={inputRef}
              className="settings-input"
              defaultValue={input.value}
              placeholder={input.placeholder}
              maxLength={input.maxLength}
              onCompositionStart={() => {
                composingRef.current = true;
              }}
              onCompositionEnd={(e) => {
                composingRef.current = false;
                input.onChange(e.currentTarget.value);
              }}
              onChange={(e) => {
                // 组合输入期间不向上层同步：避免任何校验/重建打断候选过程
                if (!composingRef.current) input.onChange(e.currentTarget.value);
              }}
              // 输入框里的按键不要冒泡给主界面的快捷键监听
              onKeyDown={(e) => e.stopPropagation()}
            />
            {inputError && <div className="modal-input-error">{inputError}</div>}
          </div>
        )}
        <div className="modal-actions">
          <button className="ghost" onClick={onCancel}>
            {cancelText}
          </button>
          <button
            className={danger ? "danger" : ""}
            onClick={onConfirm}
            disabled={confirmDisabled}
            autoFocus={!input}
          >
            {confirmText}
          </button>
        </div>
      </div>
    </div>,
    document.body
  );
}
