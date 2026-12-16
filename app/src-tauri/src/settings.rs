//! 应用设置：持久化在**项目内**的数据库里（`schema_meta` 表，`setting:` 前缀）。
//!
//! 为什么复用 `schema_meta` 而不是新建配置文件：
//!   1. 便携性 —— 设置必须跟着项目文件夹走，不能落到 AppData
//!   2. 这张表本来就是 key/value，写设置不需要任何 schema 迁移
//!   3. 少一个文件、少一套读写/损坏处理的代码
//!
//! ⚠️ 默认值约定：**所有开关默认关闭**。用户没主动打开之前，
//!    任何代码都不许把它写成 true（含首次启动、读取失败、异常回退）。

use rusqlite::{params, OptionalExtension};
use std::path::Path;

/// 设置键
pub const KEY_RECORD_HOTKEY_ENABLED: &str = "setting:record_hotkey_enabled";
pub const KEY_RECORD_HOTKEY: &str = "setting:record_hotkey";
pub const KEY_AUTOSTART_ENABLED: &str = "setting:autostart_enabled";
pub const KEY_SAVE_DIR: &str = "setting:record_save_dir";
/// 上一次用过的录音目录。
///
/// 为什么要记它：用户把路径从 A 改成 B 时，A 里可能还有录音。
/// 如果只扫 `data/media`，那批录音就找不回来了（踩过这个坑）。
/// 有了"上一次的目录"，A → B → 默认 这种来回切换都不会留孤儿。
pub const KEY_SAVE_DIR_PREV: &str = "setting:record_save_dir_prev";

// ---------------------------------------------------------------------------
// AI 分析（P6-b 起：章节 / 术语表 / 摘要）
//
// 这些都是"锦上添花"，所以**默认全部关闭**；只有用户自己配了 key 并打开
// 对应开关，才会真的去调 API。
// ---------------------------------------------------------------------------

/// AI 分析总开关
pub const KEY_AI_ENABLED: &str = "setting:ai_enabled";
/// API Key（明文存在项目内数据库：这是本地单人应用，且数据库本来就在项目里）
pub const KEY_AI_API_KEY: &str = "setting:ai_api_key";
/// OpenAI 兼容的 base url，例如 https://api.deepseek.com/v1
pub const KEY_AI_BASE_URL: &str = "setting:ai_base_url";
/// 模型名，例如 deepseek-chat
pub const KEY_AI_MODEL: &str = "setting:ai_model";
/// 是否在录音转写完成后自动生成章节（默认关，省 token）
pub const KEY_AI_AUTO_CHAPTERS: &str = "setting:ai_auto_chapters";
/// AI 对话「联网」开关（2026-10-28 用户：**默认开**；开关在对话输入框左边）
pub const KEY_CHAT_WEB: &str = "setting:chat_web";
/// 用户在设置页选中的服务商（预设 id，如 `deepseek`；`custom` = 自己填地址与模型）。
///
/// 为什么要存它：地址和模型名是两个自由文本，光靠它们无法判断"用户当初选的是哪个
/// 预设"，重启后下拉框就会跳回默认项，与用户实际填的地址对不上。
pub const KEY_AI_PROVIDER: &str = "setting:ai_provider";

/// 思考档位（用户 2026-09 要求：让用户自己选）。
///
/// 为什么要有这个开关：DeepSeek 默认 **开启思考且 effort=high**（官方文档），
/// 而思考产生的 reasoning token 是按输出计费的 —— 同一份分析，
/// 档位不同成本能差好几倍。用户实测过"关掉思考省 8.8 倍 token"，
/// 但也实测到"关掉之后章节时间戳全挤在前 3 分钟"（见 analysis.rs 的对照表），
/// 所以这里不给一个"一刀切"的默认值，而是把选择权交给用户：
///   * `auto` —— 按分类路由（有实测依据的分类才降到 low）；
///   * `low` / `high` / `max` —— 用户强制指定；
///   * `off` —— 显式关闭思考（最快最省，界面会警告时间戳可能出错）。
///
/// ⚠️ 这几个值是**原样发给 API** 的语义档位，不要随手改名（改了会让老设置失效）。
pub const KEY_AI_THINKING: &str = "setting:ai_thinking";
/// 课程词表 / 用户词典（用户 2026-10-03 第四件事）。
///
/// 为什么要有：本地模型听错的高难度词、专业术语、同音词会被 AI 分析**照抄**成错别字。
/// 用户在这里维护"正确写法"，分析时作为**权威写法**交给模型（见 analysis::extras_block），
/// 同一个术语全篇统一。写法：一行一条，直接写正确写法即可（也可以写「错词=正确写法」，
/// 模型两种都看得懂）。
pub const KEY_AI_DICT: &str = "setting:ai_dict";

/// 实时字幕频率档（用户 2026-10-04 要求）。
///
/// 为什么需要它：实时字幕**没有流式记忆**，每一轮都要把"已提交位置往前 3 秒上下文 +
/// 往后最多 8 秒"的整个窗口**重新听一遍**。窗口约 10 秒时，CPU 需求 ≈
/// `窗口秒数 × 模型实时率 ÷ 间隔秒数`（本机实测 small 实时率 0.13、turbo 0.41）：
///   * 每 1 秒一次 → small 要 1.3 倍算力（"勉强跟上"，时间一长会慢慢落后）；
///   * 每 2 秒一次 → 0.65 倍（占用减半、延迟只多 1 秒）；
///   * 每 4 秒一次 → 0.33 倍，**腾出的余量刚好够换 turbo 大模型**（实测 1.03 倍）。
/// 所以给用户四档，各档同时决定"间隔 + 实时用哪个模型"。
pub const KEY_LIVE_PACE: &str = "setting:live_pace";
pub const DEFAULT_LIVE_PACE: &str = "balanced";

