"""Offline preference suggestions from one short, pre-screened user utterance."""

from __future__ import annotations

import hashlib
from pathlib import Path
import re
from threading import Lock
import unicodedata

if __package__:
    from . import detect
else:
    import detect


_MODEL = Path(__file__).resolve().with_name("model")
_FILES = {
    "model_quantized.onnx": (24010842, "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"),
    "tokenizer.json": (439125, "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"),
}

# The model compares meaning. Context checks limit what can be inferred from
# similarity, especially when adjacent topics use the same vocabulary.
_DESKTOP = r"(?:电脑(?:端|版|浏览器|这头)|桌面(?:端|版|浏览器)|pc端)"
_MOBILE = r"(?:移动(?:端|版|浏览器)|手机(?:端|版|浏览器))"
_CONTEXT = {
    "response_length": r"答|回复|解释|讲|说|沟通|结论|重点|铺垫|要点|原理|步骤|说明|来龙去脉|细节|分析|正题|废话|啰嗦",
    "response_language": r"答|回复|说话|交流|沟通|解释|解说|默认语言",
    "target_platform": _DESKTOP + "|" + _MOBILE,
    "ui_style": r"界面|页面|网页|视觉设计|布局|配色|版面|\bui\b",
    "parallelism": r"任务|分工|智能体|代理|子工作|\bagents?\b",
    "writing_style": r"写作|写文章|写东西|措辞|文字|行文|语气|文风|报告|文章|论文|邮件|表达|文案|翻译|笔调|文笔",
    "delivery_format": r"交付|文档|结果|答|回复|呈现|输出|展示|给我|汇总|分点|表格|列出|列出来|清单|排成|列成|对比|格式|资料",
}
_ANCHORS = {
    ("response_length", "brief"): (
        "我喜欢回答开门见山，一上来就说结论", "我更想直接听要点，铺垫多了看着累",
        "答复能用一两句话说清最好", "回复简单一点，挑重点讲就够了",
        "希望答复直接切入正题，省去开场白", "我喜欢把结论放在前面，背景少说一点",
        "我更喜欢精炼的回答，省去冗长的介绍",
        "以后回复废话少说，只要干货", "今后回答废话少一点", "往后回答少啰嗦", "希望答复三两句讲完",
        "回答少些废话，捡重要的讲", "今后请少啰嗦，三两句话讲清楚就好", "以后回答只挑要紧的说",
        "我希望回复能短就短", "以后讲话少点客套，省掉多余的话", "今后回答尽量短平快，干脆点",
        "回答尽量浓缩成两三句话", "回复少些铺垫，直奔正题就行",
        "我希望以后答复废话少一些，直奔正题", "回答三言两语说完就好", "今后回复尽量用一句话讲完",
    ),
    ("response_length", "detailed"): (
        "我喜欢把答案背后的来龙去脉都讲透", "我希望解释覆盖每一步，最好有具体细节",
        "回答时我更想知道原因和完整的推导过程", "讲原理的时候掰开揉碎了说更好",
        "我喜欢答复时把问题一步步拆开说，解释得越透彻越好",
        "回答请多讲一些细节", "以后回复多讲点细节，解释透彻些", "今后回答请把每个细节都说清楚",
    ),
    ("response_language", "zh"): ("我习惯用中文交流和回答", "希望回复用汉语，中文我读得更顺"),
    ("response_language", "en"): ("我更习惯全程用英文交流", "我喜欢英语作答，回复用英文更好"),
    ("target_platform", "desktop"): (
        "以后做项目只需适配电脑端", "我希望只照顾桌面端的使用体验", "以后只考虑桌面浏览器就够了",
        "今后项目把电脑端做好就行", "我希望每个项目光出电脑版就够了", "往后光做桌面版即可",
        "以后项目只管电脑端就行", "做项目时光做电脑端就够了", "以后电脑端就足够了", "往后只照顾电脑端",
        "今后做项目只管桌面端就好", "以后每个项目照顾到电脑端就够了",
    ),
    ("target_platform", "mobile"): (
        "以后做项目只需适配手机端", "我希望只照顾移动端的使用体验", "以后只考虑移动浏览器就够了",
        "今后项目把手机端做好就行", "我希望每个项目光出手机版就够了", "往后光做移动版即可",
        "以后项目只管移动端就行", "以后只管移动端就好", "往后只照顾手机端",
        "今后做项目只管移动端就好", "以后每个项目照顾到手机端就够了",
    ),
    ("target_platform", "both"): (
        "以后做项目要兼顾电脑端和手机端", "我希望同时适配桌面端和移动端",
        "往后要把电脑版和手机版都照顾到", "希望电脑端移动端都能用", "我希望电脑端和移动端一起考虑",
    ),
    ("ui_style", "minimal"): (
        "我喜欢界面清爽克制，留出足够的空白", "我习惯页面元素少一些，看着利落",
        "我希望界面看起来素一点，装饰越少越好", "我喜欢简单的界面，元素越少越好",
    ),
    ("ui_style", "rich"): (
        "我喜欢界面色彩鲜明，视觉效果强烈", "页面配色大胆一点，装饰丰富有层次我更喜欢",
    ),
    ("parallelism", "max"): ("我喜欢把能用的智能体都用上", "希望把可用的子代理数量开到上限"),
    ("parallelism", "parallel"): ("我喜欢拆分任务让多个智能体同时干活", "我希望能独立做的工作分头同时进行", "我喜欢同时开展几个任务，分开做"),
    ("parallelism", "serial"): ("我喜欢一次只做一个任务", "我希望做完一项任务再开始下一项"),
    ("writing_style", "natural"): (
        "我喜欢文章读起来像真人写的，语言流畅自然", "论文我更喜欢少点机器味，读起来顺口",
        "我希望写作时用平实的语言，像平常说话一样",
    ),
    ("writing_style", "formal"): ("我偏爱论文用词严谨，书面语气庄重", "我喜欢行文规范，措辞正式准确"),
    ("delivery_format", "markdown"): ("我希望用 Markdown 格式交付文档",),
    ("delivery_format", "pdf"): ("我希望文档给我 PDF 版本",),
    ("delivery_format", "docx"): ("我喜欢结果整理成 Word 文档",),
    ("delivery_format", "table"): ("我喜欢把结果排成表格，方便对照", "我希望对比数据按行和列排好，一眼能看明白"),
    ("delivery_format", "list"): ("我喜欢答案分点列出，一项一行", "我希望把结果整理成一条条清单", "今后请把结果一条条列给我看"),
    ("delivery_format", "plain"): ("我喜欢纯文本输出", "我希望交付时只给我无格式的纯文字"),
}

