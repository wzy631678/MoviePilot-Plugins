"""资源标签解析与订阅规则匹配。

设计参考 MoviePilot 的订阅过滤字段（resolution / quality / effect / include / exclude /
size_range / CNSUB / SPECSUB / FREE / GZ 等），但保持「结构化多选」，不引入规则语法、
优先级、洗版或规则组 —— 不同维度之间 AND，同一维度内 OR。

纯函数，无 IO，便于单测。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

# ---------------------------------------------------------------- 选项定义

RULE_OPTIONS: dict[str, Any] = {
    "resolutions": [
        {"value": "4k", "label": "4K / 2160p / UHD"},
        {"value": "1080p", "label": "1080p / 1080i"},
        {"value": "720p", "label": "720p"},
        {"value": "480p", "label": "480p / SD"},
    ],
    "codecs": [
        {"value": "h264", "label": "H.264 / x264 / AVC"},
        {"value": "h265", "label": "H.265 / x265 / HEVC"},
        {"value": "av1", "label": "AV1"},
        {"value": "vc1", "label": "VC-1"},
        {"value": "xvid", "label": "XviD / DivX"},
    ],
    "sources": [
        {"value": "webdl", "label": "WEB-DL / WEBRip"},
        {"value": "bluray", "label": "BluRay / BDRip"},
        {"value": "remux", "label": "REMUX / 原盘 / 蓝光原盘"},
        {"value": "hdtv", "label": "HDTV / 电视录制"},
        {"value": "dvd", "label": "DVDRip / DVD"},
        {"value": "tc", "label": "TC / 枪版 / 预览版"},
    ],
    "subtitle": [
        {"value": "any", "label": "不限"},
        {"value": "cnsub", "label": "必须中文字幕（内封/内嵌/简繁/中字）"},
        {"value": "specsub", "label": "必须特效字幕"},
        {"value": "both", "label": "中文字幕 + 特效字幕都要"},
        {"value": "exclude_nosub", "label": "排除无字幕 / 生肉"},
    ],
    "promotion": [
        {"value": "any", "label": "不限"},
        {"value": "free", "label": "只要免费 / FREE / 2x 等促销"},
        {"value": "no_hr", "label": "排除 H&R"},
    ],
    "hdr": [
        {"value": "any", "label": "不限"},
        {"value": "require", "label": "必须 HDR / 杜比视界"},
        {"value": "exclude", "label": "排除 HDR / 杜比视界"},
    ],
    # 站点种子标签里还能稳定认出来的维度：音轨 / 画质增强 / 发布组 / 版本。
    # 与分辨率、编码、来源一样是「同维度 OR、跨维度 AND」，不填就是不限。
    "audio": [
        {"value": "aac", "label": "AAC"},
        {"value": "ddp", "label": "DDP / DD+ / E-AC3"},
        {"value": "truehd", "label": "TrueHD"},
        {"value": "atmos", "label": "Atmos / 杜比全景声"},
        {"value": "dts", "label": "DTS / DTS-HD"},
        {"value": "ac3", "label": "AC3 / DD"},
        {"value": "avs3", "label": "AVS3 音轨"},
        {"value": "cn_audio", "label": "国语 / 粤语 / 双音轨"},
    ],
    "effect": [
        {"value": "10bit", "label": "10bit / 高色深"},
        {"value": "60fps", "label": "60fps / 高帧率"},
    ],
    "group": [
        {"value": "any", "label": "不限"},
        {"value": "official", "label": "只要官组 / 官方 / 原组"},
    ],
    "edition": [
        {"value": "any", "label": "不限"},
        {"value": "no_ad", "label": "只要「广告已删」"},
        {"value": "exclude_trimmed", "label": "排除去头尾 / 精简版"},
    ],
}

_RESOLUTION_VALUES = tuple(o["value"] for o in RULE_OPTIONS["resolutions"])
_CODEC_VALUES = tuple(o["value"] for o in RULE_OPTIONS["codecs"])
_SOURCE_VALUES = tuple(o["value"] for o in RULE_OPTIONS["sources"])
_AUDIO_VALUES = tuple(o["value"] for o in RULE_OPTIONS["audio"])
_EFFECT_VALUES = tuple(o["value"] for o in RULE_OPTIONS["effect"])


class RuleSet(BaseModel):
    """一条订阅的资源筛选规则。全部留空 = 不限制（保持原来的极简行为）。"""

    resolutions: list[Literal["4k", "1080p", "720p", "480p"]] = Field(default_factory=list)
    codecs: list[Literal["h264", "h265", "av1", "vc1", "xvid"]] = Field(default_factory=list)
    sources: list[Literal["webdl", "bluray", "remux", "hdtv", "dvd", "tc"]] = Field(
        default_factory=list
    )
    subtitle: Literal["any", "cnsub", "specsub", "both", "exclude_nosub"] = "any"
    promotion: Literal["any", "free", "no_hr"] = "any"
    hdr: Literal["any", "require", "exclude"] = "any"
    audio: list[Literal["aac", "ddp", "truehd", "atmos", "dts", "ac3", "avs3",
                        "cn_audio"]] = Field(default_factory=list)
    effect: list[Literal["10bit", "60fps"]] = Field(default_factory=list)
    group: Literal["any", "official"] = "any"
    edition: Literal["any", "no_ad", "exclude_trimmed"] = "any"
    min_size_gb: float | None = None
    max_size_gb: float | None = None
    min_seeders: int | None = None
    min_grabs: int | None = None

    @model_validator(mode="after")
    def _check(self) -> "RuleSet":
        self.resolutions = list(dict.fromkeys(self.resolutions))
        self.codecs = list(dict.fromkeys(self.codecs))
        self.sources = list(dict.fromkeys(self.sources))
        self.audio = list(dict.fromkeys(self.audio))
        self.effect = list(dict.fromkeys(self.effect))
        for name in ("min_size_gb", "max_size_gb"):
            value = getattr(self, name)
            if value is not None and (value < 0 or value > 100000):
                raise ValueError(f"{name} 需在 0 ~ 100000 GB 之间")
        if (self.min_size_gb is not None and self.max_size_gb is not None
                and self.min_size_gb > self.max_size_gb):
            raise ValueError("最小体积不能大于最大体积")
        for name in ("min_seeders", "min_grabs"):
            value = getattr(self, name)
            if value is not None and not (0 <= value <= 100000):
                raise ValueError(f"{name} 需在 0 ~ 100000 之间")
        return self

    def is_empty(self) -> bool:
        return not (self.resolutions or self.codecs or self.sources
                    or self.audio or self.effect) and (
            self.subtitle == "any" and self.promotion == "any" and self.hdr == "any"
            and self.group == "any" and self.edition == "any"
            and self.min_size_gb is None and self.max_size_gb is None
            and self.min_seeders is None and self.min_grabs is None
        )

    def summary(self) -> str:
        """给订阅列表用的中文摘要。"""
        if self.is_empty():
            return "不限资源"
        parts: list[str] = []
        chip_keys = ("resolutions", "codecs", "sources", "audio", "effect")
        label = {
            group: {o["value"]: o["label"].split(" /")[0] for o in items}
            for group, items in RULE_OPTIONS.items()
            if group in chip_keys
        }
        for key in chip_keys:
            values = getattr(self, key)
            if values:
                parts.append("/".join(label[key][v] for v in values))
        for key in ("subtitle", "group", "edition"):
            value = getattr(self, key)
            if value != "any":
                parts.append(next(o["label"] for o in RULE_OPTIONS[key]
                                  if o["value"] == value))
        if self.promotion != "any":
            parts.append("仅促销" if self.promotion == "free" else "排除 H&R")
        if self.hdr != "any":
            parts.append("要 HDR" if self.hdr == "require" else "排除 HDR")
        if self.min_size_gb is not None or self.max_size_gb is not None:
            parts.append(f"{self.min_size_gb or 0}~{self.max_size_gb or '∞'} GB")
        if self.min_seeders:
            parts.append(f"做种≥{self.min_seeders}")
        if self.min_grabs:
            parts.append(f"完成≥{self.min_grabs}")
        return " · ".join(parts)


def parse_rules(raw: Any) -> RuleSet:
    """兼容历史数据：None / 空串 / 非法 JSON 一律回退到空规则。"""
    import json

    if isinstance(raw, RuleSet):
        return raw
    if isinstance(raw, dict):
        try:
            return RuleSet(**raw)
        except Exception:
            return RuleSet()
    if not raw:
        return RuleSet()
    try:
        return RuleSet(**json.loads(raw))
    except Exception:
        return RuleSet()


# ---------------------------------------------------------------- 标签解析

SIZE_VALUE_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(TiB|GiB|MiB|KiB|TB|GB|MB|KB|B)(?![A-Za-z])", re.I
)
_SIZE_FACTOR = {
    "tib": 1024.0, "tb": 1024.0,
    "gib": 1.0, "gb": 1.0,
    "mib": 1 / 1024, "mb": 1 / 1024,
    "kib": 1 / 1024 ** 2, "kb": 1 / 1024 ** 2,
    "b": 1 / 1024 ** 3,
}
NUMBER_RE = re.compile(r"\d+")
DATE_RE = re.compile(r"20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}|\d{1,2}\s*(?:小时|分钟|天)前")

_PATTERNS: dict[str, tuple[str, ...]] = {
    "4k": (r"2160\s*[pi]", r"\b4\s*k\b", r"\buhd\b"),
    "1080p": (r"1080\s*[pi]", r"\bfhd\b", r"全高清"),
    "720p": (r"720\s*[pi]", r"\bhd\b"),
    "480p": (r"480\s*[pi]", r"\bsd\b", r"\bdvd\b"),
    "h264": (r"x[\s.]?264", r"h[\s.]?264", r"\bavc\b"),
    "h265": (r"x[\s.]?265", r"h[\s.]?265", r"\bhevc\b"),
    "av1": (r"\bav1\b",),
    "vc1": (r"\bvc-?1\b",),
    "xvid": (r"\bxvid\b", r"\bdivx\b"),
    "webdl": (r"web-?dl", r"web-?rip", r"\bweb\b", r"网络版"),
    "bluray": (r"blu-?ray", r"\bbd-?rip\b", r"\bbr-?rip\b", r"蓝光(?!原盘)"),
    "remux": (r"\bremux\b", r"原盘", r"\bbdmv\b", r"蓝光原盘"),
    "hdtv": (r"\bhdtv\b", r"电视(?:台|版|录制)"),
    "dvd": (r"\bdvd-?rip\b", r"\bdvd\b"),
    "tc": (r"\btc\b", r"枪版", r"\bcam-?rip\b", r"预览版"),
}
_COMPILED = {
    key: tuple(re.compile(p, re.I) for p in patterns)
    for key, patterns in _PATTERNS.items()
}

CN_SUB_RE = re.compile(
    r"中文字幕|中字|简体(?:中文)?|繁体(?:中文)?|简繁|双语字幕|内封|内嵌|内挂|"
    r"字幕组|\bcns(?:ub)?\b|\bgb\b|中文配音|国配", re.I
)
SPEC_SUB_RE = re.compile(r"特效字幕|特效(?:简|繁|中字)?|特校字幕|\bspecsub\b", re.I)
NO_SUB_RE = re.compile(r"无字幕|无中字|无字|生肉|\braw\b|\bno\s*sub\b", re.I)
FREE_RE = re.compile(r"\bfree\b|免费|\b2[\s.]?[0x]?\s?x\b|双倍上传|\b50\s*%\b|\b30\s*%\b|促销", re.I)
HR_RE = re.compile(r"h\s*&\s*r|hit\s*(?:and|&)\s*run|\bhr\b|禁转", re.I)
HDR_RE = re.compile(r"hdr10\+?|\bhdr\b|dolby\s*vision|杜比视界|\bdovi\b|\bdv\b|\bhlg\b", re.I)
GROUP_RE = re.compile(r"官组|官方|原组|\bgz\b|\bwiki\b|\bcmct\b|\bfrds\b", re.I)
NO_AD_RE = re.compile(r"广告已删|已删广告|去广告|无广告|去除广告", re.I)
TRIMMED_RE = re.compile(r"去头尾|精简版|精简|剪辑版|\bcut\s*版\b", re.I)

# 站点种子里常见的音轨 / 画质增强标记，结构化后能进规则筛（原来只做一个徽章）。
_AUDIO_PATTERNS: dict[str, tuple[str, ...]] = {
    "aac": (r"\baac\b",),
    "ddp": (r"\bddp\d*(?:\.\d+)?\b", r"\bdd\+", r"\be-?ac3\b", r"dolby\s*digital\s*plus"),
    "truehd": (r"\btruehd\b",),
    "atmos": (r"\batmos\b", r"杜比全景声"),
    "dts": (r"\bdts(?:-?hd)?\b",),
    "ac3": (r"\bac3\b", r"\bdd5?\.?1\b"),
    "avs3": (r"\bavs3\b", r"\bavs\s?3\b"),
    "cn_audio": (r"国语|国配|粤语|双音轨|中文配音|普通话",),
}
_EFFECT_PATTERNS: dict[str, tuple[str, ...]] = {
    "10bit": (r"10\s*bit", r"\bhi10p\b"),
    "60fps": (r"60\s*fps", r"\b60p\b", r"高帧率"),
}
_AUDIO_COMPILED = {
    key: tuple(re.compile(p, re.I) for p in patterns)
    for key, patterns in _AUDIO_PATTERNS.items()
}
_EFFECT_COMPILED = {
    key: tuple(re.compile(p, re.I) for p in patterns)
    for key, patterns in _EFFECT_PATTERNS.items()
}
_AUDIO_BADGE = {
    "aac": "AAC", "ddp": "DDP", "truehd": "TrueHD", "atmos": "Atmos",
    "dts": "DTS", "ac3": "AC3", "avs3": "AVS3", "cn_audio": "国语",
}

_BADGE_LABEL = {
    "4k": "4K", "1080p": "1080p", "720p": "720p", "480p": "480p/SD",
    "h264": "H.264", "h265": "H.265", "av1": "AV1", "vc1": "VC-1", "xvid": "XviD",
    "webdl": "WEB-DL", "bluray": "BluRay", "remux": "REMUX", "hdtv": "HDTV",
    "dvd": "DVD", "tc": "枪版",
}


@dataclass
class TorrentAttrs:
    """一条种子解析出的可筛选属性 + 展示徽章。"""

    resolutions: set[str] = field(default_factory=set)
    codecs: set[str] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)
    audio: set[str] = field(default_factory=set)
    effects: set[str] = field(default_factory=set)
    cnsub: bool = False
    specsub: bool = False
    nosub: bool = False
    free: bool = False
    hr: bool = False
    hdr: bool = False
    official: bool = False
    no_ad: bool = False
    trimmed: bool = False
    badges: list[str] = field(default_factory=list)

    def public(self) -> dict[str, Any]:
        return {
            "resolutions": sorted(self.resolutions),
            "codecs": sorted(self.codecs),
            "sources": sorted(self.sources),
            "audio": sorted(self.audio),
            "effects": sorted(self.effects),
            "cnsub": self.cnsub,
            "specsub": self.specsub,
            "nosub": self.nosub,
            "free": self.free,
            "hr": self.hr,
            "hdr": self.hdr,
            "official": self.official,
            "no_ad": self.no_ad,
            "trimmed": self.trimmed,
            "badges": self.badges,
        }


def parse_size_gb(text: str) -> float | None:
    """'1.2 GiB' / '850 MB' / '1.5TB' → GB（按 1024 进制近似）。"""
    if not text:
        return None
    m = SIZE_VALUE_RE.search(str(text))
    if not m:
        return None
    try:
        return round(float(m.group(1)) * _SIZE_FACTOR[m.group(2).lower()], 3)
    except (ValueError, KeyError):
        return None


def parse_int(text: str) -> int | None:
    if not text:
        return None
    m = NUMBER_RE.search(str(text).replace(",", ""))
    return int(m.group(0)) if m else None


def extract_date(text: str) -> str:
    m = DATE_RE.search(text or "")
    return m.group(0) if m else ""


def extract_attributes(*parts: str) -> TorrentAttrs:
    """从标题、副标题、整行文本、站点标签中识别资源属性。"""
    text = " ".join(str(p or "") for p in parts)
    attrs = TorrentAttrs()
    for key, patterns in _COMPILED.items():
        if any(p.search(text) for p in patterns):
            if key in _RESOLUTION_VALUES:
                attrs.resolutions.add(key)
            elif key in _CODEC_VALUES:
                attrs.codecs.add(key)
            elif key in _SOURCE_VALUES:
                attrs.sources.add(key)
    attrs.cnsub = bool(CN_SUB_RE.search(text))
    attrs.specsub = bool(SPEC_SUB_RE.search(text))
    attrs.nosub = bool(NO_SUB_RE.search(text))
    attrs.free = bool(FREE_RE.search(text))
    attrs.hr = bool(HR_RE.search(text))
    attrs.hdr = bool(HDR_RE.search(text))
    for key, patterns in _AUDIO_COMPILED.items():
        if any(p.search(text) for p in patterns):
            attrs.audio.add(key)
    for key, patterns in _EFFECT_COMPILED.items():
        if any(p.search(text) for p in patterns):
            attrs.effects.add(key)
    attrs.official = bool(GROUP_RE.search(text))
    attrs.no_ad = bool(NO_AD_RE.search(text))
    attrs.trimmed = bool(TRIMMED_RE.search(text))

    badges: list[str] = []
    for key in ("4k", "1080p", "720p", "480p", "h264", "h265", "av1", "vc1", "xvid",
                "remux", "webdl", "bluray", "hdtv", "dvd", "tc"):
        if key in attrs.resolutions or key in attrs.codecs or key in attrs.sources:
            badges.append(_BADGE_LABEL[key])
    if attrs.specsub:
        badges.append("特效字幕")
    elif attrs.cnsub:
        badges.append("中文字幕")
    if attrs.nosub and not attrs.cnsub:
        badges.append("无字幕")
    if attrs.hdr:
        badges.append("HDR")
    if attrs.free:
        badges.append("FREE")
    if attrs.hr:
        badges.append("H&R")
    for key in ("aac", "ddp", "truehd", "atmos", "dts", "ac3", "avs3", "cn_audio"):
        if key in attrs.audio:
            badges.append(_AUDIO_BADGE[key])
    for key in ("10bit", "60fps"):
        if key in attrs.effects:
            badges.append(key)
    if attrs.official:
        badges.append("官组")
    if attrs.no_ad:
        badges.append("广告已删")
    if attrs.trimmed:
        badges.append("精简版")
    attrs.badges = list(dict.fromkeys(badges))
    return attrs


def attrs_from_public(raw: Any) -> TorrentAttrs:
    """把 TorrentItem.public() 里的 attrs 字典还原为可匹配对象。"""
    if isinstance(raw, TorrentAttrs):
        return raw
    if not isinstance(raw, dict):
        return TorrentAttrs()
    return TorrentAttrs(
        resolutions=set(raw.get("resolutions") or []),
        codecs=set(raw.get("codecs") or []),
        sources=set(raw.get("sources") or []),
        audio=set(raw.get("audio") or []),
        effects=set(raw.get("effects") or []),
        cnsub=bool(raw.get("cnsub")),
        specsub=bool(raw.get("specsub")),
        nosub=bool(raw.get("nosub")),
        free=bool(raw.get("free")),
        hr=bool(raw.get("hr")),
        hdr=bool(raw.get("hdr")),
        official=bool(raw.get("official")),
        no_ad=bool(raw.get("no_ad")),
        trimmed=bool(raw.get("trimmed")),
        badges=list(raw.get("badges") or []),
    )


MAX_FALLBACKS = 2


def parse_fallbacks(raw: Any) -> list["RuleSet"]:
    """替代规则：主规则没命中时依次降级尝试，最多 2 条。

    兼容 dict（单条）/ list（多条）/ JSON 字符串；空规则或非法规则一律丢掉，
    免得「替代规则 = 不限」把硬规格悄悄放成什么都能下。
    """
    import json

    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else []
        except Exception:
            return []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[RuleSet] = []
    for item in raw:
        if len(out) >= MAX_FALLBACKS:
            break
        try:
            rs = RuleSet(**item) if isinstance(item, dict) else RuleSet()
        except Exception:
            continue
        if not rs.is_empty():
            out.append(rs)
    return out


def rule_chain(sub: dict) -> list[tuple[str, "RuleSet"]]:
    """「优先 1，替代 2」的执行链：主规则 → 替代 1 → 替代 2。"""
    chain = [("主规则", parse_rules((sub or {}).get("rules")))]
    for i, rs in enumerate(parse_fallbacks((sub or {}).get("fallback_rules")), 1):
        chain.append((f"替代{i}", rs))
    return chain


_REASON_TEXT = {
    "分辨率不符": "分辨率不符",
    "编码不符": "编码不符",
    "来源不符": "来源不符",
    "无中文字幕": "无中文字幕",
    "无特效字幕": "无特效字幕",
    "字幕不全": "字幕不全",
    "无字幕": "无字幕",
    "非促销": "非免费/促销",
    "H&R": "H&R",
    "无 HDR": "无 HDR",
    "含 HDR": "含 HDR",
    "音轨不符": "音轨不符",
    "画质不符": "画质不符",
    "非官组": "非官组",
    "含广告": "含广告",
    "精简版": "精简版",
    "体积未知": "体积未知",
    "体积过小": "体积过小",
    "体积过大": "体积过大",
    "做种未知": "做种未知",
    "做种不足": "做种不足",
    "完成数未知": "完成数未知",
    "完成数不足": "完成数不足",
    "媒体库已有单集，跳过整季包": "整季包（库里已有单集）",
    "整季包不含待补集": "整季包不含待补集",
}


_CODEC_LABEL = {"h264": "H.264", "h265": "H.265", "av1": "AV1",
                "vc1": "VC-1", "xvid": "XviD"}

# 不是「规格不符」的淘汰原因：资源本身就不是这部剧（集数不对、电影/剧场版混进来、
# 体积和集数对不上的假整季包）。这类种子不能拿它的分辨率/编码去算「站点实际规格」，
# 更不能触发自动换编码——否则一部 1080p/H.264 的电影会让规则被改成 H.264。
_NOT_SPEC_REASONS = (
    "关键词/集数不符",
    "电影/剧场版资源，不是剧集",
    "整季包体积和集数对不上（像电影/单集）",
)


def _not_a_spec_candidate(row: dict) -> bool:
    return (bool(row.get("duplicate"))
            or str(row.get("reason") or "") in _NOT_SPEC_REASONS)


def _codec_resolution_advice(rejected: list[dict], rules: "RuleSet") -> str:
    """规则同时限分辨率和编码时，说清站点真实的「分辨率/编码」组合。

    典型坑：用户要「1080p + H.265」，站点却是「1080p 全是 H.264、H.265 全是 4K」。
    单看「被挡原因：编码不符」看不出永远无命中；这里把站点实际组合摆出来，
    并点明没有任何组合能同时满足规则，用户一眼就知道该放宽编码还是分辨率。

    返回形如 ``站点资源是 1080p/H.264(22条)、4K/H.265(29条)，没有同时满足
    1080p+H.265 的组合``；无矛盾或无可分析组合时返回空串。纯函数，便于单测。
    """
    from collections import Counter

    try:
        rs = parse_rules(rules)
    except Exception:
        return ""
    want_res = set(rs.resolutions or [])
    want_codec = set(rs.codecs or [])
    if not want_res or not want_codec:
        return ""  # 只限了其中一维，组合分析无意义
    combos: Counter[tuple[str, str]] = Counter()
    for row in rejected or []:
        if _not_a_spec_candidate(row):
            continue
        attrs = attrs_from_public(row.get("attrs") or {})
        if not attrs.resolutions or not attrs.codecs:
            continue
        # 每个资源可能有多个分辨率/编码标签，全部计入组合，避免漏掉
        for res in attrs.resolutions:
            for codec in attrs.codecs:
                combos[(str(res), str(codec))] += 1
    if not combos:
        return ""
    # 站点是否已有「同时满足规则分辨率和编码」的组合
    if any(res in want_res and codec in want_codec for res, codec in combos):
        return ""
    # 组合说明只在「错位」时才有价值：站点既有「分辨率符合」的资源、又有
    # 「编码符合」的资源，但它们从不凑在一起（如 1080p 全是 H.264、H.265 全是
    # 4K）。此时单看「编码不符/分辨率不符」都看不出永远无命中的真相，必须摆组合。
    # 若所有资源只是纯分辨率或纯编码不符（如全是 4K/H.265、规则要 1080p/H.265），
    # 走回原来的分辨率分布说明更直接，这里不抢话。
    has_match_res = any(res in want_res for res, _ in combos)
    has_match_codec = any(codec in want_codec for _, codec in combos)
    if not (has_match_res and has_match_codec):
        return ""
    res_label = {"4k": "4K", "1080p": "1080p", "720p": "720p", "480p": "480p/SD"}
    combo_bits = [f"{res_label.get(r, r)}/{_CODEC_LABEL.get(c, c)}({n}条)"
                  for (r, c), n in combos.most_common(4)]
    want_res_txt = "/".join(res_label.get(x, x) for x in sorted(want_res))
    want_codec_txt = "/".join(_CODEC_LABEL.get(x, x) for x in sorted(want_codec))
    return (f"站点资源是 {'、'.join(combo_bits)}，"
            f"没有同时满足 {want_res_txt}+{want_codec_txt} 的组合")


def codec_swap_advice(rejected: list[dict], rules: "RuleSet") -> dict | None:
    """规则命中不了且是「分辨率×编码错位」时，给出可自动换的编码建议。

    用户要「1080p + H.265」，站点却是「1080p 全是 H.264、H.265 全是 4K」——
    永远无命中。此时若能明确判断「目标分辨率下站点只有另一种编码」，就建议把
    编码换成那种（保留分辨率优先，用户选的「自动调换默认是 1080p 为主」）。

    返回 ``{"from": "h265", "to": "h264", "label": "H.264", "reason": "…"}``；
    无法明确（规则不唯一 / 目标分辨率下编码不唯一 / 已有满足组合）时返回 None。
    纯函数，便于单测。
    """
    from collections import Counter

    try:
        rs = parse_rules(rules)
    except Exception:
        return None
    want_res = [str(x).lower() for x in (rs.resolutions or [])]
    want_codec = [str(x).lower() for x in (rs.codecs or [])]
    # 只有「规则同时唯一限定了分辨率和编码」才好自动换；多选时别乱动
    if len(want_res) != 1 or len(want_codec) != 1:
        return None
    res, codec = want_res[0], want_codec[0]
    combos: Counter[tuple[str, str]] = Counter()
    for row in rejected or []:
        if _not_a_spec_candidate(row):
            continue
        attrs = attrs_from_public(row.get("attrs") or {})
        if not attrs.resolutions or not attrs.codecs:
            continue
        for r in attrs.resolutions:
            for c in attrs.codecs:
                combos[(str(r), str(c))] += 1
    if not combos:
        return None
    # 已有「规则分辨率+规则编码」的组合 → 无需换，是别的原因被挡
    if any(r == res and c == codec for r, c in combos):
        return None
    # 目标分辨率下出现的编码集合：必须非空、且唯一（错位才明确）
    at_res = {c for r, c in combos if r == res}
    if not at_res or len(at_res) != 1:
        return None
    new_codec = at_res.pop()
    if new_codec == codec:
        return None
    return {
        "from": codec,
        "to": new_codec,
        "label": _CODEC_LABEL.get(new_codec, new_codec.upper()),
        "reason": (f"站点资源是 "
                   f"{'、'.join(f'{r}/{_CODEC_LABEL.get(c, c)}({n}条)' for (r, c), n in combos.most_common(4))}，"
                   f"没有同时满足 {res}+{_CODEC_LABEL.get(codec, codec)} 的组合，"
                   f"而目标分辨率 {res} 下只有 {_CODEC_LABEL.get(new_codec, new_codec)}"),
    }


def fallback_advice(rejected: list[dict], rules: "RuleSet") -> str:
    """主规则 0 命中时，说清「站点到底有什么、卡在哪一维度」。

    返回 ``4K(12条)`` 这种人能读的摘要；没有可用规格时返回空串。纯函数，便于单测。
    只对「关键词/集数对得上、只是规格不符」的资源给建议，避免拿不相干的种子
    忽悠用户放宽规则。

    以前只数分辨率，于是出现「站点实际有 1080p(1条)，主规则限 1080p」这种
    自相矛盾的提示（真实原因是编码/来源/字幕不符，用户以为插件坏了）。
    现在同时给出各维度被挡的条数，并且**主规则本来就限 1080p、站点也只有
    1080p 时不再重复写「主规则限 1080p」**。
    """
    from collections import Counter

    counts: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    for row in rejected or []:
        if _not_a_spec_candidate(row):
            continue
        attrs = attrs_from_public(row.get("attrs") or {})
        for res in attrs.resolutions:
            counts[res] += 1
        why = str(row.get("reason") or "").strip()
        if why and why in _REASON_TEXT:
            reasons[_REASON_TEXT[why]] += 1
    if not counts and not reasons:
        return ""
    label = {"4k": "4K", "1080p": "1080p", "720p": "720p", "480p": "480p/SD"}
    bits = [f"{label.get(k, k)}({v}条)" for k, v in counts.most_common(3)]
    want_res = [str(x).lower() for x in (parse_rules(rules).resolutions or [])]
    want = "/".join(label.get(x, x) for x in want_res)
    parts: list[str] = []
    # v1.10.94：分辨率×编码组合矛盾。规则同时限分辨率和编码时，站点资源往往是
    # 「1080p 全是 H.264、H.265 全是 4K」这种错位组合，单看「被挡原因：编码不符」
    # 根本看不出永远无命中的真相。这里把站点真实的「分辨率/编码」组合摆出来，
    # 并点明没有任何组合能同时满足规则，用户一眼就懂该放宽哪一维。
    combo = _codec_resolution_advice(rejected, rules)
    if combo:
        # 组合说明信息量更大（含分辨率+编码），直接用它，不再重复单纯分辨率分布
        parts.append(combo)
    elif bits:
        parts.append(f"站点实际有 {'、'.join(bits)}")
    # 被挡的真实维度：编码 / 来源 / 字幕 / 促销…（分辨率不符就不重复说了）
    dims = [f"{k} {v} 条" for k, v in reasons.most_common(3) if k != "分辨率不符"]
    if dims:
        parts.append("被挡原因：" + "、".join(dims))
    # 只有「站点规格确实超出主规则」时才补这句；两者一致就是自相矛盾
    if want and bits:
        site_res = {str(k).lower() for k in counts}
        if not site_res <= set(want_res):
            parts.append(f"主规则限 {want}")
    elif want:
        parts.append(f"主规则限 {want}")
    return "，".join(parts)


def match_rules(
    attrs: TorrentAttrs | dict[str, Any],
    rules: RuleSet,
    *,
    size_gb: float | None = None,
    seeders: int | None = None,
    grabs: int | None = None,
) -> tuple[bool, str]:
    """不同维度 AND，同维度 OR。返回 (是否通过, 淘汰原因)。"""
    attrs = attrs_from_public(attrs)
    rules = parse_rules(rules)
    if rules.resolutions and not (attrs.resolutions & set(rules.resolutions)):
        return False, "分辨率不符"
    if rules.codecs and not (attrs.codecs & set(rules.codecs)):
        return False, "编码不符"
    if rules.sources and not (attrs.sources & set(rules.sources)):
        return False, "来源不符"
    if rules.subtitle == "cnsub" and not attrs.cnsub:
        return False, "无中文字幕"
    if rules.subtitle == "specsub" and not attrs.specsub:
        return False, "无特效字幕"
    if rules.subtitle == "both" and not (attrs.cnsub and attrs.specsub):
        return False, "字幕不全"
    if rules.subtitle == "exclude_nosub" and attrs.nosub and not attrs.cnsub:
        return False, "无字幕"
    if rules.promotion == "free" and not attrs.free:
        return False, "非促销"
    if rules.promotion == "no_hr" and attrs.hr:
        return False, "H&R"
    if rules.hdr == "require" and not attrs.hdr:
        return False, "无 HDR"
    if rules.hdr == "exclude" and attrs.hdr:
        return False, "含 HDR"
    if rules.audio and not (attrs.audio & set(rules.audio)):
        return False, "音轨不符"
    if rules.effect and not (attrs.effects & set(rules.effect)):
        return False, "画质不符"
    if rules.group == "official" and not attrs.official:
        return False, "非官组"
    if rules.edition == "no_ad" and not attrs.no_ad:
        return False, "含广告"
    if rules.edition == "exclude_trimmed" and attrs.trimmed:
        return False, "精简版"
    if rules.min_size_gb is not None:
        if size_gb is None:
            return False, "体积未知"
        if size_gb < rules.min_size_gb:
            return False, "体积过小"
    if rules.max_size_gb is not None:
        if size_gb is None:
            return False, "体积未知"
        if size_gb > rules.max_size_gb:
            return False, "体积过大"
    if rules.min_seeders is not None:
        if seeders is None:
            return False, "做种未知"
        if seeders < rules.min_seeders:
            return False, "做种不足"
    if rules.min_grabs is not None:
        if grabs is None:
            return False, "完成数未知"
        if grabs < rules.min_grabs:
            return False, "完成数不足"
    return True, ""