/// 四档实时频率：值 → (间隔秒数, 是否用 turbo, 人话说明)
pub const LIVE_PACES: [(&str, f64, bool, &str); 4] = [
    // 第 4 项是设置页下拉选项的悬停提示（2026-10-20：不写秒数 / 模型名，只说对用户的影响；
    // 实际节奏：eco 每 3 秒、balanced 每 2 秒、fast 每 1 秒、accurate 每 4 秒并换 turbo 模型）
    ("eco", 3.0, false, "电脑最轻松，字幕晚几秒出现"),
    ("balanced", 2.0, false, "速度和电脑负担都适中（推荐）"),
    ("fast", 1.0, false, "字幕出得最快，电脑负担最重"),
    ("accurate", 4.0, true, "字幕晚几秒，但准确度接近录完后的校对"),
];

pub fn live_pace(db_path: &Path) -> String {
    let v = get(db_path, KEY_LIVE_PACE)
        .ok()
        .flatten()
        .unwrap_or_default()
        .trim()
        .to_lowercase();
    if LIVE_PACES.iter().any(|(k, _, _, _)| *k == v) {
        v
    } else {
        DEFAULT_LIVE_PACE.to_string()
    }
}

/// 频率档 → 交给 worker 的 (间隔秒数, 实时模型, 是否给实时喂课程词表)。
///
/// 「追准」档把实时模型换成 turbo（用户原话是"能不能又准又跟得上"）：
/// 实测 4 秒一次时 turbo 刚好 1.03 倍，而 small 只用到 0.33 倍，余量白放着。
pub fn live_pace_params(db_path: &Path, chosen_model: &str) -> (f64, String, bool) {
    let p = live_pace(db_path);
    match LIVE_PACES.iter().find(|(k, _, _, _)| *k == p) {
        Some((_, step, turbo, _)) => {
            let model = if *turbo { "turbo".to_string() } else { chosen_model.to_string() };
            // 只有"追准"档才给实时喂词表：词表当 initial_prompt 在实时链路上实测有
            // "被当成正文续写"的风险（见 live_transcribe.py 里那段注释），所以限定在
            // 本来就慢一档的模式下开，用户切回别的档就自动关掉。
            (*step, model, *turbo)
        }
        None => (2.0, chosen_model.to_string(), false),
    }
}

/// 给语音识别用的「术语提示」（喂给 whisper 的 initial_prompt，**本地、不花钱**）。
///
/// whisper 的提示窗口大约 224 token，超了会挤掉真正的内容，所以这里**限制长度**并写日志。
/// 组成：用户维护的课程词表（多语言、多科目都行）+ 本内容已生成的术语表（更贴题）。
pub fn asr_prompt(db_path: &Path, extra_terms: &str) -> String {
    let dict = ai_dict(db_path);
    let mut parts: Vec<String> = Vec::new();
    if !dict.trim().is_empty() {
        parts.push(dict.trim().to_string());
    }
    if !extra_terms.trim().is_empty() {
        parts.push(extra_terms.trim().to_string());
    }
    let joined = parts.join("、").replace('\n', "、");
    // 约 600 字符 ≈ 150-200 token（中意英混排），给 224 token 的窗口留余量
    const LIMIT: usize = 600;
    let out: String = joined.chars().take(LIMIT).collect();
    if joined.chars().count() > LIMIT {
        eprintln!("[prompt] 术语提示超过 {LIMIT} 字符，已截断（whisper 提示窗口约 224 token）");
    }
    out
}
/// 思考档位可选值（顺序即界面顺序）
pub const THINKING_LEVELS: [&str; 5] = ["auto", "low", "high", "max", "off"];
/// 默认思考档位。
///
/// 选 `auto` 而不是 `low`：`low` 会改变所有分类的行为，而 `auto` 只在
/// **有实测依据**的分类上降级（章节走 low；术语表 / 知识点不管哪一档都不思考，2026-10-15），没测过的一律保持 high。
/// 换句话说：默认档位只省钱、不冒险。
pub const DEFAULT_AI_THINKING: &str = "auto";

/// 档位的中文名（设置页下拉与日志共用）。
/// 2026-10-20 用户：设置页不出现 reasoning_effort / token 这类参数，只说对用户的影响。
/// 档位与 API 参数的对应关系见 `analysis::resolve_effort`（low / high / max 原样传给服务商）。
pub fn thinking_label(v: &str) -> &'static str {
    match v {
        "low" => "省钱",
        "high" => "标准",
        "max" => "最强",
        "off" => "不思考",
        _ => "自动（推荐）",
    }
}

/// 档位的一句话说明（设置页下拉下面那行小字）
pub fn thinking_hint(v: &str) -> &'static str {
    match v {
        // 术语表 / 知识点不管选哪一档都不思考（2026-10-15 实测质量不变，见 analysis::resolve_effort）
        "low" => "更省钱，章节质量和「标准」差不多。",
        "high" => "质量最稳，花费比「省钱」高。",
        "max" => "最贵，只在结果明显不够好时再用。",
        "off" => "最快最省，但章节容易出错，不建议。",
        // 自动：章节走 low，术语表 / 知识点不思考，摘要 / 精讲 / 对话走 high（都有实测依据）
        _ => "按内容自动选择，在质量和花费之间取平衡。",
    }
}

// ---------------------------------------------------------------------------
// 录音质量（用户报过"有时完全识别不到我说话"）
// ---------------------------------------------------------------------------

