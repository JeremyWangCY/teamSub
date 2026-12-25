# -*- coding: utf-8 -*-
"""
TeamSub 翻译子系统
===================
职责边界（与 UI 完全解耦）：
  1. 语言判定与目标语言决策      detect_lang / decide_target
  2. 服务端 token 用量与缓存命中统计
  3. 引擎适配（OpenAI 兼容 / DeepL / Azure）  Provider 家族
  4. 批处理调度 + 重试 + 降级     TranslationService

调用方只需：svc.submit(rec_id, text) → 结果通过 on_result 回调返回。
"""
from __future__ import annotations

import difflib
import hashlib
import http.client
import json
import os
import queue
import random
import re
import socket
import ssl
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path

def _data_home() -> Path:
    """配置放哪：冻结成 exe 时跟 exe 走，源码运行时跟脚本走。

    单文件 exe 的 ``__file__`` 在临时解压目录里（退出即删），照它存配置等于
    每次启动都恢复默认设置。
    """
    import sys
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


APP_DIR = _data_home()
DATA_DIR = Path(os.environ.get("TEAMSUB_DATA_DIR", APP_DIR))
CONFIG_PATH = DATA_DIR / "appconfig.json"


def _config_path() -> Path:
    if CONFIG_PATH == DATA_DIR / "appconfig.json" and os.environ.get("TEAMSUB_DATA_DIR"):
        return Path(os.environ["TEAMSUB_DATA_DIR"]) / "appconfig.json"
    return CONFIG_PATH

# ---------------------------------------------------------------------------
# 凭据保护
# ---------------------------------------------------------------------------
# 配置文件是明文 JSON，API Key 原样写进去就等于把账号借给任何能读到它的程序
# （同步盘、自动备份、误发的日志都算）。用 Windows DPAPI 加密：密钥与当前
# 登录用户绑定，换用户/换机器解不开，正好符合「这份配置只属于这台机器」。
SECRET_FIELDS = ("api_key", "fallback_api_key")
_DPAPI_PREFIX = "dpapi:"


def _protect(text: str) -> str:
    """加密一个密钥字段；环境不支持时原样返回（宁可可用，不要丢配置）。"""
    try:
        import base64
        import win32crypt
        blob = win32crypt.CryptProtectData(
            text.encode("utf-8"), "TeamSub", None, None, None, 0)
        return _DPAPI_PREFIX + base64.b64encode(blob).decode("ascii")
    except Exception:
        return text


def _unprotect(text):
    """解密；旧配置里的明文（没有前缀）原样返回，下次保存自动转为密文。"""
    if not isinstance(text, str) or not text.startswith(_DPAPI_PREFIX):
        return text
    try:
        import base64
        import win32crypt
        blob = base64.b64decode(text[len(_DPAPI_PREFIX):])
        _, data = win32crypt.CryptUnprotectData(blob, None, None, None, 0)
        return data.decode("utf-8")
    except Exception:
        # 换了用户或换了机器：解不开就当没填，让用户重新输入，不要带着空密钥
        # 去请求接口然后报一堆看不懂的 401。
        return ""


# ---------------------------------------------------------------- 语境主题
# 主题 = 领域提示 + 领域术语表。固定内容置于系统提示词中。
TOPICS = {
    "general": {
        "name": "通用会议",
        "brief": "通用商务/技术会议，可能多语混说，口语化，有重复和口头语。",
        "glossary": "",
    },
    "auto_styling": {
        "name": "汽车造型与内饰",
        # 主题说明只写「模型看不出来的东西」：这是什么会、什么行业习惯。
        # 具体译名放到 glossary —— 两处都写会互相打架，也白花 token。
        "brief": (
            "汽车造型设计与内外饰工程评审（主机厂与供应商对接场景）。"
            "常见对象：车身覆盖件与内外饰零件、曲面质量、间隙/面差、模具可行性、总布置。"
            "译名遵循中国主机厂工程口语习惯。"
        ),
        "glossary": (
            "class-A surface=A 面\n"
            "door trim=门板\n"
            "instrument panel=仪表板\n"
            "console=副仪表板\n"
            "headliner=顶棚\n"
            "gap=间隙\n"
            "flush=面差\n"
            "draft angle=拔模角\n"
            "datum=基准\n"
            "section=断面\n"
            "grain=皮纹\n"
            "clip=卡扣"
        ),
    },
    "mechanical": {
        "name": "机械与制造",
        "brief": "机械设计、制造工艺、模具、装配与质量。术语按机械行业通用译法。",
        "glossary": "fixture=夹具\njig=工装\nmachining=机加工\nassembly=装配",
    },
    "it_software": {
        "name": "软件与 IT",
        "brief": "软件开发、架构、运维。技术名词（API、deploy、merge、commit）保留英文不译。",
        "glossary": "deploy=部署\nmerge=合并\nrollback=回滚",
    },
    "finance": {
        "name": "财务与商务",
        "brief": "财务、成本、采购与商务谈判。数字、币种、比例必须精确，不得口语化改写。",
        "glossary": "EBITDA=息税折旧摊销前利润\ncapex=资本性支出",
    },
    "legal": {
        "name": "法律与合同",
        "brief": "合同条款、合规与法务沟通。用词严谨，保留条款编号与主体全称。",
        "glossary": "",
    },
    "medical": {
        "name": "医疗与器械",
        "brief": "临床、医疗器械与注册事务。术语按医学通用译法，剂量与单位不得改写。",
        "glossary": "",
    },
}


def all_topics(cfg=None) -> dict:
    """可用主题 = 预设 ∪ 自定义 − 已删除；同名 key 时自定义覆盖预设（即预设也可改）。"""
    out = {k: dict(v) for k, v in TOPICS.items()}
    for k in (getattr(cfg, "topics_hidden", None) or []):
        out.pop(k, None)                    # 用户删掉的内置主题不再出现
    custom = getattr(cfg, "topics_custom", None) or {}
    for k, v in custom.items():
        base = dict(out.get(k, {"name": k, "brief": "", "glossary": ""}))
        for kk, vv in (v or {}).items():
            if vv is not None:
                base[kk] = vv
        base["custom"] = True
        out[k] = base
    return out


def format_topic_export(topic: dict) -> dict:
    """把单个主题整理为便于发给 AI 仿写或跨机分享的 JSON 结构。"""
    glossary_raw = (topic.get("glossary") or "").strip()
    glossary_list = [line.strip() for line in glossary_raw.splitlines() if line.strip()]
    return {
        "name": (topic.get("name") or "未命名主题").strip(),
        "brief": (topic.get("brief") or "").strip(),
        "glossary": glossary_list,
    }


def _normalize_glossary(value) -> str:
    """兼容字符串（换行分隔）、字符串列表（['a=b']）或字典（{'a': 'b'}）三种 AI 常见输出格式。"""
    lines = []
    if isinstance(value, str):
        raw_lines = value.splitlines()
    elif isinstance(value, list):
        raw_lines = [str(item) for item in value if item is not None]
    elif isinstance(value, dict):
        raw_lines = [f"{k}={v}" for k, v in value.items()]
    else:
        raise ValueError("glossary 格式无效，应为字符串、列表或键值对字典")
    for line in raw_lines:
        s = line.strip()
        if not s:
            continue
        if "=" not in s and "：" in s:
            s = s.replace("：", "=", 1)
        elif "=" not in s and ":" in s:
            s = s.replace(":", "=", 1)
        if "=" not in s or not all(part.strip() for part in s.split("=", 1)):
            raise ValueError(f"译名对照「{s[:40]}」格式无效，请按「原文=译文」填写")
        k, v = s.split("=", 1)
        lines.append(f"{k.strip()}={v.strip()}")
    return "\n".join(lines)


def parse_topics_import(raw_text: str) -> list[dict]:
    """解析导入的 JSON 文本（支持含 ```json 代码块），返回 [{'name', 'brief', 'glossary'}]。

    支持三种常见顶层结构：
      1. 单个主题对象：{"name": "...", "brief": "...", "glossary": "..." / [...]}
      2. 主题数组：[{"name": "...", ...}, ...]
      3. 包含 topics 字段或键值映射的对象：{"topics": [...]} 或 {"key1": {"name": ...}}
    """
    text = (raw_text or "").strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.M).strip()
    if not text:
        raise ValueError("文件内容为空")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 格式无法解析（第 {exc.lineno} 行）：{exc.msg}") from None

    items = []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        if "name" in data or "brief" in data or "glossary" in data:
            items = [data]
        elif isinstance(data.get("topics"), list):
            items = data["topics"]
        elif isinstance(data.get("topics"), dict):
            items = [{"name": k, **v} if isinstance(v, dict) else v
                     for k, v in data["topics"].items()]
        else:
            items = [{"name": k, **v} if isinstance(v, dict) else v
                     for k, v in data.items()]
    else:
        raise ValueError("JSON 顶层必须是对象或数组")

    parsed = []
    for idx, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f"第 {idx} 项不是有效的主题对象")
        name = str(item.get("name") or item.get("title") or "").strip()
        brief = str(item.get("brief") or item.get("description") or item.get("prompt") or "").strip()
        glossary = _normalize_glossary(item.get("glossary") or item.get("terms") or "")
        if not name:
            if not brief and not glossary:
                continue
            name = f"导入主题 {idx}"
        parsed.append({"name": name[:40], "brief": brief, "glossary": glossary})
    if not parsed:
        raise ValueError("未在文件中找到有效的主题（需包含 name、brief 或 glossary）")
    return parsed


# 短于此长度的文本不带上下文，减少简短口头语的输入开销。
DEFAULT_CTX_MIN_LEN = 12


# ---------------------------------------------------------------- 语言判定
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
LATIN_RE = re.compile(r"[A-Za-z]{2,}")
ZW_RE = re.compile(r"[\u200b-\u200f\u2060\ufeff]")
PUNCT = str.maketrans({"：": ":", "，": ",", "。": ".", "；": ";", "？": "?", "！": "!",
                       "（": "(", "）": ")", "、": ",", "　": " "})


