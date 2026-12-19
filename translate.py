"""翻译 — 免 Key 在线直连（必应 → Google GTX → MyMemory 三通道容灾）+ 超轻离线词典兜底。

在线直连（默认，开箱即用）：必应（Edge 内置翻译接口，免 Key）→ Google GTX
  → MyMemory 三通道容灾，逐块并发、前一路径拿不到即降级，三路全败的块转超轻离线词典兜底；
Ollama（本地大模型）：模型自动检测（优先 Qwen/DeepSeek），不可用自动转离线词典；
GLM / MiniMax / 自定义 OpenAI 兼容：一次请求批量翻译全部文字块；
离线兜底（offline_dict.py）：~2MB 内置压缩词典 + 高频界面/技术短语 + 词形还原，
  零外部 exe 进程，启动 <20ms，取代旧 273MB CTranslate2 大包。

信号契约不变：done(list[str], int) 按输入顺序回传全部译文，failed(str, int)。
"""
import json
import os
import re
import urllib.parse

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

import offline_dict

# OpenAI 兼容 / Ollama 预设：base 不带 /chat/completions 后缀
PRESETS = {
    "online": {},
    "glm": {"base": "https://open.bigmodel.cn/api/paas/v4", "model": "glm-4.7-flash"},
    "minimax": {"base": "https://api.minimaxi.com/v1", "model": "MiniMax-M2"},
    "custom": {"base": "", "model": ""},
    "ollama": {"base": "http://localhost:11434", "model": ""},
    "local": {},
}

# ---- 技术代码 token 保护 ----------------------------------------------
# 离线引擎对 CSS 属性对/标签/路径这类 ASCII 代码词会逐词错译
# （white-space→「白- 空格」、overflow-x→「express- x」，用户实测）。
# 翻译前抽成字母数字占位 zz0zz（引擎实测 100% 原样保留），译后还原。
_CODE_TOKEN = re.compile(
    r"https?://\S+?"                                        # URL
    r"|<!?/?[A-Za-z][^<>{}]{0,60}?>"                        # HTML/XML 标签
    r"|#[0-9a-fA-F]{3,8}\b"                                 # 十六进制色
    r"|[A-Za-z][A-Za-z0-9_-]*\s*:\s*[A-Za-z0-9][A-Za-z0-9.-]*"  # CSS 属性对（值限单 token）
    r"|\b[A-Za-z]+(?:[-_][A-Za-z0-9]+)+\b"                  # 连字符/下划线词
    r"|\b[\w.-]+\.(?:html|htm|css|js|json|py|png|jpe?g|gif|md|txt|yaml|yml|ini|bat|sh)\b"
)
_PLACEHOLDER = re.compile(r"zz(\d{1,3})zz")

# 英文句子结构判别：常见停用词（前后加空格做整词匹配）
_EN_STOP = (" the ", " and ", " of ", " to ", " a ", " in ", " is ", " are ",
            " for ", " with ", " on ", " when ", " that ", " this ", " how ",
            " can ", " be ", " it ")


def _protect_codes(texts):
    """texts → (受保护文本列表, 每条的 token 表)。"""
    out = []
    for t in texts:
        toks: list[str] = []

        def _sub(m):
            toks.append(m.group(0))
            return f"zz{len(toks) - 1:02d}zz"

        out.append((_CODE_TOKEN.sub(_sub, t), toks))
    return out


_CSS_COMMENT = re.compile(r"/\*\s*([A-Za-z][^*/]{2,160}?)\s*\*/")


def _extract_comments(prot):
    """把 /* 英文注释 */ 抽成占位：注释是自然语言（代码块里唯一该翻的
    部分），注释文本记为待翻行并追加到 token 表尾部（占位 zzJJzz 走统一
    还原）；未翻/失败时 token 保持英文原文，注释原样保留、代码主体不受
    引擎乱码影响。返回 [(行下标, tok 下标, 注释文本)]。"""
    jobs = []
    for i, (t, toks) in enumerate(prot):
        def _csub(m):
            inner = m.group(1).strip()
            j = len(toks)
            toks.append(inner)
            jobs.append((i, j, inner))
            return f"/* zz{j:02d}zz */"

        t2 = _CSS_COMMENT.sub(_csub, t)
        prot[i] = (t2, toks)
    return jobs


