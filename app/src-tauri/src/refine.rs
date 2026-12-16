//! 精校的**分块续跑**：让"暂停 → 去上下一节课 → 回来接着跑"成立。
//!
//! 为什么要有这个模块（用户 2026-09-30 的 ③）：
//!   老师课间只有十来分钟，而录音一停 App 就自动跑精校 + 翻译，期间**不能开新录音** ——
//!   下一节课开头那一段就永远录不到了（用户实际踩过）。
//!
//! 关键设计选择（以及为什么）：
//!   * **暂停 = 跑完当前分块就不再请求下一块**，而不是"把线程挂起"。
//!     工作进程（`asr_worker.py`）是录音与转写共用的一个进程，
//!     挂起它等于把下一节课的录音也一起堵住；"不再请求"才能立刻腾出进程。
//!   * 进度**落盘**（`videometa.refine_done_ms/refine_state`）：
//!     用户暂停后很可能直接关 App，只有落盘才能在下次打开时接着跑。
//!   * 分块边界可能切到词，所以每块向后多带 `LEAD_MS` 再丢掉落在起点之前的词
//!     （worker 会按绝对时间返回时间戳，这里按时间过滤即可）。
//!   * 块与块之间再跑一次"连续重复合并"（`merge_identical_neighbors`），
//!     免得边界处重复的词被当成两段留下。

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::OnceLock;
use tauri::{AppHandle, Emitter};

use crate::db;
use crate::models::SubtitleCue;
use crate::{app_paths, asr};

/// 每块多长（毫秒）。**暂停的最长等待就是这一块跑完的时间**：
/// 2 分钟的音频在用户机器上约 35 秒（实测精校约 3.6× 实时）。
/// 所以暂停最多等半分钟，换来的是"下一节课能立刻开始录"。
/// 可用 `TN_REFINE_CHUNK_MS` 覆盖（验证脚本要把块调小才好观察）。
pub fn chunk_ms() -> u64 {
    std::env::var("TN_REFINE_CHUNK_MS")
        .ok()
        .and_then(|v| v.parse::<u64>().ok())
        .filter(|v| *v >= 5_000)
        .unwrap_or(120_000)
}

/// 测试用：跑到第 N 块结束时自动请求暂停（真实暂停是用户点按钮置位）。
fn pause_after_chunks() -> Option<usize> {
    std::env::var("TN_REFINE_PAUSE_AFTER_CHUNKS")
        .ok()
        .and_then(|v| v.parse::<usize>().ok())
}

/// 每块向后多带的音频（毫秒）：块边界常常切在半个词上，
/// 多带一点让模型听完整，再丢掉"结束时间落在本块起点之前"的词。
pub const LEAD_MS: u64 = 800;

/// 「暂停精校」开关。用户在界面点暂停时置位，分块循环在**块与块之间**检查它。
static PAUSE: AtomicBool = AtomicBool::new(false);

pub fn request_pause() {
    PAUSE.store(true, Ordering::SeqCst);
}

pub fn clear_pause() {
    PAUSE.store(false, Ordering::SeqCst);
}

pub fn pause_requested() -> bool {
    PAUSE.load(Ordering::SeqCst)
}

// ---------------------------------------------------------------------------
// 「这个进程里真的有任务在跑吗」—— 2026-10-03 修 bug 的关键
//
// 起因（用户报）：点了「暂停」没反应；精校完成后还挂着「暂停」按钮。
// 根因有两个，都跟"只信内存"有关：
//   * 暂停只是置了一个**进程内的原子标志**，而分块循环只在自己跑到块边界时才看它。
//     如果那个内容其实**没有任务在跑**（App 重启过、上一轮已结束），点暂停就纯粹没反应；
//   * 反过来，内存里那个"正在跑"的槽如果没被清掉（例如精校由别的路径触发、没人调
//     `refine_done`），界面就会在**已经完成**之后继续显示「精校中 + 暂停」。
//
// 所以现在：内存只用来回答"本进程有没有活任务"，**界面显示的一切以数据库为准**。
static LIVE: OnceLock<std::sync::Mutex<std::collections::HashSet<String>>> = OnceLock::new();