def normalize_text(text: str) -> str:
    """文本归一化：不改变语义，只消除无意义的表层差异。"""
    t = unicodedata.normalize("NFKC", text or "")
    t = ZW_RE.sub("", t).translate(PUNCT)
    t = re.sub(r"\s+", " ", t).strip()
    return t


# 支持的语言：代码 → 中文名、本族语名、各引擎代码、目标语风格。
# 风格一句话写给模型看，只写「译成这种语言时该用什么口吻」，不写语言常识。
LANGS = {
    "zh": dict(english="Chinese", name="中文", native="简体中文", deepl="ZH-HANS", azure="zh-Hans",
               style="简体中文，中国大陆通行说法。"),
    "en": dict(english="English", name="英语", native="English", deepl="EN-US", azure="en",
               style="Natural spoken English."),
    "ja": dict(english="Japanese", name="日语", native="日本語", deepl="JA", azure="ja",
               style="自然な話し言葉、です・ます調。"),
    "ko": dict(english="Korean", name="韩语", native="한국어", deepl="KO", azure="ko",
               style="자연스러운 구어체 존댓말(해요체)."),
    "fr": dict(english="French", name="法语", native="Français", deepl="FR", azure="fr",
               style="Français parlé naturel, vouvoiement."),
    "de": dict(english="German", name="德语", native="Deutsch", deepl="DE", azure="de",
               style="Natürliches gesprochenes Deutsch, Sie-Form."),
    "es": dict(english="Spanish", name="西班牙语", native="Español", deepl="ES", azure="es",
               style="Español neutro y natural."),
    "pt": dict(english="Portuguese", name="葡萄牙语", native="Português", deepl="PT-BR", azure="pt",
               style="Português do Brasil, natural."),
    "ru": dict(english="Russian", name="俄语", native="Русский", deepl="RU", azure="ru",
               style="Естественный разговорный русский."),
    "it": dict(english="Italian", name="意大利语", native="Italiano", deepl="IT", azure="it",
               style="Italiano parlato naturale."),
    "ar": dict(english="Arabic", name="阿拉伯语", native="العربية", deepl="AR", azure="ar",
               style="العربية الفصحى المبسطة."),
    "th": dict(english="Thai", name="泰语", native="ไทย", deepl="TH", azure="th",
               style="ภาษาไทยที่เป็นธรรมชาติและสุภาพ"),
    "vi": dict(english="Vietnamese", name="越南语", native="Tiếng Việt", deepl="VI", azure="vi",
               style="Tiếng Việt tự nhiên, lịch sự."),
}
LANG_NAME = {code: v["name"] for code, v in LANGS.items()}
# 语言选择器：右侧淡色显示本族语名；英文名和代码只用来搜
LANG_HINT = {code: v["native"] for code, v in LANGS.items()}
LANG_KEYS = {code: f'{v["english"]} {code}' for code, v in LANGS.items()}
LATIN_LANGS = ("en", "fr", "de", "es", "pt", "it", "vi")

KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
HANGUL_RE = re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]")
THAI_RE = re.compile(r"[\u0e00-\u0e7f]")
ARABIC_RE = re.compile(r"[\u0600-\u06ff\u0750-\u077f]{2,}")
CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]{2,}")
LATIN_WORD_RE = re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff']{2,}")
VI_RE = re.compile(r"[ăđơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]", re.I)
# 拉丁字母语言靠高频虚词 + 特征字母区分；只求「会议口语里够用」，不做通用语种识别
STOPWORDS = {
    "en": set("the and is are to of you we it that this what have will can not do for with "
              "on be i so just yeah okay".split()),
    "fr": set("le la les des est et je nous vous pas une un que qui pour dans sur ce c'est "
              "avec il elle on mais oui".split()),
    "de": set("der die das und ist nicht ich wir sie ein eine zu mit auf es den dem auch "
              "wie aber ja noch".split()),
    "es": set("el la los las es y que de no por para con una un del lo se está pero como "
              "sí muy".split()),
    "pt": set("o a os as é e que não de do da para com um uma por em você isso mas "
              "sim muito".split()),
    "it": set("il lo la gli è e che non di per con un una del della sono questo ma ci "
              "sì molto".split()),
}
ACCENTS = {"es": "ñ¿¡", "pt": "ãõ", "de": "ßäöü", "fr": "œêâîûùëç", "it": "ìò"}


def _latin_lang(text: str, prefer=()) -> str:
    """拉丁字母句子是哪种语言。证据不足时按 prefer（当前互译的语言）兜底。"""
    if len(VI_RE.findall(text)) >= 2:
        return "vi"
    words = [w.lower() for w in LATIN_WORD_RE.findall(text)] + \
            [w.lower() for w in re.findall(r"\b[aeoyiàáéèòóíúç]\b", text, re.I)]
    low = text.lower()
    score = {code: sum(w in stop for w in words) for code, stop in STOPWORDS.items()}
    for code, chars in ACCENTS.items():
        score[code] += 2 * sum(low.count(ch) for ch in chars)
    best = max(score.values())
    latin_prefer = [c for c in prefer if c in LATIN_LANGS]
    if best == 0:
        return latin_prefer[0] if latin_prefer else "en"
    top = [code for code, value in score.items() if value == best]
    for code in latin_prefer:               # 并列时偏向本场互译的那种语言
        if code in top:
            return code
    return "en" if "en" in top else top[0]


def detect_lang(text: str, prefer=()) -> str:
    """文字级语言判定：零成本、零延迟、结果稳定。

    先按文字系统分：假名 → 日语，谚文 → 韩语，泰文、阿拉伯文、西里尔文各自
    对应，只有汉字 → 中文；拉丁字母再用虚词与特征字母区分（见 _latin_lang）。

    混说时以非拉丁文字的字数与拉丁词数加权占比判定：一个英文词的信息量约
    等于 1.6 个汉字，因此分母用 lat*1.6 归一。阈值 0.25 偏向非拉丁语言——
    「带英文术语的中文句子」远比「带中文词的英文句子」常见。
    prefer 是当前互译的两种语言，只用来给证据不足的拉丁句子兜底。
    """
    t = ZW_RE.sub("", text or "")
    han = len(CJK_RE.findall(t))
    kana = len(KANA_RE.findall(t))
    scores = {
        "ja": kana + han if kana else 0,
        "zh": han if not kana else 0,
        "ko": len(HANGUL_RE.findall(t)),
        "th": len(THAI_RE.findall(t)) / 2.5,     # 泰文不分词，约 2.5 个字符一个词
        "ar": len(ARABIC_RE.findall(t)) * 1.6,
        "ru": len(CYRILLIC_RE.findall(t)) * 1.6,
    }
    other, weight = max(scores.items(), key=lambda kv: kv[1])
    lat = len(LATIN_WORD_RE.findall(t))
    if weight == 0:
        return _latin_lang(t, prefer) if lat else (next(iter(prefer), "en"))
    if lat == 0 or weight / (weight + lat * 1.6) >= 0.25:
        return other
    return _latin_lang(t, prefer)


def decide_target(src: str, mode: str, pair=("zh", "en")):
    """返回目标语言；None 表示无需翻译（已经是目标语言）。

    mode 为 auto 时在 pair 两种语言间互译：A 说的译成 B，B 说的译成 A，
    第三种语言（会上偶尔冒出来的）译成 A——A 是用户自己的语言。
    mode 为语言代码时，一律译成该语言。
    """
    if mode in LANGS:
        return None if src == mode else mode
    a, b = pair
    if a == b:
        return None if src == a else a
    if src == a:
        return b
    return a


def direction_label(mode: str, pair=("zh", "en")) -> str:
    if mode in LANGS:
        return "全部译成" + LANG_NAME[mode]
    return f"{LANG_NAME.get(pair[0], pair[0])} ⇄ {LANG_NAME.get(pair[1], pair[1])}"


# ---------------------------------------------------------------- 译文质检
NUM_RE = re.compile(r"[+\-−]?\d[\d,，.]*")
UNIT_ALIASES = {
    'mm': 'mm', 'millimeter': 'mm', 'millimeters': 'mm', '毫米': 'mm',
    'cm': 'cm', 'centimeter': 'cm', 'centimeters': 'cm', '厘米': 'cm',
    'm': 'm', 'meter': 'm', 'meters': 'm', '米': 'm',
    'km': 'km', 'kilometer': 'km', 'kilometers': 'km', '千米': 'km', '公里': 'km',
    'inch': 'in', 'inches': 'in', 'in': 'in', '英寸': 'in',
    'foot': 'ft', 'feet': 'ft', 'ft': 'ft', '英尺': 'ft',
    'kg': 'kg', 'kilogram': 'kg', 'kilograms': 'kg', '千克': 'kg', '公斤': 'kg',
    'g': 'g', 'gram': 'g', 'grams': 'g', '克': 'g',
    'degree': 'deg', 'degrees': 'deg', '°': 'deg', '度': 'deg',
    '%': '%', '％': '%',
}
UNIT_RE = re.compile('|'.join(re.escape(u) + (r'(?![a-z])' if u.isascii() and u.isalpha() else '')
                              for u in sorted(UNIT_ALIASES, key=len, reverse=True)), re.I)


def extract_numbers(text: str) -> set:
    """抽取文本中的数字，归一化千分位与句末点。"""
    out = set()
    for m in NUM_RE.finditer(text or ""):
        raw = m.group().replace(",", "").replace("，", "").replace('−', '-').lstrip('+').rstrip(".")
        if raw.endswith("."):
            raw = raw[:-1]
        if raw and any(c.isdigit() for c in raw):
            out.add(raw)
    return out


def extract_quantities(text):
    """Recognize explicit numeric units, preserving signs and unit scale."""
    quantities = set()
    for number in NUM_RE.finditer(text or ''):
        suffix = (text or '')[number.end():].lstrip()
        unit = UNIT_RE.match(suffix)
        if unit:
            value = next(iter(extract_numbers(number.group())), '')
            quantities.add((value, UNIT_ALIASES[unit.group().lower()]))
    return quantities


