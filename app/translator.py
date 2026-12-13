"""上下文感知翻译（v0.2）。

模式：
- ollama      本机 Ollama（默认优先）：GET /api/tags 检测模型，POST /api/chat 翻译
- bundled     内置 llama.cpp（Vulkan）+ Qwen3-4B GGUF，llama-server 常驻
- custom_gguf 用户自己的 .gguf，同样走内置 llama-server
- local_api   OpenAI 兼容接口（LM Studio 等）/v1/chat/completions
- online      MyMemory 在线免费接口（无上下文，质量最差，仅兜底）

所有 LLM 模式都带前 3 句原文+译文作上下文，只输出一行中文字幕。
当前模式失败时自动回退：ollama 不通 -> bundled（模型已下载时）-> online，
并通过 status 回调在界面明示。
"""
import json, os, subprocess, time, urllib.request, urllib.error

from config import APP_DIR, resolve_llm_model, file_ok

LANG_NAMES = {"en": "英语", "ja": "日语", "ko": "韩语", "ru": "俄语",
              "zh": "中文", "auto": "外语"}

SYSTEM_PROMPT = (
    "你是电影字幕翻译兼本地化译者。把用户给出的{lang}台词翻译成"
    "自然、口语化、符合中文语言习惯的简体中文，像中国人日常说话，"
    "不要翻译腔、不要逐词直译、不要保留原文语序。"
    "前后文逻辑必须连贯：结合上文（前几句原文与译文）理解人称代词"
    "（他/她/它/他们指谁）、省略的主语宾语、时态和语气，译文要能"
    "接上上一句读下去，不能前后矛盾、不能无逻辑。"
    "俚语、习语、梗、文化典故要本地化：译成意思对等、地道的中文说法，"
    "不要字面直译成看不懂的话；粗口/语气词按中文习惯等强度处理。"
    "人名、地名、专有名词的译法与上文保持完全一致，不要一会儿一个译名。"
    "当前台词可能只是半句/碎片（短句切分）：按上文的自然延续来译，"
    "不要把它当独立句子硬凑完整，不要补出原文没有的意思。"
    "只输出当前这一句的译文本身一行，不要解释、不要引号、不要拼音、不要标注说话人。"
    "上文只是参考，绝对不要重复、复述或输出上文的原文或译文，" 
    "不要把上一句和这一句拼在一起输出。"
)


def is_fragment(text):
    """短句碎片判断：无句末标点或以连词/小写续接开头。"""
    t = (text or "").strip()
    if not t:
        return False
    if t[-1] not in '。！？.!?…"」』)':
        return True
    return t[:1].islower()


import re as _re
_NAME_EN = _re.compile(r"\b[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})*\b")
_NAME_JA = _re.compile(r"[ァ-ヶー]{3,}")
_NAME_KO = _re.compile(r"[가-힣]{2,4}(?=씨|님|군|양)")
_SKIP_NAMES = {"I", "The", "And", "But", "What", "When", "Where", "Why",
               "How", "You", "He", "She", "They", "We", "It", "This",
               "That", "There", "Here", "Now", "Then", "Oh", "Well",
               "Yes", "No", "Okay", "OK", "Mr", "Mrs", "Miss"}


def extract_terms(src):
    """从原文抽专名候选（英文大写名/日文片假名/韩文敬称前名字）。"""
    terms = []
    for pat in (_NAME_EN, _NAME_JA, _NAME_KO):
        for m in pat.findall(src or ""):
            term = m.strip()
            if term and term not in _SKIP_NAMES and term not in terms:
                terms.append(term)
    return terms


class Glossary:
    """会话术语表：记住已出现专名及其上文译文，提示模型保持译法一致。"""

    def __init__(self, max_terms=30):
        self.terms = {}   # 原文专名 -> 上次出现时的中文译文整句
        self.max_terms = max_terms

    def learn(self, src, zh):
        for term in extract_terms(src):
            self.terms[term] = zh
        while len(self.terms) > self.max_terms:
            self.terms.pop(next(iter(self.terms)))

    def prompt_lines(self):
        if not self.terms:
            return ""
        lines = [f"- {term}（上文译作：{zh}）"
                 for term, zh in list(self.terms.items())[-5:]]  # v1.3.2 缩小提示词
        return "已出现专名，译法保持一致：\n" + "\n".join(lines)

    def clear(self):
        self.terms = {}


def build_system_prompt(lang, glossary=None, fragment=False):
    prompt = SYSTEM_PROMPT.format(lang=lang)
    if fragment:
        prompt += "注意：当前这一句是未说完的片段，请顺着上文语气自然续译。"
    if glossary is not None:
        lines = glossary.prompt_lines()
        if lines:
            prompt += "\n" + lines
    return prompt


