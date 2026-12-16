use std::path::{Path, PathBuf};

use rusqlite::{params, Connection, OptionalExtension};

use crate::models::HistoryRow;

/// 当前 schema 版本。
///
/// 每次改动表结构都要 +1。启动时校验，不匹配就明确报错，
/// 而不是等到某次查询时抛晦涩的 `no such column`。
///
/// 历史：
///   1 - P1：videometa
///   2 - P2+：加 caption_cues / transcript_segments 与缓存标记
///   3 - P3：字幕表加 translation 列
///   4 - P5+：加 folders 表、videometa.folder_id / favorite 列
///   5 - P6：加 analyses 表（AI 生成的章节/术语表/摘要）
///   6 - P6+：analyses.based_on（分析基于哪一版转写）
///   7 - P6+：analyses.cache_key（按输入指纹复用分析结果）
///   8 - 修 foreign_keys 没生效留下的孤儿行（见下）
///   9 - 「没听懂」标记表 marks（用户 2026-09 要求）
pub const SCHEMA_VERSION: i64 = 11;

/// 建表 + 版本校验
pub fn init(db_path: &Path) -> Result<(), String> {
    if let Some(parent) = db_path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("建数据目录失败：{e}"))?;
    }
    let conn = open(db_path)?;

    // 先建 meta 表并检查版本
    conn.execute_batch(
        "CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);",
    )
    .map_err(|e| format!("建版本表失败：{e}"))?;

    let existing: Option<i64> = conn
        .query_row(
            "SELECT CAST(value AS INTEGER) FROM schema_meta WHERE key = 'version'",
            [],
            |r| r.get(0),
        )
        .optional()
        .map_err(|e| format!("读 schema 版本失败：{e}"))?;

    let is_fresh = existing.is_none();

    if let Some(v) = existing {
        // 旧版本走「向上迁移」（下面的 ensure_column 负责加列），
        // 不再要求用户删库。只有「数据库比程序新」才拒绝，
        // 因为那种情况下我们不知道多出来的列是什么。
        if v > SCHEMA_VERSION {
            return Err(format!(
                "数据库 schema 版本比程序更新（现有 v{v} > 程序 v{SCHEMA_VERSION}）。\
                 你可能在用旧版本程序打开新数据库，请更新程序。"
            ));
        }
        if v < SCHEMA_VERSION {
            eprintln!("[db] 检测到 schema v{v}，将迁移到 v{SCHEMA_VERSION}");
        }
    }

    conn.execute_batch(
        r#"
        PRAGMA journal_mode = WAL;
        PRAGMA foreign_keys = ON;

        -- 内容元数据。一条记录 = 一个视频/音频/文件。
        --
        -- 缓存策略（铁律）：
        --   只要 has_caption 或 has_transcript 为 1，
        --   再次打开这个内容时**绝不重新处理**，直接读库。
        --   处理过的内容永不重复处理：不存的话每次打开都要重转一遍，
        --   用户实测 40+ 积分就是这么烧掉的。
        CREATE TABLE IF NOT EXISTS videometa (
            video_id        TEXT PRIMARY KEY,
            title           TEXT,
            uploader        TEXT,
            duration_sec    REAL,
            thumbnail       TEXT,
            webpage_url     TEXT NOT NULL,
            detected_lang   TEXT,
            lang_kind       TEXT,
            cue_count       INTEGER NOT NULL DEFAULT 0,
            -- 缓存状态
            has_caption     INTEGER NOT NULL DEFAULT 0,
            has_transcript  INTEGER NOT NULL DEFAULT 0,
            transcript_lang TEXT,
            transcript_segs INTEGER NOT NULL DEFAULT 0,
            asr_engine      TEXT,
            audio_path      TEXT,
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_videometa_created
            ON videometa(created_at DESC);

        -- 平台自带字幕（一般为人工或平台 ASR 生成）。
        -- 与本地 whisper 转写分开存，两者可以并存、前端随时切换。
        CREATE TABLE IF NOT EXISTS caption_cues (
            video_id   TEXT NOT NULL,
            idx        INTEGER NOT NULL,
            start_ms   INTEGER NOT NULL,
            end_ms     INTEGER NOT NULL,
            text       TEXT NOT NULL,
            translation TEXT,
            PRIMARY KEY (video_id, idx),
            FOREIGN KEY (video_id) REFERENCES videometa(video_id) ON DELETE CASCADE
        );

        -- 本地 whisper 转写结果。
        -- source: 'realtime'（小模型流式）/ 'refined'（大模型整段）
        CREATE TABLE IF NOT EXISTS transcript_segments (
            video_id   TEXT NOT NULL,
            seg_index  INTEGER NOT NULL,
            start_ms   INTEGER NOT NULL,
            end_ms     INTEGER NOT NULL,
            text       TEXT NOT NULL,
            translation TEXT,
            source     TEXT NOT NULL DEFAULT 'refined',
            confidence REAL,
            PRIMARY KEY (video_id, seg_index, source),
            FOREIGN KEY (video_id) REFERENCES videometa(video_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_transcript_lookup
            ON transcript_segments(video_id, source, seg_index);

        -- 文件夹（P5+）：归档录音与视频。
        -- 用户明确要求「创建文件夹来归类录音和翻译」，所以用真实目录概念，
        -- 而不是虚拟标签。
        CREATE TABLE IF NOT EXISTS folders (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            name       TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL
        );

        -- AI 分析产物（P6-b/c/d）：章节 / 术语表 / 摘要。
        --
        -- 为什么不塞进 videometa 的列里：三种产物结构完全不同，
        -- 而且它们是"可重新生成的派生数据"（换了模型可以重跑），
        -- 单独一张表更好清理与替换。
        --
        -- payload 存 JSON：结构随提示词演化，用 JSON 列避免频繁迁移表结构。
        CREATE TABLE IF NOT EXISTS analyses (
            video_id   TEXT NOT NULL,
            kind       TEXT NOT NULL,          -- chapters | glossary | summary
            payload    TEXT NOT NULL,          -- JSON
            model      TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            PRIMARY KEY (video_id, kind),
            FOREIGN KEY (video_id) REFERENCES videometa(video_id) ON DELETE CASCADE
        );

        -- 用户自己标记"这里没听懂"（v9，用户 2026-09 要求）。
        --
        -- 为什么单独一张表：这是**用户产生的原始数据**，和分析产物（可重新生成的
        -- 派生数据）性质完全不同 —— 不能因为重跑分析被覆盖掉。
        -- 键是 (video_id, seg_index, source)：同一段音频的不同版本转写（实时稿/精校稿）
        -- 段号会变，所以带上 source，删内容时随 videometa 级联清掉。
        CREATE TABLE IF NOT EXISTS marks (
            video_id   TEXT NOT NULL,
            seg_index  INTEGER NOT NULL,
            source     TEXT NOT NULL DEFAULT 'refined',
            note       TEXT,                   -- 用户备注（第一版可为空）
            created_at TEXT NOT NULL,
            PRIMARY KEY (video_id, seg_index, source),
            FOREIGN KEY (video_id) REFERENCES videometa(video_id) ON DELETE CASCADE
        );

        CREATE INDEX IF NOT EXISTS idx_marks_video ON marks(video_id);
        "#,
    )
    .map_err(|e| format!("建表失败：{e}"))?;

    // ---- 迁移：给 videometa 补列 ----
    // SQLite 没有 ADD COLUMN IF NOT EXISTS，所以先查 PRAGMA 再决定加不加。
    // 这样从 v3 升到 v4 时**不需要用户删库**。
    ensure_column(
        &conn,
        "videometa",
        "folder_id",
        "INTEGER REFERENCES folders(id) ON DELETE SET NULL",
    )?;
    ensure_column(&conn, "videometa", "favorite", "INTEGER NOT NULL DEFAULT 0")?;
    // v6：记录每条分析"基于哪一版转写文本"（realtime=实时缓存稿 / refined=turbo 精校稿）。
    // 为什么需要：精校完成后要能标出"这份分析是基于未精校文本生成的"，
    // 提示用户可以重新生成；老记录为 NULL（无法证明当时已精校 → 同样提示）。
    ensure_column(&conn, "analyses", "based_on", "TEXT")?;

    // v7：缓存键。把"所有会影响分析结果的输入"（录音文件指纹、转写版本与内容指纹、
    // 语言、目标语言、提示词版本、模型）压成一个字符串存下来 —— 只有键一致才复用结果。
    // 之前只按 (video_id, kind) 判缓存，换目标语言/换模型都不会失效（用户 2026-09 反馈）。
    ensure_column(&conn, "analyses", "cache_key", "TEXT")?;

    // v10（2026-09-30）：精校/翻译的**进度落盘**，支持"暂停 → 去上下一节课 → 回来接着跑"。
    //
    // 为什么放库里而不是内存：用户的实际场景就是"课间中断/切页面/可能关掉 App"，
    // 只存内存的话一关就从头再来 —— 而重新精校一节 48 分钟的课要跑约 3 分钟
    // （实测 3.59× 实时）。代价只是两列：
    //   refine_done_ms —— 已经精校到音频的第几毫秒（续跑从这里开始）；
    //   refine_state   —— ''（没跑过）/ 'running' / 'paused' / 'done'。
    //     'running' 只可能是"崩溃/被杀"留下的残留，启动时会自动改判为 'paused'
    //     （否则那个内容会永远显示"正在精校"却没人跑）。
    ensure_column(&conn, "videometa", "refine_done_ms", "INTEGER NOT NULL DEFAULT 0")?;
    ensure_column(&conn, "videometa", "refine_state", "TEXT NOT NULL DEFAULT ''")?;

    // v11（2026-10-03）：精校状态机补两列 —— 用户报的两个 bug 都出在"状态不透明"：
    //   * 点了「暂停」界面没反应、不知道是在跑还是卡死 → 需要**暂停原因/说明**与
    //     **最后更新时间**给界面显示（"正在暂停"/"因导入音频已冻结"/"暂停超时"）；
    //   * 精校完成后还挂着「暂停」按钮 → 根因是状态判断混了内存槽（见 refine_cmd.rs::refine_status），
    //     这两列让"落盘状态"成为唯一权威，界面只按它渲染按钮。
    ensure_column(&conn, "videometa", "refine_note", "TEXT NOT NULL DEFAULT ''")?;
    ensure_column(&conn, "videometa", "refine_updated_at", "TEXT NOT NULL DEFAULT ''")?;

    // v8：清掉「外键级联没生效」时期留下的孤儿行。
    //
    // 来由：用户库里实测留着 7 个"父记录已删除、子行还在"的 transcript_segments
    // （说明历史上确实有过外键级联没生效的路径；新代码已在 open() 里每个连接都显式开外键）。
    // 这些行**按定义不可达**（所有读取入口都先要 videometa 里有这条记录），
    // 所以删掉不会丢任何用户能看到的内容，只是把垃圾清干净、别让它们日后被误读。
    // 只在 v7 → v8 这一次做（版本已经写 8 之后不会再进来）。
    if existing.map(|v| v < SCHEMA_VERSION).unwrap_or(false) {
        let mut removed = 0usize;
        for table in ["caption_cues", "transcript_segments", "analyses"] {
            let n = conn
                .execute(
                    &format!(
                        "DELETE FROM {table} WHERE video_id NOT IN (SELECT video_id FROM videometa)"
                    ),
                    [],
                )
                .map_err(|e| format!("清理 {table} 孤儿行失败：{e}"))?;
            if n > 0 {
                eprintln!("[db] 迁移 v8：{table} 清掉 {n} 个孤儿行（父记录已删除）");
            }
            removed += n;
        }
        if removed > 0 {
            eprintln!("[db] 迁移 v8：共清理 {removed} 行孤儿数据");
        }
    }

    // 写入/更新版本
    conn.execute(
        "INSERT INTO schema_meta (key, value) VALUES ('version', ?1)
         ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        params![SCHEMA_VERSION.to_string()],
    )
    .map_err(|e| format!("写 schema 版本失败：{e}"))?;

    if is_fresh {
        eprintln!("[db] 新建数据库，schema v{SCHEMA_VERSION}");
    } else {
        eprintln!("[db] schema 就绪 v{SCHEMA_VERSION}");
    }

    Ok(())
}

fn open(db_path: &Path) -> Result<Connection, String> {
    let conn = Connection::open(db_path).map_err(|e| format!("打开数据库失败：{e}"))?;
    conn.pragma_update(None, "journal_mode", "WAL")
        .map_err(|e| format!("设置 WAL 失败：{e}"))?;
    // ⚠️ `foreign_keys` 是**每个连接**的开关（不是数据库文件里的属性）。
    // rusqlite 自带的 SQLite 编译时默认打开了它，但本项目历史上显然有路径没生效：
    // 实测用户库里留着 7 个已删除录音的 transcript_segments 孤儿行（父记录早没了）。
    // 所以这里**每个连接**都显式打开，并用单元测试把"删内容必须级联"钉住。
    conn.pragma_update(None, "foreign_keys", "ON")
        .map_err(|e| format!("开启外键失败：{e}"))?;
    // 忙等：SQLite 默认在写锁被占时**立刻**返回 database is locked。
    // 实测（在 data.db 副本上量）：另一个连接持写锁时，UPDATE 0.3ms 就报
    // "database is locked"；设了 busy_timeout 才会等。转写/精校/分析都在写库，
    // 用户此时改名、删内容就会莫名其妙失败，所以让写操作最多等 5 秒。
    conn.busy_timeout(std::time::Duration::from_secs(5))
        .map_err(|e| format!("设置忙等超时失败：{e}"))?;
    Ok(conn)
}

/// 内容元数据 + 缓存状态。用结构体传参，避免十几个位置参数。
#[derive(Debug, Clone, Default)]
pub struct MetaUpdate {
    pub title: Option<String>,
    pub uploader: Option<String>,
    pub duration_sec: Option<f64>,
    pub thumbnail: Option<String>,
    pub webpage_url: String,
    pub detected_lang: Option<String>,
    pub lang_kind: Option<String>,
    pub cue_count: usize,

    // ---- 缓存状态 ----
    /// 是否已缓存平台字幕
    pub has_caption: bool,
    /// 是否已缓存本地转写
    pub has_transcript: bool,
    pub transcript_lang: Option<String>,
    pub transcript_segs: usize,
    pub asr_engine: Option<String>,
    pub audio_path: Option<String>,
}

/// 插入或更新元数据。
///
/// 注意 `has_caption` / `has_transcript` 的处理：只在传入 true 时置 1，
/// 传 false 时**保持原值**（用 MAX 语义），避免一次只更新标题的调用
/// 把已有的缓存标记清掉。
pub fn upsert_videometa(db_path: &Path, video_id: &str, m: &MetaUpdate) -> Result<(), String> {
    let conn = open(db_path)?;
    let now = now_iso();

    conn.execute(
        r#"
        INSERT INTO videometa (
            video_id, title, uploader, duration_sec, thumbnail,
            webpage_url, detected_lang, lang_kind, cue_count,
            has_caption, has_transcript, transcript_lang, transcript_segs,
            asr_engine, audio_path,
            created_at, updated_at
        ) VALUES (
            ?1, ?2, ?3, ?4, ?5,
            ?6, ?7, ?8, ?9,
            ?10, ?11, ?12, ?13,
            ?14, ?15,
            ?16, ?16
        )
        ON CONFLICT(video_id) DO UPDATE SET
            title           = COALESCE(excluded.title, videometa.title),
            uploader        = COALESCE(excluded.uploader, videometa.uploader),
            duration_sec    = COALESCE(excluded.duration_sec, videometa.duration_sec),
            thumbnail       = COALESCE(excluded.thumbnail, videometa.thumbnail),
            webpage_url     = excluded.webpage_url,
            detected_lang   = COALESCE(excluded.detected_lang, videometa.detected_lang),
            lang_kind       = COALESCE(excluded.lang_kind, videometa.lang_kind),
            cue_count       = MAX(excluded.cue_count, videometa.cue_count),
            -- 缓存标记只增不减，避免误清
            has_caption     = MAX(excluded.has_caption, videometa.has_caption),
            has_transcript  = MAX(excluded.has_transcript, videometa.has_transcript),
            transcript_lang = COALESCE(excluded.transcript_lang, videometa.transcript_lang),
            transcript_segs = MAX(excluded.transcript_segs, videometa.transcript_segs),
            asr_engine      = COALESCE(excluded.asr_engine, videometa.asr_engine),
            audio_path      = COALESCE(excluded.audio_path, videometa.audio_path),
            updated_at      = excluded.updated_at
        "#,
        params![
            video_id,
            m.title,
            m.uploader,
            m.duration_sec,
            m.thumbnail,
            m.webpage_url,
            m.detected_lang,
            m.lang_kind,
            m.cue_count as i64,
            m.has_caption as i64,
            m.has_transcript as i64,
            m.transcript_lang,
            m.transcript_segs as i64,
            m.asr_engine,
            m.audio_path,
            now,
        ],
    )
    .map_err(|e| format!("写入视频元数据失败：{e}"))?;

    Ok(())
}

/// 缓存状态查询结果
#[derive(Debug, Clone, Default, serde::Serialize)]
pub struct CacheState {
    pub exists: bool,
    pub has_caption: bool,
    pub has_transcript: bool,
    pub transcript_lang: Option<String>,
    pub transcript_segs: i64,
    pub cue_count: i64,
    pub audio_path: Option<String>,
    pub title: Option<String>,
    pub duration_sec: Option<f64>,
}

/// 查一个内容是否已经处理过。**这是避免重复转写的入口。**
pub fn cache_state(db_path: &Path, video_id: &str) -> Result<CacheState, String> {
    let conn = open(db_path)?;
    let row = conn
        .query_row(
            r#"
            SELECT has_caption, has_transcript, transcript_lang, transcript_segs,
                   cue_count, audio_path, title, duration_sec
            FROM videometa WHERE video_id = ?1
            "#,
            params![video_id],
            |row| {
                Ok(CacheState {
                    exists: true,
                    has_caption: row.get::<_, i64>(0)? != 0,
                    has_transcript: row.get::<_, i64>(1)? != 0,
                    transcript_lang: row.get(2)?,
                    transcript_segs: row.get(3)?,
                    cue_count: row.get(4)?,
                    audio_path: row.get(5)?,
                    title: row.get(6)?,
                    duration_sec: row.get(7)?,
                })
            },
        )
        .optional()
        .map_err(|e| format!("查询缓存状态失败：{e}"))?;

    Ok(row.unwrap_or_default())
}

/// 保存平台字幕（覆盖式：先删后插，保证幂等）
pub fn save_caption_cues(
    db_path: &Path,
    video_id: &str,
    cues: &[crate::models::SubtitleCue],
) -> Result<(), String> {
    let mut conn = open(db_path)?;
    let tx = conn
        .transaction()
        .map_err(|e| format!("开启事务失败：{e}"))?;

    tx.execute(
        "DELETE FROM caption_cues WHERE video_id = ?1",
        params![video_id],
    )
    .map_err(|e| format!("清理旧字幕失败：{e}"))?;

    {
        let mut stmt = tx
            .prepare(
                "INSERT INTO caption_cues (video_id, idx, start_ms, end_ms, text)
                 VALUES (?1, ?2, ?3, ?4, ?5)",
            )
            .map_err(|e| format!("准备插入失败：{e}"))?;

        for (i, c) in cues.iter().enumerate() {
            stmt.execute(params![
                video_id,
                i as i64,
                c.start_ms as i64,
                c.end_ms as i64,
                c.text
            ])
            .map_err(|e| format!("插入字幕失败：{e}"))?;
        }
    }

    tx.commit().map_err(|e| format!("提交失败：{e}"))?;
    Ok(())
}

/// 读取平台字幕
pub fn load_caption_cues(
    db_path: &Path,
    video_id: &str,
) -> Result<Vec<crate::models::SubtitleCue>, String> {
    let conn = open(db_path)?;
    let mut stmt = conn
        .prepare(
            "SELECT idx, start_ms, end_ms, text FROM caption_cues
             WHERE video_id = ?1 ORDER BY idx",
        )
        .map_err(|e| format!("准备查询失败：{e}"))?;

    let rows = stmt
        .query_map(params![video_id], |row| {
            Ok(crate::models::SubtitleCue {
                index: row.get::<_, i64>(0)? as usize,
                start_ms: row.get::<_, i64>(1)? as u64,
                end_ms: row.get::<_, i64>(2)? as u64,
                text: row.get(3)?,
            })
        })
        .map_err(|e| format!("查询字幕失败：{e}"))?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|e| format!("解析字幕失败：{e}"))?;

    Ok(rows)
}

/// 保存本地转写结果（覆盖式）
pub fn save_transcript(
    db_path: &Path,
    video_id: &str,
    source: &str,
    segs: &[crate::models::SubtitleCue],
) -> Result<(), String> {
    let mut conn = open(db_path)?;
    let tx = conn
        .transaction()
        .map_err(|e| format!("开启事务失败：{e}"))?;

    tx.execute(
        "DELETE FROM transcript_segments WHERE video_id = ?1 AND source = ?2",
        params![video_id, source],
    )
    .map_err(|e| format!("清理旧转写失败：{e}"))?;

    {
        let mut stmt = tx
            .prepare(
                "INSERT INTO transcript_segments
                 (video_id, seg_index, start_ms, end_ms, text, source)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            )
            .map_err(|e| format!("准备插入失败：{e}"))?;

        for (i, s) in segs.iter().enumerate() {
            stmt.execute(params![
                video_id,
                i as i64,
                s.start_ms as i64,
                s.end_ms as i64,
                s.text,
                source
            ])
            .map_err(|e| format!("插入转写失败：{e}"))?;
        }
    }

    tx.commit().map_err(|e| format!("提交失败：{e}"))?;
    Ok(())
}

/// 读取本地转写结果
pub fn load_transcript(
    db_path: &Path,
    video_id: &str,
    source: &str,
) -> Result<Vec<crate::models::SubtitleCue>, String> {
    let conn = open(db_path)?;
    let mut stmt = conn
        .prepare(
            "SELECT seg_index, start_ms, end_ms, text FROM transcript_segments
             WHERE video_id = ?1 AND source = ?2 ORDER BY seg_index",
        )
        .map_err(|e| format!("准备查询失败：{e}"))?;

    let rows = stmt
        .query_map(params![video_id, source], |row| {
            Ok(crate::models::SubtitleCue {
                index: row.get::<_, i64>(0)? as usize,
                start_ms: row.get::<_, i64>(1)? as u64,
                end_ms: row.get::<_, i64>(2)? as u64,
                text: row.get(3)?,
            })
        })
        .map_err(|e| format!("查询转写失败：{e}"))?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|e| format!("解析转写失败：{e}"))?;

    Ok(rows)
}

