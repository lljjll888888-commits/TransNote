import Modal from "./Modal";

/** 弹窗级别：1 普通确认 → 2 加重 → 3 危险（红色） */
export type ConfirmLevel = 1 | 2 | 3;

export interface ConfirmSpec {
  /** 标题（可省略；省略时只显示正文） */
  title?: string;
  /** 正文（必填） */
  body: string;
  /** 补充说明，小字灰色 */
  detail?: string;
  /** 「确定」按钮文案，默认「确定」 */
  confirmText?: string;
  /** 「取消」按钮文案，默认「取消」 */
  cancelText?: string;
  /** 危险操作（红色确定键 + 红色边框） */
  danger?: boolean;
  /** 级别，仅影响视觉强度 */
  level?: ConfirmLevel;
}

interface Props {
  spec: ConfirmSpec;
  onConfirm: () => void;
  onCancel: () => void;
}

/**
 * 模态确认框（三级确认用）。
 *
 * 为什么不用 `window.confirm`：
 *   1. 需求要求做**三级**连续确认，且文案/按钮/配色逐级加重；原生弹窗改不了样式；
 *   2. 原生弹窗在 WebView2 里是**同步阻塞**的，会卡住 Tauri 事件循环
 *      （录音计时那种每秒轮询会一起冻住）；
 *   3. 需要"逐级弹出、不可合并"，需要一个可组合的组件。
 *
 * 2026-09 改造：渲染交给共用的 `Modal`（Portal 到 body）—— 之前它渲染在侧栏子树里，
 * 被 `.sidebar` 的 backdrop-filter 困成"在侧栏内居中"，现在才是**整窗水平+垂直居中**；
 * 遮罩改为点击不关闭，打开期间临时停用全局快捷键。**文案与视觉未改动。**
 */
export default function ConfirmDialog({ spec, onConfirm, onCancel }: Props) {
  const level = spec.level ?? (spec.danger ? 3 : 1);
  return (
    <Modal
      title={spec.title}
      body={spec.body}
      detail={spec.detail}
      // 级别要**真的传下去**：Modal 原来把 level 丢掉了（只按 danger 分 level-1/level-3），
      // 于是"逐级加重"的第 2 级在界面上跟第 1 级一模一样，`.level-2` 的样式永远用不上。
      level={level}
      // 「确定删除」一律用红色（用户 2026-09 要求）：删除是一级/三级都要表达危险语义，
      // 但只要不是删除，就不要红色（组件其余部分完全一致，只有语义色不同）
      danger={spec.danger ?? (level === 3 || /删除/.test(spec.confirmText ?? ""))}
      confirmText={spec.confirmText ?? "确定"}
      cancelText={spec.cancelText ?? "取消"}
      onConfirm={onConfirm}
      onCancel={onCancel}
    />
  );
}