/// 麦克风软件增益（1 / 2 / 4 / 8）。系统输入音量在 Windows 里只能去控制面板调，
/// 所以这里给一个录音链路内的增益，让"麦克风太小声"能就地解决。
pub const KEY_MIC_GAIN: &str = "setting:mic_gain";

/// 实时字幕用的模型别名（small / base / tiny）。
/// 越小越快、越糙；实时稿只是"上课跟得上"，精校稿仍由 turbo 产出。
pub const KEY_LIVE_MODEL: &str = "setting:live_model";

/// **翻译模型**：默认 NLLB-200-distilled-600M。
///
/// 2026-12-16 默认从 M2M100 换成 NLLB。用 20 句课堂句子（意 / 英 → 中）
/// 按术语是否译对打分：
///
/// | 模型 | 术语命中 | 单句耗时 | 体积 | 许可 |
/// |---|---|---|---|---|
/// | m2m100    | 38/58（66%） | 0.50s | 0.5 GB | MIT |
/// | **nllb** 600M | **47/58（81%）** | 0.84s | 0.65 GB | CC-BY-NC-4.0（禁止商用） |
/// | nllb 1.3B | 49/58（84%） | 1.74s | 1.4 GB | CC-BY-NC-4.0 |
///
/// 1.3B 只多 3 个百分点却慢一倍，还会漏翻半句，没有采用。
/// 模型不随程序分发，由用户首次启动时自己从 Hugging Face 下载（runtime/fetch_models.py）。
/// 要把本程序用于商业用途，必须换回 m2m100（设 `TN_MT_MODEL=m2m100`，
/// 模型用 runtime/convert_translate_model.py 转换）。
pub const KEY_MT_MODEL: &str = "setting:mt_model";

/// 默认翻译模型。
pub const DEFAULT_MT_MODEL: &str = "nllb";

/// 可选的翻译模型别名（与 asr_worker.py 的 TRANSLATE_MODELS 对应）。
pub const MT_MODELS: [&str; 2] = ["nllb", "m2m100"];

/// **语音识别的语言**（用户 2026-09 报"明明是意大利语却识别出英语/西班牙语/阿拉伯语"）。
///
/// 为什么要这个设置：whisper 在 `language=None` 时会**逐窗口猜语言**。
/// 实时字幕的窗口只有几秒、用的又是最小的模型，猜错一次整段就变成另一种语言
/// （真机现场：同一节意大利语课，实时稿里出现日语、俄语、西班牙语碎片）。
/// 把语言钉死之后，模型不再猜 —— 实测准确率提升是数量级的。
///
/// 取值：`auto`（默认，仍让模型判断，但会**锁定首次判定结果**，见 live_transcribe.py）
/// 或 `TARGET_LANGS` 里的语言码（如 `it`）。
pub const KEY_ASR_LANG: &str = "setting:asr_lang";
/// 默认：自动（但会在首个足够长的窗口后锁定，不再逐窗重猜）
pub const DEFAULT_ASR_LANG: &str = "auto";

/// **第二语言**（可选）：语言课的老师常常两种语言混着讲
/// （用户 2026-09 指出："英语课老师肯定会说英语和第二个语言给学生讲课"）。
///
/// 钉死一种语言会把另一半说成外语腔调，所以这里允许再声明一种：
///   * 判定**只在 {主语言, 第二语言} 里挑** —— 罗马尼亚语/日语那种误判永远进不来；
///   * 判定必须跑在**≥24 秒**的音频上（实测 6 秒窗口连意大利语都能判成英语 0.63，
///     而 24 秒窗口 base 与 turbo 都稳定给 it 0.94~0.99）；
///   * 第二语言要**明显占优**才会切过去，否则一直用主语言。
///
/// 取值：`none`（默认，不启用）或 `TARGET_LANGS` 里的语言码。
pub const KEY_ASR_LANG2: &str = "setting:asr_lang2";
/// 默认：不启用第二语言
pub const DEFAULT_ASR_LANG2: &str = "none";

/// 读语音识别语言。返回 `None` = 自动（不指定）。
///
/// 越界或读不到一律当自动 —— 与其它设置项同样的"回落默认、绝不猜"策略。
pub fn asr_lang(db_path: &Path) -> Option<String> {
    let v = get(db_path, KEY_ASR_LANG)
        .ok()
        .flatten()
        .map(|s| s.trim().to_lowercase())
        .unwrap_or_else(|| DEFAULT_ASR_LANG.to_string());
    if v == "auto" || !TARGET_LANGS.contains(&v.as_str()) {
        None
    } else {
        Some(v)
    }
}

/// 读第二语言（可选）。返回 `None` = 没启用。
pub fn asr_lang2(db_path: &Path) -> Option<String> {
    let v = get(db_path, KEY_ASR_LANG2)
        .ok()
        .flatten()
        .map(|s| s.trim().to_lowercase())
        .unwrap_or_else(|| DEFAULT_ASR_LANG2.to_string());
    if v == "none" || v.is_empty() || !TARGET_LANGS.contains(&v.as_str()) {
        None
    } else {
        Some(v)
    }
}

/// 读翻译模型别名。任何越界 / 空值一律回落默认（绝不把未知别名丢给 worker）。
/// 环境变量 `TN_MT_MODEL` 优先于设置。
pub fn mt_model(db_path: &Path) -> String {
    let known = |v: String| {
        let v = v.trim().to_lowercase();
        MT_MODELS.contains(&v.as_str()).then_some(v)
    };
    crate::env_any(&["TN_MT_MODEL"])
        .and_then(known)
        .or_else(|| get(db_path, KEY_MT_MODEL).ok().flatten().and_then(known))
        .unwrap_or_else(|| DEFAULT_MT_MODEL.to_string())
}