/// 界面该显示哪一份转写稿：**有精校稿就用精校稿，否则用实时稿**。
///
/// ⚠️ 存在的理由（2026-09-30 修的一个真 bug）：`transcript_segments` 里
/// `refined`（精校）与 `realtime`（实时缓存）是**同一张表的两套行**，
/// 各自都有 `seg_index`（都从 0 开始）。以前读译文时不区分来源，
/// 于是 563 段精校 + 201 段实时 = **764 行**被一起读出来，
/// 和 563 段的原文列表按下标一配 —— 意大利语原文下面写着**另一句的**中文
/// （用户截图：`credenzioni` 那句下面是「蛋糕对我来说有点」；
///  按钮还显示「重新翻译（764/563）」，764 > 563 本身就是证据）。
/// 现在原文与译文必须用**同一个来源**，这个函数就是那个唯一来源的判据。
pub fn display_transcript_source(db_path: &Path, video_id: &str) -> String {
    let has = |want: &str| {
        transcript_sources(db_path, video_id)
            .map(|v| v.iter().any(|(s, n)| s == want && *n > 0))
            .unwrap_or(false)
    };
    if has("refined") {
        "refined".to_string()
    } else {
        "realtime".to_string()
    }
}

/// 保存某条字幕/转写的译文。
///
/// `source` 同样只对 `transcript_segments` 有意义：**不加来源过滤会把精校与实时
/// 两套行一起改掉**（同一下标各有一行），于是实时稿上会冒出精校稿的译文。
pub fn save_cue_translations(
    db_path: &Path,
    video_id: &str,
    source_kind: &str,
    source: &str,
    translations: &[String],
) -> Result<(), String> {
    let table = match source_kind {
        "caption" => "caption_cues",
        _ => "transcript_segments",
    };
    let key_col = if source_kind == "caption" { "idx" } else { "seg_index" };
    let by_source = source_kind != "caption";

    let mut conn = open(db_path)?;
    let tx = conn
        .transaction()
        .map_err(|e| format!("开启事务失败：{e}"))?;

    {
        let sql = if by_source {
            format!(
                "UPDATE {table} SET translation = ?1 WHERE video_id = ?2 AND {key_col} = ?3 \
                 AND source = ?4"
            )
        } else {
            format!("UPDATE {table} SET translation = ?1 WHERE video_id = ?2 AND {key_col} = ?3")
        };
        let mut stmt = tx.prepare(&sql).map_err(|e| format!("准备更新失败：{e}"))?;
        for (i, t) in translations.iter().enumerate() {
            // 空译文写成 NULL：让"没有译文"在库里就是一种状态，
            // 而不是 "" 和 NULL 两种（合并去重时要判断它，界面也按 falsy 算）。
            let val: Option<&str> = if t.trim().is_empty() { None } else { Some(t.as_str()) };
            if by_source {
                stmt.execute(params![val, video_id, i as i64, source])
                    .map_err(|e| format!("写入译文失败：{e}"))?;
            } else {
                stmt.execute(params![val, video_id, i as i64])
                    .map_err(|e| format!("写入译文失败：{e}"))?;
            }
        }
    }

    tx.commit().map_err(|e| format!("提交失败：{e}"))?;
    Ok(())
}