def all_glossary_pairs(cfg) -> list:
    """用户术语表 + 当前主题自带术语表，合并为 [(原文, 译文)]。"""
    pairs = []
    for src in (getattr(cfg, "glossary", "") or "",
                (all_topics(cfg).get(getattr(cfg, "topic", ""), {}) or {}).get("glossary", "")):
        for line in (src or "").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip()
                if k and v:
                    pairs.append((k, v))
    return pairs


def qa_check(source: str, translation: str, cfg, src: str, tgt: str) -> list:
    """返回问题列表 [{type, detail}]。只报可机检的硬问题，不评判文风或术语叫法。"""
    issues = []
    tr = (translation or "").strip()
    if not tr:
        return [{"type": "empty", "detail": "译文为空"}]

    # 1) 数字与单位一致性：原文里的数字与量值必须原样出现在译文里
    sn, tn = extract_numbers(source), extract_numbers(tr)
    missing = sorted(sn - tn)
    if missing:
        issues.append({"type": "number", "detail": "数字未保留：" + "、".join(missing[:5])})
    missing_units = extract_quantities(source) - extract_quantities(tr)
    if missing_units:
        issues.append({"type": "unit", "detail": "数值或单位未保留：" +
                       "、".join(f"{value} {unit}" for value, unit in sorted(missing_units)[:5])})

    # 2) 疑似未翻译：译文与原文高度一致
    if src != tgt and normalize_text(source).lower() == normalize_text(tr).lower():
        issues.append({"type": "untranslated", "detail": "疑似未翻译"})

    # 3) 长度异常：过短像漏译，过长像模型加了解释
    ls, lt = len(source or ""), len(tr)
    if ls >= 8 and lt < max(2, ls * 0.2):
        issues.append({"type": "short", "detail": f"译文过短（{lt}/{ls}）"})
    if ls >= 8 and lt > ls * 4 + 30:
        issues.append({"type": "long", "detail": f"译文过长（{lt}/{ls}）"})

    return issues


def is_translatable(text: str) -> bool:
    """过滤无信息量的片段，避免浪费调用：纯符号/纯数字/过短。"""
    t = normalize_text(text)
    if len(t) < 2:
        return False
    if not re.search(r"[^\W\d_]", t):        # 至少有一个文字（任意语种）
        return False
    return True


SENT_END = re.compile(r"[.?!。？！…]\s*$")


# ---------------------------------------------------------------- 思考强度
# 各家表达「想多深」的字段名并不统一，因此这里按「最标准 → 最兼容」排成一列
# 候选；请求时逐个试，被上游拒绝就换下一个，命中的那个记进配置不再重复试。
REASONING_LEVELS = ("auto", "off", "low", "medium", "high")
REASONING_LABELS = {"自动": "auto", "关": "off", "低": "low", "中": "medium", "高": "high"}
REASONING_TITLES = {value: key for key, value in REASONING_LABELS.items()}
# 判定「上游不接受这个参数」的错误特征；命中才降级重试，其余错误照旧上抛
_REJECT_HINTS = ("reasoning_effort", "reasoning", "thinking", "unknown", "unsupported",
                 "not support", "unrecognized", "invalid_request", "extra fields",
                 "additional properties", "not allowed")


# 国内主流 OpenAI 兼容网关（硅基流动、阿里云百炼、智谱、火山方舟等）使用 enable_thinking
# 且常会静默忽略不认识的 reasoning_effort；命中时优先发送 enable_thinking，避免关不掉思考。
_ENABLE_THINKING_HOSTS = (
    "siliconflow.", "dashscope.", "aliyuncs.com", "bigmodel.cn",
    "volces.com", "volcengine.com", "modelscope.", "infini-ai.com",
)


def _prefer_enable_thinking(base_url: str = "", model: str = "") -> bool:
    host = (urllib.parse.urlparse(base_url or "").hostname or "").lower()
    if any(h in host for h in _ENABLE_THINKING_HOSTS):
        return True
    return False


def reasoning_candidates(level: str, base_url: str = "", model: str = ""):
    """把档位翻译成候选请求字段：[(字段名, {payload 片段})]，无候选表示不改请求。"""
    level = (level or "off").lower()
    if level not in ("off", "low", "medium", "high"):
        return []
    enabled = level != "off"
    effort = "minimal" if level == "off" else level
    budget = {"off": 0, "low": 1024, "medium": 2048, "high": 4096}.get(level, 2048)
    out = [("reasoning_effort", {"reasoning_effort": effort})]
    if enabled:
        out.append(("thinking", {"thinking": {"type": "enabled"}}))
        out.append(("thinking_budget", {"thinking": {"type": "enabled", "budget_tokens": budget}}))
    else:
        out.append(("thinking", {"thinking": {"type": "disabled"}}))
    out.append(("enable_thinking", {"enable_thinking": enabled}))
    out.append(("chat_template_kwargs", {"chat_template_kwargs": {"enable_thinking": enabled}}))
    if _prefer_enable_thinking(base_url, model):
        out.sort(key=lambda item: 0 if item[0] == "enable_thinking" else 1)
    return out


def rejected_by_param(error: BaseException, field: str) -> bool:
    """上游是否因为「不认识这个字段」而拒绝；用于决定要不要换下一个候选。"""
    text = str(error or "").lower()
    if not text.startswith("http 400") and not text.startswith("http 422"):
        return False
    return any(hint in text for hint in _REJECT_HINTS) or field.lower() in text


def is_sentence_end(text: str) -> bool:
    """句末判定：ASR 已给出终止标点，说明这句话在语法上闭合。

    作为"提前翻译"的信号——有标点且短时间无改写即可提交，
    不必等满 settle_ms；ASR 常吞标点，所以它只是加速通道，不是必要条件。
    """
    t = (text or "").strip()
    return bool(t) and bool(SENT_END.search(t))


def take_context(context, n: int, max_chars: int = 0) -> tuple:
    """取最近 n 句上文（旧→新）；总字符超限时只保留更近的几句。

    句数是个粗粒度旋钮：口语字幕一句 40–80 字，10 句 ≈ 600 字；
    遇到长句连发时按字符收敛，避免提示词被上文撑大拖慢响应。
    """
    if not context or n <= 0:
        return ()
    picked, used = [], 0
    for s in reversed(list(context)[-n:]):
        ln = len(s or "")
        if picked and max_chars and used + ln > max_chars:
            break
        picked.append(s)
        used += ln
    picked.reverse()
    return tuple(picked)


