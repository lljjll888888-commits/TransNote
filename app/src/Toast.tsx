import { useEffect, useRef } from "react";
import { createPortal } from "react-dom";

/**
 * 右下角/底部居中的**短提示**（toast）。
 *
 * 为什么要它（用户 2026-09-26 要求）：把内容移进文件夹之后，原来只有底部日志控制台
 * 里的一行字 —— 而日志默认是折叠的，用户看不到任何反馈，会以为"点了没反应"。
 * 提示框必须**看得见、且不打断操作**，所以做成浮层 + 2 秒自动消失。
 *
 * 用法（父组件只持有"当前该显示什么"）：
 *   const [toast, setToast] = useState<string | null>(null);
 *   ...
 *   setToast("添加成功");
 *   ...
 *   {toast && <Toast text={toast} onDone={() => setToast(null)} />}
 *
 * 自动消失交给组件自己（setTimeout），父组件不用管计时器；
 * 父组件重渲染（换了 onDone 的引用）**不会**把计时器重置 —— 否则列表刷新几次
 * 提示就永远不消失了（见下面 doneRef 的说明）。
 */
interface Props {
  text: string;
  /** 显示多久后自动消失（毫秒）。用户指定：2 秒 */
  ms?: number;
  /** 消失时通知父组件把状态清掉 */
  onDone: () => void;
}

export default function Toast({ text, ms = 2000, onDone }: Props) {
  // 用 ref 存回调：父组件几乎肯定会写 `onDone={() => setToast(null)}`（每次渲染都是新函数），
  // 直接把它放进 useEffect 依赖 → 父组件一重渲染就清掉旧计时器、重开一个 2 秒，
  // 结果就是"列表刷得够勤，提示永远不消失"。
  const doneRef = useRef(onDone);
  useEffect(() => {
    doneRef.current = onDone;
  });

  useEffect(() => {
    const t = window.setTimeout(() => doneRef.current(), ms);
    return () => window.clearTimeout(t);
    // text 变了 = 来了一条新提示，重新计时（这是想要的）
  }, [text, ms]);

  // ⚠️ 必须用 portal 挂到 document.body，不能就地渲染。
  //
  // 为什么（2026-09-26 实测截图踩到）：toast 是在 LibraryPanel（侧栏）里渲染的，
  // 而侧栏/祖先有 `backdrop-filter`（玻璃材质）—— 那会给 `position: fixed` 造一个
  // **新的包含块**，于是 `left: 50%` 变成"侧栏宽度的 50%"、`bottom: 72px` 也以侧栏
  // 为基准：提示框跑到左下角压在列表上了（实测截图可见）。挂到 body 就不受任何祖先影响。
  return createPortal(
    <div className="toast" role="status" aria-live="polite">
      {text}
    </div>,
    document.body
  );
}