/// 把某个 (内容, 来源) 的转写稿里**连续一模一样的段**合并掉，返回被合并掉的段数。
///
/// 为什么要有它（用户 2026-09-30：「我要的不是这一次避免，而是以后也要避免，
/// 绝对不能出现」）：落库时合并只能管**新产生**的稿子；库里已经存下的、
/// 以及任何"绕过落库那条路"写进来的重复段，都得有个统一的地方收拾。
/// 这个函数就是那个地方，并且在启动时对所有内容跑一遍（`dedupe_all_transcripts`）。
///
/// 三件必须一起做的事（少一件都会留下错位）：
///   1. 合并段本身（判据复用 `models::same_run`，与落库那条路完全同一套规则）；
///   2. **译文跟着走**：合并时如果保留的那条没有译文、被合并的某条有，就把译文带过来
///      （否则用户会看到"本来有译文的那句突然没了译文"）；
///   3. **标记（☆）重映射**：标记是按 `seg_index` 存的，合并后下标会前移，
///      不重映射就会指到别的句子上去。合并后落在同一条上的多个标记去重。
pub fn dedupe_transcript(db_path: &Path, video_id: &str, source: &str) -> Result<usize, String> {
    let mut conn = open(db_path)?;
    let rows: Vec<(i64, u64, u64, String, Option<String>)> = {
        let mut stmt = conn
            .prepare(
                "SELECT seg_index, start_ms, end_ms, text, translation FROM transcript_segments
                 WHERE video_id = ?1 AND source = ?2 ORDER BY seg_index",
            )
            .map_err(|e| format!("准备查询失败：{e}"))?;
        let it = stmt
            .query_map(params![video_id, source], |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, i64>(1)? as u64,
                    r.get::<_, i64>(2)? as u64,
                    r.get::<_, String>(3)?,
                    r.get::<_, Option<String>>(4)?,
                ))
            })
            .map_err(|e| format!("查询失败：{e}"))?;
        it.collect::<Result<Vec<_>, _>>()
            .map_err(|e| format!("解析失败：{e}"))?
    };
    if rows.len() < 2 {
        return Ok(0);
    }

    // ---- 1+2. 合并（并带上译文）----
    fn nonempty(t: Option<&str>) -> bool {
        t.map(|s| !s.trim().is_empty()).unwrap_or(false)
    }
    struct Kept {
        start: u64,
        end: u64,
        text: String,
        translation: Option<String>,
    }
    let mut kept: Vec<Kept> = Vec::with_capacity(rows.len());
    let mut map: Vec<usize> = Vec::with_capacity(rows.len()); // 旧下标 → 新下标
    for (_idx, start, end, text, tr) in &rows {
        let merge_into_prev = kept
            .last()
            .map(|p| crate::models::same_run(p.end, &p.text, *start, text))
            .unwrap_or(false);
        if merge_into_prev {
            let p = kept.last_mut().expect("刚判断过非空");
            p.end = p.end.max(*end);
            // 空字符串等同于"没有译文"（翻译那边"丢弃退化译文"就是写成空的，
            // 界面的 `filter(Boolean)` 也是这么算的）。合并时优先保留有内容的那个。
            if !nonempty(p.translation.as_deref()) && nonempty(tr.as_deref()) {
                p.translation = tr.clone();
            }
            map.push(kept.len() - 1);
        } else {
            kept.push(Kept {
                start: *start,
                end: *end,
                text: text.clone(),
                translation: tr.clone(),
            });
            map.push(kept.len() - 1);
        }
    }
    let dropped = rows.len() - kept.len();
    if dropped == 0 {
        return Ok(0); // 没有可合并的：一个字都不写（别动用户数据）
    }

    // ---- 标记重映射（在同一个事务里做）----
    let marks: Vec<(i64, Option<String>, String)> = {
        let mut stmt = conn
            .prepare(
                "SELECT seg_index, note, created_at FROM marks
                 WHERE video_id = ?1 AND source = ?2 ORDER BY seg_index",
            )
            .map_err(|e| format!("准备查询标记失败：{e}"))?;
        let it = stmt
            .query_map(params![video_id, source], |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, Option<String>>(1)?,
                    r.get::<_, String>(2)?,
                ))
            })
            .map_err(|e| format!("查询标记失败：{e}"))?;
        it.collect::<Result<Vec<_>, _>>()
            .map_err(|e| format!("解析标记失败：{e}"))?
    };
    let mut new_marks: Vec<(i64, Option<String>, String)> = Vec::new();
    let had_marks = !marks.is_empty();
    for (idx, note, created) in marks {
        let old = idx.max(0) as usize;
        let Some(target) = map.get(old) else { continue };
        if new_marks.iter().any(|(i, _, _)| *i == *target as i64) {
            continue; // 两个标记并到同一条上：留一个就够（主键不许重复）
        }
        new_marks.push((*target as i64, note, created));
    }

    let tx = conn
        .transaction()
        .map_err(|e| format!("开启事务失败：{e}"))?;
    tx.execute(
        "DELETE FROM transcript_segments WHERE video_id = ?1 AND source = ?2",
        params![video_id, source],
    )
    .map_err(|e| format!("清理旧转写失败：{e}"))?;
    {
        let mut stmt = tx
            .prepare(
                "INSERT INTO transcript_segments
                 (video_id, seg_index, start_ms, end_ms, text, translation, source)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            )
            .map_err(|e| format!("准备插入失败：{e}"))?;
        for (i, k) in kept.iter().enumerate() {
            stmt.execute(params![
                video_id,
                i as i64,
                k.start as i64,
                k.end as i64,
                k.text,
                k.translation,
                source
            ])
            .map_err(|e| format!("写入合并后的转写失败：{e}"))?;
        }
    }
    if had_marks {
        tx.execute(
            "DELETE FROM marks WHERE video_id = ?1 AND source = ?2",
            params![video_id, source],
        )
        .map_err(|e| format!("清理旧标记失败：{e}"))?;
        let mut stmt = tx
            .prepare(
                "INSERT INTO marks (video_id, seg_index, source, note, created_at)
                 VALUES (?1, ?2, ?3, ?4, ?5)",
            )
            .map_err(|e| format!("准备插入标记失败：{e}"))?;
        for (idx, note, created) in &new_marks {
            stmt.execute(params![video_id, idx, source, note, created])
                .map_err(|e| format!("重映射标记失败：{e}"))?;
        }
    }
    tx.commit().map_err(|e| format!("提交失败：{e}"))?;
    Ok(dropped)
}

