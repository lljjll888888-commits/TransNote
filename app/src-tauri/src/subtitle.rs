use std::path::Path;

use crate::models::{SubtitleCue, SubtitleDoc};

/// 解析 WebVTT 字幕文件。
///
/// yt-dlp 即使指定 srt 也常直接给 vtt，所以只实现 vtt 解析足够。
/// 支持的要点：
///   - 跳过 WEBVTT 头、NOTE/STYLE/REGION 块
///   - 时间行 `00:00:01.000 --> 00:00:04.000`（也兼容逗号小数分隔符）
///   - 去掉内联标签 `<00:00:01.000><c>字</c>` 和 `<c.colorE5E5E5>` 这类
///   - 合并同名 cue 的滚动重复文本（YouTube 自动字幕常见）
pub fn parse_vtt(content: &str) -> Vec<SubtitleCue> {
    let mut cues: Vec<SubtitleCue> = Vec::new();
    let mut pending_range: Option<(u64, u64)> = None;
    let mut pending_text: Vec<String> = Vec::new();

    for raw_line in content.lines() {
        let line = raw_line.trim_end_matches(['\r', '\n']);

        // 时间行
        if line.contains("-->") {
            flush(&mut cues, &mut pending_range, &mut pending_text);
            if let Some((start, end)) = parse_time_range(line) {
                pending_range = Some((start, end));
            }
            continue;
        }

        if line.is_empty() {
            flush(&mut cues, &mut pending_range, &mut pending_text);
            continue;
        }

        // 头部 / 元数据 / 序号行
        if line.starts_with("WEBVTT")
            || line.starts_with("NOTE")
            || line.starts_with("STYLE")
            || line.starts_with("REGION")
            || line.starts_with("Kind:")
            || line.starts_with("Language:")
        {
            continue;
        }

        // 纯数字是 cue 序号
        if line.chars().all(|c| c.is_ascii_digit()) && !line.is_empty() {
            continue;
        }

        if pending_range.is_some() {
            let cleaned = clean_text(line);
            if !cleaned.is_empty() {
                pending_text.push(cleaned);
            }
        }
    }

    flush(&mut cues, &mut pending_range, &mut pending_text);

    // 去重：YouTube 自动字幕会滚动重复上一句
    dedup_rolling(&mut cues);

    for (i, cue) in cues.iter_mut().enumerate() {
        cue.index = i;
    }

    cues
}

fn flush(
    cues: &mut Vec<SubtitleCue>,
    range: &mut Option<(u64, u64)>,
    text: &mut Vec<String>,
) {
    if let Some((start, end)) = range.take() {
        let joined = text.join(" ");
        let joined = joined.trim().to_string();
        if !joined.is_empty() && end >= start {
            cues.push(SubtitleCue {
                index: cues.len(),
                start_ms: start,
                end_ms: end,
                text: joined,
            });
        }
    }
    text.clear();
}

/// 解析 `00:00:01.000 --> 00:00:04.000 align:start position:0%`
fn parse_time_range(line: &str) -> Option<(u64, u64)> {
    let (left, right) = line.split_once("-->")?;
    let start = parse_timestamp(left.trim())?;
    // 右侧可能带 align/position 等设置，取第一段
    // （`split_whitespace` 自己会跳过前后空白，前面不用再 trim）
    let right_first = right.split_whitespace().next()?;
    let end = parse_timestamp(right_first)?;
    Some((start, end))
}

/// 解析 `HH:MM:SS.mmm` 或 `MM:SS.mmm`
fn parse_timestamp(ts: &str) -> Option<u64> {
    let normalized = ts.replace(',', ".");
    let parts: Vec<&str> = normalized.split(':').collect();
    let (h, m, s) = match parts.len() {
        3 => (
            parts[0].parse::<u64>().ok()?,
            parts[1].parse::<u64>().ok()?,
            parts[2],
        ),
        2 => (0, parts[0].parse::<u64>().ok()?, parts[1]),
        _ => return None,
    };

    let (sec_str, ms_str) = match s.split_once('.') {
        Some((a, b)) => (a, b),
        None => (s, "0"),
    };
    let sec = sec_str.parse::<u64>().ok()?;
    // 毫秒补齐/截断到 3 位
    let ms_trimmed = if ms_str.len() >= 3 { &ms_str[..3] } else { ms_str };
    let ms = if ms_trimmed.is_empty() {
        0
    } else {
        let padded = format!("{:0<3}", ms_trimmed);
        padded.parse::<u64>().ok()?
    };

    Some(h * 3_600_000 + m * 60_000 + sec * 1000 + ms)
}