# Unsupported subjects and lookalike requests compete on equal footing.
_NEGATIVES = (
    "我喜欢周末看电影", "我喜欢简洁的代码接口", "我写了一个简洁的接口",
    "我希望实现一个全局偏好库", "我希望找到这个问题的答案", "我希望你解释发生了什么",
    "我喜欢读论文和写文章", "我习惯每天写一份报告", "我喜欢学习英语和中文",
    "我喜欢界面设计这个行业", "我希望打开设置页面", "我希望修复页面显示问题",
    "我喜欢分析任务进度", "我希望解决并发问题", "我喜欢研究多智能体技术",
    "我喜欢阅读 PDF 文件", "我希望处理表格数据", "我希望把文档转换成其他格式",
    "我希望回答准确可靠", "我希望先看一下结果", "我更想知道你打算怎么做",
    "我希望尽快做完任务", "我希望页面的功能更完善", "我更想知道原理",
    "我希望先讲结论再详细说明原因", "我喜欢自己写作和练习表达",
    "我喜欢用电脑工作", "我希望电脑端和移动端更好用", "我希望优先做电脑端", "我喜欢用手机端",
    "我希望修好电脑端的问题", "我喜欢在电脑上看回答", "我希望电脑端性能更好", "我喜欢桌面端的配色",
    "我喜欢在移动端看网页", "我希望回复能尽快给出", "我希望能在桌面端看到回复",
)

