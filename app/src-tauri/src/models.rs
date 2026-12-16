use serde::{Deserialize, Serialize};

/// 单条字幕
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SubtitleCue {
    pub index: usize,
    pub start_ms: u64,
    pub end_ms: u64,
    pub text: String,
}

/// 带译文的字幕/转写段落（P3 起）
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TranslatedCue {
    pub index: usize,
    pub start_ms: u64,
    pub end_ms: u64,
    /// 原文（意大利语或英语）
    pub text: String,
    /// 中文译文
    pub translation: Option<String>,
}

/// 比较用的归一化：大小写、首尾空白、句末标点都不算差异。
pub fn norm_text(s: &str) -> String {
    s.trim()
        .trim_end_matches(['.', '。', '!', '！', ',', '，', ';', '；', '?', '？'])
        .trim()
        .to_lowercase()
}

/// **"这两条该不该合并"的唯一判据**（`merge_identical_neighbors` 与
/// `db::dedupe_transcript` 都调它 —— 一处改、两处生效，避免两套规则打架）。
///
/// 条件：下一条归一化后非空、与上一条逐字相同、且紧接着（间隔 ≤ MAX_GAP_MS）。
pub fn same_run(prev_end_ms: u64, prev_text: &str, next_start_ms: u64, next_text: &str) -> bool {
    let n = norm_text(next_text);
    !n.is_empty() && n == norm_text(prev_text) && next_start_ms <= prev_end_ms + MAX_GAP_MS
}

/// **把连续一模一样的段合并成一条**（2026-09-30 用户报「同一句连着重复 11 条」）。
///
/// 现场证据（用户库里已有的精校稿，见 `scripts/probe_duplicate_segments.py`）：
///   「文件分析 2026-09-30 16:15」44:10 起 **11 条** "se è 0"（时长 40ms~3.4s，首尾相接）
///   「文件分析 2026-09-30 14:31」43:26 起 **10 条** "Non c'è"
///   「录音 2026-09-30 07:04」01:46 起 **9 条** "15."
/// 这是 whisper 在"没听清/停顿/杂音"处的解码回路：同一条被反复吐出来，
/// 每条都带一个很短的时间戳。落到界面上就是"一句话刷 11 行"。
///
/// 规则（保守，只动**完全一样且紧挨着**的）：
///   1. 归一化后逐字相同；
///   2. 间隔不超过 `MAX_GAP_MS`（同一段的重复是首尾相接的，隔很久的两句不算）；
///   3. 合并成一条：文字取第一条（带标点的原样），时间取 [第一条.start, 最后一条.end]。
///
/// 为什么不做"包含式"去重（比如 "se è 0" 与 "se è 0, quindi" 也算）：那会吃掉真内容。
/// 为什么保留第一份文字：模型在回路里通常最开始那一遍是最完整的。
pub const MAX_GAP_MS: u64 = 3_000;