/// 翻译模型在 `<models>/translate/` 下的目录名（与 mt_lang.py 的 TRANSLATE_MODELS 一致）。
pub fn mt_model_dir(alias: &str) -> &'static str {
    if alias == "m2m100" {
        "m2m100-418M-ct2"
    } else {
        "nllb-200-distilled-600M-ct2"
    }
}

/// 默认 base url。用户可以在设置页改（换供应商只需改这一项 + 模型名）。
pub const DEFAULT_AI_BASE_URL: &str = "https://api.deepseek.com/v1";
/// 默认模型（DeepSeek 当前对外提供的通用模型名，见 api-docs.deepseek.com）
pub const DEFAULT_AI_MODEL: &str = "deepseek-flash";
/// 默认服务商预设 id
pub const DEFAULT_AI_PROVIDER: &str = "deepseek";
/// 默认麦克风增益
pub const DEFAULT_MIC_GAIN: f64 = 1.0;
/// 默认实时字幕模型。
///
/// 2026-09-25 用**真实课堂音频**（informatica.mp3，参照稿是 turbo 精校的 212 词）
/// 重测了一轮，结论改成默认 `small`：
///
/// | 模型 | 跟得上? | 出稿滞后（中位/p90） | WER（越低越准） |
/// |---|---|---|---|
/// | tiny  | 跟得上 | 3.2s / 5.3s | 87% |
/// | base  | 跟得上 | 3.7s / 6.2s | 80% |
/// | small | 跟得上 | 7.2s / 10.7s | **60%** |
/// | medium| **跟不住**（单轮 9.4s） | — | 47% |
///
/// 取舍依据（用户 2026-09 明确要求"找一个既快又准的折中"）：
///   small 是**仍然跟得上**的里面最准的一档，比 base 少 20 个点的错词，
///   代价是滞后从 ~4 秒涨到 ~7-11 秒；medium/turbo 更准但根本跟不上实时，
///   所以"折中"就落在 small。想要更跟手（滞后 ~4 秒）可在设置页切回 base。
/// 最终文本仍由事后 turbo 精校稿给出（更准），实时稿只是"上课跟得上"。
/// 另：实时窗口**必须用 beam=1**（beam≥3 会在短窗口上复读，见 live_transcribe.py）。
pub const DEFAULT_LIVE_MODEL: &str = "small";

/// 默认快捷键（开启后生效）
pub const DEFAULT_HOTKEY: &str = "Ctrl+Alt+R";

// ---------------------------------------------------------------------------
// 转写与翻译（2026-09 用户要求：转写完自动翻，不用再手点一次）
// ---------------------------------------------------------------------------

/// 转写完成后**自动翻译**成目标语言。
///
/// ⚠️ 这是本项目里**唯一默认为 true** 的开关（其余开关一律默认关闭）。
/// 为什么破例：翻译是全本地、零成本、不联网的一步，而"录完/导入完还要
/// 再手点一次翻译"是用户每天都会碰到的摩擦 —— 用户明确要求默认开启。
pub const KEY_AUTO_TRANSLATE: &str = "setting:auto_translate";

/// 目标语言（NLLB 短码，如 `zh` / `en` / `ja`）。
/// 录音页、文件分析页、内容页共用**同一份**配置，改一处两处同步。
pub const KEY_TARGET_LANG: &str = "setting:target_lang";

/// 默认目标语言：中文
pub const DEFAULT_TARGET_LANG: &str = "zh";

/// 可选目标语言（与 `asr_worker.py` 的 `NLLB_LANG` 一一对应，顺序即界面顺序）。
/// 要加语言必须两边同时加，否则 worker 会报"不支持的语言对"。
pub const TARGET_LANGS: [&str; 20] = [
    "zh", "en", "it", "de", "fr", "es", "pt", "ru", "ja", "ko", "ar", "nl", "pl", "ro", "tr",
    "vi", "th", "id", "ms", "hi",
];

/// 界面主题：`system`（跟随系统）/ `light`（浅色）/ `dark`（深色）。
///
/// 默认 `system`：液态玻璃基准页是浅色原生、深色是"另一套材质规则"，
/// 跟随系统最不容易出错；深浅两套 token 都在 `app/src/theme.css`。
pub const KEY_THEME: &str = "setting:theme";
/// 主题可选值（前端下拉与后端校验共用）
pub const THEMES: [&str; 3] = ["system", "light", "dark"];
/// 默认主题
pub const DEFAULT_THEME: &str = "system";

/// 特效强度：`smooth`（流畅，默认：不做实时背景模糊）/ `glass`（真玻璃：实时模糊 + 壁纸漂移）。
///
/// 2026-10-17 改档（用户："这个 app 的初衷就是让中低配电脑也能流畅使用"）：
/// 真玻璃在 780M 核显 + 2560×1600 / 120Hz 上，字幕页快速滚动界面卡住超 50ms 15～17 次，流畅档 0 次；
/// 而两档截图几乎看不出区别（壁纸本身就是柔和渐变，模糊它几乎没有可见效果）→ 默认改成流畅，真玻璃留给想要的人手动开。
/// 旧值 `normal`（原"标准"＝真玻璃，但它只是默认值、没人刻意选过）和 `low`（原"省电"）**读的时候**都当成 `smooth`
/// （用户确认：已有电脑一起切到流畅），库里不改写 —— 退回旧版本时旧值照样认得。只有新选的 `glass` 才是真玻璃。
pub const KEY_FX: &str = "setting:fx";

/// 侧边栏「文件夹」分类栏是否折叠（用户 2026-09：折叠状态要记住）
pub const KEY_FOLDERS_COLLAPSED: &str = "setting:sidebar_folders_collapsed";
pub const FX_LEVELS: [&str; 2] = ["smooth", "glass"];
pub const DEFAULT_FX: &str = "smooth";