_BRIEF = (
    r"简[洁短练明]|精[简炼]|短平快|能短就短|短[一两些点]|三言两语|[一两三几]句|浓缩|"
    r"(?:少|省).{0,4}(?:啰嗦|废话|开场|铺垫|客套)|(?:废话|铺垫|客套话?)少|"
    r"(?:只|挑|[捡拣]).{0,5}(?:重点|要点|要紧|重要|干货)"
)
_GUARDS = {
    ("response_length", "brief"): _BRIEF + r"|要点|重点|正题|前面|铺垫|开场|开门见山|直[接奔]",
    ("response_length", "detailed"): r"细|透|展开|[一每]步|完整|推导|深入|来龙去脉|掰开|分解|拆|充分|全面",
    ("response_language", "zh"): r"中文|汉语|普通话|汉字",
    ("response_language", "en"): r"英文|英语|english",
    ("ui_style", "minimal"): r"清爽|克制|留白|空白|利落|利索|素[雅一]|简单|简[洁约]|(?:装饰|元素).{0,5}少",
    ("ui_style", "rich"): r"鲜明|大胆|醒目|丰富|层次|强烈|鲜艳|绚丽|华丽",
    ("writing_style", "natural"): r"真人|自然|顺口|流畅|平实|口语|平常说话|少.{0,4}机器味",
    ("writing_style", "formal"): r"严谨|庄重|规范|正式|书面",
    ("parallelism", "max"): r"最多|最大|用满|开满|上限|全都|都用上|全部|所有可用|尽可能多",
    ("parallelism", "parallel"): r"同时|一起|分头|分开|并行|并发|分工|协同|多个",
    ("parallelism", "serial"): r"顺序|逐[个项]|一个|一项|串行|依次|做完.+再",
    ("delivery_format", "markdown"): r"markdown|\bmd\b",
    ("delivery_format", "pdf"): r"pdf",
    ("delivery_format", "docx"): r"word|docx?",
    ("delivery_format", "table"): r"表格|列表对比|[行横].{0,6}[列纵]|[列纵].{0,6}[行横]|做成表|排成表",
    ("delivery_format", "list"): r"清单|列出|列表|分[点项条]|每[行项]|一[条项行点]一?[条项行点]|逐[条项]",
    ("delivery_format", "plain"): r"纯文本|纯文字|无格式",
}
_AMBIGUOUS = re.compile(
    r"不|别|禁止|讨厌|反感|避免|拒绝|无需|无须|勿|取消|没|而是|但是|然而|改成|换成|或(?!许)|还是|分别|"
    r"要是|若|除非|只在|前提|条件|视情况|临时|暂[且用]|仅此|下一次|下次|最近|这阵子|"
    r"先.{0,8}再|(?:少[讲说给谈]|省[去掉]).{0,3}(?:重点|要点|干货|细节|推导)|更多废话|太[简短]|"
    r"至少.{0,3}句|多[讲说].{0,3}句|做开头|的意思|询问|讨论|举例|好不好|[?吗呢]|"
    r"自动|执行|打包|运行命令|上传|提交|推送|发布|部署|授权|允许|确认|操作|删掉|github|\bexe\b|"
    r"你觉得|据我|复述|实现|开发|设计一个|修复|安装|下载|示范|游戏|与人|和人|别人|"
    r"\b(?:no|not|never|avoid|hate|dislike|but|or)\b"
)
_LONG_TERM = r"以后|今后|往后|从现在起|默认|一律|每次|长期|记住|(?:所有|任何|每个|全部|跨)项目"
_REQUEST = r"(?:我(?:本人|个人)?(?:更)?(?:希望|要求|想要|想|偏好)|希望|请|麻烦)你?"
_DURABLE = re.compile(rf"^(?:{_REQUEST})?(?:{_LONG_TERM})")
_TENTATIVE = r"习惯|喜欢|偏爱|可能|或许|也许|似乎|平时|通常|倾向"

