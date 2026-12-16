import { useCallback, useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { AI_PRESETS, presetById } from "./aiPresets";
import GlassSelect from "./GlassSelect";
import Icon from "./Icon";

interface AudioDevice {
  index: number;
  name: string;
  hostapi?: string;
  channels: number;
  default_samplerate: number;
}

interface Settings {
  recordHotkeyEnabled: boolean;
  recordHotkey: string;
  defaultHotkey: string;
  autostartEnabled: boolean;
  recordSaveDir: string;
  aiEnabled: boolean;
  /** 课程词表 / 用户词典（用户 2026-10-03 第四件事）：AI 分析时的"正确写法"权威来源 */
  aiDict?: string;
  aiKeyConfigured: boolean;
  aiKeyTail: string;
  aiBaseUrl: string;
  aiModel: string;
  aiProvider: string;
  aiAutoChapters: boolean;
  /** 思考档位：auto / low / high / max / off（用户 2026-09 要求可自选） */
  aiThinking: string;
  defaultAiThinking: string;
  /** 可选档位清单（含每个档位的一句说明） */
  thinkingLevels: { value: string; label: string; hint: string }[];
  defaultAiBaseUrl: string;
  defaultAiModel: string;
  defaultAiProvider: string;
  /** 麦克风软件增益（1/2/4/8），解决"麦克风太小声" */
  micGain: number;
  /** 实时字幕频率档（用户 2026-10-04）：eco / balanced / fast / accurate */
  livePace?: string;
  defaultLivePace?: string;
  livePaces?: { value: string; step: number; turbo: boolean; hint: string }[];
  /** 实时字幕模型（tiny/base/small/turbo） */
  liveModel: string;
  defaultLiveModel: string;
  /** 翻译模型：nllb（CC-BY-NC，禁商用）/ m2m100（MIT，可商用） */
  mtModel: string;
  defaultMtModel: string;
  /** 可用的翻译模型清单（由后端给） */
  mtModels?: string[];
  /** 语音识别语言：auto 或语言码（影响识别准确率最大的一个设置） */
  asrLang: string;
  /** 第二语言（可选）：语言课两种语言混着讲时用 */
  asrLang2: string;
  /** 转写后自动翻译（**默认开**：这是本项目唯一默认开启的开关） */
  autoTranslate: boolean;
  /** 目标语言（NLLB 短码，如 zh / en / ja） */
  targetLang: string;
  // 注：后端快照里还有 defaultAsrLang / defaultAsrLang2 / defaultTargetLang，
  // 但界面一处都没读（下拉的默认项是写死的 "auto"/"none"）。按"不留没用字段"的原则
  // 从类型里去掉 —— 后端继续发这几个字段是无害的，需要时再加回来即可。
  /** 可选目标语言清单（后端与 NLLB 映射一一对应） */
  targetLangs: { code: string; label: string }[];
  theme?: string;
}

interface Props {
  onLog: (msg: string, kind?: "err" | "ok") => void;
  /** 当前选中的麦克风（与录音共用同一份状态） */
  device: number | "";
  onDeviceChange: (idx: number | "") => void;
  /** 是否正在录音（录音中禁止切换设备） */
  recording: boolean;
}

/**
 * 设置页（设置项已定稿）。
 *
 * 本期实现：
 *   1. 麦克风选择（录音中禁止切换）
 *   2. 录音快捷键 —— 开关，**默认关闭**，状态持久化
 *   3. 录音保存路径 —— 可在程序内直接改
 *   4. 开机自启 —— 开关，**默认关闭**，状态持久化
 *
 * 明确不做：音频格式与采样率（已按用户决定取消该项）、文件命名规则（保持现状）。
 * 仅占位：降噪 / 回音消除（开关故意不可交互，等方案确认）。
 */
/** 设置分类（左侧导航）。每个 settings-section 用 data-pane 归属到其中一类。 */
const CATS = [
  { id: "mic", label: "麦克风", icon: "mic" },
  { id: "rec", label: "录音", icon: "rec" },
  { id: "lang", label: "转写与翻译", icon: "globe" },
  { id: "ai", label: "AI 分析", icon: "chat" },
  { id: "startup", label: "启动", icon: "power" },
  { id: "look", label: "外观", icon: "palette" },
  { id: "audio", label: "音频处理", icon: "eq" },
] as const;

/** 把外观设置写到 <html> 上（tokens.css 和各区域样式按 data-theme 切换）
 *  theme: system | light | dark  →  data-theme=light|dark（system 由系统偏好决定）
 *  2026-12-04 换装：「特效强度」（流畅 / 真玻璃）随玻璃一起删了。后端仍可能存着 fx 值，这里不再读；
 *  顺手把旧版本留在 <html> 上的 data-fx 清掉（样式表里已没有任何规则看它）。
 */
export function applyLook(theme?: string) {
  const html = document.documentElement;
  const pref = window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
  const t = theme === "light" || theme === "dark" ? theme : pref;
  html.dataset.theme = t;
  delete html.dataset.fx;
}


export default function SettingsView({ onLog, device, onDeviceChange, recording }: Props) {
  const [devices, setDevices] = useState<AudioDevice[]>([]);
  const [st, setSt] = useState<Settings | null>(null);
  const [busy, setBusy] = useState(false);

  const loadDevices = useCallback(async () => {
    try {
      const res = await invoke<{ devices: AudioDevice[]; default_index: number | null }>(
        "record_devices"
      );
      const list = res.devices ?? [];
      setDevices(list);
      if (device === "" && list.length > 0) {
        onDeviceChange(res.default_index != null ? res.default_index : list[0].index);
      }
    } catch (e) {
      onLog(`读取麦克风列表失败：${e}`, "err");
    }
  }, [onLog, device, onDeviceChange]);

  const loadSettings = useCallback(async () => {
    try {
      setSt(await invoke<Settings>("get_settings"));
    } catch (e) {
      onLog(`读取设置失败：${e}`, "err");
    }
  }, [onLog]);

  useEffect(() => {
    loadDevices();
    loadSettings();
    // 只在挂载时加载
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  /** 改一个设置项：后端会立刻生效并返回最新快照 */
  const change = async (key: string, value: string, okMsg: string) => {
    setBusy(true);
    try {
      const next = await invoke<Settings>("set_setting", { key, value });
      setSt(next);
      onLog(okMsg, "ok");
    } catch (e) {
      onLog(`设置失败：${e}`, "err");
      // 失败就回读真实状态，避免开关显示与后端不一致
      await loadSettings();
    } finally {
      setBusy(false);
    }
  };

  const toggleHotkey = (on: boolean) =>
    change(
      "recordHotkeyEnabled",
      on ? "true" : "false",
      on ? `录音快捷键已开启（${st?.recordHotkey ?? ""}）` : "录音快捷键已关闭"
    );

  /**
   * 改「主题」：和别的设置不一样 —— 改完还要应用到 `<html>`，
   * 所以不能直接复用 change()。这里显式写库 → 读回快照 → applyLook，
   * 失败走 change 同样的路径（记日志 + 回读真实状态），不会留下未处理的拒绝。
   */
  const changeLook = async (key: "theme", value: string, okMsg: string) => {
    setBusy(true);
    try {
      const next = await invoke<Settings>("set_setting", { key, value });
      setSt(next);
      applyLook(next.theme);
      onLog(okMsg, "ok");
    } catch (e) {
      onLog(`设置失败：${e}`, "err");
      await loadSettings();
    } finally {
      setBusy(false);
    }
  };

  const toggleAutostart = (on: boolean) =>
    change("autostartEnabled", on ? "true" : "false", on ? "已开启开机自启" : "已关闭开机自启");

  const pickSaveDir = async () => {
    setBusy(true);
    try {
      const picked = await invoke<string>("pick_directory", { title: "选择录音保存目录" });
      if (!picked) {
        onLog("未选择目录", "ok");
        return;
      }
      const next = await invoke<Settings>("set_setting", {
        key: "recordSaveDir",
        value: picked,
      });
      setSt(next);
      onLog(`录音将保存到：${picked}`, "ok");
    } catch (e) {
      onLog(`设置保存路径失败：${e}`, "err");
    } finally {
      setBusy(false);
    }
  };

  const openSaveDir = async () => {
    try {
      await invoke("open_record_save_dir");
    } catch (e) {
      onLog(`打开目录失败：${e}`, "err");
    }
  };

  const hotkeyOn = st?.recordHotkeyEnabled === true;
  const autostartOn = st?.autostartEnabled === true;
  const aiOn = st?.aiEnabled === true;
  const autoTranslateOn = st?.autoTranslate !== false; // 默认开
  const langLabel = (code: string) =>
    st?.targetLangs?.find((l) => l.code === code)?.label ?? code;
  /** 实时字幕的两个下拉：内部值（eco / small …）→ 给用户看的名字（2026-10-20：界面不出现参数和模型名） */
  const paceLabel = (v: string) =>
    ({ eco: "省电", balanced: "均衡（推荐）", fast: "最快", accurate: "最准（字幕晚几秒）" } as Record<string, string>)[v] ?? v;
  const liveModelLabel = (v: string) =>
    ({ small: "标准", medium: "更准（电脑要好一些）", turbo: "最准（电脑要很好）" } as Record<string, string>)[v] ?? v;
  /** 思考档位的名字也用后端给的 label（设置页下拉同一份） */
  const thinkingLabel = (v: string) => st?.thinkingLevels?.find((l) => l.value === v)?.label ?? v;

  /**
   * 当前思考档位的说明文字。
   *
   * 为什么要显示它：档位是个"省钱的旋钮"，但代价是质量 —— 用户按下之前
   * 必须能看见代价（尤其是"关闭思考"会让章节时间戳出错这条实测结论）。
   * 说明文字来自后端（settings::thinking_hint），前后端只有一份文案。
   */
  const thinkingHint =
    st?.thinkingLevels?.find((l) => l.value === (st?.aiThinking ?? st?.defaultAiThinking))
      ?.hint ?? "";

  /** AI Key / base url / 模型：本地编辑，失焦或点保存时提交 */
  const [keyDraft, setKeyDraft] = useState("");
  const [baseDraft, setBaseDraft] = useState("");
  const [modelDraft, setModelDraft] = useState("");
  const [testing, setTesting] = useState(false);

  /** 当前选中的设置分类（默认第一个；不记忆上次停留，用户未要求） */
  const [cat, setCat] = useState<string>(CATS[0].id);
  /** 从服务商 `GET /models` 拉回来的真实模型名（可能与内置清单不同） */
  const [fetchedModels, setFetchedModels] = useState<string[]>([]);
  const [fetchingModels, setFetchingModels] = useState(false);

  useEffect(() => {
    if (!st) return;
    setBaseDraft(st.aiBaseUrl);
    setModelDraft(st.aiModel);
  }, [st?.aiBaseUrl, st?.aiModel, st]);

  /**
   * 界面自检：把**当前分类下每个设置行**的几何与取值报给后端（`[layout]` 进日志）。
   *
   * 为什么需要（2026-09）：截图验证在本机不可靠（合成滚轮事件到不了 WebView2，
   * 设置页下半部分根本截不到），而"这一行到底渲染出来没有"是**页面自己量得准** ——
   * getBoundingClientRect 不看滚动位置，所以哪怕这一行在可视区下面也有真实宽高。
   * 于是改成报数据：分类名 + 行数 + 每行的标签/宽高/右边界/控件当前值/是否禁用。
   * 这样"设置项看不见、按钮点不动（disabled）"这类问题一读日志就知道，
   * 不需要截图，也不会因为窗口大小或滚动位置而漏看。
   */
  useEffect(() => {
    const section = document.querySelector(`.settings-section[data-pane="${cat}"]`);
    if (!section) return;
    const rows = Array.from(section.querySelectorAll(".settings-row")).map((el) => {
      const r = (el as HTMLElement).getBoundingClientRect();
      const label = (el.querySelector(".settings-label")?.textContent ?? "").trim().slice(0, 12);
      const ctrl = el.querySelector(
        ".settings-control select, .settings-control input, .settings-control button"
      ) as HTMLInputElement | HTMLSelectElement | HTMLButtonElement | null;
      const value = ctrl && "value" in ctrl ? ctrl.value : "";
      return (
        `${label}[w=${Math.round(r.width)} h=${Math.round(r.height)} ` +
        `right=${Math.round(r.right)} disabled=${ctrl ? ctrl.disabled : "n/a"} value=${value}]`
      );
    });
    // 自检上报失败不该变成"未处理的 Promise 拒绝"（报告失败无所谓，噪声很烦）
    void invoke("report_layout", {
      line: `settings-pane=${cat} rows=${rows.length} :: ${rows.join(" ")}`,
    }).catch(() => undefined);
  }, [cat, st]);

  /** 选中的服务商预设（未知 id 一律当自定义处理，避免下拉框空白） */
  const provider = st?.aiProvider || st?.defaultAiProvider || "deepseek";

  /** 在浏览器打开 DeepSeek 开放平台（网址写死在后端，前端不传网址） */
  const openDeepseek = useCallback(() => {
    invoke<string>("open_deepseek_platform")
      .then((m) => onLog(m, "ok"))
      .catch((e) => onLog(`打开 DeepSeek 开放平台失败：${e}`, "err"));
  }, [onLog]);
  const preset = presetById(provider) ?? presetById("custom")!;
  /** 下拉里可选的模型：拉取结果优先，其次内置清单 */
  const modelOptions = (() => {
    const all = [...fetchedModels, ...preset.models];
    const uniq = Array.from(new Set(all.filter(Boolean)));
    if (modelDraft && !uniq.includes(modelDraft)) uniq.unshift(modelDraft);
    return uniq;
  })();

  /** 课程词表的草稿（与后端保存值分开，便于显示"有未保存的改动"） */
  const [dictDraft, setDictDraft] = useState("");
  useEffect(() => {
    // 后端设置回来时同步草稿；正在输入时不覆盖（只在没有未保存改动时同步）
    if (st && dictDraft === "") setDictDraft(st.aiDict ?? "");
  }, [st, dictDraft]);
  const saveDict = async () => {
    if (!st || dictDraft === (st.aiDict ?? "")) return;
    await change("aiDict", dictDraft, `课程词表已保存（${dictDraft.trim() ? dictDraft.trim().split("\n").length + " 条" : "已清空"}）`);
  };
  const saveAiKey = async () => {
    if (!keyDraft.trim()) return;
    await change("aiApiKey", keyDraft.trim(), "API Key 已保存");
    setKeyDraft("");
  };

  const saveAiField = async (key: "aiBaseUrl" | "aiModel", value: string, label: string) => {
    const cur = key === "aiBaseUrl" ? st?.aiBaseUrl : st?.aiModel;
    if (value.trim() === (cur ?? "")) return;
    await change(key, value.trim(), `${label} 已更新`);
  };

  /**
   * 切换服务商：地址与模型名一起落到设置里，**不要求用户手填**。
   * 顺手清掉上一个服务商拉回来的模型列表（它不是这个服务商的）。
   */
  const pickProvider = async (id: string) => {
    const p = presetById(id);
    if (!p) return;
    setFetchedModels([]);
    setBusy(true);
    try {
      await invoke<Settings>("set_setting", { key: "aiProvider", value: p.id });
      if (p.baseUrl) {
        await invoke<Settings>("set_setting", { key: "aiBaseUrl", value: p.baseUrl });
      }
      // 模型名只在"当前这个不在新服务商的清单里"时才改，避免覆盖用户手填的值
      const keep = p.models.includes(modelDraft) || (p.id === "custom" && modelDraft.trim());
      if (!keep && p.models.length > 0) {
        const next = await invoke<Settings>("set_setting", {
          key: "aiModel",
          value: p.models[0],
        });
        setSt(next);
        setModelDraft(next.aiModel);
      } else {
        const snap = await invoke<Settings>("get_settings");
        setSt(snap);
      }
      onLog(`AI 服务商已切换为「${p.name}」`, "ok");
      await loadSettings();
    } catch (e) {
      onLog(`切换服务商失败：${e}`, "err");
      await loadSettings();
    } finally {
      setBusy(false);
    }
  };

  /** 问服务商要真实可用的模型名（内置清单会过时） */
  const fetchModels = async () => {
    setFetchingModels(true);
    try {
      const ids = await invoke<string[]>("list_ai_models");
      setFetchedModels(ids);
      onLog(`已获取 ${ids.length} 个可用模型（下拉框可直选）`, "ok");
    } catch (e) {
      onLog(`获取模型列表失败：${e}`, "err");
    } finally {
      setFetchingModels(false);
    }
  };

  const testAi = async () => {
    setTesting(true);
    try {
      const res = await invoke<{ model: string; elapsedMs: number; reply: string }>(
        "test_ai_config"
      );
      onLog(`AI 连接正常：${res.model}，${res.elapsedMs}ms`, "ok");
    } catch (e) {
      onLog(`AI 连接失败：${e}`, "err");
    } finally {
      setTesting(false);
    }
  };

  return (
    <div className="settings-view">
      <h2 className="settings-title">设置</h2>
      <div className="settings-sub">
        改动会自动保存，重启后依然有效。
      </div>

      {/* 左右分栏（用户 2026-09 要求）：左侧分类导航 + 右侧设置内容。
          分类清单就是下面这份，必须覆盖全部设置项（每个 settings-section 用 data-pane 归属）：
            · 麦克风 → data-pane="mic"
            · 录音 → data-pane="rec"
            · 转写与翻译 → data-pane="lang"
            · AI 分析 → data-pane="ai"
            · 启动 → data-pane="startup"
            · 音频处理 → data-pane="audio"
          窄窗口（<1000px）时左侧栏降级为顶部横向可滚动分类条（见 settings.css）。 */}
      <div className="settings-split" data-cat={cat}>
        <nav className="settings-nav" aria-label="设置分类">
          {CATS.map((c) => (
            <button
              key={c.id}
              className={`nav-item ${cat === c.id ? "on" : ""}`}
              onClick={() => setCat(c.id)}
              aria-current={cat === c.id ? "page" : undefined}
            >
              <Icon name={c.icon} />
              {c.label}
            </button>
          ))}
          {/* 2026-10-24 用户：设置里要有打开图文使用说明的入口。它不是分类（不切右栏），点了直接用浏览器打开 */}
          <button
            className="nav-item nav-guide"
            onClick={() =>
              void invoke<string>("open_user_guide")
                .then((m) => onLog(m, "ok"))
                .catch((e) => onLog(`打开使用说明失败：${e}`, "err"))
            }
            title="用浏览器打开图文使用说明（安装、录音、AI Key 申请、常见问题）"
          >
            <Icon name="book" />
            使用说明 ↗
          </button>
        </nav>
        <div className="settings-body">

      {/* ---------------- 麦克风 ---------------- */}
      <div className="settings-section" data-pane="mic">
        <h3>麦克风</h3>

        <div className="settings-row">
          <div className="settings-label">麦克风</div>
          <div className="settings-value">
            {/* 设备是**动态枚举**出来的（后端 sounddevice 查全部输入设备，按名字去重、
                丢掉"声音映射器"之类的重定向项），不写死任何机型 ——
                笔记本内置麦 / USB 麦 / 蓝牙耳机插上就能选到。
                用户 2026-10-01 要求做成下拉框；这里顺带留一个「刷新」，
                因为插上新设备后列表需要重新枚举。 */}
            <GlassSelect
              className="settings-input"
              style={{ width: "min(420px, 100%)" }}
              value={devices.some((d) => d.index === device) ? String(device ?? "") : ""}
              onChange={(e) => {
                const idx = Number(e.target.value);
                if (recording) {
                  onLog("录音进行中，无法切换麦克风。请先结束本次录音。", "err");
                  return;
                }
                const d = devices.find((x) => x.index === idx);
                onDeviceChange(idx);
                onLog(`麦克风已切换为「${d?.name ?? idx}」，下次录音立即生效`, "ok");
              }}
              disabled={recording || devices.length === 0}
              title={recording ? "录音中不可切换" : "下一轮录音生效"}
            >
              {devices.length === 0 && <option value="">（没有找到麦克风）</option>}
              {/* 2026-10-20 用户：采样率 / 声道这类参数对普通用户没用，只显示设备名 */}
              {devices.map((d) => (
                <option key={d.index} value={String(d.index)}>
                  {d.name}
                </option>
              ))}
            </GlassSelect>
          </div>
          <div className="settings-control">
            {/* 两个按钮**必须在同一行居中**（用户 2026-10-05 报：单独加 marginLeft 会被
                .settings-control 的规则挤到下一行，看起来像排版坏了）。
               所以包一个 inline-flex + gap 的容器。 */}
            <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <button
                className="ghost small"
                onClick={() => void loadDevices()}
                title="插上新的麦克风或耳机后点一下"
              >
                刷新
              </button>
              {/* 蓝牙耳机麦克风只能由 Windows 切到「免提」才有（实测程序无法强制切换）：这里把用户要走的那几层菜单变成一次点击。 */}
              <button
                className="ghost small"
                onClick={async () => {
                  try {
                    const msg = await invoke<string>("open_sound_settings");
                    onLog(msg, "ok");
                  } catch (e) {
                    onLog(`打开声音设置失败：${e}`, "err");
                  }
                }}
                title="打开 Windows 声音设置，把输入设备选成你的耳机"
              >
                耳机麦克风？
              </button>
            </span>
          </div>
        </div>

        {/* 2026-10-20 用户：设置说明只留对普通用户有用的话（采样率 / 接口 / 去重原理这些都删了） */}
        {recording && (
          <div className="settings-note" style={{ color: "var(--warn)" }}>
            正在录音，结束后才能换麦克风。
          </div>
        )}

        <div className="settings-note">插上新的麦克风或耳机后，点「刷新」就能在列表里选到。</div>

        {/* 用户 2026-10-03 报"检测不到我耳机的麦克风"：蓝牙耳麦在系统里只有「免提」通路，
            而耳机平时停在「音乐(A2DP)」模式 —— 那个模式下列表里能看到它、但打开会失败。
            这里把"怎么让它出现/可用"写在界面上，用户不用来问。 */}
        <div className="settings-note">
          <b>用蓝牙耳机录音？</b>耳机平时处在「听音乐」模式，这时它的麦克风用不了。
          点「耳机麦克风？」打开 Windows 声音设置，把输入设备选成你的耳机，再回来点「刷新」。
        </div>
      </div>

      {/* ---------------- 录音 ---------------- */}
      <div className="settings-section" data-pane="rec">
        <h3>录音</h3>

        <div className="settings-row">
          <div className="settings-label">录音快捷键</div>
          <div className="settings-value">
            开启后，按 {st?.recordHotkey ?? st?.defaultHotkey ?? "Ctrl+Alt+R"} 就能开始或结束录音，
            程序在后台时也有效。
          </div>
          <div className="settings-control">
            <label className="settings-switch">
              <input
                type="checkbox"
                checked={hotkeyOn}
                disabled={busy || st === null}
                onChange={(e) => toggleHotkey(e.target.checked)}
              />
              {hotkeyOn ? "已开启" : "已关闭"}
            </label>
          </div>
        </div>

        <div className="settings-row">
          <div className="settings-label">录音保存位置</div>
          <div className="settings-value" title={st?.recordSaveDir || ""}>
            {st?.recordSaveDir ? st.recordSaveDir : "默认位置（点「打开」可以看到）"}
          </div>
          <div className="settings-control" style={{ display: "flex", gap: 8 }}>
            <button className="ghost small" onClick={openSaveDir} disabled={busy}>
              打开
            </button>
            <button className="small" onClick={pickSaveDir} disabled={busy}>
              更改
            </button>
          </div>
        </div>

        <div className="settings-note">换位置后，已有的录音会一起搬过去。</div>

        {/* 「录音提示」整块已按用户要求删除（2026-10-01）：消息通知是默认行为，
            不需要占一行 + 一段说明。 */}

        <div className="settings-row">
          <div className="settings-label">麦克风音量</div>
          <div className="settings-value">录到的声音太小、字幕识别不出来时，调大一档试试。</div>
          <div className="settings-control">
            <GlassSelect
              className="settings-input"
              style={{ width: 120 }}
              value={String(st?.micGain ?? 1)}
              onChange={(e) => change("micGain", e.target.value, `麦克风音量已设为 ${e.target.value} 倍`)}
              disabled={busy || st === null || recording}
              title={recording ? "录音中不能改，结束后再调" : "下次录音生效"}
            >
              {["1", "2", "4", "8"].map((g) => (
                <option key={g} value={g}>
                  {g === "1" ? "原始音量" : `放大 ${g} 倍`}
                </option>
              ))}
            </GlassSelect>
          </div>
        </div>

        <div className="settings-row">
          <div className="settings-label">课程语言</div>
          <div className="settings-value">
            选上老师讲课用的语言，字幕会准很多。这是影响准确度最大的一项，知道语言就别选「自动」。
          </div>
          <div className="settings-control">
            <GlassSelect
              className="settings-input"
              style={{ width: 150 }}
              value={st?.asrLang ?? "auto"}
              onChange={(e) =>
                change(
                  "asrLang",
                  e.target.value,
                  e.target.value === "auto"
                    ? "课程语言已设为自动识别"
                    : `课程语言已设为${langLabel(e.target.value)}`
                )
              }
              disabled={busy || st === null}
              title="下次录音生效"
            >
              <option value="auto">自动识别</option>
              {(st?.targetLangs ?? []).map((l) => (
                <option key={l.code} value={l.code}>
                  {l.label}
                </option>
              ))}
            </GlassSelect>
          </div>
        </div>

        {/* 第二语言：语言课的老师常常两种语言混着讲（用户 2026-09 指出）。
            判定只在「课程语言 + 第二语言」里挑，所以其它语种的误判进不来；
            切换按 ≥24 秒的段落做（短窗口判定实测不可靠）。 */}
        <div className="settings-row">
          <div className="settings-label">第二语言</div>
          <div className="settings-value">
            老师会在两种语言之间来回切换时（比如语言课）再选；平时保持「不启用」。
          </div>
          <div className="settings-control">
            <GlassSelect
              className="settings-input"
              style={{ width: 150 }}
              value={st?.asrLang2 ?? "none"}
              onChange={(e) =>
                change(
                  "asrLang2",
                  e.target.value,
                  e.target.value === "none"
                    ? "已关闭第二语言"
                    : `第二语言已设为${langLabel(e.target.value)}`
                )
              }
              disabled={busy || st === null || (st?.asrLang ?? "auto") === "auto"}
              title={
                (st?.asrLang ?? "auto") === "auto"
                  ? "先选好「课程语言」"
                  : "下次录音生效"
              }
            >
              <option value="none">不启用</option>
              {(st?.targetLangs ?? []).map((l) => (
                <option key={l.code} value={l.code}>
                  {l.label}
                </option>
              ))}
            </GlassSelect>
          </div>
        </div>

        {/* 实时字幕频率（用户 2026-10-04）：实时那层没有流式记忆，每轮都要把整个窗口
            重听一遍 —— 所以"多久算一次"直接决定 CPU 占用。追准档会把模型换成 turbo。
            2026-10-20 用户：界面上不再出现"每 N 秒 / turbo"这类参数，只说对用户的影响。 */}
        <div className="settings-row">
          <div className="settings-label">实时字幕速度</div>
          <div className="settings-value">
            字幕刷新得越勤，出现得越快，电脑也越累。录音时电脑发烫或卡顿，就换成「省电」。
          </div>
          <div className="settings-control">
            <GlassSelect
              className="settings-input"
              style={{ width: 200 }}
              value={st?.livePace ?? st?.defaultLivePace ?? "balanced"}
              onChange={(e) =>
                change("livePace", e.target.value, `实时字幕速度已设为「${paceLabel(e.target.value)}」`)
              }
              disabled={busy || st === null}
              title="下次录音生效"
            >
              {(st?.livePaces ?? []).map((p) => (
                <option key={p.value} value={p.value} title={p.hint}>
                  {paceLabel(p.value)}
                </option>
              ))}
            </GlassSelect>
          </div>
        </div>

        <div className="settings-row">
          <div className="settings-label">实时字幕准确度</div>
          <div className="settings-value">
            越准越需要好的电脑，跟不上时选「标准」。录完后程序会再仔细校对一遍，最终的文字以校对结果为准。
          </div>
          <div className="settings-control">
            <GlassSelect
              className="settings-input"
              style={{ width: 200 }}
              value={st?.liveModel ?? ""}
              onChange={(e) =>
                change("liveModel", e.target.value, `实时字幕准确度已设为「${liveModelLabel(e.target.value)}」`)
              }
              disabled={busy || st === null}
              title="下次录音生效"
            >
              {/* 用户 2026-10-09：tiny/base 精度太差，**直接排除** ✅；这里同时是 Vulkan 实时档位 ✅ */}{["small", "medium", "turbo"].map((m) => (
                <option key={m} value={m}>
                  {liveModelLabel(m)}
                </option>
              ))}
            </GlassSelect>
          </div>
        </div>
      </div>

      {/* ---------------- 转写与翻译 ---------------- */}
      <div className="settings-section" data-pane="lang">
        <h3>转写与翻译</h3>

        <div className="settings-row">
          <div className="settings-label">转写后自动翻译</div>
          <div className="settings-value">录音或导入的文件转成文字后，自动翻译成下面选的语言。</div>
          <div className="settings-control">
            <label className="settings-switch">
              <input
                type="checkbox"
                checked={autoTranslateOn}
                disabled={busy || st === null}
                onChange={(e) =>
                  change(
                    "autoTranslate",
                    e.target.checked ? "true" : "false",
                    e.target.checked ? "已开启：转写后自动翻译" : "已关闭：转写后不自动翻译"
                  )
                }
              />
              {autoTranslateOn ? "已开启" : "已关闭"}
            </label>
          </div>
        </div>

        <div className="settings-row">
          <div className="settings-label">翻译成</div>
          <div className="settings-value">
            <GlassSelect
              className="settings-input"
              style={{ width: 160 }}
              value={st?.targetLang ?? "zh"}
              onChange={(e) => change("targetLang", e.target.value, `翻译语言已设为${langLabel(e.target.value)}`)}
              disabled={busy || st === null}
              title="录音页、文件分析页、内容页用的是同一个设置"
            >
              {(st?.targetLangs ?? []).map((l) => (
                <option key={l.code} value={l.code}>
                  {l.label}
                </option>
              ))}
            </GlassSelect>
          </div>
        </div>

        <div className="settings-note">翻译在你自己的电脑上完成，不联网、不花钱。改了语言后，已经翻好的内容不会自动重翻。</div>

      </div>

      {/* ---------------- 启动 ---------------- */}
      <div className="settings-section" data-pane="startup">
        <h3>启动</h3>

        <div className="settings-row">
          <div className="settings-label">开机自动启动</div>
          <div className="settings-value">打开电脑后自动运行 TransNote。</div>
          <div className="settings-control">
            <label className="settings-switch">
              <input
                type="checkbox"
                checked={autostartOn}
                disabled={busy || st === null}
                onChange={(e) => toggleAutostart(e.target.checked)}
              />
              {autostartOn ? "已开启" : "已关闭"}
            </label>
          </div>
        </div>
      </div>

      {/* ---------------- AI 分析（P6-b/c/d） ---------------- */}
      <div className="settings-section" data-pane="ai">
        <h3>AI 分析</h3>

        <div className="settings-note" style={{ marginTop: 0, marginBottom: 10 }}>
          AI 帮你把一节课整理成章节、术语表、摘要和精讲。它需要联网，按用量收费，费用直接付给你选的服务商。
          <br />
          转写、翻译和实时字幕不受影响，始终离线、免费。
        </div>

        {/* 2026-10-19 用户指定位置：「设置 → AI 分析」顶部放醒目按钮，一键打开 DeepSeek 开放平台申请 / 查看 API Key。
            网址写死在后端 storage_cmd::open_deepseek_platform，前端不传网址。只在服务商选 DeepSeek 时显示。 */}
        {provider === "deepseek" && (
          <div className="settings-ds-card">
            <button onClick={openDeepseek}>打开 DeepSeek 开放平台</button>
            <div className="settings-ds-help">
              登录后在左侧找到「API keys」，新建一个并复制，粘贴到下面的「API Key」里保存就行。
              <br />
              余额用完了，在左侧「充值」里充。
            </div>
          </div>
        )}

        <div className="settings-row">
          <div className="settings-label">启用 AI 分析</div>
          <div className="settings-value">关闭时不会联网，也不会产生任何费用。</div>
          <div className="settings-control">
            <label className="settings-switch">
              <input
                type="checkbox"
                checked={aiOn}
                disabled={busy || st === null}
                onChange={(e) =>
                  change(
                    "aiEnabled",
                    e.target.checked ? "true" : "false",
                    e.target.checked ? "AI 分析已启用" : "AI 分析已关闭"
                  )
                }
              />
              {aiOn ? "已开启" : "已关闭"}
            </label>
          </div>
        </div>

        <div className="settings-row">
          <div className="settings-label">服务商</div>
          <div className="settings-value">
            <GlassSelect
              className="settings-input"
              value={provider}
              onChange={(e) => pickProvider(e.target.value)}
              disabled={busy || st === null}
            >
              {AI_PRESETS.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </GlassSelect>
          </div>
        </div>

        <div className="settings-note">
          {preset.note ?? "选好服务商后，一般只需要填 API Key，其它会自动填好。"}
        </div>

        <div className="settings-row">
          <div className="settings-label">接口地址</div>
          <div className="settings-value">
            <input
              className="settings-input"
              value={baseDraft}
              placeholder={st?.defaultAiBaseUrl}
              onChange={(e) => setBaseDraft(e.target.value)}
              onBlur={() => saveAiField("aiBaseUrl", baseDraft, "接口地址")}
              disabled={busy || st === null}
            />
          </div>
        </div>

        <div className="settings-row">
          <div className="settings-label">模型</div>
          <div className="settings-value" style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <GlassSelect
              className="settings-input"
              style={{ flex: "1 1 auto", minWidth: 0 }}
              value={modelOptions.includes(modelDraft) ? modelDraft : ""}
              onChange={(e) => {
                if (!e.target.value) return;
                setModelDraft(e.target.value);
                void saveAiField("aiModel", e.target.value, "模型");
              }}
              disabled={busy || st === null || modelOptions.length === 0}
            >
              {!modelOptions.includes(modelDraft) && (
                <option value="">（当前：{modelDraft || "未设置"}）</option>
              )}
              {modelOptions.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </GlassSelect>
            <button
              className="ghost small"
              style={{ width: "auto", flex: "0 0 auto" }}
              onClick={fetchModels}
              disabled={busy || fetchingModels || !st?.aiKeyConfigured || !aiOn}
              title="从服务商那里获取你能用的模型"
            >
              {fetchingModels ? "获取中…" : "获取模型列表"}
            </button>
          </div>
        </div>

        <div className="settings-row">
          <div className="settings-label">模型名（手填）</div>
          <div className="settings-value">
            <input
              className="settings-input"
              value={modelDraft}
              placeholder={st?.defaultAiModel}
              onChange={(e) => setModelDraft(e.target.value)}
              onBlur={() => saveAiField("aiModel", modelDraft, "模型")}
              onKeyDown={(e) => e.key === "Enter" && saveAiField("aiModel", modelDraft, "模型")}
              disabled={busy || st === null}
            />
          </div>
        </div>

        <div className="settings-row">
          <div className="settings-label">API Key</div>
          <div className="settings-value">
            {/* 2026-10-20：「已配置 ····尾号」不再用小标签，改放进输入框的占位文字里 */}
            <input
              className="settings-input"
              type="password"
              value={keyDraft}
              placeholder={
                st?.aiKeyConfigured ? `已保存（尾号 ${st.aiKeyTail}），输入新的可替换` : "粘贴你的 API Key"
              }
              onChange={(e) => setKeyDraft(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && saveAiKey()}
              disabled={busy || st === null}
            />
          </div>
          <div className="settings-control" style={{ display: "flex", gap: 8 }}>
            <button className="ghost small" onClick={saveAiKey} disabled={busy || !keyDraft.trim()}>
              保存
            </button>
            <button
              className="small"
              onClick={testAi}
              disabled={busy || testing || !st?.aiKeyConfigured || !aiOn}
              title="试连一次，看看 Key 和模型能不能用"
            >
              {testing ? "测试中…" : "测试连接"}
            </button>
          </div>
        </div>

        <div className="settings-note">
          Key 只保存在你自己的电脑上。模型列表里没有想要的，可以点「获取模型列表」，或者直接手填模型名。
        </div>

        {/* 思考档位（用户 2026-09 要求：让用户自己选，而不是我们替他定档） */}
        <div className="settings-row">
          <div className="settings-label">思考档位</div>
          <div className="settings-value">
            AI 想得越久，整理得越可靠，花费也越高。一般选「自动」就好。
            <div style={{ marginTop: 6, opacity: 0.75 }}>
              {thinkingHint}
            </div>
          </div>
          <div className="settings-control">
            <GlassSelect
              className="settings-input"
              style={{ width: 220 }}
              value={st?.aiThinking ?? st?.defaultAiThinking ?? "auto"}
              onChange={(e) =>
                change("aiThinking", e.target.value, `思考档位已设为「${thinkingLabel(e.target.value)}」`)
              }
              disabled={busy || st === null}
              title="只影响之后生成的内容，已经生成的不变"
            >
              {(st?.thinkingLevels ?? []).map((l) => (
                <option key={l.value} value={l.value} title={l.hint}>
                  {l.label}
                </option>
              ))}
            </GlassSelect>
          </div>
        </div>

        {/* 课程词表 / 用户词典（用户 2026-10-03 第四件事）：
            本地模型听错的高难度词、专业术语、同音词会被 AI 分析照抄成错别字；
            用户在这里维护"正确写法"，分析时作为权威写法交给模型（同一术语全篇统一）。 */}
        <div className="settings-row">
          <div className="settings-label">课程词表 / 专业术语</div>
          <div className="settings-value">
            机器听写难免把专业词写错。把这门课常出现的词按<b>正确写法</b>写在这里，一行一个，
            AI 整理笔记时就会照着改过来；也可以写成「错词=正确写法」。
          </div>
          <div className="settings-control" style={{ alignItems: "flex-start" }}>
            <textarea
              className="settings-input"
              style={{ width: 320, height: 96, resize: "vertical", fontSize: 12 }}
              value={dictDraft}
              placeholder={"例：\nelectromagnetic induction\neigenvalue\nTCP handshake"}
              disabled={busy || st === null}
              onChange={(e) => setDictDraft(e.target.value)}
              onBlur={() => void saveDict()}
              title="点到别处会自动保存；只影响之后生成的内容"
            />
            <div style={{ marginTop: 6, display: "flex", gap: 8, alignItems: "center" }}>
              <button
                className="small"
                style={{ width: "auto" }}
                disabled={busy || st === null || dictDraft === (st?.aiDict ?? "")}
                onClick={() => void saveDict()}
              >
                保存词表
              </button>
              <span style={{ opacity: 0.7, fontSize: 12 }}>
                {dictDraft === (st?.aiDict ?? "") ? "已保存" : "有未保存的改动"}
              </span>
            </div>
          </div>
        </div>

        <div className="settings-row">
          <div className="settings-label">转写后自动生成章节</div>
          <div className="settings-value">录音转成文字后，自动整理出章节。每次都会花一点 AI 费用，所以默认关闭。</div>
          <div className="settings-control">
            <label className="settings-switch">
              <input
                type="checkbox"
                checked={st?.aiAutoChapters === true}
                disabled={busy || st === null}
                onChange={(e) =>
                  change(
                    "aiAutoChapters",
                    e.target.checked ? "true" : "false",
                    e.target.checked ? "已开启自动章节" : "已关闭自动章节"
                  )
                }
              />
              {st?.aiAutoChapters ? "已开启" : "已关闭"}
            </label>
          </div>
        </div>
      </div>

      {/* ---------------- 占位（不实现） ---------------- */}
      <div className="settings-section" data-pane="audio">
        {/* 2026-10-20：去掉「功能开发中...」小标签（开关旁已经写着"开发中"，重复了） */}
        <h3>音频处理</h3>

        <div className="settings-row settings-locked">
          <div className="settings-label">降噪</div>
          <div className="settings-value">滤掉空调声、翻书声、键盘声这类背景噪音。</div>
          <div className="settings-control">
            <label className="settings-switch">
              <input type="checkbox" disabled />
              开发中
            </label>
          </div>
        </div>

        <div className="settings-row settings-locked">
          <div className="settings-label">回音消除</div>
          <div className="settings-value">消除大教室里的回声。</div>
          <div className="settings-control">
            <label className="settings-switch">
              <input type="checkbox" disabled />
              开发中
            </label>
          </div>
        </div>
      </div>

      {/* ---------------- 外观（主题）---------------- */}
      <div className="settings-section" data-pane="look">
        <h3>外观</h3>

        <div className="settings-row">
          <div className="settings-label">主题</div>
          <div className="settings-value">选「跟随系统」时，会跟着 Windows 的浅色 / 深色自动切换。</div>
          <div className="settings-control">
            <div className="src-switch">
              {[
                { k: "system", label: "跟随系统" },
                { k: "light", label: "浅色" },
                { k: "dark", label: "深色" },
              ].map((o) => (
                <button
                  key={o.k}
                  className={`seg ${(st?.theme ?? "system") === o.k ? "on" : ""}`}
                  onClick={() =>
                    // 走统一的 change()：失败会记日志并重读快照；
                    // 以前这里直接 await invoke，写失败会变成"未处理的 Promise 拒绝"，
                    // 而且界面上主题看着已经换了（乐观错觉）却没有回滚。
                    // 换主题必须「先写库再应用到 <html>」，所以用 changeLook 包一层。
                    void changeLook("theme", o.k, `主题已切换为「${o.label}」`)
                  }
                >
                  {o.label}
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="settings-row">
          <div className="settings-label">数据文件夹</div>
          <div className="settings-value">录音、文字和笔记都存在这里，备份时先关掉程序再复制走。</div>
          <div className="settings-control">
            <button
              className="small"
              style={{ width: "auto" }}
              onClick={() =>
                void invoke<string>("open_data_dir").then((m) => onLog(m, "ok"))
              }
              title="你的录音和笔记都在这里，想备份就把它整个复制走"
            >
              打开数据文件夹
            </button>
          </div>
        </div>
      </div>

        </div>
      </div>
    </div>
  );
}