fn live_set() -> &'static std::sync::Mutex<std::collections::HashSet<String>> {
    LIVE.get_or_init(|| std::sync::Mutex::new(std::collections::HashSet::new()))
}

pub fn mark_live(video_id: &str) {
    if let Ok(mut s) = live_set().lock() {
        s.insert(video_id.to_string());
    }
}

pub fn clear_live(video_id: &str) {
    if let Ok(mut s) = live_set().lock() {
        s.remove(video_id);
    }
}

pub fn is_live(video_id: &str) -> bool {
    live_set()
        .lock()
        .map(|s| s.contains(video_id))
        .unwrap_or(false)
}

/// 无论从哪条路径退出（正常/暂停/报错/提前 return），都要把"活任务"标记清掉。
struct LiveGuard(String);
impl Drop for LiveGuard {
    fn drop(&mut self) {
        clear_live(&self.0);
    }
}

/// 写状态 + 说明（界面按钮全部由它驱动）
pub fn set_state(video_id: &str, state: &str, note: &str) {
    let paths = app_paths();
    if let Err(e) = db::set_refine_state(&paths.db, video_id, state, note) {
        eprintln!("[refine] 写状态 {state} 失败：{e}");
    }
}

/// 失败收尾：写 `failed` + 原因（界面据此显示"失败 + 重新精校"）
pub fn mark_failed(video_id: &str, err: &str) {
    set_state(video_id, db::REFINE_FAILED, err);
}

// ---------------------------------------------------------------------------
// 状态机（**纯函数**，无 IO）：界面按钮、暂停决策都由这两个函数决定，因此可以直接单测。
//
// 为什么要把它们单独抽出来（用户 2026-10-03 的 bug①③ 都出在"状态判断"上）：
//   * "精校完成后还显示暂停按钮" —— 判断混了内存槽；
//   * "点暂停没反应" —— 没有"已完成/没在跑"这两种情况的处理。
// 抽成纯函数之后，"什么状态显示什么按钮"就成了一张可断言的真值表。
// ---------------------------------------------------------------------------

/// 点「暂停」时后端该做什么
#[derive(Debug, PartialEq, Eq)]
pub enum PauseAction {
    /// 已完成：明确拒绝（界面提示"精校已完成"），不启动任何任务
    RefuseDone,
    /// 已经是暂停：幂等返回，不重复触发
    AlreadyPaused,
    /// 真有活任务：置暂停标志 + 立刻写 `pausing`（界面 1 秒内显示「正在暂停…」）
    RequestPause,
    /// 没有活任务（App 重启/上一轮已结束）：直接判定为"已暂停、可继续"
    MarkPaused,
}

pub fn pause_action(state: &str, live: bool) -> PauseAction {
    if state == db::REFINE_DONE {
        return PauseAction::RefuseDone;
    }
    if state == db::REFINE_PAUSED {
        return PauseAction::AlreadyPaused;
    }
    if live {
        PauseAction::RequestPause
    } else {
        PauseAction::MarkPaused
    }
}

/// 界面 phase（按钮就按它渲染）。
///
/// `live` = 本进程真有活任务。**只有 `running`/`pausing` 需要它**：
/// 库里残留的 running（进程被杀/上一轮结束没写 done）一律显示成 `paused`（可继续），
/// 这样"完成之后还挂着暂停按钮"和"显示精校中却没有任务"两种情况都不会再出现。
pub fn ui_phase(state: &str, live: bool, has_refined: bool, realtime_segs: i64) -> &'static str {
    match state {
        db::REFINE_QUEUED => "queued",
        db::REFINE_RUNNING => {
            if live {
                "running"
            } else {
                "paused"
            }
        }
        db::REFINE_PAUSING => {
            if live {
                "pausing"
            } else {
                "paused"
            }
        }
        db::REFINE_RESUMING => "resuming",
        db::REFINE_PAUSED => "paused",
        db::REFINE_DONE => "done",
        db::REFINE_FAILED => "failed",
        db::REFINE_FROZEN_IMPORT => "frozen",
        // 库里没状态：按有没有稿子推导（老逻辑，保持兼容）
        _ => {
            if has_refined {
                "done"
            } else if realtime_segs > 0 {
                "idle"
            } else {
                "none"
            }
        }
    }
}

