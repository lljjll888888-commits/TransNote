/**
 * 线条图标（2026-12-04 换装）：侧栏、设置分类、存储页用的一套 24×24 描边图标。
 *
 * 为什么自己画而不用 emoji（原来侧栏是 📁、⚙）：emoji 在 Windows 上是彩色贴图，大小、基线都和文字对不齐，
 * 也正是用户说的"AI 味"来源之一。这里统一 1.7 粗细、圆头圆角，颜色跟随文字（currentColor），
 * 选中时文字变蓝、图标自动跟着变蓝。
 *
 * 加新图标：往 PATHS 里加一条 d 路径（24×24 画布，只用描边，不用填充）。
 */
const PATHS = {
  tray: "M4 13l2.5-7h11l2.5 7v5H4zM4 13h5l1 2h4l1-2h5",
  folder: "M3.5 7a1 1 0 0 1 1-1h4.5l2 2h8.5a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1h-15a1 1 0 0 1-1-1z",
  plus: "M12 5v14M5 12h14",
  chevronDown: "M6 9l6 6 6-6",
  chevronRight: "M9 6l6 6-6 6",
  sliders: "M4 7h9M17 7h3M4 17h3M11 17h9M15 5v4M9 15v4",
  drive: "M3.5 14l2.5-7h12l2.5 7v4.5h-17zM3.5 14h17M7.5 16.3h.01",
  mic: "M12 3a3 3 0 0 0-3 3v6a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21",
  rec: "M12 4a8 8 0 1 0 0 16a8 8 0 1 0 0-16zM12 9a3 3 0 1 0 0 6a3 3 0 1 0 0-6z",
  globe:
    "M12 3.5a8.5 8.5 0 1 0 0 17a8.5 8.5 0 1 0 0-17zM3.5 12h17M12 3.5c2.3 2.4 3.3 5.2 3.3 8.5s-1 6.1-3.3 8.5c-2.3-2.4-3.3-5.2-3.3-8.5s1-6.1 3.3-8.5z",
  chat: "M4.5 5h15v10.5H9.5L4.5 19.5z",
  power: "M12 4v7M7.5 6.5a7 7 0 1 0 9 0",
  palette:
    "M12 3.5a8.5 8.5 0 1 0 0 17c1.1 0 1.4-.8 1.1-1.7-.4-1 .3-2 1.4-2H16.5a4 4 0 0 0 4-4c0-5.2-3.8-9.3-8.5-9.3zM7.5 11.5h.01M10 7.5h.01M14.5 7.5h.01",
  eq: "M5 20v-6M5 10V4M12 20v-9M12 7V4M19 20v-4M19 12V4M3 14h4M10 7h4M17 16h4",
  doc: "M7 3.5h7l4 4V20.5H7zM14 3.5v4h4",
  book: "M5 4.5h5.5a2 2 0 0 1 2 2V20a1.5 1.5 0 0 0-1.5-1.5H5zM19 4.5h-5.5a2 2 0 0 0-2 2V20a1.5 1.5 0 0 1 1.5-1.5H19z",
  external: "M14 4h6v6M20 4l-8 8M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5",
  upload: "M12 15V4M7.5 8.5L12 4l4.5 4.5M5 14.5v5h14v-5",
  clock: "M12 3.5a8.5 8.5 0 1 0 0 17a8.5 8.5 0 1 0 0-17zM12 7.5V12l3 2",
} as const;

export type IconName = keyof typeof PATHS;

export default function Icon({ name, size = 18, className }: { name: IconName; size?: number; className?: string }) {
  return (
    <svg
      className={className ? `icon ${className}` : "icon"}
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.7}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