/// 对所有内容、两种来源都跑一遍去重（启动时后台跑；也用于一次性清理）。
/// 返回 (处理的内容数, 合并掉的段数)。
pub fn dedupe_all_transcripts(db_path: &Path) -> Result<(usize, usize), String> {
    let conn = open(db_path)?;
    let vids: Vec<String> = {
        let mut stmt = conn
            .prepare("SELECT DISTINCT video_id FROM transcript_segments")
            .map_err(|e| format!("准备查询失败：{e}"))?;
        let it = stmt
            .query_map([], |r| r.get::<_, String>(0))
            .map_err(|e| format!("查询失败：{e}"))?;
        it.collect::<Result<Vec<_>, _>>()
            .map_err(|e| format!("解析失败：{e}"))?
    };
    drop(conn);

    let mut touched = 0usize;
    let mut total = 0usize;
    for vid in vids {
        let mut hit = 0usize;
        for src in ["refined", "realtime"] {
            match dedupe_transcript(db_path, &vid, src) {
                Ok(n) => hit += n,
                Err(e) => eprintln!("[dedupe] {vid}/{src} 合并失败：{e}"),
            }
        }
        if hit > 0 {
            touched += 1;
            total += hit;
            eprintln!("[dedupe] {vid}：合并掉 {hit} 条完全重复的段");
        }
    }
    Ok((touched, total))
}

/// 清空某个来源的转写行（重新精校时用）。
pub fn clear_transcript(db_path: &Path, video_id: &str, source: &str) -> Result<(), String> {
    let conn = open(db_path)?;
    conn.execute(
        "DELETE FROM transcript_segments WHERE video_id = ?1 AND source = ?2",
        params![video_id, source],
    )
    .map_err(|e| format!("清空旧转写失败：{e}"))?;
    Ok(())
}

/// 精校进度的状态值（与 `videometa.refine_state` 一一对应）。
///
/// 2026-10-03 扩成一整套状态机（用户报"点暂停没反应/完成后还有暂停按钮"）：
///   * `''`           没跑过
///   * `queued`       已排队、还没轮到（界面：「排队中」+ 可取消排队）
///   * `running`      正在跑（界面：「精校中」+ 暂停）
///   * `pausing`      点了暂停、当前块还在跑（界面：「正在暂停…」+ 按钮禁用）
///   * `paused`       已停住、进度已落盘（界面：「已暂停」+ 继续）
///   * `resuming`     点了继续、任务正在起（界面：「继续中…」+ 按钮禁用）
///   * `done`         全部跑完（界面：**不显示暂停/继续**，只有「重新精校」等完成态操作）
///   * `failed`       出错（含"暂停超时"）→ 界面显示原因 + 重新精校
///   * `frozen_import` 因导入音频抢资源被冻结 → 界面显示「因导入音频已冻结」+ 继续/保持冻结
pub const REFINE_IDLE: &str = "";
pub const REFINE_QUEUED: &str = "queued";
pub const REFINE_RUNNING: &str = "running";
pub const REFINE_PAUSING: &str = "pausing";
pub const REFINE_PAUSED: &str = "paused";
pub const REFINE_RESUMING: &str = "resuming";
pub const REFINE_DONE: &str = "done";
pub const REFINE_FAILED: &str = "failed";
pub const REFINE_FROZEN_IMPORT: &str = "frozen_import";

/// 写精校进度（毫秒 + 状态）。**每次写完立刻落盘**：
/// 用户点「暂停」之后可能会直接关 App，进度只能靠这一行数据活着。
pub fn set_refine_progress(
    db_path: &Path,
    video_id: &str,
    done_ms: i64,
    state: &str,
) -> Result<(), String> {
    let conn = open(db_path)?;
    conn.execute(
        "UPDATE videometa SET refine_done_ms = ?2, refine_state = ?3, refine_updated_at = ?4 \
         WHERE video_id = ?1",
        params![video_id, done_ms, state, crate::record::chrono_like_now()],
    )
    .map_err(|e| format!("写精校进度失败：{e}"))?;
    Ok(())
}

/// 只改状态与说明（进度不动）。界面按钮全部由它驱动，所以**每次状态变化都要写**。
pub fn set_refine_state(
    db_path: &Path,
    video_id: &str,
    state: &str,
    note: &str,
) -> Result<(), String> {
    let conn = open(db_path)?;
    conn.execute(
        "UPDATE videometa SET refine_state = ?2, refine_note = ?3, refine_updated_at = ?4 \
         WHERE video_id = ?1",
        params![video_id, state, note, crate::record::chrono_like_now()],
    )
    .map_err(|e| format!("写精校状态失败：{e}"))?;
    Ok(())
}

/// 读精校进度：(已处理毫秒, 状态)
pub fn refine_progress(db_path: &Path, video_id: &str) -> Result<(i64, String), String> {
    let (ms, st, _note, _at) = refine_progress_full(db_path, video_id)?;
    Ok((ms, st))
}

/// 读完整精校状态：(已处理毫秒, 状态, 说明/暂停原因, 最后更新时间)
pub fn refine_progress_full(
    db_path: &Path,
    video_id: &str,
) -> Result<(i64, String, String, String), String> {
    let conn = open(db_path)?;
    let mut stmt = conn
        .prepare(
            "SELECT refine_done_ms, refine_state, refine_note, refine_updated_at \
             FROM videometa WHERE video_id = ?1",
        )
        .map_err(|e| format!("准备查询失败：{e}"))?;
    let row = stmt
        .query_row(params![video_id], |r| {
            Ok((
                r.get::<_, i64>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, String>(3)?,
            ))
        })
        .optional()
        .map_err(|e| format!("查询精校进度失败：{e}"))?;
    Ok(row.unwrap_or((0, REFINE_IDLE.to_string(), String::new(), String::new())))
}

/// 因导入音频而**冻结**所有正在跑的精校，返回被冻结的 video_id 列表。
///
/// 为什么要有它（用户 2026-10-03 的 bug②）：转写与精校共用一个工作进程，
/// 导入音频时精校拿不到算力，界面上却什么都不显示 —— 用户以为"卡死了，
/// 也不知道这些任务还在不在跑"。冻结 = 明确写状态 + 说明，界面能看到、能控制。
pub fn freeze_running_refines(db_path: &Path, note: &str) -> Result<Vec<String>, String> {
    let conn = open(db_path)?;
    let ids: Vec<String> = {
        let mut stmt = conn
            .prepare(
                "SELECT video_id FROM videometa WHERE refine_state IN (?1, ?2, ?3, ?4)",
            )
            .map_err(|e| format!("准备查询失败：{e}"))?;
        let rows = stmt
            .query_map(
                params![
                    REFINE_RUNNING,
                    REFINE_PAUSING,
                    REFINE_QUEUED,
                    REFINE_RESUMING
                ],
                |r| r.get::<_, String>(0),
            )
            .map_err(|e| format!("查询正在精校的内容失败：{e}"))?;
        rows.filter_map(|r| r.ok()).collect()
    };
    for id in &ids {
        set_refine_state(db_path, id, REFINE_FROZEN_IMPORT, note)?;
    }
    Ok(ids)
}

/// 导入结束：把**仍处于冻结**的那些任务返回给调用方（它去把它们接着跑起来）。
///
/// ⚠️ 只处理"还冻着"的：如果用户在导入期间手动点了「暂停」或「继续」，
/// 状态已经不是 `frozen_import`，这里**绝不覆盖**用户的选择（用户明确要求）。
pub fn take_still_frozen(db_path: &Path) -> Result<Vec<String>, String> {
    let conn = open(db_path)?;
    let mut stmt = conn
        .prepare("SELECT video_id FROM videometa WHERE refine_state = ?1")
        .map_err(|e| format!("准备查询失败：{e}"))?;
    let ids: Vec<String> = stmt
        .query_map(params![REFINE_FROZEN_IMPORT], |r| r.get::<_, String>(0))
        .map_err(|e| format!("查询冻结任务失败：{e}"))?
        .filter_map(|r| r.ok())
        .collect();
    Ok(ids)
}

/// 启动时的收尾：把"上次崩溃/被杀留下的 running"改判为 paused。
///
/// 不这么做的话，那条内容会永远显示「正在精校…」却没有任何任务在跑
/// （界面按钮也会一直是"忙"），用户只能重新精校一遍 —— 而进度其实就在库里。
/// 返回改判的条数。
pub fn demote_stale_refine_running(db_path: &Path) -> Result<usize, String> {
    let conn = open(db_path)?;
    let n = conn
        .execute(
            // 2026-10-03：`pausing` / `resuming` / `frozen_import` 同样是"进程内状态"，
            // 被杀之后都不可能有任务在跑 —— 一起改判为 paused（可继续），
            // 否则界面会永远显示"正在暂停…"却没人动。
            "UPDATE videometa SET refine_state = ?1, refine_note = '程序上次被中断，已改为可继续', \
             refine_updated_at = ?3 WHERE refine_state IN (?2, 'pausing', 'resuming', 'frozen_import')",
            params![REFINE_PAUSED, REFINE_RUNNING, crate::record::chrono_like_now()],
        )
        .map_err(|e| format!("改判残留精校状态失败：{e}"))?;
    Ok(n)
}

/// 追加一批转写段（**续跑用**）：不删已有行，从 `from_index` 开始往后接。
///
/// 与 `save_transcript`（先删同来源再写）的分工：
///   · 首次/整份重转 → `save_transcript`；
///   · 暂停后继续跑的分块 → 这个函数（已完成的段不能丢）。
pub fn append_transcript(
    db_path: &Path,
    video_id: &str,
    source: &str,
    from_index: usize,
    segs: &[crate::models::SubtitleCue],
) -> Result<(), String> {
    let mut conn = open(db_path)?;
    let tx = conn
        .transaction()
        .map_err(|e| format!("开启事务失败：{e}"))?;
    {
        let mut stmt = tx
            .prepare(
                "INSERT OR REPLACE INTO transcript_segments
                 (video_id, seg_index, start_ms, end_ms, text, source)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            )
            .map_err(|e| format!("准备插入失败：{e}"))?;
        for (i, s) in segs.iter().enumerate() {
            stmt.execute(params![
                video_id,
                (from_index + i) as i64,
                s.start_ms as i64,
                s.end_ms as i64,
                s.text,
                source
            ])
            .map_err(|e| format!("追加转写失败：{e}"))?;
        }
    }
    tx.commit().map_err(|e| format!("提交失败：{e}"))?;
    Ok(())
}

