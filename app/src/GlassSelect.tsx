import {
  Children,
  Fragment,
  isValidElement,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type KeyboardEvent,
  type ReactElement,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";

/**
 * 玻璃下拉框（用户 2026-10-14：「app 里面这个可以展开的选项栏……这样看着太丑陋了」）。
 *
 * 原生 `<select>` 展开后的列表是 Windows 系统画的（直角、灰色高亮条），CSS 管不到，
 * 和液态玻璃界面摆在一起很突兀。这里换成自绘的弹层：玻璃面板 + 圆角 + 选中打勾。
 *
 * **用法与原生 `<select>` 一致**（替换时只改标签名）：
 *   <GlassSelect className="settings-input" value={v} onChange={(e) => set(e.target.value)} disabled={…}>
 *     <option value="a">A</option> …
 *   </GlassSelect>
 * `onChange` 收到的是 `{ target: { value } }`，现有写法 `e.target.value` 不用改。
 *
 * 键盘：空格 / 回车 / ↓ 展开；↑↓ 移动；回车选中；Esc 关闭；按字母跳到对应项（同原生）。
 * 弹层挂到 body（portal）：面板是 overflow:hidden 的圆角容器，挂在里面会被裁掉。
 */

interface Opt {
  value: string;
  label: ReactNode;
  text: string;
  disabled: boolean;
  title?: string;
}

interface Props {
  value: string | number;
  onChange?: (e: { target: { value: string } }) => void;
  children?: ReactNode;
  className?: string;
  style?: CSSProperties;
  disabled?: boolean;
  title?: string;
}

const textOf = (n: ReactNode): string => {
  if (n == null || typeof n === "boolean") return "";
  if (typeof n === "string" || typeof n === "number") return String(n);
  if (Array.isArray(n)) return n.map(textOf).join("");
  if (isValidElement(n)) return textOf((n.props as { children?: ReactNode }).children);
  return "";
};

/** 把 <option> 子元素（含数组、片段、条件渲染的 false）摊平成选项表 */
function collect(children: ReactNode, out: Opt[] = []): Opt[] {
  Children.forEach(children, (c) => {
    if (!isValidElement(c)) return;
    const el = c as ReactElement<{ children?: ReactNode; value?: string | number; disabled?: boolean; title?: string }>;
    if (el.type === Fragment) {
      collect(el.props.children, out);
      return;
    }
    if (el.type === "option") {
      const text = textOf(el.props.children);
      out.push({
        value: el.props.value != null ? String(el.props.value) : text,
        label: el.props.children,
        text,
        disabled: !!el.props.disabled,
        title: el.props.title,
      });
    }
  });
  return out;
}

export default function GlassSelect({ value, onChange, children, className, style, disabled, title }: Props) {
  const opts = collect(children);
  const cur = String(value ?? "");
  const selIdx = opts.findIndex((o) => o.value === cur);
  const [open, setOpen] = useState(false);
  const [hi, setHi] = useState(-1);
  const [pos, setPos] = useState<{ left: number; top: number; width: number; maxH: number; up: boolean } | null>(null);
  const btnRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const typed = useRef({ s: "", t: 0 });
  const listId = useId();

  const place = useCallback(() => {
    const b = btnRef.current?.getBoundingClientRect();
    if (!b) return;
    const below = window.innerHeight - b.bottom - 12;
    const above = b.top - 12;
    const want = Math.min(300, opts.length * 34 + 12);
    const up = below < want && above > below;
    setPos({
      left: Math.min(b.left, window.innerWidth - Math.max(b.width, 160) - 8),
      top: up ? b.top - 6 : b.bottom + 6,
      width: b.width,
      maxH: Math.max(120, Math.min(300, up ? above : below)),
      up,
    });
  }, [opts.length]);

  const openList = () => {
    if (disabled || opts.length === 0) return;
    place();
    setHi(selIdx >= 0 ? selIdx : opts.findIndex((o) => !o.disabled));
    setOpen(true);
  };
  const close = (refocus = true) => {
    setOpen(false);
    if (refocus) btnRef.current?.focus();
  };
  const pick = (i: number) => {
    const o = opts[i];
    if (!o || o.disabled) return;
    close();
    if (o.value !== cur) onChange?.({ target: { value: o.value } });
  };

  // 开着时：点外面 / 滚动 → 关（和原生一致，避免弹层飘在错位的地方）；改窗口大小 → 跟着重新定位
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      const t = e.target as Node;
      if (btnRef.current?.contains(t) || listRef.current?.contains(t)) return;
      close(false);
    };
    const onScroll = (e: Event) => {
      if (listRef.current?.contains(e.target as Node)) return;
      close(false);
    };
    const onResize = () => place();
    document.addEventListener("mousedown", onDown, true);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onResize);
    return () => {
      document.removeEventListener("mousedown", onDown, true);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", onResize);
    };
  }, [open, place]);

  // 高亮项保持在可视区内
  useLayoutEffect(() => {
    if (!open || hi < 0) return;
    // 只滚弹层自己（scrollIntoView 会连带滚外层容器，触发上面的"滚动即关闭"）
    const list = listRef.current;
    const el = list?.querySelector<HTMLElement>(`[data-i="${hi}"]`);
    if (!list || !el) return;
    if (el.offsetTop < list.scrollTop) list.scrollTop = el.offsetTop - 5;
    else if (el.offsetTop + el.offsetHeight > list.scrollTop + list.clientHeight)
      list.scrollTop = el.offsetTop + el.offsetHeight - list.clientHeight + 5;
  }, [open, hi]);

  const step = (from: number, dir: 1 | -1) => {
    for (let k = 1; k <= opts.length; k++) {
      const i = (from + dir * k + opts.length) % opts.length;
      if (!opts[i].disabled) return i;
    }
    return from;
  };

  const onKey = (e: KeyboardEvent) => {
    if (disabled) return;
    const k = e.key;
    if (!open) {
      if (k === "ArrowDown" || k === "ArrowUp" || k === "Enter" || k === " ") {
        e.preventDefault();
        openList();
      }
      return;
    }
    if (k === "Escape" || k === "Tab") {
      if (k === "Escape") e.preventDefault();
      close(k === "Escape");
    } else if (k === "ArrowDown") {
      e.preventDefault();
      setHi((h) => step(h < 0 ? -1 : h, 1));
    } else if (k === "ArrowUp") {
      e.preventDefault();
      setHi((h) => step(h < 0 ? 0 : h, -1));
    } else if (k === "Home" || k === "End") {
      e.preventDefault();
      setHi(k === "Home" ? step(-1, 1) : step(0, -1));
    } else if (k === "Enter" || k === " ") {
      e.preventDefault();
      pick(hi);
    } else if (k.length === 1) {
      // 按字母跳转（1 秒内连续输入算一个前缀）
      const now = Date.now();
      typed.current = { s: (now - typed.current.t < 1000 ? typed.current.s : "") + k.toLowerCase(), t: now };
      const i = opts.findIndex((o) => !o.disabled && o.text.toLowerCase().startsWith(typed.current.s));
      if (i >= 0) setHi(i);
    }
  };

  // 值对不上任何选项时，原生 <select> 显示第一项 —— 保持一致
  const label = selIdx >= 0 ? opts[selIdx].label : opts[0]?.label ?? "";

  return (
    <>
      <button
        ref={btnRef}
        type="button"
        className={`gsel ${className ?? ""} ${open ? "open" : ""}`}
        style={style}
        disabled={disabled}
        title={title}
        role="combobox"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        onClick={() => (open ? close() : openList())}
        onKeyDown={onKey}
      >
        <span className="gsel-label">{label}</span>
        <span className="gsel-caret" aria-hidden="true" />
      </button>
      {open &&
        pos &&
        createPortal(
          <div
            ref={listRef}
            id={listId}
            role="listbox"
            className={`gsel-pop ${pos.up ? "up" : ""}`}
            style={{
              left: pos.left,
              top: pos.top,
              minWidth: pos.width,
              maxHeight: pos.maxH,
              transform: pos.up ? "translateY(-100%)" : undefined,
            }}
          >
            {opts.map((o, i) => (
              <div
                key={`${o.value}-${i}`}
                data-i={i}
                role="option"
                aria-selected={i === selIdx}
                aria-disabled={o.disabled || undefined}
                title={o.title}
                className={`gsel-opt ${i === selIdx ? "sel" : ""} ${i === hi ? "hi" : ""} ${o.disabled ? "dis" : ""}`}
                onMouseEnter={() => !o.disabled && setHi(i)}
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => pick(i)}
              >
                <span className="gsel-check" aria-hidden="true">
                  {i === selIdx ? "✓" : ""}
                </span>
                <span className="gsel-text">{o.label}</span>
              </div>
            ))}
          </div>,
          document.body
        )}
    </>
  );
}