/// 库里存的特效档 → 当前档位（见 [`KEY_FX`]：旧的 normal / low 都归到 smooth，不认识的也回默认）
pub fn normalize_fx(raw: Option<&str>) -> &'static str {
    match raw.map(|s| s.trim().to_lowercase()).as_deref() {
        Some("glass") => "glass",
        _ => DEFAULT_FX,
    }
}

/// 目标语言的中文显示名（前端下拉直接用，避免两边各写一份）
pub fn target_lang_label(code: &str) -> &'static str {    match code {
        "zh" => "中文",
        "en" => "英语",
        "it" => "意大利语",
        "de" => "德语",
        "fr" => "法语",
        "es" => "西班牙语",
        "pt" => "葡萄牙语",
        "ru" => "俄语",
        "ja" => "日语",
        "ko" => "韩语",
        "ar" => "阿拉伯语",
        "nl" => "荷兰语",
        "pl" => "波兰语",
        "ro" => "罗马尼亚语",
        "tr" => "土耳其语",
        "vi" => "越南语",
        "th" => "泰语",
        "id" => "印尼语",
        "ms" => "马来语",
        "hi" => "印地语",
        _ => "中文",
    }
}

/// 读一个**默认开启**的开关（读不到 / 解析失败都按 true）。
///
/// 与 `get_bool` 相反：这个函数只给 `KEY_AUTO_TRANSLATE` 用 —— 它默认是"开"，
/// 所以"读不到"必须也回 true，否则首次启动就会被当成用户关过。
pub fn get_bool_default_true(db_path: &Path, key: &str) -> bool {
    match get(db_path, key) {
        Ok(Some(v)) => v == "true" || v == "1",
        _ => true,
    }
}

fn open(db_path: &Path) -> Result<rusqlite::Connection, String> {
    let conn = rusqlite::Connection::open(db_path).map_err(|e| format!("打开数据库失败：{e}"))?;
    conn.pragma_update(None, "journal_mode", "WAL")
        .map_err(|e| format!("设置 WAL 失败：{e}"))?;
    Ok(conn)
}

/// 读一个设置项（不存在则返回 None）
pub fn get(db_path: &Path, key: &str) -> Result<Option<String>, String> {
    let conn = open(db_path)?;
    conn.query_row(
        "SELECT value FROM schema_meta WHERE key = ?1",
        params![key],
        |r| r.get::<_, String>(0),
    )
    .optional()
    .map_err(|e| format!("读设置失败（{key}）：{e}"))
}

/// 写一个设置项
pub fn set(db_path: &Path, key: &str, value: &str) -> Result<(), String> {
    let conn = open(db_path)?;
    conn.execute(
        "INSERT INTO schema_meta (key, value) VALUES (?1, ?2)
         ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        params![key, value],
    )
    .map_err(|e| format!("写设置失败（{key}）：{e}"))?;
    Ok(())
}

/// 读布尔开关。**任何解析失败都返回 false（关闭）**，
/// 绝不能让"读不到"变成"打开"。
pub fn get_bool(db_path: &Path, key: &str) -> bool {
    match get(db_path, key) {
        Ok(Some(v)) => v == "true" || v == "1",
        _ => false,
    }
}

/// AI 对话「联网」开关。**例外：没设置过 = 开**（用户 2026-10-28 定默认开），
/// 所以不能用 get_bool（它读不到就当关）。写进库里的值照常是 "true" / "false"。
pub fn chat_web_enabled(db_path: &Path) -> bool {
    match get(db_path, KEY_CHAT_WEB) {
        Ok(Some(v)) => v == "true" || v == "1",
        Ok(None) => true,
        Err(_) => false,
    }
}

pub fn set_bool(db_path: &Path, key: &str, value: bool) -> Result<(), String> {
    set(db_path, key, if value { "true" } else { "false" })
}

/// 课程词表（设置里的多行文本）。空 = 没有词表；此时分析请求**逐字节**与老版本一致，
/// 前缀缓存仍然命中（见 `analysis::doc_task_extras`）。
pub fn ai_dict(db_path: &Path) -> String {
    get(db_path, KEY_AI_DICT)
        .ok()
        .flatten()
        .unwrap_or_default()
}

/// 语言清单给前端（单独一个函数：塞进 snapshot 的大 json! 里会挤爆宏的递归预算）
fn target_langs_json() -> Vec<serde_json::Value> {
    TARGET_LANGS
        .iter()
        .map(|c| serde_json::json!({ "code": c, "label": target_lang_label(c) }))
        .collect()
}

/// 四档实时频率给前端（同上）
fn live_paces_json() -> Vec<serde_json::Value> {
    LIVE_PACES
        .iter()
        .map(|(v, step, turbo, hint)| {
            serde_json::json!({ "value": v, "step": step, "turbo": turbo, "hint": hint })
        })
        .collect()
}

