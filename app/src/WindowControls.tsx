import { useEffect, useState } from "react";
import { getCurrentWindow } from "@tauri-apps/api/window";

/**
 * 自绘窗口按钮（最小化 / 最大化·还原 / 关闭）—— 用户 2026-10-15：
 * 「app 最上方那条状态栏（带关闭等等的那一条）保留原状感觉太突兀了，把它美化成 app 的样子」。
 *
 * 系统标题栏已在 tauri.conf.json 里关掉（decorations: false），拖动由顶栏上的
 * `data-tauri-drag-region` 负责（双击顶栏 = 最大化/还原，Tauri 自带）。
 */
export default function WindowControls() {
  const [max, setMax] = useState(false);

  useEffect(() => {
    let dead = false;
    let un: (() => void) | undefined;
    const w = (() => {
      try {
        return getCurrentWindow();
      } catch {
        return null; // 浏览器预览（无 Tauri）
      }
    })();
    if (!w) return;
    const sync = () => void w.isMaximized().then((m) => !dead && setMax(m)).catch(() => {});
    sync();
    w.onResized(sync)
      .then((f) => (dead ? f() : (un = f)))
      .catch(() => {});
    return () => {
      dead = true;
      un?.();
    };
  }, []);

  const act = (fn: (w: ReturnType<typeof getCurrentWindow>) => Promise<void>) => () => {
    try {
      void fn(getCurrentWindow()).catch(() => {});
    } catch {
      /* 浏览器预览 */
    }
  };

  return (
    <div className="win-ctrl" role="group" aria-label="窗口">
      <button type="button" className="win-btn" title="最小化" aria-label="最小化" onClick={act((w) => w.minimize())}>
        <svg viewBox="0 0 12 12" aria-hidden="true"><path d="M2 6.5h8" /></svg>
      </button>
      <button
        type="button"
        className="win-btn"
        title={max ? "还原" : "最大化"}
        aria-label={max ? "还原" : "最大化"}
        onClick={act((w) => w.toggleMaximize())}
      >
        {max ? (
          <svg viewBox="0 0 12 12" aria-hidden="true">
            <rect x="2" y="3.6" width="6.4" height="6.4" rx="1.4" />
            <path d="M4.2 3.6V3a1.2 1.2 0 0 1 1.2-1.2H9a1.2 1.2 0 0 1 1.2 1.2v3.6A1.2 1.2 0 0 1 9 7.8h-.6" />
          </svg>
        ) : (
          <svg viewBox="0 0 12 12" aria-hidden="true"><rect x="2.2" y="2.2" width="7.6" height="7.6" rx="1.6" /></svg>
        )}
      </button>
      <button type="button" className="win-btn close" title="关闭" aria-label="关闭" onClick={act((w) => w.close())}>
        <svg viewBox="0 0 12 12" aria-hidden="true"><path d="M3 3l6 6M9 3l-6 6" /></svg>
      </button>
    </div>
  );
}
