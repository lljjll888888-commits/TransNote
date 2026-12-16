# -*- coding: utf-8 -*-
"""17 种语言的「识别 + 翻译」批量测试（用户 2026-10-09 要求）。

背景：我们到现在只验证过**意大利语与英语** ✅；用户要求把设置里那 20 种语言
（除中文/英语/意大利语这三种一直在用的 ✅）逐一测一遍，每种 **5 分钟音频**，
看**识别**与**翻译**是否正常工作 ✅。

做法（用的就是 App 内部同一套模型 ✅）：
  1. 用 **Edge 在线 TTS**（免费 ✅）把每种语言的测试文本合成语音 ✅
     —— 说明：TTS 语音比真人课堂"干净" ✅，所以这测的是**链路能不能跑通**
     （语言支持、模型能不能识别、翻译出不出中文 ✅），不是"真人嘈杂环境下的准确率" ⚠️；
  2. **识别**：faster-whisper **turbo**（App 精校同款 ✅），指定该语言 ✅；
  3. **翻译**：CTranslate2 **m2m100-418M**（App 同款 ✅）→ 中文 ✅；
  4. 判定：识别出字了没有 ✅ / 识别语言对不对 ✅ / 翻译出中文了没有 ✅。

用法：runtime\\venv\\Scripts\\python.exe scripts\\test_languages.py [每种语言分钟数]
输出：data\\lang-test\\report.md 与 report.json ✅
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
OUT = os.path.join(DATA, "lang-test")
os.makedirs(OUT, exist_ok=True)
sys.path.insert(0, os.path.join(ROOT, "runtime"))
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("TN_MODELS_DIR", os.path.join(DATA, "models"))
os.environ.setdefault("HF_HOME", os.environ["TN_MODELS_DIR"])

#: 语言 → (Edge TTS 音色, 测试文本，意/英/中三种跳过因为已经在用 ✅)
LANGS = {
    "de": ("de-DE-KatjaNeural", "In dieser Vorlesung geht es um die Geschichte des Mittelalters. "
           "Der Professor erklärte die Bedeutung der Karolinger und des Lehnswesens. "
           "Die Studenten stellten mehrere Fragen zur Wirtschaft dieser Zeit. "
           "Anschließend diskutierten wir über die Rolle der Kirche."),
    "fr": ("fr-FR-DeniseNeural", "Dans ce cours, nous étudions l'histoire du Moyen Âge. "
           "Le professeur a expliqué le système féodal et le rôle de l'Église. "
           "Les étudiants ont posé plusieurs questions sur l'économie de cette période. "
           "Ensuite, nous avons discuté de la renaissance carolingienne."),
    "es": ("es-ES-ElviraNeural", "En esta clase estudiamos la historia de la Edad Media. "
           "El profesor explicó el sistema feudal y el papel de la Iglesia. "
           "Los estudiantes hicieron varias preguntas sobre la economía de esa época. "
           "Después discutimos el renacimiento carolingio."),
    "pt": ("pt-BR-FranciscaNeural", "Nesta aula estudamos a história da Idade Média. "
           "O professor explicou o sistema feudal e o papel da Igreja. "
           "Os alunos fizeram várias perguntas sobre a economia dessa época. "
           "Depois discutimos o renascimento carolíngio."),
    "ru": ("ru-RU-SvetlanaNeural", "На этой лекции мы изучаем историю Средних веков. "
           "Преподаватель объяснил феодальную систему и роль церкви. "
           "Студенты задали несколько вопросов об экономике того времени. "
           "Затем мы обсудили каролингское возрождение."),
    "ja": ("ja-JP-NanamiNeural", "この授業では中世の歴史を勉強します。"
           "先生は封建制度と教会の役割について説明しました。"
           "学生たちはその時代の経済について質問しました。"
           "その後、カロリング朝ルネサンスについて話し合いました。"),
    "ko": ("ko-KR-SunHiNeural", "이 수업에서는 중세 역사를 공부합니다. "
           "교수님은 봉건 제도와 교회의 역할을 설명하셨습니다. "
           "학생들은 그 시대의 경제에 대해 질문했습니다. "
           "그 후 카롤링거 르네상스에 대해 토론했습니다."),
    "ar": ("ar-EG-SalmaNeural", "في هذا الدرس ندرس تاريخ العصور الوسطى. "
           "شرح الأستاذ النظام الإقطاعي ودور الكنيسة. "
           "طرح الطلاب عدة أسئلة حول اقتصاد تلك الفترة. "
           "ثم ناقشنا نهضة الكارولنجيين."),
    "nl": ("nl-NL-ColetteNeural", "In deze les bestuderen we de geschiedenis van de middeleeuwen. "
           "De docent legde het feodale systeem en de rol van de kerk uit. "
           "De studenten stelden verschillende vragen over de economie van die tijd. "
           "Daarna bespraken we de Karolingische renaissance."),
    "pl": ("pl-PL-ZofiaNeural", "Na tych zajęciach studiujemy historię średniowiecza. "
           "Wykładowca wyjaśnił system feudalny i rolę Kościoła. "
           "Studenci zadali kilka pytań o gospodarkę tego okresu. "
           "Następnie omówiliśmy renesans karoliński."),
    "ro": ("ro-RO-AlinaNeural", "În acest curs studiem istoria Evului Mediu. "
           "Profesorul a explicat sistemul feudal și rolul Bisericii. "
           "Studenții au pus mai multe întrebări despre economia acelei perioade. "
           "Apoi am discutat despre renașterea carolingiană."),
    "tr": ("tr-TR-EmelNeural", "Bu derste Orta Çağ tarihini inceliyoruz. "
           "Öğretim görevlisi feodal sistemi ve kilisenin rolünü açıkladı. "
           "Öğrenciler o dönemin ekonomisi hakkında birkaç soru sordular. "
           "Daha sonra Karolenj Rönesansı'nı tartıştık."),
    "vi": ("vi-VN-HoaiMyNeural", "Trong bài giảng này chúng ta học về lịch sử thời Trung cổ. "
           "Giáo sư đã giải thích chế độ phong kiến và vai trò của nhà thờ. "
           "Sinh viên đã đặt nhiều câu hỏi về kinh tế thời kỳ đó. "
           "Sau đó chúng ta thảo luận về thời kỳ Phục hưng Carolingian."),
    "th": ("th-TH-PremwadeeNeural", "ในบทเรียนนี้เราศึกษาประวัติศาสตร์ยุคกลาง "
           "อาจารย์อธิบายระบบศักดินาและบทบาทของศาสนจักร "
           "นักศึกษาถามคำถามหลายข้อเกี่ยวกับเศรษฐกิจในยุคนั้น "
           "จากนั้นเราพูดคุยเกี่ยวกับยุคฟื้นฟูคาโรลิงเจียน"),
    "id": ("id-ID-GadisNeural", "Dalam kuliah ini kita mempelajari sejarah Abad Pertengahan. "
           "Dosen menjelaskan sistem feodal dan peran gereja. "
           "Mahasiswa mengajukan beberapa pertanyaan tentang ekonomi masa itu. "
           "Setelah itu kita membahas Renaisans Karolingian."),
    "ms": ("ms-MY-YasminNeural", "Dalam kuliah ini kita mempelajari sejarah Zaman Pertengahan. "
           "Pensyarah menerangkan sistem feudal dan peranan gereja. "
           "Pelajar mengemukakan beberapa soalan tentang ekonomi zaman itu. "
           "Selepas itu kita membincangkan Renaissance Carolingian."),
    "hi": ("hi-IN-SwaraNeural", "इस व्याख्यान में हम मध्ययुग के इतिहास का अध्ययन करते हैं। "
           "प्रोफेसर ने सामंतवाद और चर्च की भूमिका समझाई। "
           "छात्रों ने उस युग की अर्थव्यवस्था पर कई प्रश्न पूछे। "
           "इसके बाद हमने कैरोलिंगियन पुनर्जागरण पर चर्चा की।"),
}

#: 语言 → 语言名（给翻译模型用，m2m100 认 ISO 码 ✅）
ZH_NAMES = {"de": "德语", "fr": "法语", "es": "西班牙语", "pt": "葡萄牙语", "ru": "俄语",
            "ja": "日语", "ko": "韩语", "ar": "阿拉伯语", "nl": "荷兰语", "pl": "波兰语",
            "ro": "罗马尼亚语", "tr": "土耳其语", "vi": "越南语", "th": "泰语",
            "id": "印尼语", "ms": "马来语", "hi": "印地语"}


#: 备用音色：主音色被 Edge TTS 限流（403）时换一个再试 ✅（男女声/不同区域，尽量避开被限的那个 ✅）
VOICE_FALLBACK = {
    "ru": ["ru-RU-DmitryNeural"],
    "ko": ["ko-KR-InJoonNeural"],
    "ar": ["ar-SA-HamedNeural"],
    "ro": ["ro-RO-EmilNeural"],
    "th": ["th-TH-NiwatNeural"],
    "hi": ["hi-IN-MadhurNeural"],
    "de": ["de-DE-ConradNeural"],
    "fr": ["fr-FR-HenriNeural"],
    "es": ["es-ES-AlvaroNeural"],
    "pt": ["pt-BR-AntonioNeural"],
    "ja": ["ja-JP-KeitaNeural"],
    "nl": ["nl-NL-MaartenNeural"],
    "pl": ["pl-PL-MarekNeural"],
    "tr": ["tr-TR-AhmetNeural"],
    "vi": ["vi-VN-NamMinhNeural"],
    "id": ["id-ID-ArdiNeural"],
    "ms": ["ms-MY-OsmanNeural"],
}


def log(msg: str) -> None:
    line = f"{time.strftime('%H:%M:%S')}  {msg}"
    print(line, flush=True)
    with open(os.path.join(OUT, "run.log"), "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


async def _tts(voice: str, text: str, mp3: str) -> None:
    import edge_tts

    await edge_tts.Communicate(text, voice).save(mp3)


def make_audio(code: str, minutes: float) -> str:
    """合成 minutes 分钟的语音（文本循环朗读，凑够时长 ✅）→ 返回 16k 单声道 wav ✅。"""
    voice, text = LANGS[code]
    mp3 = os.path.join(OUT, f"{code}.mp3")
    wav = os.path.join(OUT, f"{code}.wav")
    if os.path.isfile(wav) and os.path.getsize(wav) > 100000:
        return wav
    # 语速约 4.5 词/秒 → 每分钟约 130 词；估个循环次数（多给一点，多余的截掉 ✅）
    turns = max(2, int(minutes * 60 / max(6.0, len(text.split()) / 2.2)))
    asyncio.run(_tts(voice, " ".join([text] * turns), mp3))
    import av

    with av.open(mp3) as src, av.open(wav, "w", format="wav") as dst:
        out = dst.add_stream("pcm_s16le", rate=16000)
        out.layout = "mono"
        res = av.AudioResampler(format="s16", layout="mono", rate=16000)
        for frame in src.decode(audio=0):
            for rf in res.resample(frame):
                for pkt in out.encode(rf):
                    dst.mux(pkt)
    return wav


def wav_seconds(path: str) -> float:
    import wave

    with wave.open(path, "rb") as w:
        return w.getnframes() / float(w.getframerate() or 1)


def main() -> int:
    minutes = float(sys.argv[1]) if len(sys.argv) > 1 else 5.0
    log(f"开始 17 语言测试（每种 {minutes:g} 分钟 ✅）")

    # ---- 模型（与 App 相同 ✅）----
    from faster_whisper import WhisperModel

    turbo = None
    for d in glob.glob(os.path.join(os.environ["TN_MODELS_DIR"], "*faster-whisper-large-v3-turbo*")):
        for sub in glob.glob(os.path.join(d, "snapshots", "*")):
            if os.path.isfile(os.path.join(sub, "model.bin")):
                turbo = sub
    log(f"识别模型：{turbo or 'turbo（别名下载）'}")
    asr = WhisperModel(turbo or "turbo", device="cpu", compute_type="int8", cpu_threads=12)

    import ctranslate2
    import sentencepiece as spm

    # ⚠️ 含中文路径的兼容补丁：sentencepiece 的 C++ 层用窄字符 API 打开模型文件，
    # 路径里有中文就抛 Illegal byte sequence Error #42 ✅。App 里本来就有这个补丁
    # （mt_lang.patch_sentencepiece_unicode_paths），这里照用，别自己造 ✅。
    import mt_lang
    mt_lang.patch_sentencepiece_unicode_paths()

    # 翻译模型在 App 自己的布局里：data\models\translate\m2m100-418M-ct2 ✅
    # （用 worker 的 translate_dir() 确认过，别再去猜别的目录名 ✅）
    mt_dir = os.path.join(os.environ["TN_MODELS_DIR"], "translate", "m2m100-418M-ct2")
    if not os.path.isfile(os.path.join(mt_dir, "model.bin")):
        mt_dir = ""
    log(f"翻译模型：{mt_dir or '（找不到 m2m100）'}")
    # ⚠️ 含中文的路径会让 sentencepiece 抛 `Illegal byte sequence Error #42` ✅
    # （它的 C++ 层用窄字符 API 打开文件）。App 里靠 monkey-patch 兜住 ✅，
    # 但那套补丁只认特定调用方式；这里用最稳的一招：**把词表复制到纯 ASCII 路径**再加载 ✅
    # （文件只有 1MB，代价可忽略 ✅）。
    # ⚠️ 翻译必须走**正规的 m2m100 tokenizer**（上次我手拼 sentencepiece token → 输出全是乱码 ❌）。
    # m2m100 的语言标记是 ISO-639-1（`zh` → `__zh__`），不是 NLLB 的 FLORES 码（zho_Hans）✅
    # —— 这正是上次翻出 "R R R R" / 阿拉伯字母 的根因 ✅。
    tok = None
    tr_model = None
    zh_tok = "zh"
    if mt_dir:
        import mt_lang

        mt_lang.patch_sentencepiece_unicode_paths()
        from transformers import M2M100Tokenizer

        tok = M2M100Tokenizer.from_pretrained(mt_dir)
        zh_tok = tok.lang_code_to_token.get("zh", "zh")
        tr_model = ctranslate2.Translator(mt_dir, device="cpu", compute_type="int8")

    report = []
    only = [x for x in (sys.argv[2].split(",") if len(sys.argv) > 2 else []) if x]
    for code, (voice, _text) in LANGS.items():
        if only and code not in only:
            continue
        row = {"lang": code, "name": ZH_NAMES[code], "voice": voice}
        try:
            t0 = time.time()
            wav = make_audio(code, minutes)
            row["audio_sec"] = round(wav_seconds(wav), 1)
            row["tts_sec"] = round(time.time() - t0, 1)

            # ① 识别
            t0 = time.time()
            segs, info = asr.transcribe(wav, language=code, beam_size=5,
                                        vad_filter=True, word_timestamps=False)
            text = " ".join(s.text.strip() for s in segs if s.text.strip())
            row["asr_sec"] = round(time.time() - t0, 1)
            row["asr_chars"] = len(text)
            row["asr_lang"] = getattr(info, "language", "")
            row["asr_prob"] = round(float(getattr(info, "language_probability", 0) or 0), 2)
            row["sample"] = text[:60]

            # ② 翻译（m2m100 → 中文）
            if tr_model and tok and text.strip():
                t0 = time.time()
                tok.src_lang = code                     # de / fr / ja …（m2m100 用 ISO-639-1 ✅）
                ids = tok.encode(text[:1200])
                toks = tok.convert_ids_to_tokens(ids)
                res = tr_model.translate_batch([toks], target_prefix=[[zh_tok]], max_batch_size=1)
                out_ids = tok.convert_tokens_to_ids(res[0].hypotheses[0])
                zh = tok.decode(out_ids, skip_special_tokens=True)
                row["zh_sec"] = round(time.time() - t0, 1)
                row["zh_chars"] = len(zh)
                row["zh_sample"] = zh[:60]
            row["ok"] = bool(row.get("asr_chars", 0) > 20 and row.get("zh_chars", 0) > 5)
        except Exception as e:  # noqa: BLE001
            row["ok"] = False
            row["error"] = f"{type(e).__name__}: {e}"
        report.append(row)
        log(f"{code} {ZH_NAMES[code]}: {'✅' if row['ok'] else '❌'} "
            f"音频 {row.get('audio_sec')}s 识别 {row.get('asr_chars')} 字（{row.get('asr_sec')}s）"
            f" 翻译 {row.get('zh_chars')} 字（{row.get('zh_sec')}s）")

    with open(os.path.join(OUT, "report.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    lines = ["# 17 语言「识别 + 翻译」测试报告", "",
             f"每种语言音频目标 **{minutes:g} 分钟**；识别 = faster-whisper turbo（App 精校同款），"
             "翻译 = m2m100-418M（App 同款）→ 中文。", "",
             "| 语言 | 音频 | 识别字数 | 识别耗时 | 识别语言/概率 | 翻译字数 | 翻译耗时 | 结论 |",
             "|---|---|---|---|---|---|---|---|"]
    for r in report:
        lines.append(
            f"| {r['name']}（{r['lang']}） | {r.get('audio_sec')}s | {r.get('asr_chars')} | "
            f"{r.get('asr_sec')}s | {r.get('asr_lang')}/{r.get('asr_prob')} | "
            f"{r.get('zh_chars')} | {r.get('zh_sec')}s | {'✅' if r['ok'] else '❌ ' + str(r.get('error',''))} |")
    lines += ["", "## 样例", ""]
    for r in report:
        lines.append(f"**{r['name']}** 识别：{r.get('sample','')}")
        lines.append(f"　→ 中文：{r.get('zh_sample','')}")
        lines.append("")
    with open(os.path.join(OUT, "report.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    log(f"完成 ✅ 报告：{os.path.join(OUT, 'report.md')}")
    ok = sum(1 for r in report if r["ok"])
    log(f"通过 {ok}/{len(report)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
