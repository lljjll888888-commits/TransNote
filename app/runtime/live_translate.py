"""实时字幕的中文翻译（P6 第 1 刀扩展）——**独立进程**。

为什么单独一个进程
------------------
1. 实时字幕（`live_transcribe.py`）的"一轮推理耗时"直接等于字幕滞后，
   **绝不能再往那个进程里塞翻译**，否则原文也会跟着变慢。
2. 翻译和转写一样是重活，放在录音进程（asr_worker）里会有 GIL 抢调度
   的老问题（见 live_transcribe.py 顶部那段血泪史）。
3. 它崩了/卡了都不影响录音与实时原文 —— 界面上只是"译文暂时没有"。

协议（stdin/stdout 都是 JSON 行，UTF-8）
--------------------------------------
  stdin : {"index":12,"text":"Dite un po'","lang":"it"}
  stdout: {"type":"live_translation","index":12,"zh":"你们说……"}
          {"type":"live_xlate_error","message":"..."}
          {"type":"live_xlate_ready","model":"nllb"}

环境变量
--------
  TN_LIVE_MODELS_DIR  模型根目录（必填，沿用实时字幕那一套）
  TN_MT_THREADS       翻译线程数（默认 2：要给实时转写留 CPU）
  TN_MT_MODEL         翻译模型别名（默认 nllb）
"""
import json
import os
import sys
import threading
import time
import traceback

# 译文质量闸门（判"复读式退化" + 解码参数）。**必须**和批量路径用同一套，
# 见 mt_quality.py 顶部：为什么光加 beam 治不了「字母字母字母…」。
import mt_quality as mt
# 语言码与模型目录：与批量翻译**共用一份**（见 mt_lang.py 顶部：
# 原来是两份表，实时这份缺 10 种语言，会静默把源语言当成意大利语）
import mt_lang as ml

#: 课堂默认源语言（模型判不出来时用它）
DEFAULT_SRC = os.environ.get("TN_LIVE_SRC_LANG", "it")
MODEL_ALIAS = ml.resolve_alias(os.environ.get("TN_MT_MODEL", ml.DEFAULT_TRANSLATE_MODEL))


def _log(*args):
    print("[live-xlate]", *args, file=sys.stderr, flush=True)


