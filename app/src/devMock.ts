/**
 * 浏览器预览用的假后端（只在 `npm run dev` + 普通浏览器里生效）。
 *
 * 为什么要它：界面改动要"截图验证"（AGENTS.md §3），但截真窗口会抢用户桌面焦点；
 * 而前端脱离 Tauri 直接跑会卡在第一个 invoke 上，整页空白。
 * 这里在 **没有 `__TAURI_INTERNALS__`** 时塞一个最小桩：命令返回演示数据，事件监听返回空操作。
 * 真 app（Tauri 里）有 `__TAURI_INTERNALS__`，本文件什么都不做；生产构建里 main.tsx
 * 只在 `import.meta.env.DEV` 时才 import 它，所以不会进安装包。
 */
const w = window as unknown as Record<string, unknown>;

if (!w.__TAURI_INTERNALS__) {
  const cues = (texts: string[]) =>
    texts.map((text, i) => ({ index: i, start_ms: i * 6200, end_ms: i * 6200 + 5800, text }));
  const it = [
    "Buongiorno a tutti, oggi parliamo della teoria dei giochi.",
    "Partiamo da un esempio classico: il dilemma del prigioniero.",
    "Due giocatori devono scegliere se cooperare o tradire.",
    "Se entrambi cooperano, ottengono un risultato migliore.",
    "Ma ciascuno ha un incentivo individuale a tradire.",
    "Questo è ciò che chiamiamo equilibrio di Nash.",
    "Vediamo ora la matrice dei payoff alla lavagna.",
    "Le righe rappresentano le strategie del primo giocatore.",
  ];
  const zh = [
    "大家早上好，今天我们讲博弈论。",
    "我们从一个经典例子开始：囚徒困境。",
    "两个参与者必须选择合作还是背叛。",
    "如果双方都合作，会得到更好的结果。",
    "但每个人都有背叛的个体动机。",
    "这就是我们所说的纳什均衡。",
    "现在我们来看黑板上的收益矩阵。",
    "行代表第一个参与者的策略。",
  ];
  const history = [
    { video_id: "rec-1", title: "博弈论 · 第 3 讲 纳什均衡", duration_sec: 5410, cue_count: 0, has_caption: false, has_transcript: true, transcript_lang: "it", transcript_segs: 812, folder_id: 1, favorite: true, created_at: "2026-12-03T06:10:00Z" },
    { video_id: "rec-2", title: "微观经济学 · 消费者理论", duration_sec: 4820, cue_count: 0, has_caption: false, has_transcript: true, transcript_lang: "it", transcript_segs: 640, folder_id: 1, favorite: false, created_at: "2026-11-28T06:10:00Z" },
    { video_id: "rec-3", title: "Statistics Lecture 7 — Regression", duration_sec: 3600, cue_count: 0, has_caption: false, has_transcript: true, transcript_lang: "en", transcript_segs: 455, folder_id: 2, favorite: false, created_at: "2026-11-20T06:10:00Z" },
    { video_id: "rec-4", title: "2026-10-12 课堂录音", duration_sec: 2710, cue_count: 0, has_caption: false, has_transcript: true, transcript_lang: "it", transcript_segs: 301, folder_id: null, favorite: false, created_at: "2026-10-12T06:10:00Z" },
  ];
  const result = (id: string) => {
    const h = history.find((x) => x.video_id === id) ?? history[0];
    return {
      video_id: h.video_id, title: h.title, duration_sec: h.duration_sec,
      captions: [], caption_translations: [], caption_from_cache: true,
      transcript_lang: h.transcript_lang, transcript: cues(it), transcript_translations: zh,
      transcript_from_cache: true, transcript_done: true, transcript_refined: true, actions: [],
    };
  };
  const settings = {
    recordHotkeyEnabled: true, recordHotkey: "Ctrl+Alt+R", defaultHotkey: "Ctrl+Alt+R",
    autostartEnabled: false, recordSaveDir: "D:\\TransNote\\媒体库", aiEnabled: true, aiDict: "",
    aiKeyConfigured: new URLSearchParams(location.search).get("nokey") !== "1" /* ?nokey=1 = 没配 AI Key（截引导卡片用） */, aiKeyTail: "a1b2", aiBaseUrl: "https://api.deepseek.com", aiModel: "deepseek-chat",
    aiProvider: "deepseek", aiAutoChapters: true, chatWeb: true, aiThinking: "auto", defaultAiThinking: "auto",
    thinkingLevels: [{ value: "auto", label: "自动", hint: "" }], defaultAiBaseUrl: "", defaultAiModel: "", defaultAiProvider: "",
    targetLang: "zh", targetLangs: [{ code: "zh", label: "中文" }, { code: "en", label: "英语" }, { code: "it", label: "意大利语" }], theme: "system", fx: "smooth", foldersCollapsed: false,
  };
  // AI 对话的"盘上记录"：chat_ask 问完接上去，之后 chat_get 读到的就是存过盘的（与真后端一致）。
  // 交给界面的一律是副本 —— 免得这里改了数组，界面 state 跟着被悄悄改掉。
  type MockChat = { messages: Record<string, unknown>[]; [k: string]: unknown };
  const chatRecord = () =>
    (w.__chatRec ??= {
      video_id: "rec-1", title: "博弈论 · 第 3 讲", created_at: "", updated_at: "",
      files: [1, 2, 3, 4, 5].map((i) => ({
        name: `屏幕截图 2026-10-11 18480${i}.png`, stored: `f${i}`, size: 1_600_000 + i * 90_000,
        kind: "image", note: "", chars: 2000 + i * 700, added_at: "",
      })),
      messages: [
        { role: "user", content: "这节课讲了哪几个重点？", at: "10-15 15:20" },
        {
          role: "ai", at: "10-15 15:20",
          content: "根据本录音，这节课的重点有三个：\n1. 囚徒困境的设定与收益矩阵 [00:06]\n2. 为什么个体理性会导致集体次优 [00:24]\n3. 纳什均衡的定义 [00:31]\n\n建议复习时先把收益矩阵自己画一遍。",
        },
        { role: "user", content: "给这节课起一个简短的意大利语标题", at: "10-15 15:22" },
        {
          role: "ai", at: "10-15 15:22",
          content: "**首选**\n- Il dilemma del prigioniero e l'equilibrio di Nash\n\n**备选**\n- Razionalità individuale, esito collettivo\n- Giochi, strategie, equilibri",
        },
        { role: "user", content: "纳什是谁？", at: "10-28 10:02" },
        {
          role: "ai", at: "10-28 10:02",
          content: "课堂里只提到了「纳什均衡」这个名字，没有介绍纳什本人。网上的资料：\n\n约翰·纳什（John Nash，1928–2015）是美国数学家，1950 年在博士论文里提出了纳什均衡 [维基百科](https://zh.wikipedia.org/wiki/约翰·纳什)，1994 年因此获得诺贝尔经济学奖。\n\n🔎 本次联网：查维基百科（zh）「约翰·纳什」\n\n**联网来源**\n1. [约翰·纳什 - 维基百科](https://zh.wikipedia.org/wiki/约翰·纳什)",
        },
      ],
    }) as MockChat;
  const table: Record<string, (a: Record<string, unknown>) => unknown> = {
    // ?setup=1 = 模型没下（看首次启动的下载页）；&paused=1 = 下载没完成的样子
    models_status: () => {
      const qs = new URLSearchParams(location.search);
      const on = qs.get("setup") === "1";
      const m = (key: string, label: string, bytes: number, done: number) => ({
        key, label, bytes, required: true, installed: !on || done >= bytes, done: on ? done : bytes,
      });
      return {
        running: on && qs.get("paused") !== "1",
        models: [m("small", "实时字幕", 264464607, 264464607), m("translate", "翻译", 642499536, 301e6), m("turbo", "课后精校", 1624555275, 0)],
      };
    },
    record_devices: () => ({ devices: [{ index: 1, name: "麦克风阵列", hostapi: "MME", channels: 2, default_samplerate: 44100 }], default_index: 1 }),
    list_history: () => history,
    list_folders: () => [{ id: 1, name: "经济学", count: 2 }, { id: 2, name: "统计", count: 1 }],
    get_settings: () => settings,
    set_setting: () => settings,
    open_cached: (a) => result(String(a.videoId)),
    translation_status: () => ({ captionTotal: 0, captionTranslated: 0, transcriptTotal: 8, transcriptTranslated: 8, modelInstalled: true }),
    record_status: () => null,
    list_marks: () => [{ seg_index: 5 }],
    content_languages: () => ({ source: "it", target: "zh" }),
    list_ai_models: () => ["deepseek-chat", "deepseek-reasoner"],
    // 2026-12-04 换装第 6 步：存储管理成了独立页面，模拟数据补成后端 storage_overview 的真实格式，截图才看得出彩条和课程列表
    storage_overview: () => ({
      items: [
        { video_id: "v1", title: "博弈论 · 第 3 讲 纳什均衡", video_bytes: 702e6, audio_bytes: 0, has_video: true, has_audio: false, has_content: true },
        { video_id: "v2", title: "微观经济学 · 消费者理论", video_bytes: 0, audio_bytes: 96e6, has_video: false, has_audio: true, has_content: true },
        { video_id: "v4", title: "2026-10-12 课堂录音", video_bytes: 0, audio_bytes: 0, has_video: false, has_audio: false, has_content: true },
      ],
      totalVideoBytes: 702e6,
      totalAudioBytes: 96e6,
      modelsBytes: 611e6,
      subtitlesBytes: 64e6,
      dbBytes: 8.6e6,
      mediaDir: "D:\TransNote\媒体库",
    }),
    // AI 对话演示数据（5 个上传文件 + 跨对话记忆 —— 验证"资料不再常驻顶部"）
    chat_get: () => ({
      root: "",
      others: [
        { video_id: "rec-2", title: "Le invasioni del X secolo", updated_at: "", message_count: 12, file_count: 0 },
        { video_id: "rec-3", title: "文件分析 2026-10-07 16:12", updated_at: "", message_count: 2, file_count: 0 },
      ],
      record: structuredClone(chatRecord()),
    }),
    // AI 对话提问：与真后端一样**回答完才存盘**（chat.rs 的 chat_ask），用来复现 / 验证
    // "想的途中换页面，问题和「正在思考」还在、回答到了直接显示"（用户 2026-12-12）。
    //   ?slow=N 把"思考"放慢 N 倍（默认 1.5 秒）；?chatfail=1 回答失败（记录里留一条失败说明，同真后端）
    chat_ask: async (a) => {
      const qs = new URLSearchParams(location.search);
      const slow = Number(qs.get("slow")) || 1;
      await new Promise((r) => setTimeout(r, 1500 * slow));
      const d = new Date();
      const p = (n: number) => String(n).padStart(2, "0");
      const at = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
      const rec = chatRecord(); // 回答完再取最新记录接上去（同修好后的后端）
      const q = String(a.question);
      rec.messages.push({ role: "user", content: q, at, files: [] });
      if (qs.get("chatfail") === "1") {
        const error = "模拟的超时";
        rec.messages.push({ role: "assistant", content: `⚠️ 这次回答失败：${error}`, at, files: [], error: true });
        return { record: structuredClone(rec), ok: false, error };
      }
      rec.messages.push({ role: "assistant", content: `（模拟回答）关于「${q}」：……`, at, files: [] });
      return { record: structuredClone(rec), ok: true };
    },
    // 上传附件：模拟"识别扫描件要一会儿"（?slow=N 同上），完了接到"盘上"记录（同修好后的后端）
    pick_files: () => ["C:\\模拟\\第3讲讲义（扫描件）.pdf"],
    chat_upload: async (a) => {
      const slow = Number(new URLSearchParams(location.search).get("slow")) || 1;
      await new Promise((r) => setTimeout(r, 1500 * slow));
      const rec = chatRecord();
      const name = String(a.path).split("\\").pop() ?? "file";
      const files = rec.files as Record<string, unknown>[];
      const stored = `up${files.length + 1}`;
      files.push({ name, stored, size: 2_400_000, kind: "pdf", note: "云端视觉识别 12 页", chars: 9800, added_at: "", sent_to_model: false });
      rec.messages.push({ role: "assistant", content: `📎 已上传「${name}」（2.3 MB，云端视觉识别 12 页）。现在可以就它提问。`, at: "", files: [name] });
      return { record: structuredClone(rec) };
    },
    chat_delete_file: (a) => {
      const rec = chatRecord();
      const files = rec.files as Record<string, unknown>[];
      const f = files.find((x) => x.stored === a.stored);
      rec.files = files.filter((x) => x.stored !== a.stored);
      rec.messages.push({ role: "assistant", content: `🗑 已移除上传的文件「${f?.name ?? a.stored}」。`, at: "", files: [] });
      return { record: structuredClone(rec) };
    },
    // 分析页演示数据（摘要 + 术语表；时间戳照常带着 —— 用来验证"界面不显示"）
    open_deepseek_platform: () => "已在浏览器打开 https://platform.deepseek.com/（开发预览：不真的打开）",
    open_external_url: (a) => `已在浏览器打开 ${String(a.url)}（开发预览：不真的打开）`,
    open_user_guide: () => "已在浏览器打开使用说明（开发预览：不真的打开）",
    get_analysis: (a) => {
      const k = String(a.kind);
      const demo: Record<string, unknown> = {
        summary: {
          overview:
            "本节介绍教材的结构与「概念图」学习法，然后进入第一章：11 世纪的复兴。老师从农业、城市、商业三个核心出发，" +
            "分析公元 1000 年后人口增长的气候与农业原因，说明修道院的编年史为什么可以当史料，以及犁、挽具、马蹄铁、耙等农业技术革新。",
          points: [
            { text: "学习方法：先通读、划重点，再挑出 5–10 个带日期的关键概念画进概念图。", refs_ms: [0, 8440] },
            { text: "第一章的三个核心是农业、城市与商业，三者互相推动。", refs_ms: [13440] },
            { text: "公元 1000 年后欧洲人口明显增长，气候转暖与耕地扩大是主要原因。", refs_ms: [27040] },
            { text: "修道院编年史：记录了饥荒、丰收与天象，是研究这一时期最重要的史料之一。", refs_ms: [28520] },
            { text: "重犁、肩轭式挽具、马蹄铁和耙的普及让单位土地产量大幅提高。", refs_ms: [31810] },
          ],
          emphasis: [
            { text: "概念图不是摘要，而是一两个能唤起推理过程的关键词；不要整段抄书。", refs_ms: [28520] },
            { text: "作业：20 分钟内用同样方法处理第 2 段；周一前完成第 3 段和本章第一张概念图。", refs_ms: [31810] },
          ],
        },
        // 精讲 v2（讲义）演示：一节博弈论课，各类内容块都用上了；原文版放旧版数据，用来看"升级提示"
        structure: {
          title: "囚徒困境与纳什均衡",
          subtitle: "从一个两人博弈出发，理解「个体理性导致集体非理性」，并学会找纯策略纳什均衡。",
          intro:
            "这节课用囚徒困境引出博弈论的核心问题：每个人都做对自己最好的选择，结果却对大家都不好。" +
            "主线是「收益矩阵 → 最优反应 → 纳什均衡」。建议先看第 1 节把矩阵读懂，再跟着第 3 节的步骤自己找一遍均衡。",
          sections: [
            {
              heading: "博弈的三要素与收益矩阵",
              refs_ms: [0],
              blocks: [
                {
                  type: "para",
                  text:
                    "一个博弈由三样东西定义：参与者、每个人可选的策略、以及每种策略组合下各自得到的收益。" +
                    "两个人、每人两种策略时，最方便的写法就是收益矩阵：行是甲的策略，列是乙的策略，格子里先写甲的收益、再写乙的收益。",
                },
                {
                  type: "table",
                  label: "囚徒困境的收益矩阵（刑期取负数，数字越大越好）",
                  headers: ["甲 \\ 乙", "乙：坦白", "乙：沉默"],
                  rows: [
                    ["甲：坦白", "(−5, −5)", "(0, −10)"],
                    ["甲：沉默", "(−10, 0)", "(−1, −1)"],
                  ],
                },
                {
                  type: "callout",
                  tone: "tip",
                  label: "读矩阵的小技巧",
                  text: "看甲时只看每个格子的第一个数、比较同一列；看乙时只看第二个数、比较同一行。",
                },
              ],
            },
            {
              heading: "为什么两个人都会坦白",
              refs_ms: [8440],
              blocks: [
                {
                  type: "para",
                  text:
                    "不管乙怎么选，甲坦白都更好：乙坦白时 −5 好于 −10，乙沉默时 0 好于 −1。这种「无论对方怎么做都更好」的策略叫占优策略。" +
                    "乙的处境完全对称，所以两人都坦白，各判 5 年 —— 明明都沉默只要各判 1 年。",
                },
                {
                  type: "callout",
                  tone: "key",
                  label: "老师强调",
                  text: "囚徒困境的要点不是「人很自私」，而是：个体理性的选择加在一起，可能得到集体非理性的结果。考试常考这句话的解释。",
                },
                {
                  type: "callout",
                  tone: "example",
                  label: "生活里的类比",
                  text: "两家加油站打价格战：各自降价都能抢到客人，结果两家一起降价、谁都没多赚，利润却都变薄了。",
                },
              ],
            },
            {
              heading: "纳什均衡：怎么找",
              refs_ms: [13440],
              blocks: [
                {
                  type: "para",
                  text: "纳什均衡是这样一个策略组合：给定别人的选择，谁单独改变自己的策略都不会更好。它不要求结果「最好」，只要求「没人想单独跑」。",
                },
                {
                  type: "steps",
                  items: [
                    { title: "固定乙的每一列", text: "在每一列里找出甲收益最大的格子，在第一个数下面画线 —— 这是甲的最优反应。" },
                    { title: "固定甲的每一行", text: "在每一行里找出乙收益最大的格子，在第二个数下面画线 —— 这是乙的最优反应。" },
                    { title: "找两个数都画了线的格子", text: "这个格子里双方都在对对方做最优反应，谁也不想单独改，它就是纯策略纳什均衡。" },
                  ],
                },
                {
                  type: "formula",
                  label: "纳什均衡的定义",
                  text: "u_i(s_i*, s_-i*) ≥ u_i(s_i, s_-i*)   对所有参与者 i、所有策略 s_i 成立",
                  note: "u_i 是 i 的收益；s_-i* 表示「除 i 以外其他人的均衡策略」。读法：别人不动时，i 换任何策略都不会更好。",
                },
                {
                  type: "callout",
                  tone: "warn",
                  label: "易错",
                  text: "纳什均衡不一定是帕累托最优：囚徒困境里（坦白，坦白）是均衡，但（沉默，沉默）对两人都更好。",
                },
              ],
            },
            {
              heading: "这个概念从哪里来",
              refs_ms: [27040],
              blocks: [
                {
                  type: "timeline",
                  items: [
                    { time: "1928", title: "冯·诺依曼证明极小极大定理", text: "零和博弈第一次有了严格的数学基础。" },
                    { time: "1944", title: "《博弈论与经济行为》出版", text: "博弈论成为经济学的分析工具。" },
                    { time: "1950", title: "纳什提出均衡概念", text: "把分析从零和博弈推广到一般的非合作博弈。" },
                  ],
                },
                {
                  type: "concepts",
                  items: [
                    { title: "占优策略", text: "不论对手怎么选，都比自己其他策略更好的策略。", example: "囚徒困境里的「坦白」" },
                    { title: "最优反应", text: "给定对手的策略时，让自己收益最大的策略。" },
                  ],
                },
              ],
            },
          ],
          key_concepts: [
            { term: "纳什均衡", def: "给定他人策略，任何人单独偏离都不会获益的策略组合。", example: "（坦白，坦白）" },
            { term: "占优策略", def: "无论对方如何选择都严格更好的策略。" },
            { term: "帕累托最优", def: "不可能在不损害任何人的前提下让某人变得更好的状态。", example: "（沉默，沉默）" },
            { term: "收益矩阵", def: "列出每种策略组合下各方收益的表格。" },
          ],
          questions: [
            {
              q: "如果两个囚徒可以事先商量好都沉默，结果会改变吗？",
              hint: "想想商量好之后，每个人单独背叛还有没有好处。",
              answer: "通常不会：承诺没有约束力，给定对方沉默，自己坦白（0）仍好于沉默（−1），所以双方都有背叛的动机。",
            },
            {
              q: "纳什均衡一定唯一吗？",
              hint: "试着构造一个两个格子都「双画线」的矩阵。",
              answer: "不一定，比如协调博弈（两人都想选同一家餐厅）有两个纯策略均衡。",
            },
          ],
          recap: [
            { title: "三要素", text: "参与者、策略、收益；两人两策略用收益矩阵表示。" },
            { title: "占优策略", text: "不管对方怎么选都更好的策略，囚徒困境里是坦白。" },
            { title: "纳什均衡", text: "谁单独改都不会更好；用画线法找双画线的格子。" },
            { title: "均衡 ≠ 最好", text: "个体理性可能导致集体非理性。" },
          ],
        },
        "structure@orig": {
          flows: [
            {
              title: "Metodo per studiare un capitolo",
              steps: [
                { text: "Leggere la prima parte del capitolo con la matita.", refs_ms: [0] },
                { text: "Sottolineare le parti importanti.", refs_ms: [8440] },
              ],
            },
          ],
          comparisons: [],
          highlights: [{ text: "Prima si legge e si capisce, poi si costruisce la mappa.", refs_ms: [27040] }],
        },
        concepts: {
          items: [
            { name: "mappa concettuale", note: "概念图：用关键词和连线表示概念之间的依赖关系", level: "重点", refs_ms: [0] },
            { name: "rinascita dell'XI secolo", note: "11 世纪的复兴：农业、城市、商业同时发展", level: "重点", refs_ms: [13440] },
            { name: "crescita demografica", note: "人口增长：公元 1000 年后气候转暖、耕地扩大", level: "基础", refs_ms: [27040] },
            { name: "cronache monastiche", note: "修道院编年史：当时最重要的史料，但记录者有立场", level: "易错", refs_ms: [28520] },
            { name: "aratro pesante", note: "重犁：能翻动北欧的黏重土壤", level: "基础", refs_ms: [31810] },
          ],
        },
        "summary@orig": {
          overview: "La lezione tratta l'amor cortese e il manuale di Andrea Cappellano.",
          points: [
            { text: "L'amor cortese nasce nelle corti del sud della Francia e segue regole precise.", refs_ms: [0, 8440] },
            { text: "L'ideologia è così strutturata che esiste un manuale famoso in tutta Europa.", refs_ms: [13440, 27040] },
          ],
          emphasis: [{ text: "Il «prontuario»: una sorta di libro delle istruzioni.", refs_ms: [28520] }],
        },
        glossary: [
          { term: "amor cortese", zh: "宫廷爱情", start_ms: 0, note: "" },
          { term: "prontuario", zh: "手册", start_ms: 28520, note: "" },
        ],
        chapters: [
          { start_ms: 0, title: "宫廷爱情的定义" },
          { start_ms: 28520, title: "什么是「手册」" },
        ],
        // ?qa=1：带一份答疑（看答疑页底部的导出按钮）；默认没有，保持"还没有答疑内容"的空状态
        ...(new URLSearchParams(location.search).get("qa") === "1"
          ? {
              qa: {
                items: [
                  { point: "Ma ciascuno ha un incentivo individuale a tradire.", explain: "每个人单独看都有背叛的动机：不管对方怎么选，自己背叛都更划算。", refs_ms: [24000] },
                ],
                advice: "先把收益矩阵画出来，再逐格找最优反应。",
              },
            }
          : {}),
      };
      // ?fresh=1：当作什么都还没生成（验证「生成分析」的顺序）；?missing=a,b：只缺这几项
      const qs = new URLSearchParams(location.search);
      // 本次会话里「生成」过的算有（与真后端一致：生成完就落库）
      const generated = (w.__generated ??= new Set<string>()) as Set<string>;
      if ((qs.get("fresh") === "1" || (qs.get("missing") ?? "").split(",").includes(k)) && !generated.has(k))
        return { exists: false };
      ((w.__demo ??= {}) as Record<string, unknown>)[k] = demo[k];
      if (k in demo) return { exists: true, model: "deepseek-chat", result: demo[k] };
      // 生成过、但没有演示数据的（如章节原文版）：与真后端一致 —— 生成完就落库、读得到
      // （内容是 generate_analysis 当时给的同一个空壳）。原来一律报"没有"，面板完成后去库里重读时会变回「未生成」。
      return generated.has(k)
        ? { exists: true, model: "mock", result: k.startsWith("chapters") ? [] : {} }
        : { exists: false };
    },
    // 生成：记下每次请求的开始 / 结束时间（window.__genLog），按类别给个假耗时，用来验证顺序与"只跑缺的"。
    // 还模拟后端的任务位与「阶段」事件（analysis_flow.rs 的 emit_stage / ensure_target_analysis）：
    //   原文版先发 base、等目标版（目标版没生成过就替它生成并"落库"），同一类已在跑时发 dup 并等它；
    //   ?slow=N 把耗时放慢 N 倍（好截到"等底稿"）；?failonce=a,b 这几类第一次调用失败
    //   （复现用户 2026-12-10 的"目标版显示失败，其实原文版已经替它生成好了"）。
    generate_analysis: async (a) => {
      const k = String(a.kind);
      const vid = String(a.videoId);
      const qs = new URLSearchParams(location.search);
      const slow = Number(qs.get("slow")) || 1;
      const sleep = (t: number) => new Promise((r) => setTimeout(r, t * slow));
      const ms: Record<string, number> = { chapters: 300, glossary: 200, concepts: 250, summary: 500, structure: 800 };
      const gen = (w.__generated ??= new Set<string>()) as Set<string>;
      const busy = (w.__inflight ??= new Set<string>()) as Set<string>;
      const failedOnce = (w.__failedOnce ??= new Set<string>()) as Set<string>;
      const absent = (key: string) =>
        !gen.has(key) && (qs.get("fresh") === "1" || (qs.get("missing") ?? "").split(",").includes(key));
      const stage = (s: string) => emit("analysis://stage", { videoId: vid, kind: k, stage: s });
      const saved = (w.__demo ?? {}) as Record<string, unknown>;
      const result = (cached: boolean) => ({
        cached,
        model: "mock",
        result: saved[k] ?? (k.startsWith("chapters") ? [] : {}),
      });
      if (k.endsWith("@orig")) {
        const base = k.replace("@orig", "");
        stage("base");
        while (busy.has(base)) await sleep(50);
        if (absent(base)) {
          busy.add(base);
          await sleep(ms[base] ?? 300);
          busy.delete(base);
          gen.add(base);
        }
      }
      if (busy.has(k)) {
        stage("dup");
        while (busy.has(k)) await sleep(50);
        if (!absent(k)) return result(true);
        throw "同一类刚才那次生成没有成功：模拟失败";
      }
      busy.add(k);
      stage("run");
      const log = (w.__genLog ??= []) as { kind: string; start: number; end?: number }[];
      const rec: { kind: string; start: number; end?: number } = { kind: k, start: Math.round(performance.now()) };
      log.push(rec);
      await sleep(ms[k.replace("@orig", "")] ?? 300);
      busy.delete(k);
      rec.end = Math.round(performance.now());
      if ((qs.get("failonce") ?? "").split(",").includes(k) && !failedOnce.has(k)) {
        failedOnce.add(k);
        throw "精讲：第 3 次调用失败（可重试）：模拟的超时";
      }
      gen.add(k);
      return result(false);
    },
  };
  // ?live=1：模拟"正在录音 + 实时字幕"（黑字整句 + 译文 + 一行灰字），截图验证实时字幕的样式
  const live = new URLSearchParams(location.search).get("live") === "1";
  const t0 = Date.now();
  if (live) {
    table.record_status = () => ({
      active: true, path: "", started_at_ms: t0 - 42000, samplerate: 16000, device: "麦克风（模拟）",
      session_id: "rec-1", worker_alive: true, elapsed_ms: Date.now() - t0 + 42000, live_model: "small",
    });
  }
  // 事件：记下 listen 注册的回调，好往里推模拟消息
  let cb = 0;
  const callbacks: Record<number, (e: unknown) => void> = {};
  const listeners: Record<string, number[]> = {};
  const emit = (event: string, payload: unknown) =>
    (listeners[event] ?? []).forEach((id) => callbacks[id]?.({ event, id, payload }));
  w.__TAURI_INTERNALS__ = {
    metadata: { currentWindow: { label: "main" }, currentWebview: { label: "main" } },
    transformCallback: (f: (e: unknown) => void) => {
      callbacks[++cb] = f;
      return cb;
    },
    unregisterCallback: () => {},
    convertFileSrc: (p: string) => p,
    invoke: async (cmd: string, args: Record<string, unknown> = {}) => {
      if (cmd === "plugin:event|listen") {
        const ev = String(args.event);
        (listeners[ev] ??= []).push(Number(args.handler));
        return Number(args.handler);
      }
      if (cmd.startsWith("plugin:event|")) return cb;
      const f = table[cmd];
      if (f) return f(args);
      console.debug("[devMock] 未模拟的命令", cmd, args);
      return null;
    },
  };
  w.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener: () => {} };

  // 截图用的 URL 开关（无头浏览器点不了按钮）：?open=1&theme=dark&click=.settings-sidebar-entry&click=.nav-item~4
  //   open=N  → 打开内容库第 N 门课；theme → 强制主题
  //   click=选择器[~第几个]（可重复，按顺序每 300ms 点一个）
  const q = new URLSearchParams(location.search);
  // ?shot=1：截图对比用（app/scripts/css_shots.py）。同一个页面每次截出来必须逐像素相同：
  //   关掉所有动画 / 过渡（壁纸漂移、主题切换渐变、闪烁的光标），并把时钟钉死（日志栏里有时间）。
  if (q.get("shot") === "1") {
    const st = document.createElement("style");
    st.textContent =
      "*,*::before,*::after{animation:none!important;transition:none!important;caret-color:transparent!important}";
    document.head.appendChild(st);
    const FIXED = new Date("2026-10-16T10:00:00").getTime();
    const RealDate = Date;
    class FixedDate extends RealDate {
      constructor(...a: ConstructorParameters<typeof Date> | []) {
        super(...((a.length ? a : [FIXED]) as [number]));
      }
      static now() {
        return FIXED;
      }
    }
    (window as unknown as { Date: DateConstructor }).Date = FixedDate as unknown as DateConstructor;
  }
  const click = (spec: string) => {
    const [sel, nth] = spec.split("~");
    (document.querySelectorAll(sel)[(Number(nth) || 1) - 1] as HTMLElement | undefined)?.click();
  };
  setTimeout(() => {
    const n = Number(q.get("open"));
    if (n) click(`.course-item~${n}`);
    const clicks = q.getAll("click");
    clicks.forEach((s, i) => setTimeout(() => click(s), 300 * (i + 1)));
    // 主题最后设：打开设置页会按已存的设置重新套一次主题
    const th = q.get("theme");
    if (th) setTimeout(() => (document.documentElement.dataset.theme = th), 300 * (clicks.length + 1));
    const fx = q.get("fx"); // 默认是流畅档（data-fx=low）；fx=glass → 真玻璃（去掉 data-fx）
    if (fx)
      setTimeout(() => {
        if (fx === "glass") delete document.documentElement.dataset.fx;
        else document.documentElement.dataset.fx = fx;
      }, 300 * (clicks.length + 1));
    // 截图模式：一切就位后整页重画一次。页面加载时内容一层层出来，元素会被推动（实测「补生成缺失项」下移约 24px），
    // 浏览器会沿用移动前画好的文字，结果同一状态每次截出来差零点几个像素；重画一次就和"直接画在最终位置"一样了。
    if (q.get("shot") === "1")
      setTimeout(() => {
        const root = document.getElementById("root");
        if (!root) return;
        root.style.display = "none";
        void root.offsetHeight;
        root.style.display = "";
      }, 300 * (clicks.length + 1) + 1500);
  }, 500);

  if (live) {
    const msg = (payload: unknown) => emit("asr://message", payload);
    const lines: [number, number, string, string][] = [
      [0, 8440, "L'amor cortese nasce nelle corti del sud della Francia.", "宫廷之爱诞生于法国南部的宫廷。"],
      [13440, 17880, "I poeti lo descrivono con regole molto precise,", "诗人用非常明确的规则来描写它，"],
      [17910, 27040, "e uno scrittore medievale ha raccolto queste regole in un trattato,", "一位中世纪作家把这些规则收进了一部论著，"],
      [26960, 28520, "cioè un piccolo manuale.", "也就是一本小手册。"],
      [28520, 32520, "A cosa serve un manuale?", "手册有什么用？"],
    ];
    setTimeout(() => {
      lines.forEach(([s, e, text, zh], i) => {
        msg({ type: "live_segment", index: i, start_ms: s, end_ms: e, text });
        if (i < lines.length - 1) msg({ type: "live_translation", index: i, zh });
      });
      msg({ type: "live_partial", start_ms: 31810, text: "Un manuale raccoglie le regole in ordine, così chi legge" });
    }, 1500);
  }
}

export {};