def _needs_mt_cmt(inner: str) -> bool:
    """注释是自然语言的强标志：不做停用词检查，只要求拉丁主导。"""
    letters = [ch for ch in inner if ch.isalpha()]
    if not letters:
        return False
    cjk = sum(1 for ch in letters
              if "\u2e80" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf")
    return cjk * 2 < len(letters)


def _restore_codes(line: str, toks: list[str]) -> str:
    """占位还原；下标越界（引擎吞/改占位）时保守保留原样。"""

    def _sub(m):
        i = int(m.group(1))
        return toks[i] if i < len(toks) else m.group(0)

    return _PLACEHOLDER.sub(_sub, line)


def _needs_mt(line: str, n_toks: int = 0) -> bool:
    """行级语言分流：en→zh 模型把中文输入整句编成 unk（输出
    「2025/1997/29*, ⁇ ⁇ ⁇」式乱码，用户实测截图）。

    送翻需同时满足：
    - 拉丁字母占主导（CJK 不足一半）——中文行原样保留
    - 非「代码块」：抽出的 token ≥ 2 且全行无中文时是 CSS/代码段，不翻
      （技术代码原样保留才是正确行为）
    - 有英文句子结构：常见停用词（the/and/of/…）出现，区分英文句子与
      无语义的标识符串"""
    if not line.strip():
        return False
    letters = [ch for ch in line if ch.isalpha()]
    if not letters:
        return False                       # 纯数字/符号：无需翻译
    cjk = sum(1 for ch in letters
              if "\u2e80" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf")
    if cjk * 2 >= len(letters):
        return False                       # 中文主导：原样保留
    if n_toks >= 2 and cjk == 0:
        return False                       # 多 token 零中文：代码块
    low = " " + line.lower() + " "
    stop = sum(low.count(w) for w in _EN_STOP)
    return stop >= 2 or (stop >= 1 and n_toks <= 1)


_OLLAMA_HOST = "http://localhost:11434"
_OLLAMA_PREFS = ("qwen", "deepseek", "glm")   # 模型自动检测优先级
_TIMEOUT_MS = 20_000
_ONLINE_TIMEOUT_MS = 8_000
# 必应（Edge 内置翻译接口）：免 Key、无需 token，POST 字符串数组；from 留空 = 自动识别源语言。
# 非公开端点，微软调整后由后续通道（GTX / MyMemory / 离线）自动兜底。
_BING_URL = "https://edge.microsoft.com/translate/translatetext?from=&isEnterpriseClient=false"
_OLLAMA_TIMEOUT_MS = 120_000


def local_available() -> bool:
    return offline_dict.available()


def installed_pairs() -> list:
    """轻量离线词典支持的语言对。"""
    return ["en-zh", "zh-en"] if offline_dict.has_full_dict() else ["en-zh(内置)"]


def offline_summary() -> str:
    cnt, mb = offline_dict.stats()
    if offline_dict.has_full_dict():
        return f"超轻离线词典就绪（{cnt:,} 词条 · {mb:.1f} MB · 零外部进程）"
    return f"内置短语词典就绪（{cnt} 条高频短语）"


class TranslateClient(QObject):
    done = Signal(list, int)      # [译文, ...]（与输入等长）, tag
    failed = Signal(str, int)

    def __init__(self, cfg: dict | None = None, parent=None):
        super().__init__(parent)
        self._cfg = cfg if cfg is not None else {}
        self._nam = QNetworkAccessManager(self)
        self._pending = 0                      # 并发中的请求数
        self._online_state = {}                # tag -> {texts, results, pending, target}
        self.last_engine = ""                  # 最近一次成功翻译的实际引擎（完成提示用）

    # ------------------------------------------------ 入口
    def busy(self) -> bool:
        return self._pending > 0

    def engine_ready(self) -> tuple[bool, str]:
        """(可用, 提示) — 设置页状态行用。"""
        tc = self._cfg.get("translate", {})
        engine = tc.get("engine", "online")
        if engine == "online":
            return True, "在线直连 · 免 Key（必应 + GTX + MyMemory 多通道容灾）"
        if engine == "ollama":
            base = tc.get("api_base") or _OLLAMA_HOST
            return True, f"Ollama 本地大模型 · {base}（模型自动检测）"
        if engine == "local":
            return True, offline_summary()
        if not tc.get("api_key"):
            return True, "未配置 API 密钥，自动改用免 Key 在线直连"
        return True, f"{engine.upper()} · {self._model_of(engine)}"

    def _model_of(self, engine: str) -> str:
        tc = self._cfg.get("translate", {})
        return tc.get("model") or PRESETS.get(engine, {}).get("model") or ""

    @staticmethod
    def _dst_name(target: str) -> str:
        return {"zh-CN": "简体中文", "zh-TW": "繁体中文", "en": "英语",
                "ja": "日语", "ko": "韩语"}.get(target, target)

    def translate(self, texts, target: str = "zh-CN", source: str = "auto", tag: int = 0):
        """批量翻译：texts 为 str 或 list[str]；done 按输入顺序回传等长 list。"""
        if isinstance(texts, str):
            texts = [texts]
        texts = [t or "" for t in texts]
        if not texts or not any(t.strip() for t in texts):
            self.done.emit([""] * len(texts), tag)
            return

        tc = self._cfg.get("translate", {})
        engine = tc.get("engine", "online")
        if engine == "online":
            self._online_translate(texts, target, tag)
        elif engine == "ollama":
            self._ollama_translate(texts, target, tag)
        elif engine in ("glm", "minimax", "custom"):
            key = tc.get("api_key", "")
            base = tc.get("api_base") or PRESETS.get(engine, {}).get("base", "")
            model = self._model_of(engine)
            if key and base and model:
                self._api_translate(texts, base, key, model, target, source, tag,
                                    engine_label=engine.upper())
                return
            # 密钥/参数未配置 → 免 Key 在线直连(真翻译质量);词典插件只作最后兜底
            self._online_translate(texts, target, tag)
        else:
            if local_available():
                self._local_translate(texts, target, tag)
            else:
                self.failed.emit("无可用翻译引擎：请在 设置→翻译 配置", tag)

    # ------------------------------------------------ 在线直连（免 Key 多通道 · 必应批量防限流）
    def _online_translate(self, texts: list, target: str, tag: int):
        """必应整批 JSON 数组（每批 ≤12 块 / 3000 字，防高并发 429 限流）→
        仅对缺失或疑似未译块按限流并发（≤4）走 Google GTX → MyMemory → 离线词典补齐。"""
        st = {
            "texts": list(texts),
            "results": ["" for _ in texts],
            "target": target,
            "channels": [None for _ in texts],
            "batches": self._make_bing_batches(texts),
            "batch_pending": 0,
            "fallback_queue": [],      # 待走 GTX/MyMemory 的 (idx, stage)
            "fallback_active": 0,
        }
        self._online_state[tag] = st
        st["batch_pending"] = len(st["batches"])
        if not st["batches"]:
            self._online_done(st, tag)
            return
        for indices in st["batches"]:
            self._bing_batch_req(st, tag, indices)

    @staticmethod
    def _make_bing_batches(texts: list, max_items: int = 12, max_chars: int = 3000) -> list:
        batches, cur, chars = [], [], 0
        for i, t in enumerate(texts):
            if not (t or "").strip():
                continue
            tl = len(t)
            if cur and (len(cur) >= max_items or chars + tl > max_chars):
                batches.append(cur)
                cur, chars = [], 0
            cur.append(i)
            chars += tl
        if cur:
            batches.append(cur)
        return batches

    @staticmethod
    def _looks_untranslated(src: str, out: str, target: str) -> bool:
        """检测必应是否把英文/中文原文原样吐回（未真正翻译）。"""
        s = (src or "").strip()
        o = (out or "").strip()
        if not o:
            return True
        if s.lower() != o.lower():
            return False
        tgt = (target or "zh-CN").lower()
        letters = [ch for ch in s if ch.isalpha()]
        if len(letters) < 3:
            return False
        cjk = sum(1 for ch in letters if "\u2e80" <= ch <= "\u9fff")
        latin = sum(1 for ch in letters if ch.isascii() and ch.isalpha())
        if tgt.startswith("zh") and latin >= 3 and cjk == 0:
            # 常见专有英文缩写/纯大写标识符允许原样，普通英文词句应重试 GTX
            if not s.isupper():
                return True
        if tgt.startswith("en") and cjk >= 2:
            return True
        return False

    def _bing_batch_req(self, st: dict, tag: int, indices: list):
        bing_to = {"zh-CN": "zh-Hans", "zh-TW": "zh-Hant"}.get(
            st["target"], st["target"])
        url = QUrl(f"{_BING_URL}&to={urllib.parse.quote(bing_to)}")
        payload = [st["texts"][idx] for idx in indices]
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = QNetworkRequest(url)
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute,
                         QNetworkRequest.NoLessSafeRedirectPolicy)
        req.setTransferTimeout(_ONLINE_TIMEOUT_MS)
        req.setHeader(QNetworkRequest.ContentTypeHeader, "application/json")
        reply = self._nam.post(req, body)
        self._pending += 1

        def _fin(r=reply, idxs=indices):
            self._pending -= 1
            err = r.error()
            data = bytes(r.readAll()) if err == QNetworkReply.NoError else b""
            r.deleteLater()
            parsed = self._bing_parse_batch(data, len(idxs)) if err == QNetworkReply.NoError else None
            if parsed is not None:
                for pos, idx in enumerate(idxs):
                    out = parsed[pos]
                    if out and not self._looks_untranslated(st["texts"][idx], out, st["target"]):
                        st["results"][idx] = out
                        st["channels"][idx] = 0
                    else:
                        # 必应漏翻或原样吐回 → 入队列交由 Google GTX 补翻
                        st["fallback_queue"].append((idx, 1))
            else:
                for idx in idxs:
                    st["fallback_queue"].append((idx, 1))
            st["batch_pending"] -= 1
            if st["batch_pending"] <= 0:
                self._drain_fallback_queue(st, tag)

        reply.finished.connect(_fin)

    def _drain_fallback_queue(self, st: dict, tag: int):
        """受控并发（最多 4 路）执行 GTX → MyMemory 降级，避免瞬发雪崩触发限流。"""
        while st["fallback_active"] < 4 and st["fallback_queue"]:
            idx, stage = st["fallback_queue"].pop(0)
            self._online_req(st, tag, idx, stage)
        if st["fallback_active"] <= 0 and not st["fallback_queue"] and st["batch_pending"] <= 0:
            self._online_done(st, tag)

    def _online_req(self, st: dict, tag: int, i: int, stage: int):
        text = st["texts"][i]
        body = None
        if stage == 0:      # 通道一：必应单条兼容
            bing_to = {"zh-CN": "zh-Hans", "zh-TW": "zh-Hant"}.get(
                st["target"], st["target"])
            url = QUrl(f"{_BING_URL}&to={urllib.parse.quote(bing_to)}")
            body = json.dumps([text], ensure_ascii=False).encode("utf-8")
        elif stage == 1:    # 通道二：Google GTX 直连
            qs = urllib.parse.urlencode({"client": "gtx", "sl": "auto",
                                         "tl": st["target"], "dt": "t", "q": text})
            url = QUrl(f"https://translate.googleapis.com/translate_a/single?{qs}")
        else:               # 通道三：MyMemory 容灾
            src = self._guess_src(text)
            qs = urllib.parse.urlencode({"q": text, "langpair": f"{src}|{st['target']}"})
            url = QUrl(f"https://api.mymemory.translated.net/get?{qs}")
        req = QNetworkRequest(url)
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute,
                         QNetworkRequest.NoLessSafeRedirectPolicy)
        req.setTransferTimeout(_ONLINE_TIMEOUT_MS)
        req.setHeader(QNetworkRequest.ContentTypeHeader, "application/json")
        reply = self._nam.post(req, body) if body is not None else self._nam.get(req)
        self._pending += 1
        st["fallback_active"] += 1

        def _fin(r=reply, s=stage):
            self._pending -= 1
            st["fallback_active"] -= 1
            err = r.error()
            data = bytes(r.readAll()) if err == QNetworkReply.NoError else b""
            r.deleteLater()
            if err == QNetworkReply.NoError:
                out = self._ONLINE_PARSERS[s](data)
                if out and not (s < len(self._ONLINE_PARSERS) - 1
                                and self._looks_untranslated(text, out, st["target"])):
                    st["results"][i] = out
                    st["channels"][i] = s
            if not st["results"][i] and s + 1 < len(self._ONLINE_PARSERS):
                st["fallback_queue"].append((i, s + 1))
            self._drain_fallback_queue(st, tag)

        reply.finished.connect(_fin)

    def _online_done(self, st: dict, tag: int):
        self._online_state.pop(tag, None)
        missing = [i for i, r in enumerate(st["results"])
                   if st["texts"][i].strip() and not r.strip()]
        if missing and local_available():
            # 三通道都拿不到的块 → 离线词典补齐后按序合并
            self._local_translate([st["texts"][i] for i in missing], st["target"], tag,
                                  merge=(st["results"], missing))
        elif missing and len(missing) == sum(1 for t in st["texts"] if t.strip()):
            self.failed.emit("在线翻译全部通道不可用，请检查网络连接", tag)
        else:
            self.last_engine = self._engine_label(st["channels"])
            self.done.emit(st["results"], tag)

    @staticmethod
    def _engine_label(channels: list) -> str:
        names = ["必应", "Google", "MyMemory"]
        used = [names[c] for c in sorted({c for c in channels if c is not None})]
        if not used:
            return "在线直连"
        return used[0] if len(used) == 1 else f"在线直连（{' + '.join(used)}）"

    @staticmethod
    def _bing_parse_batch(data: bytes, n: int) -> list | None:
        """必应批量响应 [{"translations":[{"text":...}]}, ...] → 等长 list。"""
        try:
            arr = json.loads(data.decode("utf-8"))
            if not isinstance(arr, list) or len(arr) == 0:
                return None
            out = []
            for item in arr[:n]:
                tr = (item.get("translations") or [{}])[0].get("text", "").strip()
                out.append(tr)
            while len(out) < n:
                out.append("")
            return out
        except Exception:
            return None

    @staticmethod
    def _bing_parse(data: bytes) -> str:
        """必应单条响应解析（兼容单测）。"""
        res = TranslateClient._bing_parse_batch(data, 1)
        return res[0] if res else ""

    @staticmethod
    def _gtx_parse(data: bytes) -> str:
        """GTX 响应 [[["译","原",...],...], ...] → 拼接全部句段。"""
        try:
            obj = json.loads(data.decode("utf-8"))
            return "".join(s[0] for s in obj[0] if s and s[0]).strip()
        except Exception:
            return ""

    @staticmethod
    def _mymemory_parse(data: bytes) -> str:
        try:
            obj = json.loads(data.decode("utf-8"))
            if int(obj.get("responseStatus", -1)) == 200:
                return (obj.get("responseData") or {}).get("translatedText", "").strip()
        except Exception:
            pass
        return ""
    # 在线通道表：下标 = 通道号（_online_req 按 0 → 1 → 2 依次降级）
    _ONLINE_PARSERS = (_bing_parse, _gtx_parse, _mymemory_parse)

    @staticmethod
    def _guess_src(text: str) -> str:
        """MyMemory 需要显式源语言：按 CJK 占比粗判 zh-CN / en。"""
        def cjk(ch):
            return '⺀' <= ch <= '鿿' or '　' <= ch <= '〿'
        n = sum(1 for ch in text if cjk(ch))
        return "zh-CN" if n / max(1, len(text)) > 0.3 else "en"

    # ------------------------------------------------ Ollama（本地大模型）
    def _ollama_translate(self, texts: list, target: str, tag: int):
        tc = self._cfg.get("translate", {})
        base = (tc.get("api_base") or PRESETS["ollama"]["base"]).rstrip("/")
        if base.endswith(("/v1", "/v1/")):
            # OpenAI 兼容端点（LM Studio / llama.cpp / 各类本地代理）：
            # 按 Ollama 专有路径拼接必然 404 → 静默降级词典（“翻译效果很差”的根因）
            base = base.rstrip("/")
            if tc.get("model"):
                self._api_translate(texts, base, "", tc["model"], target, "auto", tag,
                                    engine_label="本地模型")
                return
            # 未填模型 → GET /v1/models 自动挑第一个
            req = QNetworkRequest(QUrl(base + "/models"))
            req.setTransferTimeout(_ONLINE_TIMEOUT_MS)
            reply = self._nam.get(req)
            self._pending += 1

            def _models(r=reply):
                self._pending -= 1
                data = bytes(r.readAll()) if r.error() == QNetworkReply.NoError else b""
                r.deleteLater()
                names = []
                if r.error() == QNetworkReply.NoError:
                    try:
                        names = [m.get("id", "") for m in
                                 json.loads(data.decode("utf-8")).get("data", [])]
                    except Exception:
                        names = []
                if names:
                    self._api_translate(texts, base, "", names[0], target, "auto", tag,
                                        engine_label="本地模型")
                else:
                    self._offline_fallback(texts, target, tag, "本地服务未返回可用模型")

            reply.finished.connect(_models)
            return
        if tc.get("model"):
            self._ollama_chat(base, tc["model"], texts, target, tag)
            return
        # 模型自动检测：GET /api/tags，优先 Qwen / DeepSeek
        req = QNetworkRequest(QUrl(base + "/api/tags"))
        req.setTransferTimeout(_ONLINE_TIMEOUT_MS)
        reply = self._nam.get(req)
        self._pending += 1

        def _tags(r=reply):
            self._pending -= 1
            data = bytes(r.readAll()) if r.error() == QNetworkReply.NoError else b""
            r.deleteLater()
            model = ""
            if r.error() == QNetworkReply.NoError:
                try:
                    names = [m.get("name", "") for m in
                             json.loads(data.decode("utf-8")).get("models", [])]
                    for pref in _OLLAMA_PREFS:
                        model = next((n for n in names if pref in n.lower()), "")
                        if model:
                            break
                    model = model or (names[0] if names else "")
                except Exception:
                    model = ""
            if model:
                self._ollama_chat(base, model, texts, target, tag)
            else:
                self._offline_fallback(texts, target, tag, "未检测到本机 Ollama 服务/模型")

        reply.finished.connect(_tags)

    def _ollama_chat(self, base: str, model: str, texts: list, target: str, tag: int):
        dst = self._dst_name(target)
        system = (f"你是精准的翻译引擎。把用户消息中的 JSON 数组里每段文本翻译成{dst}，"
                  f"保持术语准确。只输出一个与输入等长的 JSON 字符串数组（每个元素对应输入同下标文本），"
                  f"不要输出解释、代码块标记或其他任何内容。"
                  f'示例：["Hello world","Save changes"] → ["你好，世界","保存更改"]')
        body = json.dumps({"model": model, "stream": False,
                           "messages": [{"role": "system", "content": system},
                                        {"role": "user",
                                         "content": json.dumps(texts, ensure_ascii=False)}],
                           "temperature": 0.1})
        req = QNetworkRequest(QUrl(base + "/api/chat"))
        req.setTransferTimeout(_OLLAMA_TIMEOUT_MS)
        req.setRawHeader(b"Content-Type", b"application/json")
        reply = self._nam.post(req, body.encode("utf-8"))
        self._pending += 1

        def _chat(r=reply, n=len(texts)):
            self._pending -= 1
            data = bytes(r.readAll()) if r.error() == QNetworkReply.NoError else b""
            r.deleteLater()
            out = None
            if r.error() == QNetworkReply.NoError:
                try:
                    content = json.loads(data.decode("utf-8")).get("message", {}).get("content", "")
                    out = self._parse_batch(content, n)
                except Exception:
                    out = None
            if out is None:
                self._offline_fallback(texts, target, tag, "Ollama 推理失败")
                return
            self.last_engine = f"Ollama · {model}"
            self.done.emit(out, tag)

        reply.finished.connect(_chat)

    def _offline_fallback(self, texts: list, target: str, tag: int, reason: str):
        """所选引擎不可用 → 离线插件兜底；连插件都没有才报失败。"""
        if local_available():
            self._local_translate(texts, target, tag)
        else:
            self.failed.emit(f"{reason}，且未找到离线插件", tag)

    # ------------------------------------------------ OpenAI 兼容（GLM / MiniMax / 自定义 / 本地 /v1 端点）
    def _api_translate(self, texts: list, base: str, key: str, model: str,
                       target: str, source: str, tag: int, engine_label: str = ""):
        dst = self._dst_name(target)
        src = "原文语言" if source in ("auto", "", None) else source
        system = (f"你是精准的翻译引擎。把用户消息中的 JSON 数组里每段文本由{src}翻译成{dst}，"
                  f"保持术语准确。只输出一个与输入等长的 JSON 字符串数组（每个元素对应输入同下标文本），"
                  f"不要输出解释、代码块标记或其他任何内容。"
                  f'示例：["Hello world","Save changes"] → ["你好，世界","保存更改"]')
        body = json.dumps({"model": model,
                           "messages": [{"role": "system", "content": system},
                                        {"role": "user",
                                         "content": json.dumps(texts, ensure_ascii=False)}],
                           "temperature": 0.1})
        url = QUrl(base.rstrip("/") + "/chat/completions")
        req = QNetworkRequest(url)
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute,
                         QNetworkRequest.NoLessSafeRedirectPolicy)
        req.setTransferTimeout(_TIMEOUT_MS)
        req.setRawHeader(b"Content-Type", b"application/json")
        if key:
            req.setRawHeader(b"Authorization", b"Bearer " + key.encode("utf-8"))
        reply = self._nam.post(req, body.encode("utf-8"))
        self._pending += 1

        def _fin(r=reply, t=tag, n=len(texts), tgt=target, m=model,
                 lb=engine_label or model):
            self._pending -= 1
            err = r.error()
            data = bytes(r.readAll()) if err == QNetworkReply.NoError else b""
            r.deleteLater()
            if err != QNetworkReply.NoError:
                self._offline_fallback(texts, tgt, t, f"网络错误 ({err})")
                return
            try:
                obj = json.loads(data.decode("utf-8"))
                content = (obj.get("choices") or [{}])[0].get("message", {}).get("content", "")
            except Exception:
                content = data.decode("utf-8", "replace")
            out = self._parse_batch(content, n)
            if out is None:
                self._offline_fallback(texts, tgt, t, "译文解析失败")
            else:
                self.last_engine = lb
                self.done.emit(out, t)

        reply.finished.connect(_fin)

    @staticmethod
    def _parse_batch(content: str, n: int) -> list | None:
        """从模型回复里抠出等长 JSON 数组；容错代码块围栏/前后杂文。"""
        if not content:
            return None
        s = content.strip()
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s).strip()
        try:
            arr = json.loads(s)
        except Exception:
            i, j = s.find("["), s.rfind("]")
            if i < 0 or j <= i:
                return None
            try:
                arr = json.loads(s[i:j + 1])
            except Exception:
                return None
        if not isinstance(arr, list):
            return None
        out = ["" if a is None else str(a) for a in arr]
        if len(out) < n:                      # 模型少数行 → 按原文补齐
            out = out + ["" for _ in range(n - len(out))]
        elif len(out) > n:
            out = out[:n]
        return out

    # ------------------------------------------------ 超轻离线词典兜底（纯内存，毫秒级，0 外部进程）
    def _local_translate(self, texts: list, target: str, tag: int, merge=None):
        """merge=(base_results, indices)：只把结果写回指定下标后整体发出。

        保留代码 token 保护与 /* 英文注释 */ 保护，纯内存查表后经单次事件循环
        异步 emit（保持与网络路径完全一致的信号时序）。"""
        prot = _protect_codes(texts)
        cmt = _extract_comments(prot)
        cmt_pending = [(li, j, inner) for li, j, inner in cmt if _needs_mt_cmt(inner)]
        to_en = (target or "zh-CN").lower().startswith("en")
        full = list(texts)
        for i, (pt, toks) in enumerate(prot):
            if to_en:
                # 中→英：含中文的行送词典
                has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in pt)
                if has_cjk:
                    tr_line = offline_dict.translate_lines([pt], target)[0]
                    full[i] = _restore_codes(tr_line, toks)
                else:
                    full[i] = _restore_codes(pt, toks)
            else:
                # 英→中：拉丁主导且非纯代码块送词典（单词/短语同样支持，放宽停用词限制）
                letters = [ch for ch in pt if ch.isalpha()]
                cjk = sum(1 for ch in letters
                          if "\u2e80" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf")
                if letters and cjk * 2 < len(letters) and not (len(toks) >= 2 and cjk == 0):
                    tr_line = offline_dict.translate_lines([pt], target)[0]
                    full[i] = _restore_codes(tr_line, toks)
                else:
                    full[i] = _restore_codes(pt, toks)
        if cmt_pending:
            cmt_zh = offline_dict.translate_lines([x[2] for x in cmt_pending], target)
            for (li, j, _inner), zh in zip(cmt_pending, cmt_zh):
                if zh.strip():
                    prot[li][1][j] = zh
            for i, (pt, toks) in enumerate(prot):
                if any(li == i for li, _j, _in in cmt_pending):
                    full[i] = _restore_codes(pt, toks)

        def _emit():
            if merge is not None:
                base, indices = merge
                for j, idx in enumerate(indices):
                    if j < len(full) and full[j]:
                        base[idx] = full[j]
                self.last_engine = "在线直连 + 离线词典兜底"
                self.done.emit(base, tag)
            else:
                self.last_engine = "离线词典（轻量兜底）"
                self.done.emit(full, tag)

        QTimer.singleShot(0, _emit)


if __name__ == "__main__":
    # 自测：解析容错 + 引擎选择/降级 + 在线直连真实请求（需网络）
    import sys
    from PySide6.QtCore import QCoreApplication, QTimer

    P = TranslateClient._parse_batch
    assert P('["你好","世界"]', 2) == ["你好", "世界"]
    assert P('```json\n["a","b","c"]\n```', 3) == ["a", "b", "c"]
    assert P('结果如下：\n["x","y"]\n以上。', 2) == ["x", "y"]
    assert P('["only"]', 2) == ["only", ""]
    assert P('["a","b","c"]', 2) == ["a", "b"]
    assert P("不是数组", 1) is None
    print("parse_batch 解析自测通过")

    gtx = TranslateClient._gtx_parse(
        b'[[["\\u4f60\\u597d","hello",null,null,10]],null,"en",[["hello",["\\u4f60\\u597d"],null,null,10]]]')
    assert gtx == "你好", gtx
    mm = TranslateClient._mymemory_parse(
        b'{"responseData":{"translatedText":"\\u4f60\\u597d"},"responseStatus":200}')
    assert mm == "你好", mm
    assert TranslateClient._mymemory_parse(b'{"responseStatus":403}') == ""
    assert TranslateClient._guess_src("hello world") == "en"
    assert TranslateClient._guess_src("你好世界") == "zh-CN"
    print("gtx / mymemory 解析与语种粗判自测通过")
    bing = TranslateClient._bing_parse(
        '[{"translations":[{"text":"\\u4f60\\u597d\\uff0c\\u4e16\\u754c","to":"zh-Hans",'
        '"sentLen":{"srcSentLen":[11],"transSentLen":[5]}}]}]'.encode("utf-8"))
    assert bing == "你好，世界", bing
    assert TranslateClient._bing_parse(b'{"error":{"code":400}}') == ""
    assert TranslateClient._bing_parse(b"[]") == ""
    assert TranslateClient._bing_parse(b"") == ""
    assert TranslateClient._engine_label([0, 0, 0]) == "必应"
    assert TranslateClient._engine_label([0, 2, 0]) == "在线直连（必应 + MyMemory）"
    assert TranslateClient._engine_label([None]) == "在线直连"
    print("bing 解析 / 通道文案自测通过")

    if not local_available():
        print("本地插件不存在，跳过降级自测")
        sys.exit(0)

    app = QCoreApplication(sys.argv)

    # Ollama 不可用（沙箱无服务）→ 自动降级离线插件
    cfg = {"translate": {"engine": "ollama", "api_base": "http://127.0.0.1:9", "model": ""}}
    client = TranslateClient(cfg)
    got, err = {}, []

    def on_done(texts, tag):
        got["r"] = texts

    def on_fail(msg, tag):
        err.append(msg)
        got["r"] = []

    client.done.connect(on_done)
    client.failed.connect(on_fail)
    client.translate(["hello world"], "zh-CN", tag=1)
    t0 = QTimer(); t0.setSingleShot(True); t0.timeout.connect(app.quit); t0.start(15_000)
    app.exec()
    assert not err, f"ollama 应降级离线插件: {err}"
    assert isinstance(got.get("r"), list) and len(got["r"]) == 1 and got["r"][0], got
    print("Ollama→离线插件降级链路 OK:", got["r"])

    # 无 Key 的付费引擎 → 必须自动改走免 Key 在线直连（用户“只翻出几个词”的根因回归）
    cfg3 = {"translate": {"engine": "glm", "api_key": ""}}
    c3 = TranslateClient(cfg3)
    online_called = []
    c3._online_translate = lambda texts, target, tag=0: online_called.append(list(texts))
    c3.translate(["hello world"], "zh-CN", tag=3)
    assert online_called == [["hello world"]], \
        f"无 Key 的 glm 应自动改走在线直连, 实际 {online_called}"

    # ollama 引擎 + /v1 结尾端点（LM Studio 等 OpenAI 兼容服务）→ 必须走 /chat/completions
    # （此前按 Ollama 专有路径拼接必然 404 → 静默降级词典，翻译效果极差的根因）
    cfg4 = {"translate": {"engine": "ollama", "api_base": "http://127.0.0.1:9/v1",
                          "model": "minimax-code/MiniMax-M3"}}
    c4 = TranslateClient(cfg4)
    api_calls = []

    def _fake_api(texts, base, key, model, target, source, tag, engine_label=""):
        api_calls.append((base, key, model, engine_label))
    c4._api_translate = _fake_api
    c4.translate(["hello"], "zh-CN", tag=4)
    assert api_calls == [("http://127.0.0.1:9/v1", "", "minimax-code/MiniMax-M3", "本地模型")], \
        f"/v1 端点应走 OpenAI 兼容且不带密钥: {api_calls}"

    # 真 Ollama（无 /v1）+ 显式模型 → 仍走 Ollama 专有 /api/chat
    cfg5 = {"translate": {"engine": "ollama", "api_base": "", "model": "qwen3"}}
    c5 = TranslateClient(cfg5)
    chat_calls = []
    c5._ollama_chat = lambda base, model, texts, target, tag: chat_calls.append((base, model))
    c5.translate(["hi"], "zh-CN", tag=5)
    assert chat_calls == [("http://localhost:11434", "qwen3")], chat_calls

    # 在线直连：真实网络请求（默认应命中必应；必应不可达时后级通道兜底，只断言拿到译文）
    cfg2 = {"translate": {"engine": "online"}}
    c2 = TranslateClient(cfg2)
    got2, err2 = {}, []
    c2.done.connect(lambda texts, tag: got2.update(r=texts))
    c2.failed.connect(lambda msg, tag: err2.append(msg))
    c2.translate(["hello world", "save button"], "zh-CN", tag=2)
    t0 = QTimer(); t0.setSingleShot(True); t0.timeout.connect(app.quit); t0.start(25_000)
    app.exec()
    assert not err2, f"在线直连失败: {err2}"
    r2 = got2.get("r")
    assert isinstance(r2, list) and len(r2) == 2, r2
    print("在线直连多通道自测通过:", r2)

    ready, tip = TranslateClient({"translate": {"engine": "online"}}).engine_ready()
    assert ready and "免 Key" in tip
    print("engine_ready 自测通过:", tip)
    print("translate 自测全部通过")