# Only promote a single, fully understood subject. Unknown modifiers, extra
# actions or qualifications leave a suggestion in the observation queue. These
# terms bound the subject, while the model still has to identify the stance.
_TOPIC_WORDS = {
    "target_platform": rf"{_DESKTOP}|{_MOBILE}|做项目时?|只用|覆盖|考虑|照顾到?|兼顾|适配|兼容|支持|"
                       r"体验|使用|做好|能用|能跑|管|顾|做|出|光|仅|需|同时|一起|和|与|及|、",
    "response_length": (
        r"回答|答复|回复|答案|解答|答|说明|解释|说话|沟通|技术问题|普通问题|日常问题|原理|步骤|细节|"
        r"掰开揉碎|来龙去脉|推导|过程|透彻|讲透|说透|一步步|每一步|展开|拆开|详细|深入|完整|"
        r"三言两语|客套话?|开场白?|废话|铺垫|啰嗦|重点|要点|结论|干货|正题|开门见山|直奔|直接|"
        r"省[去掉]?|挑|[捡拣]|要紧|重要|有用|浓缩|短平快|短|简[练短洁明]|精[简炼]|[一两三几]句|"
        r"[一两三几]|话|少|说|讲|清楚?|完|那些|这些|最|教我|我就|多给我干货"
    ),
    "response_language": r"回答|答复|回复|作答|解答|交流|沟通|中文|汉语|普通话|英文|英语|语言|全程",
    "ui_style": r"界面|页面|网页|布局|配色|元素|颜色|色彩|装饰|留出|空白|利[索落]|素|克制|"
                r"看(?:起来|上去|着)|大胆|鲜明|醒目|层次感?|鲜艳|丰富|清爽|简单|少|多|越|有",
    "writing_style": r"写作|写文章|论文|写|报告|邮件|行文|措辞|语气|文笔|文字|用词|笔调|语言|读起来|"
                     r"顺口|流畅|自然|平实|真人|机器味|书面|庄重|规范|正式|严谨|准确|少|像|平常说话|一样",
    "delivery_format": r"结果|文档|答案|回答|回复|输出|交付|呈现|格式|整理|版本|数据|对比|排好|按|"
                       r"markdown|pdf|word|docx?|纯文字|无格式|纯文本|表格|清单|列出来?|分[点条项]|"
                       r"[行列条项一和]|给|看|最终",
}
_NEUTRAL = (
    rf"{_REQUEST}|{_LONG_TERM}|(?:我更?)?(?:{_TENTATIVE})|尽量|最好|给我|为我|只需|需要|"
    r"足够|够|就|行|成|可以|即可|能|用|都|要|只|把|一点儿?|一些|点儿?|些|了|好|的|地|时|你|[ ,]"
)
_ALLOWED = {topic: re.compile(words + "|" + _NEUTRAL) for topic, words in _TOPIC_WORDS.items()}


def _platform_matches(text: str, stance: str) -> bool:
    # Device usage, a single feature or a preferred order of work do not
    # imply exclusivity, even after repeated observations across projects.
    if (_ALLOWED["target_platform"].sub("", text) or re.search(rf"用\s*(?:{_DESKTOP}|{_MOBILE})", text)
            or not re.search(r"项目|做|出|管|顾|考虑|适配|支持|覆盖|兼容", text)):
        return False
    desktop, mobile = re.search(_DESKTOP, text), re.search(_MOBILE, text)
    if desktop and mobile:
        return bool(stance == "both" and re.search(r"兼顾|同时|一起|都", text)
                    and re.search(r"适配|支持|兼顾|照顾|做好|覆盖|考虑|兼容", text))
    if stance != ("desktop" if desktop else "mobile"):
        return False
    device = _DESKTOP if desktop else _MOBILE
    return bool(re.search(
        rf"(?:只|仅|光)(?:需(?:要)?|要|用)?(?:把|做|出|管|顾|考虑|照顾|适配|支持|覆盖){device}|"
        rf"{device}(?:做好|能用|能跑)?(?:就|便)(?:足?够了|行|好|成)", text))


def _explicit(text: str, label: tuple[str, str], best: float, margin: float) -> bool:
    # Evidence for the subject and for ongoing intent must be independent of
    # the embedding. Neither a habit nor a high similarity alone can activate.
    if best < 0.82 or margin < 0.07 or not _DURABLE.match(text) or re.search(_TENTATIVE, text):
        return False
    topic = label[0]
    if topic not in _ALLOWED or _ALLOWED[topic].sub("", text):
        return False  # Scheduling actions need the dedicated rules.
    if label == ("response_length", "brief") and not re.search(_BRIEF, text):
        return False  # Asking for the conclusion first need not imply a short answer.
    scopes = {detect.infer_scope(part) for part in re.split(r"[,、]|以及|和|与|还有|另外", text)}
    if len(scopes - {"通用"}) > 1:
        return False
    return not any(other != label and re.search(_CONTEXT[other[0]], text) and re.search(pattern, text)
                   for other, pattern in _GUARDS.items())


def available() -> bool:
    """Cheap presence check for the UI. Integrity is checked at first use."""
    try:
        return all((_MODEL / name).stat().st_size == size for name, (size, _) in _FILES.items())
    except OSError:
        return False


def _read_verified(name: str) -> bytes:
    size, expected = _FILES[name]
    with (_MODEL / name).open("rb") as source:
        data = source.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("语义模型文件校验失败")
    return data