/// 读取带译文的字幕/转写。
///
/// `source` 只对 `transcript_segments` 有意义（`caption_cues` 只有一套，传什么都行）：
/// 传 `"refined"` / `"realtime"` 就只读那一份。
/// **不加来源过滤会把两套稿子混在一起**（见 `display_transcript_source` 的说明），
/// 所以这里改成必须显式传来源，避免下一个人又写成"读出全部"。
pub fn load_with_translation(
    db_path: &Path,
    video_id: &str,
    source_kind: &str,
    source: &str,
) -> Result<Vec<(crate::models::SubtitleCue, Option<String>)>, String> {
    let (table, key_col, by_source) = if source_kind == "caption" {
        ("caption_cues", "idx", false)
    } else {
        ("transcript_segments", "seg_index", true)
    };

    let conn = open(db_path)?;
    let mut sql = format!(
        "SELECT {key_col}, start_ms, end_ms, text, translation FROM {table}
         WHERE video_id = ?1"
    );
    if by_source {
        sql.push_str(" AND source = ?2");
    }
    sql.push_str(&format!(" ORDER BY {key_col}"));
    let mut stmt = conn.prepare(&sql).map_err(|e| format!("准备查询失败：{e}"))?;

    let rows = stmt
        .query_map(params![video_id, source], |row| {
            Ok((
                crate::models::SubtitleCue {
                    index: row.get::<_, i64>(0)? as usize,
                    start_ms: row.get::<_, i64>(1)? as u64,
                    end_ms: row.get::<_, i64>(2)? as u64,
                    text: row.get(3)?,
                },
                row.get::<_, Option<String>>(4)?,
            ))
        })
        .map_err(|e| format!("查询失败：{e}"))?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|e| format!("解析失败：{e}"))?;

    Ok(rows)
}

/// 历史记录，按创建时间倒序
pub fn list_history(db_path: &Path, limit: usize) -> Result<Vec<HistoryRow>, String> {
    let conn = open(db_path)?;
    let mut stmt = conn
        .prepare(
            r#"
            SELECT video_id, title, uploader, duration_sec,
                   detected_lang, cue_count, created_at,
                   has_caption, has_transcript, transcript_lang, transcript_segs,
                   folder_id, favorite
            FROM videometa
            ORDER BY created_at DESC
            LIMIT ?1
            "#,
        )
        .map_err(|e| format!("准备查询失败：{e}"))?;

    let rows = stmt
        .query_map(params![limit as i64], |row| {
            Ok(HistoryRow {
                video_id: row.get(0)?,
                title: row.get(1)?,
                uploader: row.get(2)?,
                duration_sec: row.get(3)?,
                detected_lang: row.get(4)?,
                cue_count: row.get(5)?,
                created_at: row.get(6)?,
                has_caption: row.get::<_, i64>(7)? != 0,
                has_transcript: row.get::<_, i64>(8)? != 0,
                transcript_lang: row.get(9)?,
                transcript_segs: row.get(10)?,
                folder_id: row.get(11)?,
                favorite: row.get::<_, i64>(12)? != 0,
            })
        })
        .map_err(|e| format!("查询历史失败：{e}"))?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|e| format!("解析历史记录失败：{e}"))?;

    Ok(rows)
}

/// 查询某个视频的完整元数据（含缓存标记）
pub fn get_videometa(db_path: &Path, video_id: &str) -> Result<Option<HistoryRow>, String> {
    let conn = open(db_path)?;
    let row = conn
        .query_row(
            r#"
            SELECT video_id, title, uploader, duration_sec,
                   detected_lang, cue_count, created_at,
                   has_caption, has_transcript, transcript_lang, transcript_segs,
                   folder_id, favorite
            FROM videometa WHERE video_id = ?1
            "#,
            params![video_id],
            |row| {
                Ok(HistoryRow {
                    video_id: row.get(0)?,
                    title: row.get(1)?,
                    uploader: row.get(2)?,
                    duration_sec: row.get(3)?,
                    detected_lang: row.get(4)?,
                    cue_count: row.get(5)?,
                    created_at: row.get(6)?,
                    has_caption: row.get::<_, i64>(7)? != 0,
                    has_transcript: row.get::<_, i64>(8)? != 0,
                    transcript_lang: row.get(9)?,
                    transcript_segs: row.get(10)?,
                    folder_id: row.get(11)?,
                    favorite: row.get::<_, i64>(12)? != 0,
                })
            },
        )
        .optional()
        .map_err(|e| format!("查询视频元数据失败：{e}"))?;

    Ok(row)
}

/// 数据根目录下的路径拼接工具
pub fn data_path(root: &Path, parts: &[&str]) -> PathBuf {
    let mut p = root.to_path_buf();
    for part in parts {
        p.push(part);
    }
    p
}

// ---------------------------------------------------------------------------
// 「没听懂」标记（v9）
//
// 用户 2026-09 要求：复习时能自己标记不懂的地方，再让 AI 归纳。
// 这些标记是**用户原始数据**，跟分析产物（可重新生成的派生数据）分开存。
// ---------------------------------------------------------------------------

/// 一条标记（给前端用）
#[derive(Debug, Clone, serde::Serialize)]
pub struct Mark {
    pub seg_index: i64,
    pub source: String,
    pub note: Option<String>,
    pub created_at: String,
}

/// 某个内容的全部标记，按段号排序（前端据此高亮与过滤）
pub fn list_marks(db_path: &Path, video_id: &str) -> Result<Vec<Mark>, String> {
    let conn = open(db_path)?;
    let mut stmt = conn
        .prepare(
            "SELECT seg_index, source, note, created_at FROM marks \
             WHERE video_id = ?1 ORDER BY seg_index",
        )
        .map_err(|e| format!("准备查询标记失败：{e}"))?;
    let rows = stmt
        .query_map(params![video_id], |r| {
            Ok(Mark {
                seg_index: r.get(0)?,
                source: r.get(1)?,
                note: r.get(2)?,
                created_at: r.get(3)?,
            })
        })
        .map_err(|e| format!("查询标记失败：{e}"))?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|e| format!("解析标记失败：{e}"))?;
    Ok(rows)
}

/// 标记 / 取消标记一段。返回**当前是否已标记**（前端不用自己猜状态）。
///
/// 用 INSERT OR IGNORE + DELETE 两条语句实现"切换"，
/// 而不是先查再写：多一次往返没必要，而且并发下查-写之间会有窗口。
pub fn set_mark(
    db_path: &Path,
    video_id: &str,
    seg_index: i64,
    source: &str,
    marked: bool,
) -> Result<bool, String> {
    let conn = open(db_path)?;
    if marked {
        conn.execute(
            "INSERT OR IGNORE INTO marks (video_id, seg_index, source, note, created_at) \
             VALUES (?1, ?2, ?3, NULL, ?4)",
            params![video_id, seg_index, source, now_iso()],
        )
        .map_err(|e| format!("写入标记失败：{e}"))?;
    } else {
        conn.execute(
            "DELETE FROM marks WHERE video_id = ?1 AND seg_index = ?2 AND source = ?3",
            params![video_id, seg_index, source],
        )
        .map_err(|e| format!("取消标记失败：{e}"))?;
    }
    Ok(marked)
}

/// 清空某个内容的全部标记（用户点"清空标记"时用）
pub fn clear_marks(db_path: &Path, video_id: &str) -> Result<usize, String> {
    let conn = open(db_path)?;
    let n = conn
        .execute("DELETE FROM marks WHERE video_id = ?1", params![video_id])
        .map_err(|e| format!("清空标记失败：{e}"))?;
    Ok(n)
}

/// 标记的指纹（进分析缓存键）：标记变了，答疑结果就该重算。
///
/// 只取 (段号, 来源) 排序后的串 —— 备注改字不影响答疑用的上下文？
/// 会影响（备注是给用户自己看的，不进提示词），所以这里刻意**不含 note**。
pub fn marks_fingerprint(db_path: &Path, video_id: &str) -> Result<String, String> {
    let conn = open(db_path)?;
    let mut stmt = conn
        .prepare("SELECT seg_index, source FROM marks WHERE video_id = ?1 ORDER BY seg_index, source")
        .map_err(|e| format!("准备查询标记失败：{e}"))?;
    let mut parts: Vec<String> = Vec::new();
    let rows = stmt
        .query_map(params![video_id], |r| {
            Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))
        })
        .map_err(|e| format!("查询标记失败：{e}"))?;
    for row in rows {
        let (i, s) = row.map_err(|e| format!("解析标记失败：{e}"))?;
        parts.push(format!("{i}:{s}"));
    }
    Ok(if parts.is_empty() {
        "none".to_string()
    } else {
        parts.join(",")
    })
}

/// 如果表里没有这一列就加上（幂等迁移，可反复调用）。
/// SQLite 没有 `ADD COLUMN IF NOT EXISTS`，所以先查 PRAGMA。
fn ensure_column(conn: &Connection, table: &str, column: &str, decl: &str) -> Result<(), String> {
    let sql = format!("PRAGMA table_info({table})");
    let mut stmt = conn
        .prepare(&sql)
        .map_err(|e| format!("查询表结构失败：{e}"))?;
    let exists = stmt
        .query_map([], |row| row.get::<_, String>(1))
        .map_err(|e| format!("读取列名失败：{e}"))?
        .filter_map(|r| r.ok())
        .any(|name| name == column);
    drop(stmt);

    if exists {
        return Ok(());
    }

    let alter = format!("ALTER TABLE {table} ADD COLUMN {column} {decl}");
    conn.execute(&alter, [])
        .map_err(|e| format!("加列 {table}.{column} 失败：{e}"))?;
    eprintln!("[db] 迁移：{table} 新增列 {column}");
    Ok(())
}

/// 删除一个内容的全部数据库记录。
/// caption_cues 与 transcript_segments 通过外键 ON DELETE CASCADE 自动清理。
pub fn delete_content(db_path: &Path, video_id: &str) -> Result<(), String> {
    let conn = open(db_path)?;
    conn.execute("DELETE FROM videometa WHERE video_id = ?1", params![video_id])
        .map_err(|e| format!("删除记录失败：{e}"))?;
    Ok(())
}