def _out(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def models_root():
    env = os.environ.get("TN_LIVE_MODELS_DIR") or os.environ.get("TN_MODELS_DIR")
    if env:
        return env
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")


class LiveTranslator:
    """常驻的 NLLB 翻译器（CTranslate2 int8 转换后的模型）。

    ⚠️ 为什么**不用 transformers** 的 AutoTokenizer
    ---------------------------------------------
    实测 `import transformers` 本身要 **12.5 秒**（它有一堆懒加载的重依赖）。
    实时字幕是"录音一开始就要用"的东西，这 12.5 秒会让**第一句中文晚到 15 秒以上**
    （用户报的"说完要等很久"里有一部分就是它）。
    直接用底层的 `tokenizers`（Rust 库，import 0.25s）+ 手动补 NLLB 的源语言标记，
    启动时间从 ~18 秒降到 ~5 秒，译文质量不受影响（已对比过）。
    """

    def __init__(self):
        self._translator = None
        self._tokenizer = None
        #: M2M100 走 SentencePiece（没有 tokenizer.json），NLLB 为 None
        self._sp = None
        self._lock = threading.Lock()

    def load(self):
        path = os.path.join(models_root(), "translate", ml.dir_name(MODEL_ALIAS))
        if not os.path.isdir(path):
            raise FileNotFoundError(
                f"翻译模型不存在：{path}\n请先运行 runtime/convert_translate_model.py"
            )
        import ctranslate2

        threads = int(os.environ.get("TN_MT_THREADS") or 4)
        _log(f"加载翻译模型 {MODEL_ALIAS}（{os.path.basename(path)}，线程 {threads}）")
        t0 = time.time()
        self._sp = None
        self._tokenizer = None
        if ml.is_nllb(MODEL_ALIAS):
            # NLLB：tokenizer.json 是纯 Rust（tokenizers），import 只要 0.25 秒
            import tokenizers

            tok_file = os.path.join(path, "tokenizer.json")
            if not os.path.isfile(tok_file):
                raise FileNotFoundError(f"缺少 tokenizer.json：{tok_file}")
            self._tokenizer = tokenizers.Tokenizer.from_file(tok_file)
        else:
            # M2M100：**没有** tokenizer.json（SentencePiece 模型），所以直接用
            # sentencepiece 做分词/还原。这样不必为了它 import transformers
            # （那要 12.5 秒，会把第一句中文推迟十几秒 —— 实时字幕最怕这个）。
            #
            # 与 HF 的 M2M100Tokenizer 等价的关键三步：
            #   源语言标记写在句首、句尾补 `</s>`、target_prefix 用 `__zh__`。
            import sentencepiece as spm

            # 路径含中文时 sentencepiece 的 C++ 层会打不开模型文件（见 mt_lang.py）
            ml.patch_sentencepiece_unicode_paths()
            sp_file = os.path.join(path, "sentencepiece.bpe.model")
            if not os.path.isfile(sp_file):
                raise FileNotFoundError(f"缺少 sentencepiece.bpe.model：{sp_file}")
            self._sp = spm.SentencePieceProcessor()
            if not self._sp.Load(sp_file):
                raise RuntimeError(f"sentencepiece 打不开模型：{sp_file}")
        self._translator = ctranslate2.Translator(
            path, device="cpu", inter_threads=1, intra_threads=threads
        )
        _log(f"模型就绪，用时 {time.time() - t0:.1f}s")
        # 预热：第一次推理要建各种内部缓冲，先拿一个词跑一遍，别让用户等
        t1 = time.time()
        self.translate("ciao", DEFAULT_SRC)
        _log(f"预热完成，首句耗时 {time.time() - t1:.1f}s")
        return self

    def _tokens_for(self, text: str, lang: str):
        """按所选模型的约定组装输入 token，并返回 (tokens, 目标标记)。"""
        code = (lang or "").lower()
        if self._sp is not None:
            # M2M100：__xx__ 标记在句首，句尾补 </s>（HF 的 M2M100Tokenizer 同样处理）
            src_code = ml.M2M100_LANG.get(code, ml.M2M100_LANG[DEFAULT_SRC])
            tgt = ml.M2M100_MARKER.format(ml.M2M100_LANG["zh"])
            tokens = [ml.M2M100_MARKER.format(src_code)]
            tokens += self._sp.encode(text, out_type=str)
            tokens.append("</s>")
            return tokens, tgt
        src = ml.NLLB_LANG.get(code, ml.NLLB_LANG[DEFAULT_SRC])
        tgt = ml.NLLB_LANG["zh"]
        return [src] + self._tokenizer.encode(text).tokens, tgt

    def _decode(self, tokens, tgt: str, opts: dict) -> str:
        """一次解码：返回译文（已去掉目标语言标记）"""
        kw = dict(opts)
        kw["max_decoding_length"] = mt.max_decoding_length(len(tokens))
        results = self._translator.translate_batch(
            [tokens], target_prefix=[[tgt]], **kw
        )
        hyp = results[0].hypotheses[0]
        if hyp and hyp[0] == tgt:
            hyp = hyp[1:]
        if self._sp is not None:
            # SentencePiece 直接还原：去掉结尾的 </s>，其余交给 SP 解码
            pieces = [t for t in hyp if t not in ("</s>", "<s>", "<pad>")]
            return self._sp.decode(pieces).strip()
        # 逐个 token_to_id 看起来"每个 token 一次 FFI"，实测**几乎不花钱**
        # （600 次调用 < 0.1ms，Rust 绑定是直调）；反过来"先 get_vocab() 再查字典"
        # 要 369ms 取一次 25 万条词表 —— 别做这个"优化"（2026-09 实测过）。
        # 另注意：tokenizers 0.23 **没有** token_to_ids 批量接口，而且 encode() 收的是
        # **文本**不是 token 列表（拿 token 列表喂它会报 TextInputSequence must be str）。
        tok = self._tokenizer
        ids = [i for i in (tok.token_to_id(t) for t in hyp) if i is not None]
        return tok.decode(ids, skip_special_tokens=True).strip()

    def translate(self, text: str, lang: str) -> str:
        """翻译一句，**带退化兜底**。

        2026-09-25 用户截图：一句没说完整的意大利语
        被翻成「字母字母字母…」×85。实测原因：贪心解码（beam=1）遇到断句片段
        会掉进复读循环 —— 而且**越复读越慢**（要生成到上限，实测 6.0 秒）。

        所以：主参数用 beam=3 + 禁重复 3-gram（mt.LIVE_OPTS，实测正常句子
        0.3~0.9 秒，复读那几次反而从 6 秒降到 0.7 秒）；
        万一还有判据没覆盖到的形状，再用更狠的参数重试一次；
        两次都坏就**返回空**（界面上只显示原文，比给一句「字母字母字母」诚实）。
        """
        with self._lock:
            tokens, tgt = self._tokens_for(text, lang)
            for opts in (mt.LIVE_OPTS, mt.RETRY_OPTS):
                zh = self._decode(tokens, tgt, opts)
                bad, why = mt.is_degenerate(zh)
                if not bad:
                    return zh
                _log(f"译文退化（{why}），换参数重试：{text[:50]}")
            _log(f"重试后仍退化，丢弃这条译文：{text[:50]}")
            return ""


def main() -> int:
    tr = LiveTranslator()
    try:
        tr.load()
    except Exception as e:  # noqa: BLE001
        _out({"type": "live_xlate_error", "message": f"翻译模型加载失败：{e}"})
        return 3
    _out({"type": "live_xlate_ready", "model": MODEL_ALIAS})
    _log("就绪，开始接收待翻译句子")
    sys.stderr.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if msg.get("cmd") == "quit":
            break
        text = (msg.get("text") or "").strip()
        idx = msg.get("index")
        if not text:
            continue
        try:
            t0 = time.time()
            zh = tr.translate(text, msg.get("lang") or "")
            # 中文统一转简体（用户 2026-10-07："有时候是繁体"）—— m2m100 的中文语料
            # 繁简都有，偶尔会吐出繁体。这一步离线免费，失败也绝不能影响翻译。
            try:
                import zh_norm
                zh = zh_norm.to_simplified(zh)
            except Exception:  # noqa: BLE001
                pass
            dt = time.time() - t0
            if dt > 2.0:
                _log(f"这句翻译用了 {dt:.1f}s（{len(text)} 字符）")
            _out({"type": "live_translation", "index": idx, "zh": zh})
        except Exception as e:  # noqa: BLE001
            # 带上异常类型：否则"这句没译文"与"模型整体坏了"在日志里长得一样
            _log(f"翻译失败（跳过）：{type(e).__name__}: {e}")
            _out({"type": "live_translation", "index": idx, "zh": ""})
            if os.environ.get("TN_DEBUG"):
                traceback.print_exc()
    _log("输入结束，退出")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
