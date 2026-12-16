import { useCallback, useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import Icon from "./Icon";
import ConfirmDialog, { type ConfirmSpec } from "./ConfirmDialog";
import ContextMenu from "./ContextMenu";
import PromptDialog from "./PromptDialog";
import Toast from "./Toast";
import { fmtLength, fmtShortDate } from "./format";

export interface HistoryRow {
  video_id: string;
  title?: string;
  duration_sec?: number;
  cue_count: number;
  has_caption: boolean;
  has_transcript: boolean;
  transcript_lang?: string;
  transcript_segs: number;
  folder_id?: number | null;
  favorite: boolean;
  /** 加入内容库的时间（UTC ISO 串）；侧栏副行显示日期用 */
  created_at?: string;
}

interface Folder {
  id: number;
  name: string;
  count: number;
}

interface Props {
  items: HistoryRow[];
  activeId?: string;
  onOpen: (videoId: string) => void;
  onLog: (msg: string, kind?: "err" | "ok") => void;
  onChanged: () => void;
  /**
   * 改名成功后**立刻**把新名字写进界面（不等数据库往返，同时作废在飞的旧列表）。
   * 不这样做的话，一个改名之前发出的列表响应回来时会把旧名字盖回去 ——
   * 用户看到"刚改完是对的，切一下就变回默认名"。
   */
  onRetitle: (videoId: string, title: string) => void;
  /** 打开设置页（首页左下角入口） */
  onOpenSettings?: () => void;
  settingsActive?: boolean;
  /** 侧栏「存储管理」→ 打开存储管理页（2026-12-04 换装：原来是侧栏底部的折叠浮层） */
  onOpenStorage?: () => void;
  storageActive?: boolean;
}

/** 右键菜单定位信息 */
interface MenuState {
  x: number;
  y: number;
  item: HistoryRow;
}

/** 文件夹右键菜单定位信息 */
interface FolderMenuState {
  x: number;
  y: number;
  folder: Folder;
}

/** 待执行的三级确认：记录了逐级推进的状态与目标文件夹 */
interface PendingFolderDelete {
  folder: Folder;
  withContents: boolean;
  level: 1 | 2 | 3;
}

/**
 * 左栏：文件夹 + 内容列表 + 右键菜单。
 *
 * 用户需求（原话）：
 *   「添加一个创建文件夹的功能，这样子可以归类所有的录音和翻译」
 *   「添加一个右键可以更改录音名字+删除的功能」
 *
 * 设计取舍：重命名**只改数据库里的显示标题**，不重命名磁盘文件。
 * 因为 video_id 是主键，同时是磁盘目录名与所有缓存（字幕/转写/译文）的关联键，
 * 改它要连带搬目录，风险远大于收益。
 */
export default function LibraryPanel({
  items,
  activeId,
  onOpen,
  onLog,
  onChanged,
  onRetitle,
  onOpenSettings,
  settingsActive,
  onOpenStorage,
  storageActive,
}: Props) {
  const [folders, setFolders] = useState<Folder[]>([]);
  /** null = 显示全部 */
  const [selected, setSelected] = useState<number | null>(null);
  const [menu, setMenu] = useState<MenuState | null>(null);
  /** 「文件夹」分类栏是否折叠（用户 2026-09）——持久化，重开程序保持 */
  const [foldersCollapsed, setFoldersCollapsed] = useState(false);
  const [folderMenu, setFolderMenu] = useState<FolderMenuState | null>(null);
  /** 三级确认的当前进度；null = 没有进行中的删除流程 */
  const [triple, setTriple] = useState<PendingFolderDelete | null>(null);
  /** 「删除文件夹（保留内容）」的确认（2026-12-05 用户要求加：原来点了直接删） */
  const [keepConfirm, setKeepConfirm] = useState<Folder | null>(null);
  /** 单条内容的删除确认 */
  const [itemConfirm, setItemConfirm] = useState<HistoryRow | null>(null);
  /** 短提示（toast）的当前内容；null = 不显示。由 <Toast> 自己 2 秒后回调清空 */
  const [toast, setToast] = useState<string | null>(null);

  const loadFolders = useCallback(async () => {
    try {
      setFolders(await invoke<Folder[]>("list_folders"));
    } catch {
      /* 首次启动可能还没建表 */
    }
  }, []);

  useEffect(() => {
    loadFolders();
  }, [loadFolders]);

  // 折叠状态存设置库（schema_meta 的 key/value，不涉及表结构变更）
  useEffect(() => {
    void (async () => {
      try {
        const s = await invoke<{ foldersCollapsed?: boolean }>("get_settings");
        setFoldersCollapsed(!!s.foldersCollapsed);
      } catch {
        /* 读不到就用默认（展开） */
      }
    })();
  }, []);

  const toggleFolders = async () => {
    const next = !foldersCollapsed;
    setFoldersCollapsed(next);
    try {
      await invoke("set_setting", { key: "foldersCollapsed", value: String(next) });
    } catch (e) {
      onLog(`保存折叠状态失败：${e}`, "err");
    }
  };

  /** 名称对话框的状态：新建 / 重命名内容 / 重命名文件夹（三处共用同一个对话框组件） */
  const [ask, setAsk] = useState<
    | { kind: "new" }
    | { kind: "renameItem"; item: HistoryRow }
    | { kind: "renameFolder"; folder: Folder }
    | null
  >(null);

  const handleCreateFolder = () => setAsk({ kind: "new" });

  const handleRename = async (item: HistoryRow) => setAsk({ kind: "renameItem", item });

  /**
   * 「重新转写」：复用条目里已有的音频/视频，再跑一次本地转写。
   *
   * 为什么需要（用户报的漏洞）：录音结束后的自动转写一旦失败，
   * 界面上只在日志留一行红字，用户没有任何办法再试一次 —— 而 WAV 还在。
   * 这里就是那个"再试一次"，会覆盖旧转写与旧译文（后端先删同来源旧行）。
   */
  const handleRetranscribe = async (item: HistoryRow) => {
    const label = item.title ?? item.video_id;
    onLog(`开始重新转写「${label}」…（复用已有音频，会覆盖旧的转写与译文）`);
    try {
      const r = await invoke<{ segments: number; language?: string }>("retranscribe_content", {
        videoId: item.video_id,
      });
      onLog(`重新转写完成：${r.segments} 段，语种 ${r.language ?? "?"}`, "ok");
      onChanged();
    } catch (e) {
      onLog(`重新转写失败：${e}`, "err");
    }
  };

  const handleDelete = async (item: HistoryRow) => {    const label = item.title ?? item.video_id;
    try {
      await invoke("delete_content", { videoId: item.video_id });
      onLog(`已删除「${label}」`, "ok");
      onChanged();
      loadFolders();
    } catch (e) {
      onLog(String(e), "err");
    }
  };

  /** 真正执行文件夹删除（只在第 3 级确认后调用） */
  const runFolderDelete = async (folder: Folder, withContents: boolean) => {
    try {
      const res = await invoke<{ removedItems: number }>("delete_folder", {
        id: folder.id,
        withContents,
      });
      if (selected === folder.id) setSelected(null);
      onLog(
        withContents
          ? `已删除文件夹「${folder.name}」及其内部 ${res.removedItems ?? 0} 项内容`
          : `已删除文件夹「${folder.name}」（内部内容已移出到「未归类」）`,
        "ok"
      );
      loadFolders();
      onChanged();
    } catch (e) {
      onLog(String(e), "err");
    }
  };

  /**
   * 三级连续确认。
   *
   * 需求（改动 1）：
   *   - 三级必须逐级弹出，不可合并
   *   - **只有第 3 级点「确定删除」才真正删**，前两级只推进
   *   - 任意一级「取消」立刻终止整个流程
   *
   * 「保留内容」这条路只有一级确认（它不销毁数据，没必要三级），
   * 三级只用于「连内容一起删」。
   * （2026-12-05 之前注释这么写，代码却是直接删、一级确认也没有；现在补上了 keepConfirm。）
   */
  const startFolderDelete = (folder: Folder, withContents: boolean) => {
    if (!withContents) {
      setKeepConfirm(folder);
      return;
    }
    setTriple({ folder, withContents: true, level: 1 });
  };

  /** 三级确认弹窗当前该显示哪一屏 */
  const tripleSpec = (p: PendingFolderDelete): ConfirmSpec => {
    if (p.level === 1) {
      return {
        level: 1,
        body: "您要删除此文件夹吗",
        detail: `文件夹：「${p.folder.name}」`,
        confirmText: "确定删除",
        cancelText: "取消",
      };
    }
    if (p.level === 2) {
      return {
        level: 2,
        body: "你确定要删除此文件夹吗",
        detail: `再次确认：文件夹「${p.folder.name}」`,
        confirmText: "确定删除",
        cancelText: "取消",
      };
    }
    return {
      level: 3,
      danger: true,
      body: "你真的要删除文件夹吗!",
      detail:
        `文件夹「${p.folder.name}」内的全部内容（${p.folder.count} 项：录音/视频文件、转写、译文、字幕）` +
        `都会被一并永久删除，无法撤销。`,
      confirmText: "确定删除",
      cancelText: "取消",
    };
  };

  const handleTripleConfirm = () => {
    if (!triple) return;
    if (triple.level < 3) {
      // 前两级：只推进到下一级，绝不执行删除
      setTriple({ ...triple, level: (triple.level + 1) as 1 | 2 | 3 });
      return;
    }
    const { folder } = triple;
    setTriple(null);
    void runFolderDelete(folder, true);
  };

  /**
   * 移进/移出文件夹（右键菜单「移动到文件夹」）。
   *
   * 2026-09-26（用户要求）：成功时除了写日志，还要弹一个**看得见的短提示**，
   * 2 秒后自动消失 —— 底部日志默认是折叠的，光写日志等于没有反馈。
   */
  const handleMove = async (item: HistoryRow, folderId: number | null) => {
    try {
      await invoke("move_to_folder", { videoId: item.video_id, folderId });
      const folderName = folders.find((f) => f.id === folderId)?.name ?? "";
      onLog(folderId === null ? `已移出文件夹` : `已移入「${folderName}」`, "ok");
      // 用户明确要的字样是「添加成功」；移出文件夹时换个说法，免得读起来是错的
      setToast(folderId === null ? "已移出文件夹" : folderName ? `添加成功 · 已移入「${folderName}」` : "添加成功");
      onChanged();
      loadFolders();
    } catch (e) {
      onLog(String(e), "err");
    }
  };

  const handleRenameFolder = async (f: Folder) => setAsk({ kind: "renameFolder", folder: f });

  const handleDeleteFolder = async (f: Folder) => {
    // 保留内容的那种删除（不销毁数据，一级确认即可）
    startFolderDelete(f, false);
  };

  const visible = selected === null ? items : items.filter((i) => i.folder_id === selected);
  const unfiled = items.filter((i) => i.folder_id == null).length;

  return (
    <>
      {/* 2026-12-04 换装：程序名从顶栏挪到侧栏顶上（侧栏现在从窗口顶部通到底）。
          侧栏顶上这一块也能拖动窗口 —— 和顶栏一样只用 data-tauri-drag-region，
          ⚠️ 绝不能改用 -webkit-app-region（2026-10-17 卡顿的真因，见 shell.css 顶部说明）。 */}
      <div className="side-brand" data-tauri-drag-region>
        TransNote
      </div>

      <div className="sidebar-header">
        <span>内容库</span>
        <button className="side-add" onClick={handleCreateFolder} title="新建文件夹" aria-label="新建文件夹">
          <Icon name="plus" size={17} />
        </button>
      </div>

      {/* 文件夹列表 */}
      <div className="folder-list">
        <div
          className={`folder-row ${selected === null ? "on" : ""}`}
          onClick={() => setSelected(null)}
        >
          <Icon name="tray" />
          <span className="folder-name">全部</span>
          <span className="folder-count">{items.length}</span>
        </div>
      </div>

      {/* 「文件夹」分类栏（用户 2026-09）：与文件列表分开成独立分区；
          标题可点击折叠/展开、折叠后仍显示数量；内容多时内部可滚动（滚轮即滚）。 */}
      <section className="side-section">
        <button
          className="side-section-head"
          onClick={toggleFolders}
          title={foldersCollapsed ? "展开「文件夹」分类" : "折叠「文件夹」分类"}
          aria-expanded={!foldersCollapsed}
        >
          文件夹
          <span className="side-count">{folders.length}</span>
          <Icon name={foldersCollapsed ? "chevronRight" : "chevronDown"} size={15} className="side-caret" />
        </button>
        {!foldersCollapsed && (
          <div className="side-section-body">
            {folders.length === 0 && (
              <div className="folder-hint">还没有文件夹，点上方「+ 文件夹」新建</div>
            )}
            {folders.map((f) => (
              <div
                key={f.id}
                className={`folder-row ${selected === f.id ? "on" : ""}`}
                onClick={() => setSelected(f.id)}
                onContextMenu={(e) => {
                  e.preventDefault();
                  e.stopPropagation();
                  setFolderMenu({ x: e.clientX, y: e.clientY, folder: f });
                }}
                title="右键：重命名 / 删除文件夹"
              >
                <Icon name="folder" />
                <span className="folder-name">{f.name}</span>
                <span className="folder-count">{f.count}</span>
              </div>
            ))}
            {selected === null && unfiled > 0 && folders.length > 0 && (
              <div className="folder-hint">{unfiled} 项未归类</div>
            )}
          </div>
        )}
      </section>

      {/* 内容列表 */}
      <div className="side-label">课程</div>
      <div className="course-list">
        {visible.length === 0 && (
          <div style={{ padding: 14, color: "var(--text-dim)", fontSize: 12 }}>
            {items.length === 0 ? "还没有内容" : "这个文件夹是空的"}
          </div>
        )}
        {visible.map((h) => (
          <div
            key={h.video_id}
            className={`course-item ${activeId === h.video_id ? "active" : ""}`}
            onClick={() => onOpen(h.video_id)}
            onContextMenu={(e) => {
              e.preventDefault();
              e.stopPropagation();
              setMenu({ x: e.clientX, y: e.clientY, item: h });
            }}
            title="右键可重命名 / 移动 / 删除"
          >
            <div className="title">{h.title ?? h.video_id}</div>
            {/* 2026-12-05 用户要求：副行原来是「转写 812」（段数，对人没意义），改成「时长 · 日期」；
                没字幕也没转写的仍提示「未转写」 */}
            <div className="meta">
              {[
                fmtLength(h.duration_sec),
                fmtShortDate(h.created_at),
                !h.has_caption && !h.has_transcript ? "未转写" : "",
              ]
                .filter(Boolean)
                .join(" · ") || "\u00a0"}
            </div>
          </div>
        ))}
      </div>

      {/* 侧栏底部固定两行：存储管理、设置（细线和课程列表隔开） */}
      <div className="side-foot">
        {onOpenStorage && (
          <button
            className={`storage-entry ${storageActive ? "on" : ""}`}
            onClick={onOpenStorage}
            title="视频、音频、模型和字幕占了多少空间；清理音频"
          >
            <Icon name="drive" />
            存储管理
          </button>
        )}
        {onOpenSettings && (
          <button
            className={`settings-sidebar-entry ${settingsActive ? "on" : ""}`}
            onClick={onOpenSettings}
            title="设置（麦克风等）"
          >
            <Icon name="sliders" />
            设置
          </button>
        )}
      </div>

      {/* 文件夹右键菜单 */}
      {folderMenu && (
        <ContextMenu
          x={folderMenu.x}
          y={folderMenu.y}
          onClose={() => setFolderMenu(null)}
        >
          <div className="ctx-title" title={folderMenu.folder.name}>
            {folderMenu.folder.name}
          </div>
          <div
            className="ctx-item"
            onClick={() => {
              const f = folderMenu.folder;
              setFolderMenu(null);
              handleRenameFolder(f);
            }}
          >
            重命名
          </div>
          <div className="ctx-sep" />
          <div
            className="ctx-item"
            onClick={() => {
              const f = folderMenu.folder;
              setFolderMenu(null);
              handleDeleteFolder(f);
            }}
          >
            删除文件夹（保留内容）
          </div>
          <div
            className="ctx-item danger"
            onClick={() => {
              const f = folderMenu.folder;
              setFolderMenu(null);
              startFolderDelete(f, true);
            }}
          >
            删除文件夹及内部全部内容
          </div>
          <div className="ctx-label">
            后者会删除文件夹里的 {folderMenu.folder.count} 项内容，需三级确认
          </div>
        </ContextMenu>
      )}

      {/* 内容项右键菜单 */}
      {menu && (
        <ContextMenu x={menu.x} y={menu.y} onClose={() => setMenu(null)}>
          <div className="ctx-title" title={menu.item.title ?? menu.item.video_id}>
            {menu.item.title ?? menu.item.video_id}
          </div>
          <div className="ctx-item" onClick={() => { setMenu(null); handleRename(menu.item); }}>
            重命名
          </div>
          <div
            className="ctx-item"
            onClick={() => { setMenu(null); void handleRetranscribe(menu.item); }}
            title="复用已有音频，重新跑一次本地转写（会覆盖旧转写与旧译文）"
          >
            重新转写
          </div>
          <div className="ctx-sep" />
          <div className="ctx-label">移动到文件夹</div>
          <div
            className="ctx-item"
            onClick={() => { setMenu(null); handleMove(menu.item, null); }}
          >
            （移出文件夹）
          </div>
          {folders.map((f) => (
            <div
              key={f.id}
              className={`ctx-item ${menu.item.folder_id === f.id ? "on" : ""}`}
              onClick={() => { setMenu(null); handleMove(menu.item, f.id); }}
            >
              {menu.item.folder_id === f.id ? "✓ " : ""}
              {f.name}
            </div>
          ))}
          {folders.length === 0 && (
            <div className="ctx-item disabled">（还没有文件夹，先点上方「+ 文件夹」）</div>
          )}
          <div className="ctx-sep" />
          <div className="ctx-item danger" onClick={() => { setMenu(null); setItemConfirm(menu.item); }}>
            删除
          </div>
        </ContextMenu>
      )}

      {/* 名称对话框：与删除确认框共用同一个 Modal 外壳（用户 2026-09 要求） */}
      {ask && (
        <PromptDialog
          title={ask.kind === "new" ? "新建文件夹" : "重命名"}
          label={ask.kind === "new" ? "新文件夹名称" : ask.kind === "renameItem" ? "新名称" : "文件夹新名称"}
          initial={
            ask.kind === "renameItem"
              ? ask.item.title ?? ask.item.video_id
              : ask.kind === "renameFolder"
              ? ask.folder.name
              : ""
          }
          selfName={ask.kind === "renameFolder" ? ask.folder.name : undefined}
          existing={folders.map((f) => f.name)}
          onCancel={() => setAsk(null)}
          onConfirm={async (name) => {
            const cur = ask;
            setAsk(null);
            try {
              if (cur.kind === "new") {
                await invoke("create_folder", { name });
                onLog(`已创建文件夹「${name}」`, "ok");
                loadFolders();
              } else if (cur.kind === "renameItem") {
                await invoke("rename_content", { videoId: cur.item.video_id, title: name });
                // 先改界面（立即生效、并作废在飞的旧列表），再从库里核对一遍
                onRetitle(cur.item.video_id, name);
                onLog(`已重命名为「${name}」`, "ok");
                onChanged();
              } else {
                await invoke("rename_folder", { id: cur.folder.id, name });
                onLog(`文件夹已重命名为「${name}」`, "ok");
                loadFolders();
              }
            } catch (e) {
              onLog(String(e), "err");
            }
          }}
        />
      )}

      {/* 单条内容的删除确认 */}
      {itemConfirm && (
        <ConfirmDialog
          spec={{
            level: 3,
            danger: true,
            body: `删除「${itemConfirm.title ?? itemConfirm.video_id}」？`,
            detail: "会删除本地音频/视频文件与转写、译文记录，无法撤销。",
            confirmText: "确定删除",
            cancelText: "取消",
          }}
          onCancel={() => setItemConfirm(null)}
          onConfirm={() => {
            const it = itemConfirm;
            setItemConfirm(null);
            void handleDelete(it);
          }}
        />
      )}

      {/* 删除文件夹（保留内容）：一级确认，内容移到「未归类」，不删任何文件 */}
      {keepConfirm && (
        <ConfirmDialog
          spec={{
            body: `删除文件夹「${keepConfirm.name}」？`,
            detail:
              keepConfirm.count > 0
                ? `里面的 ${keepConfirm.count} 项内容不会删除，会移到「未归类」。`
                : "这个文件夹是空的。",
            confirmText: "删除文件夹",
            cancelText: "取消",
          }}
          onCancel={() => setKeepConfirm(null)}
          onConfirm={() => {
            const f = keepConfirm;
            setKeepConfirm(null);
            void runFolderDelete(f, false);
          }}
        />
      )}

      {/* 删除文件夹的三级确认：逐级弹出，只有第 3 级才真删 */}
      {triple && (
        <ConfirmDialog
          spec={tripleSpec(triple)}
          onCancel={() => setTriple(null)}
          onConfirm={handleTripleConfirm}
        />
      )}

      {/* 移进/移出文件夹的短提示：2 秒后自动消失（计时在 Toast 里） */}
      {toast && <Toast text={toast} onDone={() => setToast(null)} />}
    </>
  );
}