/// 重命名内容（只改显示标题，不动 video_id —— 那是主键，
/// 也是磁盘目录名与所有缓存的关联键）
pub fn rename_content(db_path: &Path, video_id: &str, title: &str) -> Result<(), String> {
    let title = title.trim();
    if title.is_empty() {
        return Err("名称不能为空".to_string());
    }
    let conn = open(db_path)?;
    conn.execute(
        "UPDATE videometa SET title = ?2, updated_at = ?3 WHERE video_id = ?1",
        params![video_id, title, now_iso()],
    )
    .map_err(|e| format!("重命名失败：{e}"))?;
    Ok(())
}

// ---------------------------------------------------------------------------
// 文件夹（P5+）
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, serde::Serialize)]
pub struct Folder {
    pub id: i64,
    pub name: String,
    pub count: i64,
}

pub fn create_folder(db_path: &Path, name: &str) -> Result<Folder, String> {
    let name = name.trim();
    if name.is_empty() {
        return Err("文件夹名不能为空".to_string());
    }
    let conn = open(db_path)?;
    conn.execute(
        "INSERT INTO folders (name, created_at) VALUES (?1, ?2)",
        params![name, now_iso()],
    )
    .map_err(|e| {
        if e.to_string().contains("UNIQUE") {
            format!("已经有一个叫「{name}」的文件夹了")
        } else {
            format!("创建文件夹失败：{e}")
        }
    })?;
    let id = conn.last_insert_rowid();
    Ok(Folder {
        id,
        name: name.to_string(),
        count: 0,
    })
}

pub fn list_folders(db_path: &Path) -> Result<Vec<Folder>, String> {
    let conn = open(db_path)?;
    let mut stmt = conn
        .prepare(
            "SELECT f.id, f.name,
                    (SELECT COUNT(*) FROM videometa v WHERE v.folder_id = f.id)
             FROM folders f ORDER BY f.name",
        )
        .map_err(|e| format!("准备查询失败：{e}"))?;
    let rows = stmt
        .query_map([], |r| {
            Ok(Folder {
                id: r.get(0)?,
                name: r.get(1)?,
                count: r.get(2)?,
            })
        })
        .map_err(|e| format!("查询文件夹失败：{e}"))?
        .collect::<Result<Vec<_>, _>>()
        .map_err(|e| format!("解析文件夹失败：{e}"))?;
    Ok(rows)
}

pub fn rename_folder(db_path: &Path, id: i64, name: &str) -> Result<(), String> {
    let name = name.trim();
    if name.is_empty() {
        return Err("文件夹名不能为空".to_string());
    }
    let conn = open(db_path)?;
    conn.execute(
        "UPDATE folders SET name = ?2 WHERE id = ?1",
        params![id, name],
    )
    .map_err(|e| {
        if e.to_string().contains("UNIQUE") {
            format!("已经有一个叫「{name}」的文件夹了")
        } else {
            format!("重命名失败：{e}")
        }
    })?;
    Ok(())
}

/// 列出某个文件夹里的全部内容 id。
/// 「删除文件夹及内部全部内容」需要先拿到这些 id，才能去磁盘上删媒体与字幕。
pub fn list_folder_items(db_path: &Path, id: i64) -> Result<Vec<String>, String> {
    let conn = open(db_path)?;
    let mut stmt = conn
        .prepare("SELECT video_id FROM videometa WHERE folder_id = ?1")
        .map_err(|e| format!("准备查询失败：{e}"))?;
    let rows = stmt
        .query_map(params![id], |r| r.get::<_, String>(0))
        .map_err(|e| format!("查询文件夹内容失败：{e}"))?;
    let mut out = Vec::new();
    for r in rows {
        out.push(r.map_err(|e| format!("读取行失败：{e}"))?);
    }
    Ok(out)
}

/// 删除文件夹。里面的内容**不删除**，只是移出文件夹。
pub fn delete_folder(db_path: &Path, id: i64) -> Result<(), String> {
    let conn = open(db_path)?;
    conn.execute(
        "UPDATE videometa SET folder_id = NULL WHERE folder_id = ?1",
        params![id],
    )
    .map_err(|e| format!("移出文件夹失败：{e}"))?;
    conn.execute("DELETE FROM folders WHERE id = ?1", params![id])
        .map_err(|e| format!("删除文件夹失败：{e}"))?;
    Ok(())
}

/// 把内容放进文件夹（None = 移出）
pub fn set_folder(db_path: &Path, video_id: &str, folder_id: Option<i64>) -> Result<(), String> {
    let conn = open(db_path)?;
    conn.execute(
        "UPDATE videometa SET folder_id = ?2, updated_at = ?3 WHERE video_id = ?1",
        params![video_id, folder_id, now_iso()],
    )
    .map_err(|e| format!("移动失败：{e}"))?;
    Ok(())
}

/// 取某个内容的网页地址（从缓存打开时下载视频要用）
pub fn get_webpage_url(db_path: &Path, video_id: &str) -> Option<String> {
    let conn = open(db_path).ok()?;
    conn.query_row(
        "SELECT webpage_url FROM videometa WHERE video_id = ?1",
        params![video_id],
        |r| r.get::<_, String>(0),
    )
    .optional()
    .ok()
    .flatten()
}

/// 只更新 updated_at（缓存命中时刷新一下"最近打开"，不触发任何重算）
pub fn bump_updated_at(db_path: &Path, video_id: &str) -> Result<(), String> {
    if video_id.is_empty() {
        return Ok(());
    }
    let conn = open(db_path)?;
    conn.execute(
        "UPDATE videometa SET updated_at = ?2 WHERE video_id = ?1",
        params![video_id, now_iso()],
    )
    .map_err(|e| format!("刷新时间戳失败：{e}"))?;
    Ok(())
}

/// 生成固定的 ISO 8601 UTC 时间串（YYYY-MM-DDTHH:MM:SSZ）。
/// 不引入 chrono，自己按民用历算法换算，保证字符串排序 == 时间排序。
fn now_iso() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);

    let days = secs.div_euclid(86_400);
    let rem = secs.rem_euclid(86_400);
    let (hh, mm, ss) = (rem / 3600, (rem % 3600) / 60, rem % 60);
    let (y, m, d) = civil_from_days(days);

    format!("{y:04}-{m:02}-{d:02}T{hh:02}:{mm:02}:{ss:02}Z")
}

/// 把"1970-01-01 以来的天数"换算成 (年, 月, 日)。
/// 算法出处：Howard Hinnant 的 civil_from_days。
fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097; // [0, 146096]
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365; // [0, 399]
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100); // [0, 365]
    let mp = (5 * doy + 2) / 153; // [0, 11]
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32; // [1, 31]
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32; // [1, 12]
    let y = if m <= 2 { y + 1 } else { y };
    (y, m, d)
}

// ---------------------------------------------------------------------------
// AI 分析产物（P6-b/c/d）
// ---------------------------------------------------------------------------

/// 列出某个内容有哪些转写来源，以及各自的段数。
///
/// 为什么不写死 'refined'/'realtime'：source 是自由字符串列，
/// 写死会在遇到意外值时静默查不到稿子（分析功能就会误报"没有转写稿"）。
/// 先问数据库"你到底有什么"，再决定用哪个，稳得多。
pub fn transcript_sources(db_path: &Path, video_id: &str) -> Result<Vec<(String, i64)>, String> {
    let conn = open(db_path)?;
    let mut stmt = conn
        .prepare(
            "SELECT source, COUNT(*) FROM transcript_segments
             WHERE video_id = ?1 GROUP BY source",
        )
        .map_err(|e| format!("准备查询失败：{e}"))?;
    let rows = stmt
        .query_map(params![video_id], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, i64>(1)?))
        })
        .map_err(|e| format!("查询转写来源失败：{e}"))?;
    let mut out = Vec::new();
    for r in rows {
        out.push(r.map_err(|e| format!("读取行失败：{e}"))?);
    }
    Ok(out)
}

/// 保存一条分析产物（同 (video_id, kind) 覆盖写）。
///
/// 覆盖是刻意的：换了模型/改了提示词后重新生成，应该替换旧结果，
/// 而不是堆积多份让用户分不清哪份是新的。
/// 标记"这条内容已经有转写稿"，并更新段数。
///
/// 为什么单独一个函数：`upsert_videometa` 是全字段写入，用它来标记会把
/// webpage_url 等字段一起覆盖掉（曾经踩过）。这里只动该动的两列。
/// 写入某条分析的缓存键（生成成功后调用）
pub fn set_analysis_cache_key(
    db_path: &Path,
    video_id: &str,
    kind: &str,
    key: &str,
) -> Result<(), String> {
    let conn = open(db_path)?;
    conn.execute(
        "UPDATE analyses SET cache_key = ?3 WHERE video_id = ?1 AND kind = ?2",
        params![video_id, kind, key],
    )
    .map_err(|e| format!("写入缓存键失败：{e}"))?;
    Ok(())
}

/// 读某条分析的缓存键（用于判断"输入有没有变过"）
pub fn analysis_cache_key(db_path: &Path, video_id: &str, kind: &str) -> Option<String> {
    let conn = open(db_path).ok()?;
    conn.query_row(
        "SELECT cache_key FROM analyses WHERE video_id = ?1 AND kind = ?2",
        params![video_id, kind],
        |r| r.get::<_, Option<String>>(0),
    )
    .optional()
    .ok()
    .flatten()
    .flatten()
}

/// 标记"这条内容已经有转写稿"，并更新段数。
///
/// 为什么单独一个函数：`upsert_videometa` 是全字段写入，用它来标记会把
/// webpage_url 等字段一起覆盖掉（曾经踩过）。这里只动该动的两列。
pub fn mark_transcript_present(db_path: &Path, video_id: &str, segs: usize) -> Result<(), String> {
    let conn = open(db_path)?;
    conn.execute(
        "UPDATE videometa SET has_transcript = 1, transcript_segs = ?2, updated_at = ?3
         WHERE video_id = ?1",
        params![video_id, segs as i64, now_iso()],
    )
    .map_err(|e| format!("更新转写状态失败：{e}"))?;
    Ok(())
}

pub fn save_analysis(
    db_path: &Path,
    video_id: &str,
    kind: &str,
    payload_json: &str,
    model: &str,
    based_on: &str,
) -> Result<(), String> {
    let conn = open(db_path)?;
    conn.execute(
        "INSERT INTO analyses (video_id, kind, payload, model, created_at, based_on)
         VALUES (?1, ?2, ?3, ?4, ?5, ?6)
         ON CONFLICT(video_id, kind) DO UPDATE SET
             payload = excluded.payload,
             model = excluded.model,
             created_at = excluded.created_at,
             based_on = excluded.based_on",
        params![video_id, kind, payload_json, model, now_iso(), based_on],
    )
    .map_err(|e| format!("保存分析结果失败：{e}"))?;
    Ok(())
}