# ---------------------------------------------------------------- 配置
@dataclass
class Config:
    enabled: bool = False                   # 翻译总开关（设置页「翻译」）：
                                            # 关闭时仅记录原文，其余设置照常保存使用
    engine: str = "openai"                  # openai | deepl | azure
    base_url: str = "https://api.deepseek.com/v1"
    model: str = "deepseek-chat"
    api_key: str = ""
    azure_region: str = ""
    mode: str = "auto"                      # auto（lang_a ⇄ lang_b 互译）| 语言代码（全部译成该语言）
    lang_a: str = "zh"                      # 互译的我方语言；第三种语言也译成它
    lang_b: str = "en"                      # 互译的对方语言
    reasoning: str = "off"                  # 思考强度：auto | off | low | medium | high（默认关，降延迟）
    reasoning_field: str = ""               # 上游实际接受的字段名（探测后记住）
    reading_size: int = 12
    reading_density: str = "comfort"
    theme: str = "light"                   # light | dark（界面外观）
    float_bar: bool = False                 # 悬浮字幕窗开启
    float_on_min: bool = False              # 主窗口最小化时自动切悬浮窗
    float_prev: int = 1                     # 旧配置字段：悬浮窗现在固定滚动保留最近 40 条
    float_w: int = 460                      # 悬浮条宽度（可拖拽，记住上次尺寸）
    float_h: int = 0                        # 悬浮条高度；0 = 按内容自适应
    float_src_size: int = 10                # 悬浮窗原文字号（pt）
    float_tr_size: int = 11                 # 悬浮窗译文字号（pt）
    meeting_mode: str = "teams"             # 会议模式 key（见 modes.py）
    # ---- 语境与触发 ----
    topic: str = "general"                  # 当前主题 key
    topic_custom: str = ""                  # 临时补充说明，拼在主题 brief 之后
    topics_custom: dict = field(default_factory=dict)   # 用户自定义/覆盖的主题
    topics_hidden: list = field(default_factory=list)   # 已删除的内置主题 key（可恢复）
    context_n: int = 4                      # 附带的上文句数（4 句足够实时消歧，减 Prefill 耗时）
    ctx_min_len: int = DEFAULT_CTX_MIN_LEN  # 短于此长度不带上文
    ctx_max_chars: int = 360                # 上文总字符上限（长句时按此收敛）
    sentence_end_grace_ms: int = 450        # 句末标点 + 该时长无变化 → 立即翻译（保留原版稳妥防误切）
    supersede_grace_ms: int = 250           # 已被新句顶掉 → 该时长后立即翻译
    settle_ms: int = 1200                   # 兜底：无标点且未被顶掉时的等待上限
    merge_gap_ms: int = 1500                # 碎句合并窗口：同人 + 上一条未收句，超过则不折（0 = 关闭）
    concurrency: int = 5                    # 并发在途请求数（吞吐 ≈ 并发/单请求耗时）
    backlog_max: int = 12                   # 启动时最多自动补译多少条历史字幕
    batch_size: int = 3                     # 单请求最多合并几条
    batch_chars: int = 2400                 # 单请求最多字符数
    batch_window_ms: int = 120              # 合并窗口（温和提速）
    min_interval_ms: int = 60               # 两次 API 调用最小间隔（限速）
    timeout_s: int = 15
    max_retry: int = 2
    glossary: str = ""                      # 术语表，每行 "原文=译文"
    glossary_mode: str = "off"              # 兼容旧配置：on 扩大术语质检范围；不控制提示词注入
    fallback_engine: str = ""               # 备用引擎
    fallback_base_url: str = ""
    fallback_model: str = ""
    fallback_api_key: str = ""
    engine_profiles: dict = field(default_factory=dict)
    active_engine_profile: str = ""
    export_preferences: dict = field(default_factory=dict)
    export_dir: str = ""                                    # 默认导出文件夹（空串 = 使用系统默认）
    projects: list = field(default_factory=list)            # 历史会议项目文件夹列表
    active_project: str = ""                                # 实时会议当前选中的项目（空串 = 未分组）

    @classmethod
    def load(cls) -> "Config":
        path = _config_path()
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                known = {f for f in cls.__dataclass_fields__}
                clean = {}
                for k, v in data.items():
                    if k not in known:
                        continue
                    if k == "engine_profiles":
                        clean[k] = {
                            name: {**profile, "api_key": _unprotect(profile.get("api_key", ""))}
                            for name, profile in v.items()
                            if isinstance(name, str) and isinstance(profile, dict)
                        } if isinstance(v, dict) else {}
                    else:
                        clean[k] = _unprotect(v) if k in SECRET_FIELDS else v
                return cls(**clean)
            except Exception:
                pass
        return cls()

    def save(self) -> None:
        path = _config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = asdict(self)
        # 密钥落盘前加密：配置文件是可读的 JSON，明文密钥等于把账号借给任何
        # 能读到这个文件的程序（同步盘、备份、误发的日志都算）。
        for key in SECRET_FIELDS:
            if data.get(key):
                data[key] = _protect(data[key])
        for profile in data["engine_profiles"].values():
            if isinstance(profile, dict) and profile.get("api_key"):
                profile["api_key"] = _protect(profile["api_key"])
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def topic_instruction(self) -> str:
        """只给领域语境，不塞术语表——术语交给模型按主题常识处理更自然。

        兜底链：当前主题 → general → 任意可用主题 → 空。
        用户可能删掉 general 甚至全部内置主题，此处不能 KeyError。
        """
        topics = all_topics(self)
        t = topics.get(self.topic) or topics.get("general")
        if t is None and topics:
            t = next(iter(topics.values()))
        s = (t or {}).get("brief") or ""
        if self.topic_custom.strip():
            s += "\n补充要求：" + self.topic_custom.strip()
        return s

    def glossary_pairs(self) -> list:
        """术语对照 = 主题自带术语（用户可在主题页里编辑）。

        历史上这里还并过一份「全局术语表」，靠 glossary_mode 开关控制是否
        当硬约束。后来发现两处都写同一个词时无法仲裁，且全局表容易和主题
        说明互相矛盾，于是把术语收归主题所有：换主题就是换整套译名。
        配置里的 glossary 字段仍被读取（旧配置不至于失效），但界面不再写它。
        """
        pairs = []
        for src in (getattr(self, "glossary", "") or "",
                    (all_topics(self).get(self.topic, {}) or {}).get("glossary", "")):
            for line in (src or "").splitlines():
                if "=" in line:
                    k, v = line.split("=", 1)
                    k, v = k.strip(), v.strip()
                    if k and v:
                        pairs.append((k, v))
        return pairs

    def strict_terms(self) -> list:
        """质检硬查用的术语：默认只查**用户自己写的**那部分。

        为什么不是全部：预设主题里的术语是建议，不是验收标准。实测把
        trim=内饰件 当硬约束时，模型正确译成「门板」反而被判「术语未遵循」
        —— 术语表自己成了错误来源。
        而用户亲手敲下的译名就是他想要的叫法，值得查。

        glossary_mode 显式设成 on 时仍然全查（旧配置/脚本的用法）。
        """
        if getattr(self, "glossary_mode", "off") == "on":
            return self.glossary_pairs()
        own = ((getattr(self, "topics_custom", None) or {})
               .get(self.topic) or {}).get("glossary") or ""
        pairs = []
        for line in own.splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip()
                if k and v:
                    pairs.append((k, v))
        return pairs

    def topic_version(self) -> str:
        t = all_topics(self).get(self.topic, {})
        raw = "|".join([self.topic, t.get("brief", "") or "", t.get("glossary", "") or "",
                        self.topic_custom.strip()])
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:8]

    def pair(self) -> tuple:
        a = self.lang_a if self.lang_a in LANGS else "zh"
        b = self.lang_b if self.lang_b in LANGS else "en"
        return a, b

    def direction(self) -> str:
        return direction_label(self.mode, self.pair())

    def engine_id(self) -> str:
        return f"{self.engine}:{self.model or self.base_url}"

    def context_enabled(self, text: str) -> bool:
        return self.context_n > 0 and len(normalize_text(text)) >= self.ctx_min_len



# ---------------------------------------------------------------- 服务端用量
TOKEN_FIELDS = ("input_tokens", "output_tokens", "cache_hit_tokens", "cache_miss_tokens")


def parse_token_usage(usage):
    """Normalize reported counters; derive a missing cache split only from reported input."""
    usage = usage if isinstance(usage, dict) else {}
    def count(value):
        return value if type(value) is int and value >= 0 else None
    prompt = count(usage.get("prompt_tokens"))
    output = count(usage.get("completion_tokens"))
    details = usage.get("prompt_tokens_details")
    details = details if isinstance(details, dict) else {}
    hit = count(usage.get("prompt_cache_hit_tokens"))
    if hit is None:
        hit = count(details.get("cached_tokens"))
    miss = count(usage.get("prompt_cache_miss_tokens"))
    if prompt is not None:
        if ((hit is not None and hit > prompt) or (miss is not None and miss > prompt)
                or (hit is not None and miss is not None and hit + miss != prompt)):
            hit = miss = None
        elif hit is not None and miss is None:
            miss = prompt - hit
        elif miss is not None and hit is None:
            hit = prompt - miss
    return dict(input_tokens=prompt, output_tokens=output,
                cache_hit_tokens=hit, cache_miss_tokens=miss)


def request_key(cfg, text, src, tgt, context):
    """Identity for concurrent requests only; completed translations are never reused."""
    parts = [cfg.engine_id(), cfg.base_url, src, tgt, cfg.topic_instruction(),
             cfg.glossary_pairs(), text, context]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- 异常
class TransientError(Exception):
    pass


class PermanentError(Exception):
    pass


# ---------------------------------------------------------------- 持久连接池
# urllib.request.urlopen 每次请求都会重建 DNS + TCP + TLS 握手（单次多花 150-400ms）。
# 这里用标准库 http.client 按 (scheme, host, port) 池化复用 Keep-Alive 连接，零额外依赖；
# 若系统配置了需要代理的目标地址，自动回退到 urllib.request.urlopen 保证代理兼容。
_SSL_CONTEXT = ssl.create_default_context()


class _HTTPConnectionPool:
    """线程安全的轻量级 HTTP/HTTPS Keep-Alive 连接池。"""

    def __init__(self, max_per_host: int = 8, idle_ttl: float = 55.0):
        self._max = max_per_host
        self._ttl = idle_ttl
        self._lock = threading.Lock()
        self._pools: dict[tuple, list[tuple[http.client.HTTPConnection, float]]] = {}

    def _acquire(self, key, timeout):
        now = time.monotonic()
        with self._lock:
            bucket = self._pools.get(key)
            while bucket:
                conn, ts = bucket.pop()
                if now - ts <= self._ttl and conn.sock is not None:
                    conn.timeout = timeout
                    try:
                        conn.sock.settimeout(timeout)
                    except Exception:
                        pass
                    return conn, True
                try:
                    conn.close()
                except Exception:
                    pass
        return self._new_conn(key, timeout), False

    @staticmethod
    def _new_conn(key, timeout):
        scheme, host, port = key
        if scheme == "https":
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=_SSL_CONTEXT)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        return conn

    def _release(self, key, conn):
        now = time.monotonic()
        with self._lock:
            bucket = self._pools.setdefault(key, [])
            if len(bucket) < self._max and conn.sock is not None:
                bucket.append((conn, now))
                return
        try:
            conn.close()
        except Exception:
            pass

    @staticmethod
    def _needs_proxy(scheme: str, host: str) -> bool:
        if (host or "").lower() in ("127.0.0.1", "localhost", "::1"):
            return False
        proxies = urllib.request.getproxies()
        if not proxies or not proxies.get(scheme):
            return False
        if urllib.request.proxy_bypass(host):
            return False
        return True

    def post_json(self, url: str, body: bytes, headers: dict, timeout: float):
        parsed = urllib.parse.urlsplit(url)
        scheme = (parsed.scheme or "").lower()
        host = parsed.hostname or ""
        if scheme not in ("http", "https") or not host or self._needs_proxy(scheme, host):
            return None  # 交由调用方回退 urllib
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        key = (scheme, host, port)
        req_headers = {
            "Content-Type": "application/json",
            "Connection": "keep-alive",
            "Content-Length": str(len(body)),
        }
        req_headers.update(headers)

        # 复用连接若恰好被对端空闲关闭，透明重连重试一次（仅当首次是复用连接时）
        for attempt in range(2):
            conn, reused = self._acquire(key, timeout)
            try:
                if conn.sock is None:
                    conn.connect()
                    try:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                conn.request("POST", path, body=body, headers=req_headers)
                resp = conn.getresponse()
                raw = resp.read()
                status = resp.status
                close_conn = (resp.getheader("Connection") or "").lower() == "close"
                if close_conn:
                    conn.close()
                else:
                    self._release(key, conn)
                return status, raw
            except (http.client.RemoteDisconnected, http.client.BadStatusLine,
                    http.client.CannotSendRequest, BrokenPipeError, ConnectionResetError):
                try:
                    conn.close()
                except Exception:
                    pass
                if reused and attempt == 0:
                    continue
                raise
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                raise

    def post_json_stream(self, url: str, body: bytes, headers: dict, timeout: float, on_line):
        """通过 Keep-Alive 连接发送流式 POST，逐行回调 SSE data 行；不支持时返回 None。"""
        parsed = urllib.parse.urlsplit(url)
        scheme = (parsed.scheme or "").lower()
        host = parsed.hostname or ""
        if scheme not in ("http", "https") or not host or self._needs_proxy(scheme, host):
            return None
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        key = (scheme, host, port)
        req_headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Connection": "keep-alive",
            "Content-Length": str(len(body)),
        }
        req_headers.update(headers)

        for attempt in range(2):
            conn, reused = self._acquire(key, timeout)
            try:
                if conn.sock is None:
                    conn.connect()
                    try:
                        conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except Exception:
                        pass
                conn.request("POST", path, body=body, headers=req_headers)
                resp = conn.getresponse()
                status = resp.status
                if not (200 <= status < 300):
                    raw = resp.read()
                    close_conn = (resp.getheader("Connection") or "").lower() == "close"
                    if close_conn:
                        conn.close()
                    else:
                        self._release(key, conn)
                    return status, raw
                while True:
                    raw_line = resp.readline()
                    if not raw_line:
                        break
                    on_line(raw_line.decode("utf-8", "replace"))
                close_conn = (resp.getheader("Connection") or "").lower() == "close"
                if close_conn:
                    conn.close()
                else:
                    self._release(key, conn)
                return status, b""
            except (http.client.RemoteDisconnected, http.client.BadStatusLine,
                    http.client.CannotSendRequest, BrokenPipeError, ConnectionResetError):
                try:
                    conn.close()
                except Exception:
                    pass
                if reused and attempt == 0:
                    continue
                raise
            except Exception:
                try:
                    conn.close()
                except Exception:
                    pass
                raise


