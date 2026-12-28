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
_CONTEXT = {
    "response_length": r"答|回复|解释|讲|说|沟通|结论|重点|铺垫|要点|原理|步骤|说明|来龙去脉|细节|分析|正题",
    "response_language": r"答|回复|说话|交流|沟通|解释|解说|默认语言",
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
    ),
    ("response_length", "detailed"): (
        "我喜欢把答案背后的来龙去脉都讲透", "我希望解释覆盖每一步，最好有具体细节",
        "回答时我更想知道原因和完整的推导过程", "讲原理的时候掰开揉碎了说更好",
        "我喜欢答复时把问题一步步拆开说，解释得越透彻越好",
    ),
    ("response_language", "zh"): ("我习惯用中文交流和回答", "希望回复用汉语，中文我读得更顺"),
    ("response_language", "en"): ("我更习惯全程用英文交流", "我喜欢英语作答，回复用英文更好"),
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
    ("delivery_format", "list"): ("我喜欢答案分点列出，一项一行", "我希望把结果整理成一条条清单"),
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
)

_GUARDS = {
    ("response_length", "brief"): r"简|短|要点|重点|正题|精炼|前面|铺垫|少|省|开场|开门见山|直[接奔]|废话|一句|几句",
    ("response_length", "detailed"): r"细|透|讲清|展开|[一每]步|完整|推导|深入|来龙去脉|掰开|分解|拆|充分|全面",
    ("response_language", "zh"): r"中文|汉语|普通话|汉字",
    ("response_language", "en"): r"英文|英语|english",
    ("parallelism", "max"): r"最多|最大|用满|开满|上限|全都|都用上|全部|所有可用|尽可能多",
    ("parallelism", "parallel"): r"同时|一起|分头|分开|并行|并发|分工|协同|多个",
    ("parallelism", "serial"): r"顺序|逐[个项]|一个|一项|串行|依次|做完.+再",
    ("delivery_format", "markdown"): r"markdown|\bmd\b",
    ("delivery_format", "pdf"): r"pdf",
    ("delivery_format", "docx"): r"word|docx?",
    ("delivery_format", "table"): r"表格|列表对比|[行横].{0,6}[列纵]|[列纵].{0,6}[行横]|做成表|排成表",
    ("delivery_format", "list"): r"清单|列出|列表|分[点项条]|每[行项]|一[条项行点]|逐[条项]",
    ("delivery_format", "plain"): r"纯文本|纯文字|无格式",
}
_AMBIGUOUS = re.compile(
    r"不|别|禁止|讨厌|反感|避免|拒绝|无需|而是|但是|不过|然而|改成|换成|或者|还是|分别|"
    r"你觉得|据我|复述|实现|开发|设计一个|修复|安装|下载|示范|游戏|与人|和人|别人|"
    r"\b(?:no|not|never|avoid|hate|dislike|but|or)\b"
)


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


_lock = Lock()
_encoder = None


def _rank(text):
    global _encoder
    try:
        with _lock:
            if _encoder is None:
                _encoder = _Encoder()
            return _encoder.rank(text)
    except Exception:
        raise RuntimeError("本机语义模型不可用") from None


def infer(prompt: str) -> list[dict]:
    """Return at most one canonical suggestion. No prompt or vector is saved."""
    if not detect.safe_prompt(prompt) or len(prompt) > 120:
        return []
    text = unicodedata.normalize("NFKC", prompt).casefold().strip()
    if _AMBIGUOUS.search(text) or not any(re.search(p, text) for p in _CONTEXT.values()):
        return []
    (label, best), (_, runner_up), *_ = _rank(text.replace(",", "，"))
    margin = best - runner_up
    if label is None or best < 0.73 or margin < 0.045:
        return []
    topic, stance = label
    if not re.search(_CONTEXT[topic], text) or label in _GUARDS and not re.search(_GUARDS[label], text):
        return []
    # Confidence points are a bounded heuristic for the observation queue.
    score = 60 + min(22, round((best - 0.73) * 65 + (margin - 0.045) * 45))
    return [{
        "topic": topic, "stance": stance, "scope": detect.infer_scope(prompt),
        "text": detect.TEMPLATES[label], "score": score,
        "reason": "本地语义模型识别到相近表达，需进一步观察", "explicit": False,
    }]