/// 从库里读出来的分析产物：(payload_json, model, created_at, based_on)
///
/// 用别名而不是把四元组散在签名里：`load_analysis` 的返回类型以前是
/// `Result<Option<(String, String, String, Option<String>)>, String>` ——
/// 光看类型根本不知道哪个是哪个（clippy 也报 type_complexity）。
pub type StoredAnalysis = (String, String, String, Option<String>);

/// 读一条分析产物，返回 (payload_json, model, created_at, based_on)
/// `based_on` = 这份分析生成时用的是哪版转写（realtime / refined / NULL=旧记录）
pub fn load_analysis(
    db_path: &Path,
    video_id: &str,
    kind: &str,
) -> Result<Option<StoredAnalysis>, String> {
    let conn = open(db_path)?;
    conn.query_row(
        "SELECT payload, model, created_at, based_on FROM analyses WHERE video_id = ?1 AND kind = ?2",
        params![video_id, kind],
        |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, Option<String>>(3)?,
            ))
        },
    )
    .optional()
    .map_err(|e| format!("读取分析结果失败：{e}"))
}

/// 删除某条内容的分析产物（重跑前先清，或用户手动清）
pub fn delete_analysis(db_path: &Path, video_id: &str, kind: Option<&str>) -> Result<(), String> {
    let conn = open(db_path)?;
    match kind {
        Some(k) => conn.execute(
            "DELETE FROM analyses WHERE video_id = ?1 AND kind = ?2",
            params![video_id, k],
        ),
        None => conn.execute("DELETE FROM analyses WHERE video_id = ?1", params![video_id]),
    }
    .map_err(|e| format!("删除分析结果失败：{e}"))?;
    Ok(())
}