/// 一次性读全部设置，给前端用
pub fn snapshot(db_path: &Path) -> serde_json::Value {
    let hotkey = get(db_path, KEY_RECORD_HOTKEY)
        .ok()
        .flatten()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| DEFAULT_HOTKEY.to_string());

    let base_url = get(db_path, KEY_AI_BASE_URL)
        .ok()
        .flatten()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| DEFAULT_AI_BASE_URL.to_string());
    let model = get(db_path, KEY_AI_MODEL)
        .ok()
        .flatten()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| DEFAULT_AI_MODEL.to_string());
    let api_key = get(db_path, KEY_AI_API_KEY).ok().flatten().unwrap_or_default();

    let provider = get(db_path, KEY_AI_PROVIDER)
        .ok()
        .flatten()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| DEFAULT_AI_PROVIDER.to_string());

    let mic_gain = get(db_path, KEY_MIC_GAIN)
        .ok()
        .flatten()
        .and_then(|s| s.trim().parse::<f64>().ok())
        .filter(|v| *v >= 0.5 && *v <= 32.0)
        .unwrap_or(DEFAULT_MIC_GAIN);

    let live_model = get(db_path, KEY_LIVE_MODEL)
        .ok()
        .flatten()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| DEFAULT_LIVE_MODEL.to_string());

    // 语音识别语言（越界/读不到 → 自动）
    let asr_lang = get(db_path, KEY_ASR_LANG)
        .ok()
        .flatten()
        .map(|s| s.trim().to_lowercase())
        .filter(|s| s == "auto" || TARGET_LANGS.contains(&s.as_str()))
        .unwrap_or_else(|| DEFAULT_ASR_LANG.to_string());
    // 第二语言（可选，语言课用）
    let asr_lang2 = get(db_path, KEY_ASR_LANG2)
        .ok()
        .flatten()
        .map(|s| s.trim().to_lowercase())
        .filter(|s| s == "none" || TARGET_LANGS.contains(&s.as_str()))
        .unwrap_or_else(|| DEFAULT_ASR_LANG2.to_string());

    // 侧边栏「文件夹」分类栏的折叠状态（默认展开）
    let folders_collapsed = get_bool(db_path, KEY_FOLDERS_COLLAPSED);

    // 界面主题 / 特效强度（液态玻璃）：读不到就用默认值
    let theme = get(db_path, KEY_THEME)
        .ok()
        .flatten()
        .map(|s| s.trim().to_lowercase())
        .filter(|s| THEMES.contains(&s.as_str()))
        .unwrap_or_else(|| DEFAULT_THEME.to_string());
    let fx = normalize_fx(get(db_path, KEY_FX).ok().flatten().as_deref()).to_string();

    let target_lang = get(db_path, KEY_TARGET_LANG)
        .ok()
        .flatten()
        .map(|s| s.trim().to_lowercase())
        .filter(|s| TARGET_LANGS.contains(&s.as_str()))
        .unwrap_or_else(|| DEFAULT_TARGET_LANG.to_string());

    // 思考档位（AI 分析）：与上面同样的"读不到 / 越界 → 回落默认"策略
    let ai_thinking = get(db_path, KEY_AI_THINKING)
        .ok()
        .flatten()
        .map(|s| s.trim().to_lowercase())
        .filter(|s| THINKING_LEVELS.contains(&s.as_str()))
        .unwrap_or_else(|| DEFAULT_AI_THINKING.to_string());

    serde_json::json!({
        "recordHotkeyEnabled": get_bool(db_path, KEY_RECORD_HOTKEY_ENABLED),
        "recordHotkey": hotkey,
        "defaultHotkey": DEFAULT_HOTKEY,
        "autostartEnabled": get_bool(db_path, KEY_AUTOSTART_ENABLED),
        "recordSaveDir": get(db_path, KEY_SAVE_DIR).ok().flatten().unwrap_or_default(),

        "aiEnabled": get_bool(db_path, KEY_AI_ENABLED),
        // 只回传"有没有配"，不回传 key 本身；前端只需要知道配没配
        "aiKeyConfigured": !api_key.trim().is_empty(),
        "aiKeyTail": api_key_tail(&api_key),
        "aiBaseUrl": base_url,
        "aiModel": model,
        "aiProvider": provider,
        "aiAutoChapters": get_bool(db_path, KEY_AI_AUTO_CHAPTERS),
        "chatWeb": chat_web_enabled(db_path),
        "aiDict": ai_dict(db_path),
        "livePace": live_pace(db_path),
        "defaultLivePace": DEFAULT_LIVE_PACE,
        "livePaces": live_paces_json(),
        "defaultAiBaseUrl": DEFAULT_AI_BASE_URL,
        "defaultAiModel": DEFAULT_AI_MODEL,
        "defaultAiProvider": DEFAULT_AI_PROVIDER,
        // 思考档位：给前端的当前值 + 可选清单 + 默认值 + 每个档位的一句说明
        "aiThinking": ai_thinking,
        "defaultAiThinking": DEFAULT_AI_THINKING,
        "thinkingLevels": THINKING_LEVELS
            .iter()
            .map(|v| {
                serde_json::json!({
                    "value": v,
                    "label": thinking_label(v),
                    "hint": thinking_hint(v),
                })
            })
            .collect::<Vec<_>>(),

        "micGain": mic_gain,
        "liveModel": live_model,
        "defaultLiveModel": DEFAULT_LIVE_MODEL,
        // 语音识别语言：auto 或语言码（前端下拉复用 targetLangs 的清单）
        "asrLang": asr_lang,
        "defaultAsrLang": DEFAULT_ASR_LANG,
        // 第二语言（语言课用；none = 不启用）
        "asrLang2": asr_lang2,
        "defaultAsrLang2": DEFAULT_ASR_LANG2,

        // 转写后自动翻译 + 目标语言（录音页 / 文件分析页 / 内容页共用）
        "autoTranslate": get_bool_default_true(db_path, KEY_AUTO_TRANSLATE),
        "targetLang": target_lang,
        "mtModel": mt_model(db_path),
        "defaultMtModel": DEFAULT_MT_MODEL,
        "mtModels": MT_MODELS,
        // 外观（液态玻璃）：主题与特效强度
        "theme": theme,
        "foldersCollapsed": folders_collapsed,
        "fx": fx,
        "defaultTargetLang": DEFAULT_TARGET_LANG,
        "targetLangs": target_langs_json(),
    })
}