def _http_json(url, payload=None, timeout=60):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json", "User-Agent": "RealtimeSubtitle/0.2"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


# 用户已装模型里的优先顺序：Hunyuan-MT 是翻译专用模型，最适合字幕
OLLAMA_PREFERENCE = [
    "huihui_ai/hunyuan-mt-abliterated:7b-chimera",
    "translategemma",
    "hy-mt1.5",
    "hunyuan-mt",
    "qwen2.5:14b",
    "qwen3:14b",
    "aya-expanse:8b",
    "qwen2.5:7b",
]


def pick_ollama_model(models):
    for pref in OLLAMA_PREFERENCE:
        for m in models:
            if pref in m.lower():
                return m
    return models[0] if models else None


def _norm_zh(text):
    import re
    return re.sub(r"[\s，。！？.!?；;：:、…·\"\'“”‘’()（）\[\]]", "",
                  (text or "").lower())


def _split_sentences(text):
    import re
    return [p.strip() for p in re.split(r"(?<=[。！？!?；;…])", text or "")
            if p.strip()]


def _sentence_echo(sent, prev_sentences):
    """该句是否上文译文的回声（相同/包含/高度相似，含改写式回声）。"""
    import difflib
    ns = _norm_zh(sent)
    if len(ns) <= 4:
        return False
    for prev in prev_sentences:
        np_ = _norm_zh(prev)
        if len(np_) <= 4:
            continue
        if ns == np_ or ns in np_ or np_ in ns:
            return True
        if difflib.SequenceMatcher(None, ns, np_).ratio() >= 0.6:
            return True
    return False


def strip_echo(zh, history):
    """去掉翻译模型回声：输出里带上文译文时彻底剥掉（v1.3.6 句级剥离）。

    实测回声形态：整句粘在新句前、改写后粘在新句前（如上文「如果是
    消费的话，只要…活着就好了」->「就算是消费也好，只要…活着就好了
    ……无论什么样的伤都能痊愈」）、上文多句逐句重现、输出内自重复。
    按句拆分后，凡与上文任一句相同/包含/相似度>=0.6 的句子都删，
    但至少保留一句（整段只有回声时原样返回，交给下游按原文去重）。
    history=[(原文,译文)]。
    """
    import re
    out = (zh or "").strip()
    if not out:
        return out
    # 模型注释幻觉：（注：……）整段删
    out = re.sub(r"[（(]注[:：][^）)]*[）)]", "", out).strip()
    if not out:
        return out
    prevs = [z.strip() for _, z in (history or []) if z and z.strip()]
    prev_sentences = []
    for prev in prevs:
        # 上文按句+分句拆：回声常只重现上文的半句（逗号分句）
        prev_sentences.extend(_split_sentences(prev))
        prev_sentences.extend(
            c for c in re.split(r"[，、]", prev) if c.strip())
    # 1) 整段以某句上文译文开头（可能带标点/空格分隔）-> 剥掉该前缀
    changed = True
    while changed:
        changed = False
        for prev in prevs:
            if out != prev and out.startswith(prev):
                rest = out[len(prev):].lstrip(" 。！？!?；;，、\n")
                if rest:
                    out, changed = rest, True
    # 2) 句级剥离：删回声句与输出内重复句（多行先并成一句流）
    sentences = _split_sentences(out.replace("\n", ""))
    if len(sentences) > 1:
        kept, seen = [], []
        for sent in sentences:
            ns = _norm_zh(sent)
            if any(ns == _norm_zh(k) for k in seen):
                continue  # 输出内自重复（不只连续重复）
            if _sentence_echo(sent, prev_sentences):
                continue
            kept.append(sent)
            seen.append(sent)
        if kept:
            out = "".join(kept)
    return out.strip().lstrip(" 。！？!?；;，、…")


def _strip_think(s):
    import re
    return re.sub(r"<think>.*?</think>", "", s, flags=re.S).strip()


def detect_ollama(base_url, timeout=3):
    """返回已装模型名列表；不通返回 None。"""
    try:
        d = _http_json(base_url.rstrip("/") + "/api/tags", timeout=timeout)
        return [m["name"] for m in d.get("models", [])]
    except Exception:
        return None