_HTTP_POOL = _HTTPConnectionPool()

# 支持服务端 Prefix Caching 的网关：保留全量固定术语表以吃满 KV Cache 命中；
# 其余网关（如硅基流动等按次全额重算）仅注入本批次实际命中的术语，节省 75%+ 输入 token。
_PREFIX_CACHE_HOSTS = ("api.deepseek.com", "api.openai.com", "api.anthropic.com")


def _supports_prefix_cache(base_url: str) -> bool:
    host = (urllib.parse.urlparse(base_url or "").hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in _PREFIX_CACHE_HOSTS)


def _filter_glossary(pairs: list, texts: list[str], contexts=None) -> list:
    """仅保留在当前批次原文或上文中实际出现的术语，大幅缩减无缓存网关的输入 token。"""
    if not pairs:
        return []
    parts = [t or "" for t in texts]
    if contexts:
        for ctx in contexts:
            if ctx:
                parts.extend(c or "" for c in ctx)
    haystack = "\n".join(parts)
    if not haystack:
        return []
    hay_low = haystack.lower()
    matched = []
    for k, v in pairs:
        kl = k.lower()
        if kl.isascii() and len(kl) <= 5 and kl.replace("-", "").isalnum():
            # 短英文缩写（IP/DC/VA/LD/SP 等）做词边界匹配，避免误命中 ship/clip/said
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(kl)}(?![A-Za-z0-9])", hay_low):
                matched.append((k, v))
        elif kl in hay_low:
            matched.append((k, v))
    return matched


# 高频会议口语零延迟直译表（0.01ms、0 Token；仅在无自定义术语冲突且非强制重译时命中）
_FAST_PHRASES_EN_ZH = {
    "ok": "好的。", "okay": "好的。", "ok thanks": "好的，谢谢。", "okay thanks": "好的，谢谢。",
    "yes": "是的。", "yeah": "嗯。", "yep": "是的。", "yup": "是的。",
    "yes yes": "是的，是的。", "yes, yes": "是的，是的。", "yeah yeah": "嗯，嗯。",
    "mm-hmm": "嗯。", "mm hmm": "嗯。", "uh-huh": "嗯。", "huh": "嗯？",
    "no": "不是。", "nope": "不是。", "no problem": "没问题。",
    "sure": "当然。", "of course": "当然。", "right": "对。", "alright": "好的。", "all right": "好的。",
    "good": "好的。", "great": "太好了。", "perfect": "完美。", "nice": "不错。",
    "fine": "好的。", "got it": "明白了。", "understood": "明白。", "i see": "我明白了。",
    "exactly": "没错。", "agreed": "同意。", "correct": "正确。",
    "sounds good": "听起来不错。", "makes sense": "有道理。",
    "thanks": "谢谢。", "thank you": "谢谢。", "thank you very much": "非常感谢。",
    "you're welcome": "不客气。", "welcome": "欢迎。",
    "hello": "你好。", "hi": "你好。", "hey": "嘿。",
    "good morning": "早上好。", "good afternoon": "下午好。", "good evening": "晚上好。",
    "sorry": "抱歉。", "excuse me": "打扰一下。",
    "bye": "再见。", "goodbye": "再见。", "see you": "回头见。",
    "one moment": "稍等一下。", "just a moment": "稍等一下。", "hold on": "稍等一下。",
}
_FAST_PHRASES_ZH_EN = {
    "好的": "OK.", "好": "OK.", "行": "OK.", "是的": "Yes.", "对": "Right.", "没错": "Exactly.",
    "不是": "No.", "不行": "No.", "没问题": "No problem.", "明白": "Got it.", "明白了": "Got it.",
    "谢谢": "Thanks.", "非常感谢": "Thank you very much.", "不客气": "You're welcome.",
    "你好": "Hello.", "大家好": "Hello everyone.", "早上好": "Good morning.",
    "下午好": "Good afternoon.", "抱歉": "Sorry.", "不好意思": "Excuse me.",
    "稍等": "One moment.", "稍等一下": "Just a moment.", "再见": "Goodbye.", "拜拜": "Bye.",
}
_TRIM_END_PUNCT = re.compile(r"^[\s,.;:!?，。；：！？…\"'“”‘’]+|[\s,.;:!?，。；：！？…\"'“”‘’]+$")


# 小模型在输入极短（"The"、"and" 这类字幕截断碎片）时会把系统提示词当正文续写回来。
# 这种输出一旦被当作译文写入记录就是脏数据，必须按失败处理，交给重试与拆条兜底。
_PROMPT_ECHO_MARKERS = ("只输出译文", "不加引号", "条数与顺序", "会议实时口译", "原样保留不改写")
_QUOTE_FIX = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})

# 字幕被切碎后只剩一个语法词时，模型无从翻译（实测只会复述规则），
# 这类条目直接跳过：既不消耗一次推理，也不会在补译里报失败。
_BARE_FRAGMENTS = frozenset("""
a an the and or but so of to in on at for with from by as if than that these those this
is are was were be been being am do does did have has had will would shall should could can may might must
not i you he she it we they them his her its our your my me him us
there then just very too also well um uh hmm mm
""".split())


def is_bare_fragment(text: str) -> bool:
    """整条只剩一个虚词/冠词/助动词（字幕截断产物），没有可译内容。"""
    key = _TRIM_END_PUNCT.sub("", normalize_text(text)).strip().lower()
    return bool(key) and key in _BARE_FRAGMENTS


def is_terse_utterance(text: str, *, max_words: int = 3) -> bool:
    """极短输入（几个词或半句）：提示词要退到极简形态，否则规则清单会被模型当正文续写。"""
    body = normalize_text(text)
    return bool(body) and len(body.split()) <= max_words


def _looks_like_prompt_echo(text: str, prompt: str = "") -> bool:
    if any(marker in (text or "") for marker in _PROMPT_ECHO_MARKERS):
        return True
    # 模型常把规则句压缩后回吐，字面标记会漏；与提示词出现长段逐字重合即判回显。
    if prompt and text:
        match = difflib.SequenceMatcher(None, text, prompt, autojunk=False)
        if match.find_longest_match(0, len(text), 0, len(prompt)).size >= 16:
            return True
    return False


def _loads_lenient(text: str):
    """先严格解析；失败后仅修一次中文弯引号再试（模型常把 JSON 引号写成 “”）。"""
    try:
        return json.loads(text)
    except Exception:
        fixed = text.translate(_QUOTE_FIX)
        if fixed == text:
            raise
        return json.loads(fixed)


def fast_phrase_lookup(text: str, src: str, tgt: str) -> str | None:
    """命中高频会议确认语时直接返回译文，省去整次 API 调用与等待。"""
    key = _TRIM_END_PUNCT.sub("", normalize_text(text)).lower()
    if not key or len(key) > 24:
        return None
    if src == "en" and tgt == "zh":
        return _FAST_PHRASES_EN_ZH.get(key)
    if src == "zh" and tgt == "en":
        return _FAST_PHRASES_ZH_EN.get(key)
    return None