class _Encoder:
    def __init__(self):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_buffer(_read_verified("tokenizer.json"))
        self.tokenizer.no_padding()
        self.tokenizer.no_truncation()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.session = ort.InferenceSession(
            _read_verified("model_quantized.onnx"), sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        examples = [(label, text) for label, group in _ANCHORS.items() for text in group]
        examples.extend((None, text) for text in _NEGATIVES)
        self.labels, texts = zip(*examples)
        self.vectors = self._encode(texts)

    def _encode(self, texts):
        import numpy as np

        # Single text tokenization avoids a global Rayon thread pool. BGE uses
        # the first token of the last hidden state, normalized for cosine.
        tokens = [self.tokenizer.encode(text).ids for text in texts]
        width = max(map(len, tokens))
        ids = np.zeros((len(tokens), width), dtype=np.int64)
        mask = np.zeros_like(ids)
        for row, values in enumerate(tokens):
            ids[row, :len(values)] = values
            mask[row, :len(values)] = 1
        feeds = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        vectors = self.session.run(["last_hidden_state"], feeds)[0][:, 0, :]
        return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)

    def rank(self, text):
        import numpy as np

        vector = self._encode((text,))[0]
        scores = {}
        for label, similarity in zip(self.labels, np.einsum("ij,j->i", self.vectors, vector)):
            scores[label] = max(scores.get(label, -1.0), float(similarity))
        return sorted(scores.items(), key=lambda item: item[1], reverse=True)

    def similarity_many(self, query: str, choices: list[str]) -> list[float]:
        vectors = self._encode((query, *choices))
        return (vectors[1:] @ vectors[0]).clip(-1.0, 1.0).tolist()


_lock = Lock()
_encoder = None


def _get_encoder():
    """Called under the model lock. Keep only the encoder and fixed anchors."""
    global _encoder
    if _encoder is None:
        _encoder = _Encoder()
    return _encoder


def _rank(text):
    try:
        with _lock:
            return _get_encoder().rank(text)
    except Exception:
        raise RuntimeError("本机语义模型不可用") from None


def similarity_many(query: str, choices: list[str]) -> list[float]:
    """Compare already screened phrases in one batch, preserving input order."""
    if not isinstance(choices, list) or len(choices) > 32:
        raise ValueError("一次最多比较 32 条表达")
    for phrase in (query, *choices):
        if (not isinstance(phrase, str) or not 1 <= len(phrase) <= 120 or not phrase.strip()
                or any(unicodedata.category(c).startswith("C") for c in phrase)):
            raise ValueError("每条表达限 1 至 120 个字符")
    if not choices:
        return []
    try:
        with _lock:
            return _get_encoder().similarity_many(query, choices)
    except Exception:
        raise RuntimeError("本机语义模型不可用") from None


def similarity(left: str, right: str) -> float:
    """Cosine of two short, already screened phrases. No persistence or fallback."""
    return similarity_many(left, [right])[0]


def infer(prompt: str) -> list[dict]:
    """Return at most one canonical suggestion. No prompt or vector is saved."""
    if not detect.safe_prompt(prompt) or len(prompt) > 120:
        return []
    text = unicodedata.normalize("NFKC", prompt).casefold().strip()
    if _AMBIGUOUS.search(text) or not any(re.search(p, text) for p in _CONTEXT.values()):
        return []
    (label, best), (_, runner_up), *_ = _rank(text.replace(",", "，"))
    margin = best - runner_up
    if label not in _ANCHORS or label not in detect.TEMPLATES or best < 0.73 or margin < 0.045:
        return []
    topic, stance = label
    if not re.search(_CONTEXT[topic], text) or label in _GUARDS and not re.search(_GUARDS[label], text):
        return []
    scope = detect.infer_scope(prompt)
    text = text.rstrip("。.!")
    if topic == "target_platform" and (scope != "通用" or not _platform_matches(text, stance)):
        return []
    # Confidence points are a bounded heuristic for the observation queue.
    score = 60 + min(22, round((best - 0.73) * 65 + (margin - 0.045) * 45))
    explicit = _explicit(text, label, best, margin)
    reason = (f"本人明确要求长期适用，本地语义模型相似度 {best:.2f}，领先 {margin:.2f}"
              if explicit else "本地语义模型识别到相近表达，需进一步观察")
    return [{
        "topic": topic, "stance": stance, "scope": scope,
        "text": detect.TEMPLATES[label], "score": 92 if explicit else score,
        "reason": reason, "explicit": explicit,
    }]
