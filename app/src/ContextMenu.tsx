import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

/**
 * 通用右键菜单（用户 2026-09：修三个 Bug + 全项目统一）。
 *
 * 为什么必须用 Portal 渲染到 `document.body`（**根因**，不是临时调 z-index）：
 *   菜单原来写在侧栏的 React 子树里，虽然 CSS 是 `position: fixed; z-index: 9999`，
 *   但液态玻璃给 `.sidebar` / `.content` 加了 `backdrop-filter` ——
 *   而 `backdrop-filter`（和 `transform`/`filter` 一样）**会让元素成为 fixed 后代的
 *   包含块，并创建新的层叠上下文**。于是菜单：
 *     · 不再是"相对视口定位"，而是被囚禁在侧栏那个盒子里；
 *     · `z-index: 9999` 只在侧栏内部比较，主内容区作为**兄弟层叠上下文**照样盖住它；
 *     · 同时被侧栏的边界裁剪 —— 这正是"看得见一半、点不到、还被右侧盖住"的原因。
 *   渲染到 body 之后，祖先链上没有任何包含块/层叠上下文，fixed 才真正相对视口，
 *   层级也回到根层，不会再被任何界面区域遮挡。
 *
 * 定位规则（用户要求）：
 *   · 横向**始终向右**弹出（右侧空间够用，不做翻转）；
 *   · 纵向按**菜单实际尺寸 + 可用高度**判断：下方放不下就向上弹（底边对齐光标）；
 *   · 无论哪种情况都再做一次边界夹取，保证完整落在可视区内（含右下角）。
 *
 * 超出可视高度时：最大高度取可用高度的 80%，菜单内部滚动（滚轮即滚），
 * 上下用渐变遮罩提示"还有内容"；支持 ↑↓ 移动、Enter 确认、Esc 关闭。
 */

interface Props {
  /** 触发点（视口坐标，通常直接给 e.clientX / e.clientY） */
  x: number;
  y: number;
  onClose: () => void;
  children: React.ReactNode;
}

/** 可用高度：窗口可视高度永远优先（菜单只能显示在窗口内）；
 *  最大化时再和"屏幕可用高度（扣掉任务栏）"取小，符合用户说的"实际可用高度"。 */
function usableBox() {
  const h = window.innerHeight;
  const w = window.innerWidth;
  const sa = window.screen?.availHeight ?? h;
  const sw = window.screen?.availWidth ?? w;
  return { h: Math.min(h, sa), w: Math.min(w, sw) };
}

export default function ContextMenu({ x, y, onClose, children }: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ left: number; top: number; maxH: number } | null>(null);
  const [hl, setHl] = useState(-1);
  const [more, setMore] = useState({ up: false, down: false });

  /** 量尺寸 → 计算位置（横向向右、纵向按空间翻转 + 夹取） */
  const place = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const { h: availH, w: availW } = usableBox();
    const margin = 8;
    const maxH = Math.max(160, Math.round(availH * 0.8)); // 用户建议 80%
    const w = el.offsetWidth || 200;
    const h = Math.min(el.scrollHeight + 8, maxH);

    let top = y;
    if (y + h + margin > availH) top = y - h; // 下方不够 → 向上（底边对齐光标）
    top = Math.max(margin, Math.min(top, availH - h - margin));

    let left = x; // 横向始终向右
    if (left + w + margin > availW) left = Math.max(margin, availW - w - margin);

    setPos({ left, top, maxH });
  }, [x, y]);

  useLayoutEffect(() => {
    place();
  }, [place]);

  /** 滚动状态 → 上下渐变遮罩（告诉用户"下面还有"） */
  const syncMore = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    setMore({
      up: el.scrollTop > 2,
      down: el.scrollTop + el.clientHeight < el.scrollHeight - 2,
    });
  }, []);

  useEffect(() => {
    syncMore();
  }, [pos, syncMore]);

  /** 键盘：↑↓ 移动、Enter 确认、Esc 关闭（与鼠标操作等价） */
  useEffect(() => {
    const items = () =>
      Array.from(
        ref.current?.querySelectorAll<HTMLElement>(".ctx-item:not(.disabled)") ?? []
      );
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
        return;
      }
      const list = items();
      if (list.length === 0) return;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        const next = e.key === "ArrowDown" ? hl + 1 : hl - 1;
        const i = Math.max(0, Math.min(list.length - 1, next < 0 ? 0 : next));
        setHl(i);
        list.forEach((el, k) => el.classList.toggle("kbd", k === i));
        list[i].scrollIntoView({ block: "nearest" });
      } else if (e.key === "Enter" || e.key === " ") {
        if (hl >= 0 && list[hl]) {
          e.preventDefault();
          list[hl].click();
        }
      }
    };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, [hl, onClose]);

  /** 外部点击 / 外部滚动 / 尺寸变化 → 关闭（菜单自身滚动不关） */
  useEffect(() => {
    const inMenu = (t: EventTarget | null) =>
      !!ref.current && t instanceof Node && ref.current.contains(t);
    const onDown = (e: MouseEvent) => {
      if (!inMenu(e.target)) onClose();
    };
    const onScroll = (e: Event) => {
      if (!inMenu(e.target)) onClose();
    };
    const onResize = () => onClose();
    document.addEventListener("mousedown", onDown, true);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onResize);
    window.addEventListener("blur", onResize);
    return () => {
      document.removeEventListener("mousedown", onDown, true);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", onResize);
      window.removeEventListener("blur", onResize);
    };
  }, [onClose]);

  // 高亮跟随鼠标
  const onMouseOver = (e: React.MouseEvent) => {
    const el = (e.target as HTMLElement).closest(".ctx-item:not(.disabled)");
    if (!el || !ref.current) return;
    const list = Array.from(ref.current.querySelectorAll<HTMLElement>(".ctx-item:not(.disabled)"));
    list.forEach((x) => x.classList.remove("kbd"));
    setHl(list.indexOf(el as HTMLElement));
  };

  return createPortal(
    <div
      ref={ref}
      className={`ctx-menu ctx-portal ${more.up ? "more-up" : ""} ${more.down ? "more-down" : ""}`}
      style={{
        left: pos?.left ?? x,
        top: pos?.top ?? y,
        maxHeight: pos?.maxH,
        visibility: pos ? "visible" : "hidden",
      }}
      onScroll={syncMore}
      onMouseOver={onMouseOver}
      onClick={(e) => e.stopPropagation()}
      role="menu"
    >
      {children}
    </div>,
    document.body
  );
}