/// 只显示 key 的末 4 位，用于让用户确认"配的是哪个 key"
fn api_key_tail(key: &str) -> String {
    let k = key.trim();
    if k.len() <= 4 {
        return String::new();
    }
    k[k.len() - 4..].to_string()
}

/// 读 AI 配置（给 analysis 模块用）。未启用或缺 key 时返回 None。
pub fn ai_config(db_path: &Path) -> Option<AiConfig> {
    if !get_bool(db_path, KEY_AI_ENABLED) {
        return None;
    }
    let key = get(db_path, KEY_AI_API_KEY).ok().flatten().unwrap_or_default();
    if key.trim().is_empty() {
        return None;
    }
    let base = get(db_path, KEY_AI_BASE_URL)
        .ok()
        .flatten()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| DEFAULT_AI_BASE_URL.to_string());
    let model = get(db_path, KEY_AI_MODEL)
        .ok()
        .flatten()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| DEFAULT_AI_MODEL.to_string());
    // 思考档位：读不到 / 值不在白名单里 → 一律回落到默认档（绝不猜）
    let thinking = get(db_path, KEY_AI_THINKING)
        .ok()
        .flatten()
        .map(|s| s.trim().to_lowercase())
        .filter(|s| THINKING_LEVELS.contains(&s.as_str()))
        .unwrap_or_else(|| DEFAULT_AI_THINKING.to_string());
    Some(AiConfig {
        api_key: key.trim().to_string(),
        base_url: base.trim().trim_end_matches('/').to_string(),
        model: model.trim().to_string(),
        thinking,
    })
}

