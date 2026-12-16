import { useCallback, useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { fmtBytes } from "./format";
import { listenSafe } from "./listenTauri";

/**
 * 首次启动的模型下载。
 *
 * 安装包不带模型，缺了就自动开始下（清单、续传、校验在后端 runtime/fetch_models.py）。
 * 下载在后端进程里跑，这里只显示：用户可以先进主界面，顶栏下面留一条细的进度。
 */
type Model = { key: string; label: string; required: boolean; installed: boolean; bytes: number; done: number };
type Status = { models: Model[]; running: boolean };
type Progress =
  | { type: "progress"; key: string; done: number; total: number }
  | { type: "done"; key: string }
  | { type: "log"; message: string }
  | { type: "error"; key: string; message: string }
  | { type: "exit"; ok: boolean };

export type ModelSetupState = {
  models: Model[];
  running: boolean;
  error: string;
  /** 字节 / 秒；刚开始还没测出来时为 0 */
  speed: number;
  start: () => void;
  pause: () => void;
};

/** 返回 null = 还没查完，或者需要的模型都已经在了（不用显示任何东西）。 */
export function useModelSetup(onLog: (m: string, k?: "ok" | "err") => void): ModelSetupState | null {
  const [models, setModels] = useState<Model[]>([]);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState("");
  const [speed, setSpeed] = useState(0);
  const mark = useRef({ t: 0, key: "", done: 0 });

  const refresh = useCallback(async () => {
    const s = await invoke<Status>("models_status");
    setModels(s.models.filter((m) => m.required));
    setRunning(s.running);
    return s;
  }, []);

  const start = useCallback(() => {
    setError("");
    setSpeed(0);
    mark.current = { t: 0, key: "", done: 0 };
    setRunning(true);
    invoke("models_download").catch((e) => {
      setRunning(false);
      setError(String(e));
    });
  }, []);

  useEffect(() => {
    const un = listenSafe<Progress>("models://progress", (p) => {
      if (p.type === "progress") {
        setModels((ms) => ms.map((m) => (m.key === p.key ? { ...m, done: p.done } : m)));
        const now = Date.now();
        const k = mark.current;
        if (k.key !== p.key || !k.t) {
          mark.current = { t: now, key: p.key, done: p.done };
        } else if (now - k.t >= 2000) {
          setSpeed(((p.done - k.done) * 1000) / (now - k.t));
          mark.current = { t: now, key: p.key, done: p.done };
        }
      } else if (p.type === "done") {
        setModels((ms) => ms.map((m) => (m.key === p.key ? { ...m, installed: true, done: m.bytes } : m)));
      } else if (p.type === "log") {
        onLog(p.message);
      } else if (p.type === "error") {
        setError(p.message);
        onLog(`模型下载失败：${p.message}`, "err");
      } else {
        setSpeed(0);
        void refresh().catch(() => setRunning(false));
      }
    });
    refresh()
      .then((s) => {
        if (!s.running && s.models.some((m) => m.required && !m.installed)) start();
      })
      .catch((e) => onLog(String(e), "err"));
    return un;
  }, [onLog, refresh, start]);

  if (models.every((m) => m.installed)) return null;
  return {
    models,
    running,
    error,
    speed,
    start,
    pause: () => void invoke("models_cancel").catch((e) => onLog(String(e), "err")),
  };
}

const pct = (done: number, total: number) => (total > 0 ? Math.min(100, (done / total) * 100) : 0);
const sum = (ms: Model[], f: (m: Model) => number) => ms.reduce((a, m) => a + f(m), 0);

function remaining(st: ModelSetupState): string {
  if (st.speed <= 0) return "";
  const min = Math.ceil((sum(st.models, (m) => m.bytes) - sum(st.models, (m) => m.done)) / st.speed / 60);
  const eta = min >= 60 ? `${Math.floor(min / 60)} 小时 ${min % 60} 分` : `${min} 分钟`;
  return ` · ${fmtBytes(st.speed)}/秒 · 大约还要 ${eta}`;
}

/** 整页：首次启动时占住主界面。 */
export function ModelSetupPage({ st, onSkip }: { st: ModelSetupState; onSkip: () => void }) {
  const total = sum(st.models, (m) => m.bytes);
  const done = sum(st.models, (m) => m.done);
  return (
    <div className="setup-wrap">
      <div className="setup-card">
        <div className="setup-title">正在准备语音和翻译模型</div>
        <div className="setup-sub">
          录音转文字和翻译都在你自己的电脑上完成，需要先下载一次模型，共 {fmtBytes(total)}。以后不用再下，断网也能用。
        </div>

        <div className="progress-bar">
          <div className="progress-fill" style={{ width: `${pct(done, total)}%` }} />
        </div>
        <div className="progress-text">
          {fmtBytes(done)} / {fmtBytes(total)}
          {st.running ? remaining(st) : " · 已暂停"}
        </div>

        <div className="setup-list">
          {st.models.map((m) => (
            <div className="setup-item" key={m.key}>
              <span>{m.label}</span>
              <span className="setup-dim">
                {m.installed ? "完成" : `${pct(m.done, m.bytes).toFixed(0)}% · ${fmtBytes(m.bytes)}`}
              </span>
            </div>
          ))}
        </div>

        {st.error && !st.running && <div className="warn-box">下载没有完成：{st.error}</div>}

        <div className="setup-actions">
          <button className="ghost" onClick={onSkip}>
            先进去看看
          </button>
          {st.running ? (
            <button className="ghost" onClick={st.pause}>
              暂停
            </button>
          ) : (
            <button onClick={st.start}>继续下载</button>
          )}
        </div>
      </div>
    </div>
  );
}

/** 细条：用户先进了主界面时，留在顶栏下面。 */
export function ModelSetupStrip({ st, onOpen }: { st: ModelSetupState; onOpen: () => void }) {
  const p = pct(sum(st.models, (m) => m.done), sum(st.models, (m) => m.bytes));
  return (
    <div className="setup-strip">
      <span>
        {st.running
          ? `正在下载语音和翻译模型 ${p.toFixed(0)}%，下完才能转写和翻译`
          : `语音和翻译模型还没下完（${p.toFixed(0)}%），暂时不能转写和翻译`}
      </span>
      <button className="small ghost" onClick={st.running ? onOpen : st.start}>
        {st.running ? "查看" : "继续下载"}
      </button>
    </div>
  );
}