# ---------------------------------------------------------------- 引擎
class Provider:
    name = "base"

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.usage = None

    def translate(self, texts, src, tgt) -> list[str]:
        raise NotImplementedError

    # -- 通用 HTTP ---------------------------------------------------
    def _post(self, url, payload, headers, timeout):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        try:
            pooled = _HTTP_POOL.post_json(url, body, headers, timeout)
        except (http.client.HTTPException, TimeoutError, OSError) as e:
            raise TransientError(str(e)) from e

        if pooled is not None:
            status, raw = pooled
            if 200 <= status < 300:
                return json.loads(raw.decode("utf-8", "replace"))
            detail = raw.decode("utf-8", "replace")[:300]
            if status in (401, 403, 400, 404, 422):
                raise PermanentError(f"HTTP {status} {detail}")
            raise TransientError(f"HTTP {status} {detail}")

        # 代理或非标准 URL 回退 urllib
        req = urllib.request.Request(url, data=body, method="POST")
        req.add_header("Content-Type", "application/json")
        for k, v in headers.items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            if e.code in (401, 403, 400, 404, 422):
                raise PermanentError(f"HTTP {e.code} {detail}") from e
            raise TransientError(f"HTTP {e.code} {detail}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise TransientError(str(e)) from e


class OpenAICompatProvider(Provider):
    """OpenAI /chat/completions 协议，覆盖 DeepSeek、Qwen、Kimi、GLM、OpenAI、Azure OpenAI 等。"""
    name = "openai"

    def _sys_prompt(self, tgt, src=None, *, single: bool = False, terms=None, brief: bool = False, ctx=None):
        # 精简系统提示词：保留全部硬规则，去掉冗长解释以降低首字延迟与 token 开销。
        lang = LANGS.get(tgt, LANGS["en"])
        src_hint = f"，原文多为{LANG_NAME[src]}，他语同译" if (src in LANGS and src != tgt) else ""
        if brief:
            # 极短输入（几个词/半句）：规则清单会成为模型续写的语料，实测会整段回吐，
            # 反而只剩一句话的提示词能稳定给词。代价是丢掉风格与硬规则，短句影响可忽略。
            base = f"译为{lang['name']}（{lang['native']}）。只输出译文。"
        elif single:
            base = (
                f"会议实时口译：将用户消息直接译为{lang['name']}（{lang['native']}）{src_hint}。口吻：{lang['style']}\n"
                "硬规则：数字、单位、型号、代号、缩写、人名、公司名原样保留不改写；"
                "已是目标语原样返回；口语简短自然；只输出用户消息的译文纯文本，不加引号、解释或说话人。"
            )
        else:
            base = (
                f"会议实时口译：将 items[].text 译为{lang['name']}（{lang['native']}）{src_hint}。口吻：{lang['style']}\n"
                "硬规则：\n"
                "1. 数字、单位、型号、代号、缩写、人名、公司名原样保留，不换算改写；\n"
                "2. 已是目标语原样返回；不补解释、不合并条目；口语简短自然；\n"
                '3. 仅输出 JSON：{"translations":["..."]}，条数与顺序与 items 一致。'
            )
        topic = self.cfg.topic_instruction()
        if topic and not brief:
            base += "\n背景（仅消歧）：" + topic
        pairs = self.cfg.glossary_pairs() if terms is None else terms
        if pairs:
            body = "; ".join(f"{k}={v}" for k, v in pairs)
            base += "\n术语（优先采用）：" + body
        if single:
            if ctx and not brief:
                # 单条模式将前文放在 system 而非 user，并剥离说话人前缀，
                # 防止专用翻译小模型（如 Hy-MT2-1.8B）把前文和说话人一起翻译进译文。
                clean_ctx = [re.sub(r"^[^:：]{1,60}[:：]\s*", "", c or "").strip() for c in ctx]
                clean_ctx = [c for c in clean_ctx if c]
                if clean_ctx:
                    base += "\n前文参考（仅消歧，勿翻译）：\n" + "\n".join(clean_ctx)
        else:
            ctx_n = max(0, int(getattr(self.cfg, "context_n", 0) or 0))
            if ctx_n > 0 and not brief:
                base += "\nctx 为前文参考，仅用于消歧，勿翻译或输出说话人。"
        return base

    def translate(self, texts, src, tgt, contexts=None, on_partial=None):
        base = (self.cfg.base_url or "").rstrip("/")
        if not base:
            raise PermanentError("未配置 Base URL")
        if not base.endswith("/chat/completions"):
            base += "/chat/completions"

        try:
            import local_llm
            if local_llm.is_local_url(base):
                local_llm.ensure_started(base, self.cfg.model)
        except Exception:
            pass

        all_pairs = self.cfg.glossary_pairs()
        terms = all_pairs if _supports_prefix_cache(base) else _filter_glossary(all_pairs, texts, contexts)
        single = len(texts) == 1
        single_ctx = None
        if single:
            ctx = contexts[0] if contexts and contexts[0] else None
            if ctx:
                single_ctx = list(ctx)[-2:]
            user_content = texts[0]
        else:
            items = []
            for i, t in enumerate(texts):
                ctx = contexts[i] if contexts and i < len(contexts) else None
                item = {"text": t}
                if ctx:
                    item["ctx"] = list(ctx)
                items.append(item)
            user_content = json.dumps({"items": items}, ensure_ascii=False)

        sys_text = self._sys_prompt(tgt, src, single=single, terms=terms,
                                    brief=single and is_terse_utterance(texts[0]),
                                    ctx=single_ctx)
        payload = {
            "model": self.cfg.model,
            "temperature": 0,
            "stream": False,
            "messages": [
                {"role": "system", "content": sys_text},
                {"role": "user", "content": user_content},
            ],
        }
        headers = {"Authorization": f"Bearer {self.cfg.api_key}"}
        self.usage = None

        # 单条纯文本且调用方订阅了流式预览，且 _post 未被单测替换时启用 SSE 流式出字
        use_stream = (
            single
            and callable(on_partial)
            and type(self)._post is Provider._post
            and "_post" not in self.__dict__
        )
        if use_stream:
            content, usage, last_field = self._post_stream_with_reasoning(
                base, payload, headers, self.cfg.timeout_s, on_partial)
            self.cfg.reasoning_field = last_field
            self.usage = parse_token_usage(usage) if isinstance(usage, dict) else None
            return self._parse(content, 1, single=True, prompt=sys_text)

        data, last_field = self._post_with_reasoning(
            base, payload, headers, self.cfg.timeout_s)
        # 记在内存里即可：下次请求直接命中，不必再失败一遍；持久化交给设置里的探测
        self.cfg.reasoning_field = last_field
        self.usage = parse_token_usage(data.get("usage")) if isinstance(data, dict) else None
        try:
            content = data["choices"][0]["message"]["content"]
        except Exception as e:
            raise TransientError(f"响应结构异常: {str(data)[:200]}") from e
        return self._parse(content, len(texts), single=single, prompt=sys_text)

    def _post_stream(self, url, payload, headers, timeout, on_partial):
        stream_payload = {**payload, "stream": True, "stream_options": {"include_usage": True}}
        body = json.dumps(stream_payload, ensure_ascii=False).encode("utf-8")
        chunks = []
        usage_holder = [None]
        last_emit = [0.0]

        def on_line(line: str):
            s = line.strip()
            if not s.startswith("data:"):
                return
            raw = s[5:].strip()
            if not raw or raw == "[DONE]":
                return
            try:
                obj = json.loads(raw)
            except Exception:
                return
            if isinstance(obj.get("usage"), dict):
                usage_holder[0] = obj["usage"]
            choices = obj.get("choices")
            if not choices:
                return
            delta = (choices[0].get("delta") or {}).get("content")
            if delta:
                chunks.append(delta)
                now = time.monotonic()
                if now - last_emit[0] >= 0.06:
                    last_emit[0] = now
                    try:
                        on_partial("".join(chunks))
                    except Exception:
                        pass

        try:
            res = _HTTP_POOL.post_json_stream(url, body, headers, timeout, on_line)
        except (http.client.HTTPException, TimeoutError, OSError) as e:
            raise TransientError(str(e)) from e

        if res is None:
            # 代理环境同样走流式 SSE 读取（通过 urllib 自动走系统代理）
            req = urllib.request.Request(url, data=body, method="POST")
            req.add_header("Content-Type", "application/json")
            req.add_header("Accept", "text/event-stream")
            for k, v in headers.items():
                req.add_header(k, v)
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    for raw_line in resp:
                        on_line(raw_line.decode("utf-8", "replace"))
                return "".join(chunks), usage_holder[0]
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = e.read().decode("utf-8", "replace")[:300]
                except Exception:
                    pass
                if e.code in (400, 422) and "stream_options" in detail.lower():
                    stream_payload.pop("stream_options", None)
                    body2 = json.dumps(stream_payload, ensure_ascii=False).encode("utf-8")
                    req2 = urllib.request.Request(url, data=body2, method="POST")
                    req2.add_header("Content-Type", "application/json")
                    req2.add_header("Accept", "text/event-stream")
                    for k, v in headers.items():
                        req2.add_header(k, v)
                    chunks.clear()
                    with urllib.request.urlopen(req2, timeout=timeout) as resp2:
                        for raw_line in resp2:
                            on_line(raw_line.decode("utf-8", "replace"))
                    return "".join(chunks), usage_holder[0]
                if e.code in (401, 403, 400, 404, 422):
                    raise PermanentError(f"HTTP {e.code} {detail}") from e
                raise TransientError(f"HTTP {e.code} {detail}") from e
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                raise TransientError(str(e)) from e

        status, raw = res
        if not (200 <= status < 300):
            detail = raw.decode("utf-8", "replace")[:300]
            if status in (400, 422) and "stream_options" in detail.lower():
                # 兼容不支持 stream_options 的旧网关：去掉该字段重发一次
                stream_payload.pop("stream_options", None)
                body2 = json.dumps(stream_payload, ensure_ascii=False).encode("utf-8")
                chunks.clear()
                res2 = _HTTP_POOL.post_json_stream(url, body2, headers, timeout, on_line)
                if res2 is not None and 200 <= res2[0] < 300:
                    return "".join(chunks), usage_holder[0]
            if status in (401, 403, 400, 404, 422):
                raise PermanentError(f"HTTP {status} {detail}")
            raise TransientError(f"HTTP {status} {detail}")
        return "".join(chunks), usage_holder[0]

    def _post_stream_with_reasoning(self, url, payload, headers, timeout, on_partial):
        candidates = reasoning_candidates(
            getattr(self.cfg, "reasoning", "off"),
            base_url=url,
            model=getattr(self.cfg, "model", ""),
        )
        if not candidates:
            content, usage = self._post_stream(url, payload, headers, timeout, on_partial)
            return content, usage, ""
        known = (getattr(self.cfg, "reasoning_field", "") or "").strip()
        if known == "reasoning_effort" and _prefer_enable_thinking(url, getattr(self.cfg, "model", "")):
            known = ""
        ordered = sorted(candidates, key=lambda item: 0 if item[0] == known else 1)
        last = None
        for name, extra in ordered:
            try:
                content, usage = self._post_stream(url, {**payload, **extra}, headers, timeout, on_partial)
                return content, usage, name
            except PermanentError as exc:
                last = exc
                if not rejected_by_param(exc, name):
                    raise
        raise last

    def _post_with_reasoning(self, url, payload, headers, timeout):
        """按配置的思考强度发请求；上游不认这个字段就换下一个候选。

        思考强度是纯可选项：没有配置时请求与原版完全一致，不会引入额外调用。
        """
        candidates = reasoning_candidates(
            getattr(self.cfg, "reasoning", "off"),
            base_url=url,
            model=getattr(self.cfg, "model", ""),
        )
        if not candidates:
            return self._post(url, payload, headers, timeout), ""
        known = (getattr(self.cfg, "reasoning_field", "") or "").strip()
        # 若命中已知 enable_thinking 网关但旧配置残留了 reasoning_effort，忽略旧值直接走 enable_thinking
        if known == "reasoning_effort" and _prefer_enable_thinking(url, getattr(self.cfg, "model", "")):
            known = ""
        ordered = sorted(candidates, key=lambda item: 0 if item[0] == known else 1)
        last = None
        for name, extra in ordered:
            try:
                return self._post(url, {**payload, **extra}, headers, timeout), name
            except PermanentError as exc:
                last = exc
                if not rejected_by_param(exc, name):
                    raise
        raise last

    @staticmethod
    def _parse(content: str, n: int, *, single: bool = False, prompt: str = "") -> list[str]:
        s = (content or "").strip()
        s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
        if single and n == 1:
            # 兼容返回 JSON 包装或直接返回纯文本
            cand = ""
            if s.startswith("{"):
                try:
                    obj = _loads_lenient(s)
                    arr = obj.get("translations") if isinstance(obj, dict) else None
                    if isinstance(arr, list) and arr:
                        cand = str(arr[0]).strip()
                except Exception:
                    pass
                if not cand:
                    # 以 JSON 开头却解析不出译文：原文残片，不能当译文用
                    raise TransientError(f"译文解析失败: {s[:160]}")
            else:
                cand = s
            if not cand:
                raise TransientError("译文为空")
            if _looks_like_prompt_echo(cand, prompt):
                raise TransientError(f"模型回显提示词: {cand[:60]}")
            return [cand]
        try:
            obj = _loads_lenient(s)
            arr = obj["translations"] if isinstance(obj, dict) else obj
            flat = []
            for item in arr:
                if isinstance(item, (list, tuple)):
                    flat.extend(str(x) for x in item)
                else:
                    flat.append(str(item))
            arr = flat
            if len(arr) == n:
                return arr
            if len(arr) == 1 and n == 1:
                return arr
            raise ValueError("条数不符")
        except Exception as e:
            # 退化：整段原文只有一条时，直接当译文用
            if n == 1 and s and not s.startswith("{") and not _looks_like_prompt_echo(s, prompt):
                return [s]
            raise TransientError(f"译文解析失败: {e} / {s[:160]}") from e


class DeepLProvider(Provider):
    name = "deepl"

    def translate(self, texts, src, tgt, contexts=None):
        # 当前适配器只发送原文和语言，未接入会议背景或译名对照。
        url = self.cfg.base_url or "https://api-free.deepl.com/v2/translate"
        if "/v2/translate" not in url:
            url = url.rstrip("/") + "/v2/translate"
        # 不传 source_lang，由 DeepL 自己识别：拉丁字母语种之间本地判定可能出错
        payload = {"text": texts, "target_lang": LANGS[tgt]["deepl"]}
        data = self._post(url, payload,
                          {"Authorization": f"DeepL-Auth-Key {self.cfg.api_key}"},
                          self.cfg.timeout_s)
        try:
            return [t["text"] for t in data["translations"]]
        except Exception as e:
            raise TransientError(f"响应结构异常: {str(data)[:200]}") from e


class AzureProvider(Provider):
    name = "azure"

    def translate(self, texts, src, tgt, contexts=None):
        base = (self.cfg.base_url or "").rstrip("/")
        if not base:
            raise PermanentError("未配置 Azure 端点")
        # 不传 from，由 Azure 自动识别原文语种（理由同 DeepL）
        url = f"{base}/translate?api-version=3.0&to={LANGS[tgt]['azure']}"
        headers = {"Ocp-Apim-Subscription-Key": self.cfg.api_key}
        if self.cfg.azure_region:
            headers["Ocp-Apim-Subscription-Region"] = self.cfg.azure_region
        data = self._post(url, [{"Text": t} for t in texts], headers, self.cfg.timeout_s)
        try:
            return [d["translations"][0]["text"] for d in data]
        except Exception as e:
            raise TransientError(f"响应结构异常: {str(data)[:200]}") from e


class LocalLLMProvider(OpenAICompatProvider):
    """内置本地离线推理（llama-server + Hy-MT2-1.8B Q4_K_M），零 API Key、零网络费用。"""
    name = "local"

    def translate(self, texts, src, tgt, contexts=None, on_partial=None):
        import local_llm
        st = local_llm.model_status(self.cfg.model)
        if not st["ready"]:
            raise PermanentError("本地模型尚未下载，请先在「设置 → 服务 → 本地离线」下载模型")
        sub = Config(**asdict(self.cfg))
        sub.base_url = self.cfg.base_url if local_llm.is_local_url(self.cfg.base_url) else local_llm.DEFAULT_LOCAL_BASE_URL
        sub.model = st["alias"]
        sub.api_key = "local"
        sub.reasoning = "off"
        sub.reasoning_field = ""
        prev_cfg = self.cfg
        self.cfg = sub
        try:
            return super().translate(texts, src, tgt, contexts=contexts, on_partial=on_partial)
        finally:
            self.cfg = prev_cfg


PROVIDERS = {
    "openai": OpenAICompatProvider,
    "local": LocalLLMProvider,
    "deepl": DeepLProvider,
    "azure": AzureProvider,
}


def build_provider(cfg: Config, fallback=False) -> Provider:
    if not fallback:
        cls = PROVIDERS.get(cfg.engine, OpenAICompatProvider)
        return cls(cfg)
    # 备用通道：复制配置后覆盖连接参数
    sub = Config(**asdict(cfg))
    sub.engine = cfg.fallback_engine
    sub.base_url = cfg.fallback_base_url
    sub.model = cfg.fallback_model
    sub.api_key = cfg.fallback_api_key
    cls = PROVIDERS.get(sub.engine, OpenAICompatProvider)
    return cls(sub)


def probe_reasoning(cfg: Config, level: str = "", timeout: float = 0, persist: bool = True) -> tuple:
    """探测上游认哪个思考字段：返回 (字段名, 人话说明)。

    发一条极短请求，逐个尝试候选字段；被「不认识这个参数」拒绝就换下一个。
    命中后写回 ``cfg.reasoning_field`` 并落盘（persist=True 时），后续请求不必再失败重试。
    """
    if getattr(cfg, "engine", "openai") != "openai":
        return "", "当前引擎不支持思考参数（只有 OpenAI 兼容引擎有）"
    base = (cfg.base_url or "").rstrip("/")
    if not base:
        return "", "未配置 Base URL"
    url = base if base.endswith("/chat/completions") else base + "/chat/completions"
    level = (level or getattr(cfg, "reasoning", "off") or "off").lower()
    if level not in ("off", "low", "medium", "high"):
        level = "medium"                      # 自动档用中档探测，能区分「支持/不支持」
    if not cfg.model:
        return "", "未配置模型"
    provider = OpenAICompatProvider(cfg)
    payload = {
        "model": cfg.model,
        "temperature": 0,
        "stream": False,
        "messages": [{"role": "user", "content": '只回复两个字：好的'}],
    }
    headers = {"Authorization": f"Bearer {cfg.api_key}"}
    for name, extra in reasoning_candidates(level, base_url=url, model=cfg.model):
        try:
            provider._post(url, {**payload, **extra}, headers, timeout or cfg.timeout_s)
        except PermanentError as exc:
            if rejected_by_param(exc, name):
                continue
            return "", f"请求被拒绝：{exc}"
        except TransientError as exc:
            return "", f"网络或服务异常：{exc}"
        cfg.reasoning_field = name
        if persist:
            try:
                cfg.save()
            except Exception:
                pass
        title = REASONING_TITLES.get(level, level)
        return name, f"上游接受 {name}（{title}档可用）"
    return "", "上游不接受任何思考参数，会按模型默认行为出字"


# ---------------------------------------------------------------- 调度
@dataclass
class Job:
    rid: int
    text: str
    src: str
    tgt: str
    key: str
    ctx: tuple = ()
    enqueued: float = field(default_factory=time.time)
    single: bool = False


class TranslationService:
    """工作线程池 + 合并窗口 + 方向分组 + 单飞去重 + 失败降级。

    吞吐瓶颈不在 CPU 而在服务端推理耗时（V3.2 单请求 2–5s）。若只有 1 个在途
    请求，会议每秒 1 句的产出根本追不上；因此用 N 个 worker 并行在途，
    并对"同一句话正在翻译"做 single-flight 去重，避免并发重复请求同一文本。

    回调签名：
      on_result(rid, translated, meta)   meta: status/error/src/tgt/engine
    """

    def __init__(self, cfg: Config, on_result, *, stream: bool = False):
        self.cfg = cfg
        self.on_result = on_result
        self.stream = bool(stream)
        self.q: queue.Queue[Job] = queue.Queue()
        self.stop_evt = threading.Event()
        self.thread = None
        self.lock = threading.Lock()
        self.token_totals = dict.fromkeys(TOKEN_FIELDS, 0)
        self.token_reports = dict.fromkeys(TOKEN_FIELDS, 0)
        self.request_sequence = 0
        self.calls = 0            # 实际 API 调用次数
        self.inflight = 0
        self.waiting: dict[str, list[int]] = {}   # key -> 等待同一译文的 rid 列表
        self._short_cache: OrderedDict[str, str] = OrderedDict()  # 会话级短句 LRU 缓存
        self.threads: list[threading.Thread] = []
        self.last_call = 0.0
        self.dead_until = 0.0     # 熔断：连续永久错误后暂停
        self.last_error = ""

    # -- 生命周期 ----------------------------------------------------
    def start(self):
        if self.threads and any(t.is_alive() for t in self.threads):
            return
        self.stop_evt.clear()
        # 若使用本地离线引擎或指向本机地址，后台提前预热拉起，避免首句等待模型加载
        try:
            import local_llm
            if self.cfg.engine == "local":
                url = self.cfg.base_url if local_llm.is_local_url(self.cfg.base_url) else local_llm.DEFAULT_LOCAL_BASE_URL
                threading.Thread(
                    target=local_llm.ensure_started,
                    args=(url, self.cfg.model),
                    daemon=True,
                    name="local-llm-warmup",
                ).start()
            elif local_llm.is_local_url(self.cfg.base_url):
                threading.Thread(
                    target=local_llm.ensure_started,
                    args=(self.cfg.base_url, self.cfg.model),
                    daemon=True,
                    name="local-llm-warmup",
                ).start()
        except Exception:
            pass
        n = max(1, int(self.cfg.concurrency))
        self.threads = [threading.Thread(target=self._loop, name=f"tr-{i}", daemon=True)
                        for i in range(n)]
        for t in self.threads:
            t.start()

    def stop(self):
        self.stop_evt.set()
        for _ in range(max(1, len(self.threads))):
            try:
                self.q.put_nowait(None)
            except Exception:
                pass

    # -- 提交 --------------------------------------------------------
    def submit(self, rid: int, text: str, context=None, force: bool = False):
        """入口：判定 → 直通判定 → 合并相同在途请求 → 入队。

        context: 该句之前的若干句原文（旧→新），仅用于理解语境，不参与翻译。
        """
        if not is_translatable(text):
            self.on_result(rid, "", {"status": "skip", "reason": "无有效文本"})
            return
        if not force and is_bare_fragment(text):
            # 字幕截断剩下的单个虚词：模型只能复述规则，按跳过处理而非报失败
            self.on_result(rid, "", {"status": "skip", "reason": "片段无实义"})
            return
        pair = self.cfg.pair()
        src = detect_lang(text, pair if self.cfg.mode not in LANGS else (self.cfg.mode,))
        tgt = decide_target(src, self.cfg.mode, pair)
        if tgt is None:
            self.on_result(rid, "", {"status": "skip", "reason": "已是目标语言",
                                     "src": src, "tgt": src})
            return
        ctx = take_context(context, self.cfg.context_n,
                           getattr(self.cfg, "ctx_max_chars", 0))
        if not self.cfg.context_enabled(text):
            ctx = ()                      # 短句不附带上文
        if not force:
            fast = fast_phrase_lookup(text, src, tgt)
            if fast:
                self.on_result(rid, fast, {"status": "ok", "src": src, "tgt": tgt, "engine": "fast"})
                return
        key = request_key(self.cfg, text, src, tgt, ctx)
        with self.lock:
            if not force and not ctx and len(normalize_text(text)) <= 32 and key in self._short_cache:
                cached = self._short_cache[key]
                self._short_cache.move_to_end(key)
                self.on_result(rid, cached, {"status": "ok", "src": src, "tgt": tgt, "key": key, "engine": "cache"})
                return
            if not force and key in self.waiting:
                # 同一句已在途中：挂到该批次上，等结果一起回填，不重复请求
                self.waiting[key].append(rid)
                return
            if force:
                self.request_sequence += 1
                key += f":force:{self.request_sequence}"
            self.waiting[key] = [rid]
        self.q.put(Job(rid=rid, text=text, src=src, tgt=tgt, key=key, ctx=ctx))

    # -- 主循环 ------------------------------------------------------
    def _loop(self):
        while not self.stop_evt.is_set():
            try:
                first = self.q.get(timeout=0.2)
            except queue.Empty:
                continue
            if first is None:
                break
            batch = [first]
            # 本地小模型单条仅 ~180ms，且多条 JSON 合批易导致小模型漏条/中文引号破坏 JSON；
            # 直接单条纯文本直发，彻底消除解析失败且零合批等待。
            is_local_engine = self.cfg.engine == "local"
            if not is_local_engine:
                try:
                    import local_llm
                    is_local_engine = local_llm.is_local_url(self.cfg.base_url)
                except Exception:
                    pass
            eff_batch_size = 1 if is_local_engine else self.cfg.batch_size
            # 队列积压时适度延长合并窗口，兼顾吞吐与低延迟
            window = 0.0 if is_local_engine else (self.cfg.batch_window_ms / 1000.0)
            if not is_local_engine and self.q.qsize() > 6:
                window = max(window, 0.18)
            deadline = time.time() + window
            while len(batch) < eff_batch_size:
                remain = deadline - time.time()
                if remain <= 0:
                    break
                try:
                    nxt = self.q.get(timeout=remain)
                except queue.Empty:
                    break
                if nxt is None:
                    self.stop_evt.set()
                    break
                batch.append(nxt)
            groups: dict[tuple, list[Job]] = {}
            for job in batch:
                groups.setdefault((job.src, job.tgt), []).append(job)
            for (src, tgt), jobs in groups.items():
                self._run_group(jobs, src, tgt)

    def _throttle(self):
        gap = self.cfg.min_interval_ms / 1000.0
        with self.lock:
            wait = self.last_call + gap - time.time()
            self.last_call = max(time.time(), self.last_call + gap)
        if wait > 0:
            time.sleep(wait)

    def _run_group(self, jobs: list[Job], src: str, tgt: str):
        # 按字符预算切块，避免单请求过大
        chunks, cur, size = [], [], 0
        for j in jobs:
            L = len(j.text)
            if cur and size + L > self.cfg.batch_chars:
                chunks.append(cur)
                cur, size = [], 0
            cur.append(j)
            size += L
        if cur:
            chunks.append(cur)
        for chunk in chunks:
            self._run_chunk(chunk, src, tgt)

    def _run_chunk(self, jobs: list[Job], src: str, tgt: str):
        texts = [j.text for j in jobs]
        contexts = [j.ctx for j in jobs]
        attempt = 0
        while True:
            if time.time() < self.dead_until:
                self._fail(jobs, f"服务熔断中：{self.last_error}")
                return
            try:
                self._throttle()
                provider = build_provider(self.cfg)
                with self.lock:
                    self.calls += 1
                try:
                    if self.stream and len(jobs) == 1 and isinstance(provider, OpenAICompatProvider):
                        j0 = jobs[0]

                        def _emit_partial(partial_text):
                            with self.lock:
                                rids = list(self.waiting.get(j0.key, (j0.rid,)))
                            for rid in rids:
                                self.on_result(rid, partial_text, {
                                    "status": "streaming", "src": src, "tgt": tgt, "key": j0.key})

                        out = provider.translate(texts, src, tgt, contexts, on_partial=_emit_partial)
                    else:
                        out = provider.translate(texts, src, tgt, contexts)
                finally:
                    self._record_usage(provider)
                if len(out) != len(texts):
                    raise TransientError(f"返回条数不符 {len(out)}/{len(texts)}")
                for job, tr in zip(jobs, out):
                    tr = (tr or "").strip()
                    with self.lock:
                        waiters = self.waiting.pop(job.key, [job.rid])
                        if tr and not job.ctx and len(normalize_text(job.text)) <= 32 and ":force:" not in job.key:
                            self._short_cache[job.key] = tr
                            self._short_cache.move_to_end(job.key)
                            if len(self._short_cache) > 512:
                                self._short_cache.popitem(last=False)
                    for rid in waiters or [job.rid]:
                        self.on_result(rid, tr, {"status": "ok",
                                                 "src": src, "tgt": tgt,
                                                 "key": job.key})
                return
            except PermanentError as e:
                # 配置错误：重试无意义，熔断 60s 让用户去改配置
                self.last_error = str(e)[:160]
                self.dead_until = time.time() + 60
                self._fail(jobs, self.last_error)
                return
            except Exception as e:
                attempt += 1
                if attempt > self.cfg.max_retry:
                    # 主通道失败 → 备用通道
                    if self.cfg.fallback_engine and self.cfg.fallback_api_key:
                        if self._try_fallback(jobs, src, tgt):
                            return
                    if len(jobs) > 1 and not jobs[0].single:
                        # 批量失败时拆成单条再试一次，避免整批连坐
                        for j in jobs:
                            self.q.put(Job(rid=j.rid, text=j.text, src=j.src, tgt=j.tgt,
                                           key=j.key, ctx=j.ctx, single=True))
                        return
                    self.last_error = str(e)[:160]
                    self._fail(jobs, self.last_error)
                    return
                time.sleep((0.5 * (2 ** (attempt - 1))) + random.uniform(0, 0.3))

    def _try_fallback(self, jobs, src, tgt):
        try:
            self._throttle()
            provider = build_provider(self.cfg, fallback=True)
            with self.lock:
                self.calls += 1
            try:
                out = provider.translate([j.text for j in jobs], src, tgt, [j.ctx for j in jobs])
            finally:
                self._record_usage(provider)
            if len(out) != len(jobs):
                raise TransientError(f"备用通道返回条数不符 {len(out)}/{len(jobs)}")
            for job, tr in zip(jobs, out):
                tr = (tr or "").strip()
                with self.lock:
                    waiters = self.waiting.pop(job.key, [job.rid])
                for rid in waiters or [job.rid]:
                    self.on_result(rid, tr, {"status": "ok",
                                             "src": src, "tgt": tgt,
                                             "key": job.key,
                                             "engine": "fallback"})
            return True
        except Exception as e:
            self.last_error = f"备用通道失败: {str(e)[:120]}"
            return False

    def _fail(self, jobs, err):
        for j in jobs:
            with self.lock:
                waiters = self.waiting.pop(j.key, [j.rid])
            for rid in waiters or [j.rid]:
                self.on_result(rid, "", {"status": "fail", "error": err,
                                         "src": j.src, "tgt": j.tgt})

    # -- 状态 --------------------------------------------------------
    def _record_usage(self, provider):
        usage = getattr(provider, "usage", None)
        if not isinstance(usage, dict):
            return
        with self.lock:
            for name in TOKEN_FIELDS:
                value = usage.get(name)
                if type(value) is int and value >= 0:
                    self.token_totals[name] += value
                    self.token_reports[name] += 1

    def stats(self):
        with self.lock:
            stats = {name: self.token_totals[name] if self.token_reports[name] else None
                     for name in TOKEN_FIELDS}
            stats.update(calls=self.calls, token_reports=dict(self.token_reports),
                         queue=self.q.qsize(), error=self.last_error)
        return stats

    def test(self):
        """连通性自检：发送一句测试文本，不计入实时服务用量。"""
        t0 = time.time()
        try:
            src = "en"
            tgt = "zh"
            provider = build_provider(self.cfg)
            out = provider.translate(["This is a connectivity test for the translation engine."],
                                     src, tgt)
            return True, f"{provider.name} → {out[0][:60]}  ({time.time()-t0:.2f}s)"
        except Exception as e:
            return False, f"{type(e).__name__}: {e}"