#[derive(Debug, Clone)]
pub struct AiConfig {
    pub api_key: String,
    pub base_url: String,
    pub model: String,
    /// 思考档位：auto / low / high / max / off（见 `KEY_AI_THINKING`）
    pub thinking: String,
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_db(tag: &str) -> std::path::PathBuf {
        let dir = std::env::temp_dir().join(format!("tn-settings-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        crate::db::init(&db).unwrap();
        db
    }

    /// 思考档位：**界面能不能渲染**取决于这个快照里的字段。
    ///
    /// 为什么专门测它：这个项目踩过"新设置项没登记 → 页面空白"的坑。
    /// 前端只是个 `<select>`，它拿不到 `thinkingLevels` 就是空下拉框，
    /// 而 tsc 是查不出"后端少给了一个字段"的。
    /// 特效档改名（2026-10-17）：旧库里的 normal / low 都要读成流畅，只有新选的 glass 是真玻璃
    #[test]
    fn fx_legacy_values_read_as_smooth() {
        assert_eq!(normalize_fx(None), "smooth", "没设置过 → 默认流畅");
        assert_eq!(normalize_fx(Some("normal")), "smooth", "旧「标准」只是默认值 → 切到流畅（用户确认）");
        assert_eq!(normalize_fx(Some("low")), "smooth", "旧「省电」就是现在的流畅");
        assert_eq!(normalize_fx(Some(" Glass ")), "glass");
        assert_eq!(normalize_fx(Some("乱写的")), "smooth");
        let db = temp_db("fx");
        assert_eq!(snapshot(&db)["fx"], "smooth");
        set(&db, KEY_FX, "normal").unwrap();
        assert_eq!(snapshot(&db)["fx"], "smooth", "旧库存着 normal 也必须读成流畅");
        set(&db, KEY_FX, "glass").unwrap();
        assert_eq!(snapshot(&db)["fx"], "glass");
    }

    #[test]
    fn snapshot_carries_thinking_levels_for_the_ui() {
        let db = temp_db("thinking");
        let s = snapshot(&db);

        // 当前值 + 默认值必须有
        assert_eq!(s["aiThinking"], DEFAULT_AI_THINKING);
        assert_eq!(s["defaultAiThinking"], DEFAULT_AI_THINKING);

        // 档位清单：数量、顺序、每一项的 value/label/hint 都要有
        let levels = s["thinkingLevels"].as_array().expect("必须有 thinkingLevels");
        assert_eq!(levels.len(), THINKING_LEVELS.len());
        for (i, lv) in levels.iter().enumerate() {
            assert_eq!(lv["value"], THINKING_LEVELS[i], "顺序必须与后端常量一致");
            assert!(!lv["label"].as_str().unwrap_or("").is_empty(), "档位名不能是空的");
            assert!(
                !lv["hint"].as_str().unwrap_or("").is_empty(),
                "档位说明不能是空的（用户要能看见代价）"
            );
        }
        assert_eq!(s["aiThinking"], "auto", "默认档必须是 auto");
        let _ = std::fs::remove_dir_all(db.parent().unwrap());
    }

    /// 越界的档位值必须回落到默认档，而不是原样带进请求
    #[test]
    fn bad_thinking_value_falls_back_to_default() {
        let db = temp_db("thinking-bad");
        // 直接写一个不在白名单里的值（模拟手工改库 / 老版本残留）
        set(&db, KEY_AI_THINKING, "ultra-mega").unwrap();
        assert_eq!(snapshot(&db)["aiThinking"], DEFAULT_AI_THINKING);

        // ai_config 也必须回落（它才是真正决定发什么参数的地方）
        set_bool(&db, KEY_AI_ENABLED, true).unwrap();
        set(&db, KEY_AI_API_KEY, "test-key").unwrap();
        let cfg = ai_config(&db).expect("配好 key 且有总开关就该有配置");
        assert_eq!(cfg.thinking, DEFAULT_AI_THINKING);
        let _ = std::fs::remove_dir_all(db.parent().unwrap());
    }

    /// 合法值必须原样读出（否则设置页选了不生效）
    #[test]
    fn valid_thinking_value_round_trips() {
        let db = temp_db("thinking-ok");
        for v in THINKING_LEVELS {
            set(&db, KEY_AI_THINKING, v).unwrap();
            assert_eq!(snapshot(&db)["aiThinking"], v, "snapshot 丢了 {v}");
        }
        let _ = std::fs::remove_dir_all(db.parent().unwrap());
    }

    /// 语音识别语言：**界面能不能选、worker 能不能拿到**都取决于这几处。
    ///
    /// 2026-09 用户报"明明是意大利语却识别出英语/西语/阿语"，根因就是
    /// whisper 逐窗猜语言。修法是把语言钉死，而语言来自这个设置 ——
    /// 所以这条链路（snapshot 给界面 → asr_lang() 给 worker）必须钉住。
    #[test]
    fn asr_lang_exposes_to_ui_and_worker() {
        let db = temp_db("asrlang");

        // 默认：自动 → 界面显示 "auto"，worker 侧返回 None（不指定语言）
        assert_eq!(snapshot(&db)["asrLang"], "auto");
        assert_eq!(snapshot(&db)["defaultAsrLang"], "auto");
        assert_eq!(asr_lang(&db), None, "auto 应当翻译成\"不指定语言\"");

        // 选了意大利语 → 界面回显 it，worker 侧拿到 it（这次修复的核心）
        set(&db, KEY_ASR_LANG, "it").unwrap();
        assert_eq!(snapshot(&db)["asrLang"], "it");
        assert_eq!(asr_lang(&db).as_deref(), Some("it"));

        // 大小写与空格要容忍
        set(&db, KEY_ASR_LANG, "  ZH  ").unwrap();
        assert_eq!(snapshot(&db)["asrLang"], "zh");
        assert_eq!(asr_lang(&db).as_deref(), Some("zh"));

        // 越界值一律回落"自动"，绝不把一个乱码语言发给 whisper
        set(&db, KEY_ASR_LANG, "klingon").unwrap();
        assert_eq!(snapshot(&db)["asrLang"], "auto");
        assert_eq!(asr_lang(&db), None);

        let _ = std::fs::remove_dir_all(db.parent().unwrap());
    }

    /// 「实时字幕频率」档（用户 2026-10-04）：四档的映射必须稳定 ——
    /// 它直接决定"多久重算一次窗口"，实测窗口 10 秒时：1 秒一次要 1.3 倍算力（small 勉强）、
    /// 4 秒一次只要 0.33 倍（刚好塞得下 turbo）。所以：
    ///   · 追快 = 1 秒 + 用户选的模型；
    ///   · 追准 = 4 秒 + **强制 turbo** + 开词表提示；
    ///   · 越界/没设 → 均衡（2 秒）+ 用户选的模型，绝不把乱值传给 worker。
    #[test]
    fn live_pace_maps_to_step_and_model() {
        let db = temp_db("livepace");

        // 默认 = 均衡（2 秒），模型用用户选的
        assert_eq!(live_pace(&db), "balanced");
        assert_eq!(live_pace_params(&db, "small"), (2.0, "small".to_string(), false));

        set(&db, KEY_LIVE_PACE, "fast").unwrap();
        assert_eq!(live_pace_params(&db, "small"), (1.0, "small".to_string(), false));

        set(&db, KEY_LIVE_PACE, "eco").unwrap();
        assert_eq!(live_pace_params(&db, "medium"), (3.0, "medium".to_string(), false));

        // 追准：换 turbo + 开词表
        set(&db, KEY_LIVE_PACE, "accurate").unwrap();
        assert_eq!(live_pace_params(&db, "small"), (4.0, "turbo".to_string(), true));

        // 乱值回落均衡
        set(&db, KEY_LIVE_PACE, "turbo-please").unwrap();
        assert_eq!(live_pace(&db), "balanced");
        assert_eq!(live_pace_params(&db, "small"), (2.0, "small".to_string(), false));

        // 四档都要出现在给前端的清单里（设置页用它渲染下拉）
        let list = snapshot(&db)["livePaces"].as_array().cloned().unwrap_or_default();
        assert_eq!(list.len(), 4, "四档都要回给界面");
        assert!(list.iter().any(|p| p["value"] == "accurate" && p["turbo"] == true));

        let _ = std::fs::remove_dir_all(db.parent().unwrap());
    }

    /// 术语提示（课程词表 → whisper 的 initial_prompt）：本地免费，但**必须限长** ——
    /// whisper 的提示窗口只有约 224 token，塞多了会把真正的内容挤掉。
    #[test]
    fn asr_prompt_is_capped_and_merges_dict_with_terms() {
        let db = temp_db("asrprompt");

        // 没词表 → 空提示（等于不传，行为与老版本一致）
        assert_eq!(asr_prompt(&db, ""), "");

        set(&db, KEY_AI_DICT, "forza di gravità\nPitagora").unwrap();
        let p = asr_prompt(&db, "byte、Leibniz");
        assert!(p.contains("forza di gravità"));
        assert!(p.contains("Pitagora"));
        assert!(p.contains("byte") && p.contains("Leibniz"), "本内容术语表也要带上");
        assert!(!p.contains('\n'), "换行要换成顿号，免得模型把词表当正文");

        // 超长必须截断（whisper 提示窗口约 224 token）
        let long = "termine".repeat(500);
        let capped = asr_prompt(&db, &long);
        assert!(capped.chars().count() <= 600, "必须限长，实得 {}", capped.chars().count());

        let _ = std::fs::remove_dir_all(db.parent().unwrap());
    }
}