/// 精校的当前进度（给界面显示"已处理 12:30 / 48:51"）
#[derive(Debug, Clone, serde::Serialize)]
pub struct RefineProgress {
    pub video_id: String,
    /// 已经处理到的音频位置（毫秒）
    pub done_ms: i64,
    /// 音频总长（毫秒；拿不到时为 0）
    pub total_ms: i64,
    /// running / paused / done / failed
    pub state: String,
}

fn emit_progress(app: &AppHandle, p: &RefineProgress) {
    let _ = app.emit("refine://progress", p.clone());
}

/// 算下一块的音频范围：`(to_ms, 本块的块长)`。
///
/// ⚠️ 2026-10-04 用户报「录音一直解析失败」的根因就在这里：
/// 老写法 `to = from + chunk_ms()` **不管总长**，最后一块会请求
/// `[3359200ms, 3480000ms)` 这种越界范围（实测那份 `storia.mp3` 只有约 56 分钟），
/// worker 直接报 `分块范围不合法` → 整条精校被判失败（那 747 段已经转好的稿子全被贴上"失败"）。
///
/// 现在：**知道总长就截断到总长**；`total_ms <= 0`（导入的音频库里没时长）时保持原样，
/// 靠"连续两块为空"收尾（worker 侧也已改成"起点过末尾 = 已听完、返回 0 段"）。
///
/// 返回的本块块长用于算块号（截断之后最后一块会短一点，块号不能被算错）。
pub fn chunk_bounds(done_ms: u64, chunk_ms: u64, total_ms: i64) -> (u64, u64) {
    let mut to = done_ms.saturating_add(chunk_ms);
    if total_ms > 0 {
        let total = total_ms as u64;
        to = to.min(total).max(done_ms);
    }
    let len = to.saturating_sub(done_ms).max(1);
    (to, len)
}