class LlamaServer:
    """内置 llama-server 子进程（Vulkan），模型只加载一次。"""
    PORT = 18081

    def __init__(self, model_path):
        self.model_path = model_path
        self.proc = None

    def ensure(self):
        if self.proc and self.proc.poll() is None:
            return
        exe = os.path.join(APP_DIR, "llama", "llama-server.exe")
        if not os.path.exists(exe):
            exe = os.path.join(APP_DIR, "llama", "llama-server")  # Linux 调试
        cmd = [exe, "-m", self.model_path, "--host", "127.0.0.1",
               "--port", str(self.PORT), "-ngl", "99", "-c", "4096",
               "--parallel", "1"]
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW
        self.proc = subprocess.Popen(
            cmd, cwd=os.path.dirname(exe),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        deadline = time.time() + 180
        while time.time() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("llama-server 启动失败（模型文件可能损坏或显存不足）")
            try:
                _http_json(f"http://127.0.0.1:{self.PORT}/health", timeout=2)
                return
            except Exception:
                time.sleep(1)
        raise RuntimeError("llama-server 启动超时")

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
        self.proc = None


class Translator:
    def __init__(self, cfg, status=None):
        self.cfg = cfg
        self.status = status or (lambda s: None)
        self.history = []          # [(原文, 译文)] 最近几句短字幕上下文
        self.glossary = Glossary()  # 会话术语表，专名译法一致
        self.llama = None
        self.active_mode = cfg.get("translate_mode", "ollama")
        self.ollama_model = (cfg.get("ollama_model") or "").strip()

    def translate(self, text, src_lang, context_limit=None, record_history=True):
        # context_limit: 只带最近 N 句上下文（快速模式=1，临时字幕=0/1）；
        # record_history=False 用于临时字幕，不污染正式上下文
        self._ctx_limit = context_limit
        self._record = record_history
        text = text.strip()
        from asr_engine import clean_asr_text
        text = clean_asr_text(text)  # v1.3.6 静音标记不送翻译防幻觉
        if not text or src_lang.startswith("zh"):
            return text
        mode = self.cfg.get("translate_mode", "ollama")
        order = [mode]
        for fb in ("ollama", "bundled", "online"):
            if fb not in order:
                order.append(fb)
        last_err = None
        for m in order:
            try:
                zh = self._translate_mode(m, text, src_lang)
                if m != mode:
                    self.status(f"翻译已回退到 {m}（{mode} 不可用）")
                self.active_mode = m
                zh = strip_echo(zh.strip().strip('"').strip(), self.history)
                if zh:
                    if getattr(self, "_record", True):
                        self.history.append((text, zh))
                        self.history = self.history[-6:]
                        self.glossary.learn(text, zh)
                    return zh
            except Exception as e:
                last_err = e
                continue
        raise RuntimeError(f"所有翻译方式都失败：{last_err}")

    def reset_context(self):
        self.history = []
        self.glossary.clear()

    def close(self):
        if self.llama:
            self.llama.stop()

    def _history(self):
        lim = getattr(self, "_ctx_limit", None)
        if lim is None:
            return self.history
        return self.history[-lim:] if lim > 0 else []

    def _messages(self, text, src_lang):
        lang = LANG_NAMES.get(src_lang, "外语")
        msgs = [{"role": "system", "content": build_system_prompt(
            lang, self.glossary, fragment=is_fragment(text))}]
        for src, zh in self._history():
            msgs.append({"role": "user", "content": src})
            msgs.append({"role": "assistant", "content": zh})
        msgs.append({"role": "user", "content": text})
        return msgs

    def _translate_mode(self, mode, text, src_lang):
        if mode == "ollama":
            return self._ollama(text, src_lang)
        if mode in ("bundled", "custom_gguf"):
            return self._llama(text, src_lang)
        if mode == "local_api":
            return self._local_api(text, src_lang)
        if mode == "online":
            return self._online(text, src_lang)
        raise RuntimeError(f"未知翻译模式 {mode}")

    def _ollama(self, text, src_lang):
        base = (self.cfg.get("ollama_url") or "http://localhost:11434").rstrip("/")
        if not self.ollama_model:
            models = detect_ollama(base)
            if not models:
                raise RuntimeError("Ollama 未响应或没有已装模型")
            self.ollama_model = pick_ollama_model(models)
            self.status(f"Ollama 已连接，使用模型 {self.ollama_model}")
        messages = self._ollama_messages(text, src_lang)
        payload = {
            "model": self.ollama_model,
            "messages": messages,
            "stream": False,
            "keep_alive": "30m",  # v1.3.2 模型常驻显存，避免反复加载
            "options": {"temperature": 0.1, "num_predict": 80,
                        "num_ctx": 2048},  # 字幕短句，限制生成长度提速
        }
        if "qwen3" in self.ollama_model.lower():
            # v1.3.4 双保险关思考：think=false + /no_think 指令。
            # 实测 qwen3:4b 仅 think=false 仍每句约10.5秒（疑似思考未关），
            # 队列爆到22句；两样都加，仍慢则标签注明不推荐实时。
            payload["think"] = False
            if messages and messages[-1].get("role") == "user":
                messages[-1] = dict(messages[-1])
                messages[-1]["content"] = (
                    messages[-1]["content"].rstrip() + " /no_think")
        d = _http_json(base + "/api/chat", payload, timeout=120)
        return _strip_think(d["message"]["content"])

    def _ollama_messages(self, text, src_lang):
        """按模型名套对应提示词模板，翻译专用模型乱改格式质量会掉。"""
        name = self.ollama_model.lower()
        lang_en = {"en": "English", "ja": "Japanese", "ko": "Korean",
                   "ru": "Russian"}.get(src_lang, "the source language")
        if "translategemma" in name:
            # Google TranslateGemma 官方固定模板，不要改
            prompt = (
                f"You are a professional {lang_en} ({src_lang}) to Chinese (zh) "
                f"translator. Your goal is to accurately convey the meaning and "
                f"nuances of the original {lang_en} text while adhering to Chinese "
                f"grammar, vocabulary, and cultural sensitivities.\n"
                f"Produce only the Chinese translation, without any additional "
                f"explanations or commentary. Please translate the following "
                f"{lang_en} text into Chinese:\n\n\n{self._gemma_text(text)}")
            return [{"role": "user", "content": prompt}]
        if "hunyuan-mt" in name or "hy-mt" in name:
            # Hunyuan-MT / HY-MT1.5 官方推荐模板，上下文以参考行附上
            ctx = "\n".join(f"{s} => {z}" for s, z in self._history())
            prompt = ("Translate the following segment into natural, "
                      "localized Chinese (Simplified), keeping pronouns, "
                      "ellipsis and proper-name translations consistent "
                      "with the previous lines; if the segment is a "
                      "fragment, translate it as a natural continuation. "
                      "Without additional explanation. Output ONLY the translation of "
                      "the last segment; do NOT repeat or include any previous "
                      "line or its translation.\n")
            if ctx:
                prompt += f"\nPrevious lines for context:\n{ctx}\n"
            prompt += f"\n{text}"
            return [{"role": "user", "content": prompt}]
        # qwen / aya / 其他通用模型：上下文感知模板
        return self._messages(text, src_lang)

    def _gemma_text(self, text):
        """TranslateGemma 无对话上下文：把前几句原文+译文附在待译句前，
        保证短句指代/专名连贯；无上下文时原样。"""
        hist = self._history()
        if not hist:
            return text
        ctx = "\n".join(f"{s} => {z}" for s, z in hist)
        gloss = self.glossary.prompt_lines()
        return (f"[Previous lines for context, keep names/pronouns "
                f"consistent]\n{ctx}\n{gloss}\n[Translate ONLY this line, do not repeat previous lines]\n{text}")

    def _llama(self, text, src_lang):
        model_path, warn = resolve_llm_model(self.cfg)
        if warn:
            self.status(warn)
        if not file_ok(model_path):
            raise RuntimeError("内置翻译模型还没下载（设置里点下载，或改用 Ollama）")
        if self.llama is None or self.llama.model_path != model_path:
            if self.llama:
                self.llama.stop()
            self.llama = LlamaServer(model_path)
        self.llama.ensure()
        d = _http_json(f"http://127.0.0.1:{LlamaServer.PORT}/v1/chat/completions", {
            "messages": self._messages(text, src_lang),
            "temperature": 0.1, "max_tokens": 80,
        }, timeout=120)
        return d["choices"][0]["message"]["content"]

    def _local_api(self, text, src_lang):
        base = (self.cfg.get("local_api_url") or "http://localhost:1234/v1").rstrip("/")
        model = (self.cfg.get("local_api_model") or "").strip()
        if not model:
            d = _http_json(base + "/models", timeout=5)
            model = d["data"][0]["id"]
        d = _http_json(base + "/chat/completions", {
            "model": model,
            "messages": self._messages(text, src_lang),
            "temperature": 0.1, "max_tokens": 80,
        }, timeout=120)
        return d["choices"][0]["message"]["content"]

    def _online(self, text, src_lang):
        import urllib.parse
        q = urllib.parse.quote(text)
        url = f"https://api.mymemory.translated.net/get?q={q}&langpair={src_lang}|zh-CN"
        d = _http_json(url, timeout=20)
        return d["responseData"]["translatedText"]