/// 去掉 VTT 内联标签和时间戳标记
fn clean_text(line: &str) -> String {
    let mut out = String::with_capacity(line.len());
    let mut in_tag = false;
    for ch in line.chars() {
        match ch {
            '<' => in_tag = true,
            '>' => in_tag = false,
            _ if !in_tag => out.push(ch),
            _ => {}
        }
    }
    // VTT 实体
    let out = out
        .replace("&nbsp;", " ")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&#39;", "'");
    out.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// 滚动字幕去重：如果后一句完全包含前一句，且前一句很短，丢掉前一句
fn dedup_rolling(cues: &mut Vec<SubtitleCue>) {
    if cues.len() < 2 {
        return;
    }
    let mut keep: Vec<SubtitleCue> = Vec::with_capacity(cues.len());
    for cue in cues.drain(..) {
        if let Some(last) = keep.last_mut() {
            if last.text == cue.text {
                // 完全重复：延长上一条的时间
                last.end_ms = last.end_ms.max(cue.end_ms);
                continue;
            }
            if cue.text.starts_with(&last.text) && last.text.len() > 2 {
                // 滚动：新句包含旧句，用新句替换
                let start = last.start_ms;
                keep.pop();
                keep.push(SubtitleCue {
                    index: 0,
                    start_ms: start,
                    end_ms: cue.end_ms,
                    text: cue.text,
                });
                continue;
            }
            if last.text.starts_with(&cue.text) && cue.text.len() > 2 {
                // 旧句包含新句，忽略新句但延长时间
                last.end_ms = last.end_ms.max(cue.end_ms);
                continue;
            }
        }
        keep.push(cue);
    }
    *cues = keep;
}

/// 从目录中找到 yt-dlp 写出的第一个字幕文件
pub fn find_subtitle_file(dir: &Path) -> Option<std::path::PathBuf> {
    let entries = std::fs::read_dir(dir).ok()?;
    let mut found: Vec<std::path::PathBuf> = entries
        .filter_map(|e| e.ok())
        .map(|e| e.path())
        .filter(|p| {
            p.is_file()
                && p.extension()
                    .and_then(|s| s.to_str())
                    .map(|ext| matches!(ext.to_ascii_lowercase().as_str(), "vtt" | "srt"))
                    .unwrap_or(false)
        })
        .collect();
    // 按文件名排序保证稳定（同一时间戳前缀下 .en.vtt 会在 .it.vtt 之前）
    found.sort();
    // 优先返回 vtt
    if let Some(vtt) = found.iter().find(|p| {
        p.extension()
            .and_then(|s| s.to_str())
            .map(|e| e.eq_ignore_ascii_case("vtt"))
            .unwrap_or(false)
    }) {
        return Some(vtt.clone());
    }
    found.into_iter().next()
}

/// 从字幕文件名里推断语种，形如 `SomeTitle.en.vtt` / `xxx.zh-Hans.vtt`
pub fn lang_from_filename(path: &Path) -> Option<String> {
    let name = path.file_name()?.to_str()?;
    let stem = name.rsplit_once('.').map(|(a, _)| a).unwrap_or(name);
    let lang = stem.rsplit_once('.').map(|(_, l)| l).unwrap_or("");
    if lang.is_empty() {
        None
    } else {
        Some(lang.to_string())
    }
}

/// 简单的 srt 解析（备用，当 yt-dlp 给出 srt 时）
pub fn parse_srt(content: &str) -> Vec<SubtitleCue> {
    // srt 与 vtt 的时间行格式几乎一致，只是分隔符用逗号、没有头部
    parse_vtt(content)
}

/// 按扩展名分派解析
pub fn parse_file(path: &Path) -> Result<Vec<SubtitleCue>, String> {
    let content = std::fs::read_to_string(path)
        .map_err(|e| format!("读取字幕文件失败 {}：{e}", path.display()))?;

    let ext = path
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();

    let cues = match ext.as_str() {
        "vtt" => parse_vtt(&content),
        "srt" => parse_srt(&content),
        other => return Err(format!("不支持的字幕格式：{other}")),
    };

    if cues.is_empty() {
        return Err("字幕文件解析后为空".to_string());
    }
    Ok(cues)
}

/// 把 cue 列表落盘成项目自己的 JSON 格式
pub fn save_doc(path: &Path, doc: &SubtitleDoc) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("建字幕目录失败：{e}"))?;
    }
    let json = serde_json::to_string_pretty(doc).map_err(|e| format!("序列化字幕失败：{e}"))?;
    std::fs::write(path, json).map_err(|e| format!("写字幕文件失败：{e}"))
}

/// 读取项目自己的字幕 JSON
pub fn load_doc(path: &Path) -> Result<SubtitleDoc, String> {
    let content = std::fs::read_to_string(path)
        .map_err(|e| format!("读取字幕缓存失败 {}：{e}", path.display()))?;
    serde_json::from_str(&content).map_err(|e| format!("解析字幕缓存失败：{e}"))
}