/// 跑（或续跑）一条内容的精校。
///
/// `restart = true` 表示"从头再来"（用户点「重新精校」）：已有 refined 行会被清掉重写；
/// 否则从 `videometa.refine_done_ms` 接着跑，已完成的段保留、不重复处理。
pub async fn refine_chunked(
    app: AppHandle,
    video_id: String,
    audio_path: String,
    restart: bool,
) -> Result<(u64, String, Option<String>, Option<f64>), String> {
    let paths = app_paths();
    clear_pause();

    // 标记"本进程真的有这个活任务"（界面靠它区分"真在跑"和"库里残留 running"），
    // 并用 Drop 守卫保证任何退出路径都会清掉。
    mark_live(&video_id);
    let _live = LiveGuard(video_id.clone());

    let (saved_ms, _state) = db::refine_progress(&paths.db, &video_id).unwrap_or((0, String::new()));
    // 音频位置一律用 u64（毫秒）；只有写库时才转 i64。
    let mut done: u64 = if restart { 0 } else { saved_ms.max(0) as u64 };
    db::set_refine_progress(&paths.db, &video_id, done as i64, db::REFINE_RUNNING)?;
    db::set_refine_state(&paths.db, &video_id, db::REFINE_RUNNING, "正在精校")?;

    // 续跑时已有多少段（新块的下标要从这里往后接）
    let mut existing: usize = db::load_transcript(&paths.db, &video_id, "refined")
        .map(|v| v.len())
        .unwrap_or(0);
    if restart {
        existing = 0;
        db::clear_transcript(&paths.db, &video_id, "refined")?;
    }

    let mut lang: Option<String> = None;
    let mut prob: Option<f64> = None;

    // 拿总时长：库里没有就问 worker 要（第一块的 detected 事件里会带整份文件的时长）
    let total_ms: i64 = db::get_videometa(&paths.db, &video_id)
        .ok()
        .flatten()
        .and_then(|r| r.duration_sec)
        .map(|s| (s * 1000.0) as i64)
        .unwrap_or(0);

    let mut started_segments = existing;
    let mut empty_rounds = 0usize;
    // 本次处理到的**最后一个真实段落**的结束时间：空块收尾时用它把进度收到音频真实末尾
    // （导入的音频库里没有总时长，只能用这个办法得到准确终点；见下面 2026-10-04 的注释）
    let mut last_seg_end: u64 = done;

    // 术语提示（课程词表 + 本内容已确认的术语）：**本地、免费**，让专业词按正确写法出。
    // 精校是"最终稿"的产出环节，喂词表收益最大（实时那层只在"追准"档喂 —— 提示词在
    // 实时小窗口上实测有被"续写"的风险，见 live_transcribe.py 里的注释）。
    let asr_terms = {
        let mut terms: Vec<String> = Vec::new();
        if let Ok(Some((payload, _, _, _))) = db::load_analysis(&paths.db, &video_id, "glossary") {
            if let Ok(arr) = serde_json::from_str::<Vec<serde_json::Value>>(&payload) {
                for t in arr {
                    if let Some(x) = t.get("term").and_then(|v| v.as_str()) {
                        terms.push(x.to_string());
                    }
                }
            }
        }
        crate::settings::asr_prompt(&paths.db, &terms.join("、"))
    };
    if !asr_terms.is_empty() {
        eprintln!(
            "[refine] 已带上术语提示（{} 字）：专业词会按词表的正确写法出",
            asr_terms.chars().count()
        );
    }

    loop {
        if pause_requested() {
            db::set_refine_progress(&paths.db, &video_id, done as i64, db::REFINE_PAUSED)?;
            db::set_refine_state(
                &paths.db,
                &video_id,
                db::REFINE_PAUSED,
                "已暂停（进度已存，点「继续」从断点接着跑）",
            )?;
            emit_progress(
                &app,
                &RefineProgress {
                    video_id: video_id.clone(),
                    done_ms: done as i64,
                    total_ms,
                    state: db::REFINE_PAUSED.to_string(),
                },
            );
            eprintln!(
                "[refine] 已在 {}ms 处暂停（已写 {} 段，进度已落盘，随时可以继续）",
                done, existing
            );
            return Ok((
                existing as u64,
                db::REFINE_PAUSED.to_string(),
                lang.clone(),
                prob,
            ));
        }

        let from_u = done;
        // ⚠️ 2026-10-04：知道总长时**必须截断到总长**，否则最后一块会要 [总长, 总长+2分钟)
        // 这种越界范围 —— 那正是用户报的「分块范围不合法」的来源（worker 侧也已改成
        // "起点已过末尾 = 听完" 的宽容处理，两边都修，双保险）。
        let (to_u, chunk_ms_now) = chunk_bounds(from_u, chunk_ms(), total_ms);
        let round = (from_u / chunk_ms_now) as usize + 1;
        // 一块的音频范围：起点往前带 LEAD_MS（上一块末尾那半个词也再听一遍）
        let decode_from = from_u.saturating_sub(LEAD_MS);
        let (l, segs, p) =
            asr::transcribe_range_blocking(app.clone(), audio_path.clone(), decode_from, to_u, &asr_terms).await?;
        if lang.is_none() {
            lang = l.clone();
            prob = p;
        }

        // 丢掉"结束时间落在本块起点之前"的词（那是上一块的内容，已经写过了）
        let fresh: Vec<SubtitleCue> = segs.into_iter().filter(|s| s.end_ms >= from_u).collect();
        let fresh = crate::models::merge_identical_neighbors(&fresh);

        if !fresh.is_empty() {
            last_seg_end = fresh.iter().map(|s| s.end_ms).max().unwrap_or(last_seg_end).max(last_seg_end);
            db::append_transcript(&paths.db, &video_id, "refined", existing, &fresh)?;
            existing += fresh.len();
            empty_rounds = 0;
        } else {
            empty_rounds += 1;
        }

        // 进度单调不减：至少走到这一块的终点
        done = to_u.max(done);
        if !fresh.is_empty() {
            // 还有内容 → 进度就是这一块终点（片段级别更细，用最后一段的结束时间更准）
            done = done.max(last_seg_end);
        }
        if total_ms > 0 && done >= total_ms as u64 {
            done = total_ms as u64;
        }
        db::set_refine_progress(&paths.db, &video_id, done as i64, db::REFINE_RUNNING)?;
        emit_progress(
            &app,
            &RefineProgress {
                video_id: video_id.clone(),
                done_ms: done as i64,
                total_ms,
                state: db::REFINE_RUNNING.to_string(),
            },
        );

        // 结束条件：
        //   · 知道总长 → 覆盖完整份就停；
        //   · 不知道总长 → 连续两块都是空的（说完了/尾部静音）就停，避免无限循环。
        //     停的时候把进度收到**最后一个真实段落**的末尾 —— 这样"已处理 x 分钟"
        //     才是音频真实长度，而不是"多跑了两块"的虚高值。
        if total_ms > 0 && done >= total_ms as u64 {
            break;
        }
        if total_ms == 0 && empty_rounds >= 2 {
            if last_seg_end > 0 {
                done = last_seg_end;
            }
            break;
        }
        // 测试用：跑满 N 块之后自动置暂停（真实路径是用户点「暂停」按钮）。
        // 放在块末尾：暂停语义就是"这一块跑完就停"，这样验证到的行为与线上一致。
        if pause_after_chunks() == Some(round) {
            request_pause();
        }
    }

    // 收尾写库（**每次精校完成都写**，不是"只在时长变化时"）：
    //   · `duration_sec`：导入的音频原来库里是 0（界面显示「0 秒」，精校也只能靠
    //     "连续两块为空"收尾）。学到真实长度就写回去，下次精校能精确收在末尾。
    //   · `has_transcript` / `transcript_segs`：精校跑完就是"已有本地转写"。
    //     ⚠️ 实测坑：把这两项塞进"时长变了才执行"的分支里，第二次跑就整段跳过，
    //     界面徽标一直是"未转写"（`has_transcript=0`）—— 所以现在无条件写。
    if done > 0 || existing > 0 {
        let meta = db::get_videometa(&paths.db, &video_id).ok().flatten();
        let cur = meta.as_ref().and_then(|m| m.duration_sec).unwrap_or(0.0);
        let real_sec = if done > 0 { done as f64 / 1000.0 } else { cur };
        let title = meta.as_ref().and_then(|m| m.title.clone()).unwrap_or_default();
        // HistoryRow 里没有 webpage_url，但本项目的内容一律是 local://<video_id>
        // （录音 rec-… 与导入 imp-… 都是这个格式），按同一规律补即可。
        let _ = db::upsert_videometa(
            &paths.db,
            &video_id,
            &db::MetaUpdate {
                title: Some(title),
                webpage_url: format!("local://{video_id}"),
                duration_sec: Some(real_sec),
                has_transcript: existing > 0,
                transcript_segs: existing,
                lang_kind: Some("asr".to_string()),
                ..Default::default()
            },
        );
        if (cur - real_sec).abs() > 1.0 {
            eprintln!("[refine] 已把音频真实长度写回库：{real_sec:.1} 秒（原来是 {cur:.1}）");
        }
    }

    db::set_refine_progress(&paths.db, &video_id, done as i64, db::REFINE_DONE)?;
    // 完成态把说明清空 —— 界面在 done 下**不再显示暂停/继续**（用户 2026-10-03 的 ③）：
    // 之前完成之后还挂着一个「暂停」，是因为状态判断混了内存槽。
    db::set_refine_state(&paths.db, &video_id, db::REFINE_DONE, "")?;
    let _ = db::dedupe_transcript(&paths.db, &video_id, "refined");
    emit_progress(
        &app,
        &RefineProgress {
            video_id: video_id.clone(),
            done_ms: done as i64,
            total_ms,
            state: db::REFINE_DONE.to_string(),
        },
    );

    let added = existing - started_segments;
    eprintln!("[refine] 完成：本次新增 {added} 段，共 {existing} 段，语种 {lang:?}");
    Ok((
        existing as u64,
        db::REFINE_DONE.to_string(),
        lang.clone(),
        prob,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 用户 2026-10-03 bug③ 的**真值表**：界面按钮就按它渲染。
    /// 重点断言两件事：
    ///   1. `done` 永远映射成 "done" —— 不管内存里还有没有"正在跑"的残留（
    ///      那正是"精校完成后还显示暂停按钮"的根因）；
    ///   2. 库里有 `running` 但没有活任务时，显示成 "paused"（可继续），
    ///      而不是"精校中"（否则用户会以为任务在跑、还会去点暂停）。
    #[test]
    fn ui_phase_truth_table() {
        // 完成态：无论 live 与否都是 done（不给暂停/继续任何机会）
        assert_eq!(ui_phase(db::REFINE_DONE, true, true, 30), "done");
        assert_eq!(ui_phase(db::REFINE_DONE, false, true, 30), "done");
        // 真在跑 → running（显示暂停）
        assert_eq!(ui_phase(db::REFINE_RUNNING, true, false, 0), "running");
        // 残留 running（进程被杀/上一轮结束没写 done）→ paused（显示继续）
        assert_eq!(ui_phase(db::REFINE_RUNNING, false, false, 0), "paused");
        // 正在暂停：有活任务才有意义，没有就当已暂停
        assert_eq!(ui_phase(db::REFINE_PAUSING, true, false, 0), "pausing");
        assert_eq!(ui_phase(db::REFINE_PAUSING, false, false, 0), "paused");
        assert_eq!(ui_phase(db::REFINE_RESUMING, true, false, 0), "resuming");
        assert_eq!(ui_phase(db::REFINE_PAUSED, false, false, 0), "paused");
        // 因导入冻结：明确的状态（界面显示"因导入音频已冻结"+按钮）
        assert_eq!(ui_phase(db::REFINE_FROZEN_IMPORT, false, false, 0), "frozen");
        assert_eq!(ui_phase(db::REFINE_QUEUED, false, false, 0), "queued");
        assert_eq!(ui_phase(db::REFINE_FAILED, false, false, 0), "failed");
        // 状态为空时按稿子推导（老数据兼容）
        assert_eq!(ui_phase(db::REFINE_IDLE, false, true, 5), "done");
        assert_eq!(ui_phase(db::REFINE_IDLE, false, false, 5), "idle");
        assert_eq!(ui_phase(db::REFINE_IDLE, false, false, 0), "none");
    }

    /// 点「暂停」的决策：已完成拒绝、已暂停幂等、有活任务才真去暂停、
    /// 没有活任务就直接判为"可继续的已暂停"（以前这里点了没反应）。
    #[test]
    fn pause_action_decisions() {
        assert_eq!(pause_action(db::REFINE_DONE, true), PauseAction::RefuseDone);
        assert_eq!(pause_action(db::REFINE_DONE, false), PauseAction::RefuseDone);
        assert_eq!(pause_action(db::REFINE_PAUSED, true), PauseAction::AlreadyPaused);
        assert_eq!(pause_action(db::REFINE_RUNNING, true), PauseAction::RequestPause);
        assert_eq!(pause_action(db::REFINE_RUNNING, false), PauseAction::MarkPaused);
        assert_eq!(pause_action(db::REFINE_FROZEN_IMPORT, false), PauseAction::MarkPaused);
        assert_eq!(pause_action(db::REFINE_IDLE, false), PauseAction::MarkPaused);
    }

    /// 活任务注册表：界面用它区分"真在跑"和"库里残留 running"。
    #[test]
    fn live_registry_tracks_running_tasks() {
        assert!(!is_live("t-live-1"));
        mark_live("t-live-1");
        assert!(is_live("t-live-1"));
        clear_live("t-live-1");
        assert!(!is_live("t-live-1"), "退出后必须清掉，否则界面永远显示精校中");
    }

    /// 分块边界（用户 2026-10-04「录音一直解析失败」的根因）：
    /// 知道总长时必须**截断到总长**，不能请求越界范围。
    #[test]
    fn chunk_bounds_clamps_to_duration() {
        // 常见情况：没到末尾 → 就是一块
        assert_eq!(chunk_bounds(0, 120_000, 3_360_000), (120_000, 120_000));
        // 用户那份真实数据：done=3359200、总长约 3360000 → 必须截断到 3360000
        assert_eq!(chunk_bounds(3_359_200, 120_000, 3_360_000), (3_360_000, 800));
        // 已经到位（done == total）→ 不再往前跑（块长至少 1，避免除零）
        assert_eq!(chunk_bounds(3_360_000, 120_000, 3_360_000), (3_360_000, 1));
        // 总长未知（导入的音频库里是 0）→ 保持老行为，靠"连续空块"收尾
        assert_eq!(chunk_bounds(0, 120_000, 0), (120_000, 120_000));
        assert_eq!(chunk_bounds(3_360_000, 120_000, 0), (3_480_000, 120_000));
    }
}