pub fn merge_identical_neighbors(cues: &[SubtitleCue]) -> Vec<SubtitleCue> {
    let mut out: Vec<SubtitleCue> = Vec::with_capacity(cues.len());
    for c in cues {
        match out.last_mut() {
            Some(prev) if same_run(prev.end_ms, &prev.text, c.start_ms, &c.text) => {
                // 同一句的重复：只把时间往后延，文字不动
                prev.end_ms = prev.end_ms.max(c.end_ms);
            }
            _ => out.push(c.clone()),
        }
    }
    // 下标重排（界面的「跳转」「标记」都按 seg_index 走，必须连续）
    for (i, c) in out.iter_mut().enumerate() {
        c.index = i;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cue(i: usize, s: u64, e: u64, t: &str) -> SubtitleCue {
        SubtitleCue { index: i, start_ms: s, end_ms: e, text: t.to_string() }
    }

    /// 用户截图里的那种形态：同一条连着 11 次，首尾相接（含 40ms 的碎片）
    #[test]
    fn merges_the_eleven_times_loop_from_the_users_screenshot() {
        let mut v = vec![cue(0, 0, 2000, "adesso scriviamo il resto")];
        let mut t = 2000;
        for _ in 0..11 {
            v.push(cue(0, t, t + 40, "se è 0"));
            t += 40;
        }
        v.push(cue(0, t, t + 1000, "vai"));
        let m = merge_identical_neighbors(&v);
        assert_eq!(m.len(), 3, "11 条重复应当并成 1 条，实得 {} 条", m.len());
        assert_eq!(m[1].text, "se è 0");
        assert_eq!(m[1].start_ms, 2000);
        assert_eq!(m[1].end_ms, 2000 + 40 * 11, "合并后要覆盖整段时间");
        assert_eq!(m[2].index, 2, "下标必须重排连续");
    }

    /// 标点/大小写/空白不同，内容其实一样 → 也要合并
    #[test]
    fn merges_despite_case_and_trailing_punctuation() {
        let v = vec![
            cue(0, 0, 1000, "Certo."),
            cue(1, 1000, 2000, " certo "),
            cue(2, 2000, 3000, "Certo"),
        ];
        let m = merge_identical_neighbors(&v);
        assert_eq!(m.len(), 1);
        assert_eq!(m[0].text, "Certo.", "保留第一份原样文字");
        assert_eq!(m[0].end_ms, 3000);
    }

    /// 隔得远的相同两句**不能**并（那是老师真的又讲了一遍）
    #[test]
    fn keeps_far_apart_repeats_separate() {
        let v = vec![cue(0, 0, 1000, "ok"), cue(1, 9000, 10_000, "ok")];
        assert_eq!(merge_identical_neighbors(&v).len(), 2);
    }

    /// 真内容不能被吃掉：不同的句子原样保留
    #[test]
    fn keeps_distinct_sentences() {
        let v = vec![
            cue(0, 0, 1000, "se è 0"),
            cue(1, 1000, 2000, "se è 1"),
            cue(2, 2000, 3000, ""),
        ];
        assert_eq!(merge_identical_neighbors(&v).len(), 3, "空文本不参与合并");
    }
}

/// 字幕文件的持久化格式（落盘到 data/subtitles/<video_id>/cues.json）
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SubtitleDoc {
    pub video_id: String,
    pub title: Option<String>,
    pub uploader: Option<String>,
    pub duration_sec: Option<f64>,
    pub thumbnail: Option<String>,
    pub webpage_url: String,
    pub detected_lang: Option<String>,
    /// "manual" = 人工字幕， "auto" = 自动生成字幕
    pub lang_kind: Option<String>,
    pub cues: Vec<SubtitleCue>,
}

/// 返回给前端的提取结果
#[derive(Debug, Clone, Serialize)]
pub struct ExtractResult {
    pub video_id: String,
    pub title: Option<String>,
    pub uploader: Option<String>,
    pub duration_sec: Option<f64>,
    pub thumbnail: Option<String>,
    pub webpage_url: String,
    pub detected_lang: Option<String>,
    pub lang_kind: Option<String>,
    pub cue_count: usize,
    pub subtitles: Vec<SubtitleCue>,
}

impl ExtractResult {
    pub fn from_doc(doc: SubtitleDoc) -> Self {
        Self {
            cue_count: doc.cues.len(),
            video_id: doc.video_id,
            title: doc.title,
            uploader: doc.uploader,
            duration_sec: doc.duration_sec,
            thumbnail: doc.thumbnail,
            webpage_url: doc.webpage_url,
            detected_lang: doc.detected_lang,
            lang_kind: doc.lang_kind,
            subtitles: doc.cues,
        }
    }
}

/// 历史记录条目（来自 SQLite）
#[derive(Debug, Clone, Serialize)]
pub struct HistoryRow {
    pub video_id: String,
    pub title: Option<String>,
    pub uploader: Option<String>,
    pub duration_sec: Option<f64>,
    pub detected_lang: Option<String>,
    pub cue_count: i64,
    pub created_at: String,
    /// 已缓存平台字幕
    pub has_caption: bool,
    /// 已缓存本地转写（有它就意味着再次打开是瞬时的）
    pub has_transcript: bool,
    pub transcript_lang: Option<String>,
    pub transcript_segs: i64,
    /// 所属文件夹（None = 未归类）
    pub folder_id: Option<i64>,
    /// 是否收藏
    pub favorite: bool,
}
