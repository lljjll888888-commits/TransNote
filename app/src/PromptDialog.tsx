import { useState } from "react";
import Modal from "./Modal";

/**
 * 「输入名称」对话框（新建文件夹 / 重命名）。
 *
 * 与删除确认框**共用同一个 Modal 外壳**（用户 2026-09 要求：位置、尺寸、圆角、
 * 遮罩、动效、按钮排布完全一致，只换内容）。语义差异只有一处：
 * 新建的「确定」用系统强调色（蓝），删除的「确定」用红色。
 *
 * 校验（用户要求）：
 *   · 空名称 → 确定键置灰 + 明确提示；
 *   · 同名 → 明确提示，**不静默覆盖、不自动改名**。
 */
interface Props {
  title: string;
  /** 输入框上方的小标题，例如「新文件夹名称」 */
  label: string;
  placeholder?: string;
  /** 已有名称（用于同名检查；比较时忽略首尾空格与大小写） */
  existing?: string[];
  /** 打开时的初始值（重命名时给原名） */
  initial?: string;
  /** 重命名场景要排除自己，否则"改成自己原名"会被判成同名 */
  selfName?: string;
  confirmText?: string;
  onConfirm: (name: string) => void;
  onCancel: () => void;
}

export default function PromptDialog({
  title,
  label,
  placeholder,
  existing = [],
  initial = "",
  selfName,
  confirmText = "确定",
  onConfirm,
  onCancel,
}: Props) {
  const [value, setValue] = useState(initial);
  const trimmed = value.trim();

  const taken = existing
    .filter((n) => n !== selfName)
    .some((n) => n.trim().toLowerCase() === trimmed.toLowerCase());

  const error = trimmed.length === 0 ? "名称不能为空" : taken ? `已经有叫「${trimmed}」的文件夹了` : "";

  return (
    <Modal
      title={title}
      body=""
      confirmText={confirmText}
      input={{
        value,
        onChange: setValue,
        label,
        placeholder: placeholder ?? "输入名称",
        maxLength: 64,
      }}
      inputError={error}
      confirmDisabled={!!error}
      onConfirm={() => {
        if (error) return;
        onConfirm(trimmed);
      }}
      onCancel={onCancel}
    />
  );
}