/// 列出某条内容已有哪些分析（给界面显示"已生成/未生成"）
pub fn list_analyses(db_path: &Path, video_id: &str) -> Result<Vec<(String, String)>, String> {
    let conn = open(db_path)?;
    let mut stmt = conn
        .prepare("SELECT kind, created_at FROM analyses WHERE video_id = ?1")
        .map_err(|e| format!("准备查询失败：{e}"))?;
    let rows = stmt
        .query_map(params![video_id], |r| {
            Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?))
        })
        .map_err(|e| format!("查询分析列表失败：{e}"))?;
    let mut out = Vec::new();
    for r in rows {
        out.push(r.map_err(|e| format!("读取行失败：{e}"))?);
    }
    Ok(out)
}
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn iso_format_is_sortable() {
        let s = now_iso();
        assert_eq!(s.len(), 20, "应为 YYYY-MM-DDTHH:MM:SSZ 共 20 字符，实际 {s}");
        assert!(s.ends_with('Z'));
        assert_eq!(&s[4..5], "-");
        assert_eq!(&s[10..11], "T");
    }

    /// 转写来源枚举：不能写死字符串，要能适应意外的 source 值
    #[test]
    fn transcript_sources_lists_what_exists() {
        let dir = std::env::temp_dir().join(format!("tn-src-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        init(&db).unwrap();

        upsert_videometa(
            &db,
            "v1",
            &MetaUpdate {
                title: Some("t".into()),
                webpage_url: "local://v1".into(),
                ..Default::default()
            },
        )
        .unwrap();

        let cue = |i: usize| crate::models::SubtitleCue {
            index: i,
            start_ms: i as u64 * 1000,
            end_ms: i as u64 * 1000 + 500,
            text: format!("riga {i}"),
        };
        // 两条 realtime、三条 refined
        save_transcript(&db, "v1", "realtime", &[cue(0), cue(1)]).unwrap();
        save_transcript(
            &db,
            "v1",
            "refined",
            &[cue(0), cue(1), cue(2)],
        )
        .unwrap();

        let mut src = transcript_sources(&db, "v1").unwrap();
        src.sort();
        assert_eq!(
            src,
            vec![("realtime".to_string(), 2), ("refined".to_string(), 3)],
            "应如实列出两种来源与各自段数"
        );

        // 不存在的来源 → 空列表（而不是报错）
        assert!(transcript_sources(&db, "nope").unwrap().is_empty());

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 库里的"连续重复段"要能合并，而且**译文要跟着走、标记要重映射**。
    /// （2026-09-30 用户截图：同一句连续 11 行 ｜ ☆ 标记是按 seg_index 存的）
    #[test]
    fn dedupe_merges_repeats_and_remaps_marks() {
        let dir = std::env::temp_dir().join(format!("tn-dedupe-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        init(&db).unwrap();
        upsert_videometa(
            &db,
            "v9",
            &MetaUpdate {
                title: Some("t".into()),
                webpage_url: "local://v9".into(),
                ..Default::default()
            },
        )
        .unwrap();

        // 0=正常句，1~3=同一句重复（其中第 2 条才带译文），4=正常句
        let cue = |i: usize, s: u64, t: &str| crate::models::SubtitleCue {
            index: i,
            start_ms: s,
            end_ms: s + 500,
            text: t.to_string(),
        };
        save_transcript(
            &db,
            "v9",
            "refined",
            &[
                cue(0, 0, "prima"),
                cue(1, 1_000, "se è 0"),
                cue(2, 1_500, "se è 0"),
                cue(3, 2_000, "se è 0"),
                cue(4, 3_000, "dopo"),
            ],
        )
        .unwrap();
        // 只有中间那一条有译文（验证合并时会把译文带过来）
        save_cue_translations(&db, "v9", "transcript", "refined", &[
            String::new(),
            String::new(),
            "如果是0".to_string(),
            String::new(),
            String::new(),
        ])
        .unwrap();
        // 标记：#3（重复段里最后一条）与 #4
        set_mark(&db, "v9", 3, "refined", true).unwrap();
        set_mark(&db, "v9", 4, "refined", true).unwrap();

        let dropped = dedupe_transcript(&db, "v9", "refined").unwrap();
        assert_eq!(dropped, 2, "3 条重复应并成 1 条，少 2 条");

        let rows = load_with_translation(&db, "v9", "transcript", "refined").unwrap();
        assert_eq!(rows.len(), 3, "0/重复/4 → 共 3 段");
        assert_eq!(rows[1].0.text, "se è 0");
        assert_eq!(rows[1].0.start_ms, 1_000);
        assert_eq!(rows[1].0.end_ms, 2_500, "时间要覆盖被合并掉的那几条");
        assert_eq!(rows[1].1.as_deref(), Some("如果是0"), "译文不能丢");
        assert_eq!(rows[2].0.index, 2, "下标必须重排连续");

        let marks = list_marks(&db, "v9").unwrap();
        let idx: Vec<i64> = marks.iter().map(|m| m.seg_index).collect();
        assert_eq!(idx, vec![1, 2], "原来的 #3 要跟着并到 #1 上，#4 变 #2");

        // 再跑一次：没有可合并的了 → 一个字都不写、返回 0
        assert_eq!(dedupe_transcript(&db, "v9", "refined").unwrap(), 0);

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 精校进度：新库要有两列（v10 迁移），写读要一致，崩溃残留要能改判。
    /// （2026-09-30 用户 ③：暂停后关 App 也要能从断点继续）
    #[test]
    fn refine_progress_roundtrip_and_stale_demotion() {
        let dir = std::env::temp_dir().join(format!("tn-refine-db-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        init(&db).unwrap();
        upsert_videometa(
            &db,
            "v7",
            &MetaUpdate {
                title: Some("t".into()),
                webpage_url: "local://v7".into(),
                ..Default::default()
            },
        )
        .unwrap();

        // 新库默认：0 / 空状态
        assert_eq!(refine_progress(&db, "v7").unwrap(), (0, REFINE_IDLE.to_string()));
        set_refine_progress(&db, "v7", 90_000, REFINE_RUNNING).unwrap();
        assert_eq!(refine_progress(&db, "v7").unwrap(), (90_000, REFINE_RUNNING.to_string()));
        set_refine_progress(&db, "v7", 90_000, REFINE_PAUSED).unwrap();
        assert_eq!(refine_progress(&db, "v7").unwrap(), (90_000, REFINE_PAUSED.to_string()));

        // 模拟"崩溃留下 running" → 启动时改判为 paused，进度保留
        set_refine_progress(&db, "v7", 120_000, REFINE_RUNNING).unwrap();
        assert_eq!(demote_stale_refine_running(&db).unwrap(), 1);
        assert_eq!(refine_progress(&db, "v7").unwrap(), (120_000, REFINE_PAUSED.to_string()));
        // 再跑一次不重复改（幂等）
        assert_eq!(demote_stale_refine_running(&db).unwrap(), 0);

        // 追加式写入：已有段不许被清掉（续跑的关键）
        let cue = |i: usize, s: u64| crate::models::SubtitleCue {
            index: i,
            start_ms: s,
            end_ms: s + 500,
            text: format!("块{i}"),
        };
        save_transcript(&db, "v7", "refined", &[cue(0, 0)]).unwrap();
        append_transcript(&db, "v7", "refined", 1, &[cue(0, 60_000), cue(1, 61_000)]).unwrap();
        let all = load_transcript(&db, "v7", "refined").unwrap();
        assert_eq!(all.len(), 3, "追加而不是覆盖");
        assert_eq!(all[0].text, "块0");
        assert_eq!(all[2].start_ms, 61_000);

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 隔得远的相同两句不能并（老师真的又讲了一遍）
    #[test]
    fn dedupe_keeps_far_apart_repeats() {        let dir = std::env::temp_dir().join(format!("tn-dedupe-far-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        init(&db).unwrap();
        upsert_videometa(
            &db,
            "v8",
            &MetaUpdate {
                title: Some("t".into()),
                webpage_url: "local://v8".into(),
                ..Default::default()
            },
        )
        .unwrap();
        let cue = |i: usize, s: u64| crate::models::SubtitleCue {
            index: i,
            start_ms: s,
            end_ms: s + 500,
            text: "ok".to_string(),
        };
        save_transcript(&db, "v8", "realtime", &[cue(0, 0), cue(1, 30_000)]).unwrap();
        assert_eq!(dedupe_transcript(&db, "v8", "realtime").unwrap(), 0);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn civil_from_days_epoch() {
        assert_eq!(civil_from_days(0), (1970, 1, 1));
        // 2000-01-01 是第 10957 天
        assert_eq!(civil_from_days(10_957), (2000, 1, 1));
    }

    /// 精校状态机 v11：状态/说明/更新时间要落盘；导入冻结只冻"在跑"的，
    /// 而且**绝不覆盖用户自己的选择**（用户 2026-10-03 的 bug②明确要求）。
    #[test]
    fn refine_state_machine_freeze_and_manual_choice() {
        let dir = std::env::temp_dir().join(format!("tn-refine-sm-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        init(&db).unwrap();
        for id in ["r1", "r2", "r3"] {
            upsert_videometa(
                &db,
                id,
                &MetaUpdate {
                    title: Some(id.into()),
                    webpage_url: format!("local://{id}"),
                    ..Default::default()
                },
            )
            .unwrap();
        }
        // r1 在跑、r2 已暂停（用户手动）、r3 已完成
        set_refine_progress(&db, "r1", 60_000, REFINE_RUNNING).unwrap();
        set_refine_state(&db, "r1", REFINE_RUNNING, "正在精校").unwrap();
        set_refine_state(&db, "r2", REFINE_PAUSED, "用户手动暂停").unwrap();
        set_refine_state(&db, "r3", REFINE_DONE, "").unwrap();

        let (ms, st, note, at) = refine_progress_full(&db, "r1").unwrap();
        assert_eq!(ms, 60_000);
        assert_eq!(st, REFINE_RUNNING);
        assert_eq!(note, "正在精校");
        assert!(!at.is_empty(), "必须写最后更新时间（界面要显示）");

        // 导入音频 → 冻结：只冻在跑的 r1
        let frozen = freeze_running_refines(&db, "因导入音频已冻结").unwrap();
        assert_eq!(frozen, vec!["r1".to_string()]);
        assert_eq!(refine_progress_full(&db, "r1").unwrap().1, REFINE_FROZEN_IMPORT);
        assert_eq!(
            refine_progress_full(&db, "r1").unwrap().2,
            "因导入音频已冻结",
            "冻结原因要写进 note，界面才显示得出来"
        );
        assert_eq!(refine_progress_full(&db, "r2").unwrap().1, REFINE_PAUSED, "手动暂停的不动");
        assert_eq!(refine_progress_full(&db, "r3").unwrap().1, REFINE_DONE, "已完成的不动");

        // 用户在导入期间手动点「继续精校」→ 状态不再是 frozen → 导入结束时不能覆盖它
        set_refine_state(&db, "r1", REFINE_RESUMING, "用户手动继续").unwrap();
        let still = take_still_frozen(&db).unwrap();
        assert!(still.is_empty(), "用户已经自己处理过的，不能再被自动恢复覆盖");
        assert_eq!(refine_progress_full(&db, "r1").unwrap().1, REFINE_RESUMING);

        // 另一种情况：用户没动 → 导入结束应当能拿到它去自动恢复
        set_refine_state(&db, "r1", REFINE_FROZEN_IMPORT, "因导入音频已冻结").unwrap();
        assert_eq!(take_still_frozen(&db).unwrap(), vec!["r1".to_string()]);

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 启动清理：running / pausing / resuming / frozen 都是"进程内状态"，
    /// 被杀之后不可能还有任务在跑 → 一律改判为 paused（可继续），
    /// 否则界面会永远显示「正在暂停…」却没人动。
    #[test]
    fn stale_refine_states_demote_to_paused() {
        let dir = std::env::temp_dir().join(format!("tn-refine-stale-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        init(&db).unwrap();
        for (id, st) in [
            ("a", REFINE_RUNNING),
            ("b", REFINE_PAUSING),
            ("c", REFINE_RESUMING),
            ("d", REFINE_FROZEN_IMPORT),
            ("e", REFINE_DONE),
            ("f", REFINE_PAUSED),
        ] {
            upsert_videometa(
                &db,
                id,
                &MetaUpdate {
                    title: Some(id.into()),
                    webpage_url: format!("local://{id}"),
                    ..Default::default()
                },
            )
            .unwrap();
            set_refine_state(&db, id, st, "").unwrap();
        }
        let n = demote_stale_refine_running(&db).unwrap();
        assert_eq!(n, 4, "running/pausing/resuming/frozen 四种都要改判");
        for id in ["a", "b", "c", "d"] {
            assert_eq!(refine_progress_full(&db, id).unwrap().1, REFINE_PAUSED, "{id} 应改为可继续");
        }
        assert_eq!(refine_progress_full(&db, "e").unwrap().1, REFINE_DONE, "完成的不动");
        assert_eq!(refine_progress_full(&db, "f").unwrap().1, REFINE_PAUSED, "本来就是暂停");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 删内容必须把转写/字幕/分析一并带走。
    ///
    /// 这条以前是**假的**：`PRAGMA foreign_keys` 是每个连接的设置，老代码只在
    /// init() 里开过，delete_content 用的是 open() 的连接 → 级联从没生效，
    /// 用户库里实测留下 7 个已删除录音的 transcript_segments 孤儿行。
    #[test]
    fn delete_content_cascades_on_every_connection() {
        let dir = std::env::temp_dir().join(format!("tn-cascade-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        init(&db).unwrap();

        upsert_videometa(
            &db,
            "v1",
            &MetaUpdate {
                title: Some("t".into()),
                webpage_url: "local://v1".into(),
                ..Default::default()
            },
        )
        .unwrap();
        let cue = crate::models::SubtitleCue {
            index: 0,
            start_ms: 0,
            end_ms: 500,
            text: "ciao".into(),
        };
        save_transcript(&db, "v1", "refined", &[cue]).unwrap();
        save_analysis(&db, "v1", "chapters", "[]", "m", "refined").unwrap();

        delete_content(&db, "v1").unwrap();

        // 用**新连接**去数（和删除时的连接不是同一个，正是原来出问题的地方）
        let conn = open(&db).unwrap();
        for table in ["transcript_segments", "caption_cues", "analyses"] {
            let n: i64 = conn
                .query_row(
                    &format!("SELECT COUNT(*) FROM {table} WHERE video_id = 'v1'"),
                    [],
                    |r| r.get(0),
                )
                .unwrap();
            assert_eq!(n, 0, "{table} 里不该留下已删除内容的行（外键级联没生效）");
        }

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// v7 库里残留的孤儿行要在启动时清掉，且**不能**误删正常行。
    #[test]
    fn marks_round_trip_and_cascade() {
        let dir = std::env::temp_dir().join(format!("tn-marks-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        init(&db).unwrap();
        upsert_videometa(
            &db,
            "v1",
            &MetaUpdate {
                title: Some("课".into()),
                webpage_url: "local://v1".into(),
                ..Default::default()
            },
        )
        .unwrap();

        // 空的时候指纹是 none（答疑的缓存键要用它判断"标记变没变"）
        assert_eq!(marks_fingerprint(&db, "v1").unwrap(), "none");
        assert!(list_marks(&db, "v1").unwrap().is_empty());

        // 标记三段（其中一段重复标 → 幂等，不该报错也不该重复）
        assert!(set_mark(&db, "v1", 3, "refined", true).unwrap());
        set_mark(&db, "v1", 3, "refined", true).unwrap();
        set_mark(&db, "v1", 7, "refined", true).unwrap();
        set_mark(&db, "v1", 7, "realtime", true).unwrap();
        let m = list_marks(&db, "v1").unwrap();
        assert_eq!(m.len(), 3, "重复标记应幂等（实得 {} 条）", m.len());
        assert_eq!(m[0].seg_index, 3);
        // 指纹按 (段号, 来源) 排序 —— 同段号时 realtime 排在 refined 前面（字母序），
        // 只要**稳定**就行：它的用途是"标记变没变"，不是给人看
        assert_eq!(
            marks_fingerprint(&db, "v1").unwrap(),
            "3:refined,7:realtime,7:refined"
        );

        // 取消一条
        assert!(!set_mark(&db, "v1", 7, "realtime", false).unwrap());
        assert_eq!(list_marks(&db, "v1").unwrap().len(), 2);

        // 删内容 → 标记跟着走（外键级联，这正是"标记属于内容"的意思）
        delete_content(&db, "v1").unwrap();
        assert!(list_marks(&db, "v1").unwrap().is_empty(), "删内容应清掉它的标记");

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 清空标记：只动这一条内容的，不碰别人的。
    #[test]
    fn clear_marks_only_touches_one_video() {
        let dir = std::env::temp_dir().join(format!("tn-marks-clear-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        init(&db).unwrap();
        for v in ["a", "b"] {
            upsert_videometa(
                &db,
                v,
                &MetaUpdate {
                    title: Some(v.into()),
                    webpage_url: format!("local://{v}"),
                    ..Default::default()
                },
            )
            .unwrap();
            set_mark(&db, v, 1, "refined", true).unwrap();
        }
        assert_eq!(clear_marks(&db, "a").unwrap(), 1);
        assert!(list_marks(&db, "a").unwrap().is_empty());
        assert_eq!(list_marks(&db, "b").unwrap().len(), 1, "别的内容的标记不能被清掉");

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn migration_v8_removes_only_orphans() {
        let dir = std::env::temp_dir().join(format!("tn-v8-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        init(&db).unwrap();

        // 正常记录
        upsert_videometa(
            &db,
            "keep",
            &MetaUpdate {
                title: Some("留着".into()),
                webpage_url: "local://keep".into(),
                ..Default::default()
            },
        )
        .unwrap();
        let cue = crate::models::SubtitleCue {
            index: 0,
            start_ms: 0,
            end_ms: 1,
            text: "x".into(),
        };
        save_transcript(&db, "keep", "refined", &[cue]).unwrap();

        // 手工造一条"父记录已删、子行还在"的孤儿（模拟旧版本留下的状态）。
        // 注意要先关外键才能插进去 —— rusqlite 自带的 SQLite 编译时就默认开着外键，
        // 而用户库里那 7 条孤儿行说明**历史上确实有过级联没生效的路径**。
        {
            let conn = Connection::open(&db).unwrap();
            conn.pragma_update(None, "foreign_keys", "OFF").unwrap();
            conn.execute(
                "INSERT INTO transcript_segments (video_id, source, seg_index, start_ms, end_ms, text)
                 VALUES ('gone', 'refined', 0, 0, 1, 'x')",
                [],
            )
            .unwrap();
            // 把版本改回 v7，让下次 init() 走一次迁移
            conn.execute(
                "UPDATE schema_meta SET value = '7' WHERE key = 'version'",
                [],
            )
            .unwrap();
        }

        init(&db).unwrap(); // 应当执行 v8 清理

        let conn = open(&db).unwrap();
        let orphan: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM transcript_segments WHERE video_id = 'gone'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        let kept: i64 = conn
            .query_row(
                "SELECT COUNT(*) FROM transcript_segments WHERE video_id = 'keep'",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert_eq!(orphan, 0, "孤儿行应被清掉");
        assert_eq!(kept, 1, "正常行不能被误删");

        let _ = std::fs::remove_dir_all(&dir);
    }
}

