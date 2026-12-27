"""订阅输入模型与关键词/集数匹配。纯逻辑，可在 MP 之外单测。"""
from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .rules import RuleSet

TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class SubscriptionIn(BaseModel):
    """一条订阅。site_ids 存 MP 站点域名（domain），downloader_id 存 MP 下载器名。"""

    name: str = Field(min_length=1, max_length=200)
    kind: Literal["series", "movie"] = "series"
    # 第几部 / 第几季：有些剧分多部，靠它区分搜索关键词（剧名 + 第N部）
    season: int | None = None
    site_ids: list[str] = Field(default_factory=list)
    include_words: str = ""
    exclude_words: str = ""
    ep_start: int | None = None
    ep_end: int | None = None
    # 已提交过下载的集数台账：补搜只找「第一个还没下到的集」，避免重复下载
    delivered_eps: list[int] = Field(default_factory=list)
    # 媒体库当前已入库集数缓存（卡片显示用；删掉的集不在里面，但台账仍保留，不回头重下）
    library_eps: list[int] = Field(default_factory=list)
    # 电影专用：媒体库里有没有这部（电影没有季集，不能数集数，只能判存在）
    lib_in: bool = False
    rules: RuleSet = Field(default_factory=RuleSet)
    # 替代规则：主规则 0 命中时按顺序降级再筛一次（优先 1、替代 2）。
    # 最多 2 条，空规则丢掉，免得「替代 = 不限」把硬规格悄悄放宽。
    fallback_rules: list[RuleSet] = Field(default_factory=list)
    # 优先整季包：媒体库里还没有单集时先找整季包一次盖住多集；已有单集就只补缺集。
    # 关掉则始终按缺集下单集，不下整季包。
    pack_first: bool = True
    # 完结规格变通总开关：默认开。订阅的集数区间全部播完（TMDB 显示已全部播完）后，
    # 若站点里主规则规格的种子不全，自动切到 1080p / 4K 里集数更全的那个规格下，
    # 剩 ≤3 集再按同一发布组补齐。关掉就严格按主规则；还没播完 / 追更中不做规格切换。
    season_switch: bool = True
    # 兼容老订阅数据里的旧字段名（语义已升级为「完结规格变通」）
    auto_fill: bool = True
    # 下载完到点自动删除：单条订阅开关（默认关）。到点后删下载器里的种子任务
    # 和视频文件；全局开关（固定设置）打开时所有订阅 / 资源都删，不看这个开关。
    auto_delete: bool = False
    downloader_id: str = ""
    qb_category: str = ""
    save_path: str = ""
    # recommend = 按 TMDB 推荐时间（recommend_date 那天起每天守候，不手动定星期几几点）
    # daily 是早期默认值，v1.10.5 起启动时自动搬成 recommend，保留字面量只为兼容老数据
    schedule_mode: Literal["recommend", "daily", "weekly", "interval"] = "recommend"
    # 默认晚上 19:00：TMDB 的推荐更新日只有「哪天」，真正出种多在当晚 19 点前后，
    # 凌晨 3 点去搜往往比首播晚了半天，免费种子的窗口已经过了。
    schedule_time: str = "19:00"
    schedule_weekday: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"] = "mon"
    schedule_interval: int = 120
    # 本轮没搜到（还没更新）时，每 retry_interval 分钟再搜一次，
    # 连续重试不超过 retry_window 分钟，避免整天挂着空转。
    retry_interval: int = 10
    retry_window: int = 120
    # 每轮有结果时推送到 MP 通知（QQ / 微信 / TG 等，取决于 MP 里的通知配置）
    notify: bool = True
    enabled: bool = False
    # 推荐更新时间：默认取 TMDB 下一集播出日期（真实时间），用户可在表单里自己改。
    # 只作参考展示，不强制驱动调度——用户说「这个是推荐时间真实时间让我可以自己选择」。
    recommend_date: str = ""
    # TMDB 播出状态缓存：airing=还在更，finished=整季已播完，unknown=查过但没播出日，""=还没查
    air_state: Literal["", "airing", "finished", "unknown"] = ""
    # 已完结归档：订阅区间全部下完、且 TMDB 这一季也播完了，就自动挪进「已完结」分区。
    # 归档只作记录：不再进调度器、不再补搜，看完把文件删了也不会重新下载、不会回到订阅中。
    archived: bool = False
    # 归档时间（仅展示/追溯用）
    archived_at: str = ""

    @field_validator("fallback_rules")
    @classmethod
    def valid_fallbacks(cls, v: list[RuleSet]) -> list[RuleSet]:
        return [r for r in (v or [])[:2] if not r.is_empty()]

    @field_validator("recommend_date")
    @classmethod
    def valid_recommend(cls, v: str) -> str:
        v = (v or "").strip()
        if v and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
            raise ValueError("推荐更新时间格式必须为 YYYY-MM-DD")
        return v

    @field_validator("name", "include_words", "exclude_words", "qb_category", "downloader_id")
    @classmethod
    def strip_text(cls, v: str) -> str:
        return v.strip()

    @field_validator("site_ids")
    @classmethod
    def clean_sites(cls, v: list[str]) -> list[str]:
        return list(dict.fromkeys(str(x).strip() for x in (v or []) if str(x).strip()))

    @field_validator("save_path", "qb_category")
    @classmethod
    def safe_path(cls, v: str) -> str:
        v = v.strip()
        if ".." in v:
            raise ValueError("路径不允许包含 '..'")
        return v

    @field_validator("schedule_time")
    @classmethod
    def valid_time(cls, v: str) -> str:
        if not TIME_RE.match(v or ""):
            raise ValueError("时间格式必须为 HH:MM")
        return v

    @field_validator("schedule_interval")
    @classmethod
    def valid_interval(cls, v: int) -> int:
        if v < 5 or v > 10080:
            raise ValueError("间隔需在 5 ~ 10080 分钟之间")
        return v

    @field_validator("retry_interval")
    @classmethod
    def valid_retry_interval(cls, v: int) -> int:
        if v < 1 or v > 1440:
            raise ValueError("重试间隔需在 1 ~ 1440 分钟之间")
        return v

    @field_validator("retry_window")
    @classmethod
    def valid_retry_window(cls, v: int) -> int:
        if v < 0 or v > 10080:
            raise ValueError("重试总时长需在 0 ~ 10080 分钟之间，0 表示不重试")
        return v

    @field_validator("delivered_eps", "library_eps")
    @classmethod
    def clean_delivered(cls, v: list[int]) -> list[int]:
        out: list[int] = []
        for raw in v or []:
            try:
                num = int(raw)
            except (TypeError, ValueError):
                continue
            if 1 <= num <= 999 and num not in out:
                out.append(num)
        return sorted(out)

    @model_validator(mode="after")
    def valid_episode(self) -> "SubscriptionIn":
        for field in ("ep_start", "ep_end"):
            v = getattr(self, field)
            if v is not None and not (1 <= v <= 999):
                raise ValueError("集数需在 1 ~ 999 之间")
        if self.season is not None and not (0 <= self.season <= 99):
            raise ValueError("第几部需在 0 ~ 99 之间")
        if self.ep_start and self.ep_end and self.ep_start > self.ep_end:
            raise ValueError("起始集不能大于结束集")
        return self


def split_words(raw: str) -> list[str]:
    parts = re.split(r"[,，]", raw or "")
    return list(dict.fromkeys(p.strip().lower() for p in parts if p.strip()))


EPISODE_PATTERNS = (
    re.compile(r"[sS]\d{1,2}[eE](\d{1,3})"),
    re.compile(r"[eE][pP]?(\d{1,3})(?!\d)"),
    re.compile(r"第\s*(\d{1,3})\s*[集话話]"),
    # 裸数字集号（站点常补零：Show S01 2021 0289 1080p / Show [289] / Show 289 2160p）。
    # 允许前导零（0*\d{1,3}），前后必须是分隔符或边界，避免把 2021 年份、2160/1080
    # 分辨率、720p 里的编码当集号——这些要么后跟数字/p，要么超出 \d{1,3} 吃不下。
    re.compile(r"[\[【\s](0*\d{1,3})[\]】\s]"),
)

SEASON_PATTERNS = (
    re.compile(r"[sS](\d{1,2})[eE]\d{1,3}"),
    re.compile(r"第\s*([0-9一二三四五六七八九十]{1,3})\s*[季部]"),
    re.compile(r"\bS(\d{1,2})\b(?!\d)"),
)

_CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
           "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


# ---------------------------------------------------------------- 整季包（Season Pack）集数识别
# 整季包和单集是两种东西：单集标题带 S01E03 / 第3集，整季包带 Season 1 / 全集 /
# E01-E12 / 1-12集。以前统一走 parse_episode，整季包认不出集数就被「关键词/集数不符」
# 挡掉，或者被 [12] 这种裸数字误认成第 12 集。这里单独识别它覆盖哪些集。
_PACK_RANGE_PATTERNS = (
    # E01-E12 / EP01~EP12 / S01E01-S01E12
    re.compile(r"[sS]\d{1,2}[eE](\d{1,3})\s*[-~～至]\s*(?:[sS]\d{1,2}[eE])?(\d{1,3})(?!\d)", re.I),
    re.compile(r"[eE][pP]?(\d{1,3})\s*[-~～至]\s*[eE]?[pP]?(\d{1,3})(?!\d)", re.I),
    # 第1-12集 / 1-12集 / 01~12话
    re.compile(r"第?\s*(\d{1,3})\s*[-~～至]\s*(\d{1,3})\s*[集话話]", re.I),
    # 全12集 / 共 24 话
    re.compile(r"[全共]\s*(\d{1,3})\s*[集话話]", re.I),
    # [01-12] / 【1-12】
    re.compile(r"[\[【]\s*(\d{1,3})\s*[-~～至]\s*(\d{1,3})\s*[\]】]"),
    # 裸数字区间（站点分季打包最常这么写）：S01 2023 1-50 / 51-100 / 101-200 1080p
    # 必须要求前后是分隔符或字符串边界，避免把 1080p 的 "080"、编码里的数字当区间。
    re.compile(
        r"(?<![\d])(\d{1,3})\s*[-~～至]\s*(\d{1,3})(?![\d]|p\b|P\b)", re.I),
)
_PACK_WORDS = re.compile(
    r"complete|full[\s._-]*season|season[\s._-]*pack|boxset|box[\s._-]*set|"
    r"全季|整季|全集|合集|全\d{1,3}\s*[集话話]|第[0-9一二三四五六七八九十]{1,3}\s*[季部]|"
    r"\bseason\s*\d{1,2}\b", re.I
)
# 裸季号（Show.S01.1080p / Show.S01.2023.1080p）只是「弱整季标志」：
# 站点写 `Renegade Immortal S01 2023 172 1080p` 是第 172 集单集，写
# `A Record of a Mortals Journey S01 2023 1080p` 才是整季包——区别只在有没有独立集号。
# 以前把 \bs\d{1,2}\b 直接算整季词，单集同时得到 ep=172 和 pack=True，
# 库里已有单集时被「跳过整季包」整批挡掉，站点有资源却一直「还没更新」。
_PACK_WEAK_WORDS = re.compile(r"\bs\d{1,2}\b(?!\s*[eE]\d)", re.I)
# 裸季号后面跟的「独立数字」＝集号候选：S01 2023 206 / S01.206 / S01 2023 1080p(无)
# 只取 1~3 位、且不是年份/分辨率/编码的数字，避免把 2023、1080 当集号。
# 允许前导零（站点 300+ 集常补零写成 0289 / 00289）：0*\d{1,3} 吃到 289 并去零。
_LOOSE_EP_AFTER_SEASON = re.compile(
    r"\bs\d{1,2}\b(?!\s*[eE]\d)(?:\s*[.\-_ ]\s*(?:19|20)\d{2})?"
    r"\s*[.\-_ ]\s*(0*\d{1,3})(?!\d)",
    re.I,
)
_MAX_PACK_EPS = 999

# 电影 / 剧场版标记：带这些词的种子是电影，不是剧集的单集或整季包。
# 用户实测：订阅「完美世界」280-338 集，站点一条 2026 年电影
# 「完美世界剧场版 九劫焚天 完美世界 剧场版之九劫焚天_完美世界之九劫焚天 完美世界剧场版 第二部 Perfect World」
# 标题里的「第二部」被 _PACK_WORDS 的 第X部 当成整季词 → 认成覆盖 280-338 的整季包，
# 2 GB 的电影被提交下载，9 集台账直接记成已下、已下载资源记成 59 集。
_MOVIE_MARKERS = re.compile(
    r"剧场版|劇場版|映画|映畫|电影版|電影版|大电影|大電影|动画电影|動畫電影|"
    r"院线电影|网络电影|\bmovie\b|\btheatrical\b|\bfeature\s+film\b",
    re.I,
)


def looks_like_movie(title: str) -> bool:
    """片名写明「剧场版 / Movie / 大电影」：这是电影，不能当剧集的单集或整季包。"""
    return bool(_MOVIE_MARKERS.search(str(title or "")))


# 正片之外的衍生标记：订阅的是《完美世界》，资源却是《完美世界 特别篇 / 番外 / 总集篇》，
# 片名包含订阅名也照样不是同一部，整理时不能硬按订阅身份入库。
_EXTRA_EDITION = re.compile(
    r"剧场版|劇場版|映画|映畫|电影版|電影版|大电影|大電影|动画电影|動畫電影|"
    r"院线电影|网络电影|特别篇|特別篇|特别版|特別版|番外|总集篇|總集篇|"
    r"导演剪辑|導演剪輯|剧场|劇場",
    re.I,
)

# 比对片名前先把这些噪声去掉：季集号、分辨率、编码、年份等
_TITLE_NOISE = re.compile(
    r"(?i)(?:s\d{1,2}e\d{1,4}|s\d{1,2}(?![a-z])|ep?\d{1,4}|"
    r"第\s*[0-9零一二三四五六七八九十百]{1,4}\s*[集话話期季部]|"
    r"2160p|1080p|720p|480p|4k|8k|web-?dl|webrip|blu-?ray|bdrip|hdtv|"
    r"h\.?264|h\.?265|x264|x265|hevc|avc|aac|ddp?|dts|flac|10bit|hdr10?|"
    r"(?<!\d)(?:19|20)\d{2}(?!\d))"
)
# 订阅名末尾的「第X季 / 第X部 / Season N」不算片名的一部分
_SUB_TAIL = re.compile(
    r"(?i)\s*(?:第\s*[0-9零一二三四五六七八九十]{1,3}\s*[季部]|season\s*\d{1,2})\s*$"
)


def _name_key(text: str) -> str:
    return "".join(re.findall(r"[0-9a-z\u4e00-\u9fff]+", str(text or "").lower()))


def resource_mismatch(resource_title: str, sub_title: str,
                      kind: str = "series") -> str:
    """比对「下载到的资源名」和「订阅的片名」：对不上返回原因，对得上返回空串。

    用户实测：订阅《完美世界》，下到的却是《完美世界剧场版 九劫焚天 第二部》，
    自动重整还按订阅身份硬把它当成《完美世界》入库。片名差这么多就不该重整，
    更不能记成已下——宁可停下让用户看，也不把别的片塞进订阅的媒体库。
    """
    title = str(resource_title or "").strip()
    sub = str(sub_title or "").strip()
    if not title or not sub:
        return ""  # 没片名可比，不硬判，交给原有的 TMDB 身份校验
    if kind != "movie":
        m = _MOVIE_MARKERS.search(title)
        if m and not _MOVIE_MARKERS.search(sub):
            return "电影/剧场版资源，不是订阅的剧集"
        m = _EXTRA_EDITION.search(title)
        if m and not _EXTRA_EDITION.search(sub):
            return f"资源是「{m.group(0)}」衍生版，不是订阅的正片"
    tkey = _name_key(_TITLE_NOISE.sub(" ", title))
    skey = _name_key(_SUB_TAIL.sub("", sub))
    if not skey:
        return ""
    if skey in tkey:
        return ""
    # 中文订阅名遇到站点只写英文原名（如「古乐风华录」→ The Melody of Love）：
    # 资源标题一个中文都没有时不硬判，和 match_title 的处理一致
    has_cjk_sub = bool(re.search(r"[\u4e00-\u9fff]", skey))
    has_cjk_title = bool(re.search(r"[\u4e00-\u9fff]", tkey))
    if has_cjk_sub and not has_cjk_title:
        return ""
    # 英文片名按词比：至少一个 3 个字母以上的词出现就算对得上（大小写/标点已归一）
    for word in re.findall(r"[a-z]{3,}", skey):
        if word in tkey:
            return ""
    return f"片名对不上（资源《{title[:24] + ('…' if len(title) > 24 else '')}》≠ 订阅《{sub}》）"


def episode_coverage(
    title: str, ep_start: int | None = None, ep_end: int | None = None,
    total_eps: int | None = None,
) -> tuple[bool, list[int]]:
    """单独识别整季包覆盖的集数。返回 (是不是整季包, 覆盖集数列表)。

    单集资源一律返回 (False, [])；整季包再按订阅区间裁剪，避免把订阅范围外的集
    算进台账（订阅 165-200，就不能因为一个 1-200 的合集把 1-164 全记成已下）。
    """
    text = str(title or "")
    # 电影 / 剧场版不是剧集：先挡掉，免得「剧场版 第二部」里的「第二部」被 第X部
    # 当成整季词，把整个订阅区间误算成覆盖。
    if looks_like_movie(text):
        return False, []
    has_range = any(p.search(text) for p in _PACK_RANGE_PATTERNS)
    # 只用「S01E03 / EP03 / 第3集」这种明确单集格式判单集：parse_episode 里的
    # 裸数字规则会把 "Season 1" 的 " 1 "、E01-E12 的 "E01" 也认成集号。
    strict_ep = None
    for pattern in EPISODE_PATTERNS[:3]:
        m = pattern.search(text)
        if m:
            try:
                strict_ep = int(m.group(1))
            except (TypeError, ValueError):
                pass
            break
    # 有明确单集号且没有集数范围，就是单集——哪怕标题里写了「第一季 第3集」
    if not text or (strict_ep is not None and not has_range):
        return False, []

    def _span() -> tuple[int, int]:
        start = int(ep_start or 0) or 1
        end = int(ep_end or 0) or int(total_eps or 0) or 0
        if end and end >= start:
            return start, end
        return 0, 0

    lo, hi = _span()
    if not hi:
        return False, []
    scope = set(range(lo, hi + 1))

    # 站点常把年份粘在季号后面（S01 2023 206 / S01 2023 1080p），这种写法里
    # 独立出现的数字可能正是集号。有集号就按单集处理，绝不判成整季包。
    loose_ep = None
    if not has_range and _PACK_WEAK_WORDS.search(text):
        m = _LOOSE_EP_AFTER_SEASON.search(text)
        if m:
            try:
                loose_ep = int(m.group(1))
            except (TypeError, ValueError):
                loose_ep = None
        if loose_ep is not None and not (1 <= loose_ep <= _MAX_PACK_EPS):
            loose_ep = None
    if loose_ep is not None:
        return False, []

    has_strong = bool(_PACK_WORDS.search(text))
    if not (has_range or has_strong or _PACK_WEAK_WORDS.search(text)):
        return False, []

    ranged: set[int] = set()
    range_seen = False
    for pattern in _PACK_RANGE_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        try:
            groups = [g for g in m.groups() if g]
            # 「全12集」只给一个数字，意思是 1-12 集；范围型给两个数字
            a, b = (1, int(groups[0])) if len(groups) == 1 else (
                int(groups[0]), int(groups[1]))
        except (TypeError, ValueError, IndexError):
            continue
        if not (1 <= a <= b <= _MAX_PACK_EPS) or b - a > 500:
            continue
        range_seen = True
        ranged = {e for e in range(a, b + 1) if e in scope}
        break
    if range_seen:
        # v1.10.91：标题写明了集数范围就以它为准。范围落在订阅区间外（订阅 280-338、
        # 资源是「第001-118集」）就是「不含待补集」，返回 (True, []) 让上层淘汰；
        # 绝不能退回去按整个订阅区间认定覆盖——那会把 1-118 的包当成 280-338 整季包提交。
        return True, sorted(ranged)
    # 没有明确集数范围，但有整季词（Season 1 / 全集 / Complete）或裸季号 S01：
    # 按订阅区间认定覆盖，之后由选种器只挑真正缺的集。
    if has_strong or _PACK_WEAK_WORDS.search(text):
        return True, sorted(scope)
    return False, []


_SPEC_TAIL = re.compile(
    r"^(?:[0-9]{3,4}p|[248]k|4k|web[-._]?dl|webrip|bluray|blu[-._]ray|remux|hdtv|"
    r"dvdrip|h\.?26[45]|x26[45]|hevc|avc|aac|ac3|ddp?[0-9.]*|flac|atmos|truehd|"
    r"10bit|8bit|hdr[0-9]*|sdr|dv|dovi|chs|cht|eng|gb|big5|"
    r"内嵌|中字|中文字幕|国语|双语|简中|繁中|国配|粤语)$", re.I)
_TAIL_EP = re.compile(r"^(?:[sS]\d{1,2}[eE]\d{1,4}|[eE][pP]?\d{1,4}|\d{1,3})$")
_YEAR = re.compile(r"^(?:19|20)\d{2}$")
_SEASON_TOKEN = re.compile(r"^[sS]\d{1,2}$")


def short_title(title: str, limit: int = 28) -> str:
    """把种子标题压短，但绝不把集号截掉。

    运行记录里以前直接 ``title[:28]``，结果 ``Renegade Immortal S01 2023 172
    1080p`` 被切成 ``Renegade Immortal S01 2023 1``、``A Good Day to Ascend
    S01E2026`` 被切成 ``A Good Day to Ascend S01E202``——用户看到「第 1 集 /
    第 202 集 关键词/集数不符」，而种子实际是第 172 / 26 集，记录自己打自己的脸。
    这里先剥掉尾部规格词（1080p/WEB-DL/H265…），再保证集号原样保留。
    """
    text = " ".join(str(title or "").split())
    if len(text) <= limit:
        return text
    tokens = text.split(" ")
    # 1) 剥尾部规格词，标题变短往往就够了
    while len(" ".join(tokens)) > limit and len(tokens) > 1 and _SPEC_TAIL.match(tokens[-1]):
        tokens.pop()
    out = " ".join(tokens)
    if len(out) <= limit:
        return out
    # 2) 末尾若是集号（172 / S01E26 / EP26），整段保留，只压前面的剧名。
    #    注意排除年份（2023）和裸季号（S01）——它们不是集号，压掉才不误导。
    tail = tokens[-1] if len(tokens) > 1 else ""
    if (tail and _TAIL_EP.match(tail) and not _YEAR.match(tail)
            and not _SEASON_TOKEN.match(tail) and len(tail) + 4 <= limit):
        head = " ".join(tokens[:-1])
        room = limit - len(tail) - 2          # 留出 "… "
        if len(head) > room:
            head = head[:room]
            if " " in head:
                head = head[:head.rfind(" ")]
        return f"{head.rstrip(' ._-')}… {tail}"
    # 3) 兜底：按词边界截断
    cut = out[:limit]
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(" ._-") + "…"


def parse_season(title: str) -> int | None:
    """从标题里解析第几季/第几部；认不出就返回 None（按不限制处理）。"""
    text = title or ""
    for pattern in SEASON_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        raw = m.group(1)
        if raw.isdigit():
            num = int(raw)
        elif raw in _CN_NUM:
            num = _CN_NUM[raw]
        elif raw.startswith("十"):
            num = 10 + (_CN_NUM.get(raw[1:], 0) if len(raw) > 1 else 0)
        else:
            continue
        if 0 <= num <= 99:
            return num
    return None


def next_episode(sub: dict) -> int | None:
    """下一个要下的集数：区间内**第一个还没下到**的集；电影或区间补完返回 None。

    这里用「第一个缺失集」而不是「最高集 + 1」。原因（11/27 用户反馈）：
    订阅《大夏守墓人》1-59，台账里下过 7~13、19、20，但 1~6、14~18 从未下过。
    水位式（最高 20 + 1 = 21）会让 1~6、14~18 永远补不上，从第 1 集开始订阅却
    直接从 21 追，明显不对。

    防重下的关键不在这个函数，而在 _sync_library：它每轮把「媒体库存量 ∪ 下载/转移
    历史」并进 delivered_eps，所以「下到过、后来看完删掉」的集仍留在台账里，不会被
    当成缺失。真正会重下的只有「下过且 MP 下载/转移记录也被清」的极端情况。
    """
    if (sub.get("kind") or "series") == "movie":
        return None
    start = int(sub.get("ep_start") or 1)
    end = int(sub.get("ep_end") or 999)
    done = {int(x) for x in (sub.get("delivered_eps") or [])}
    for ep in range(start, end + 1):
        if ep not in done:
            return ep
    return None


def recommend_from_air(air: dict) -> tuple[str, str]:
    """按 TMDB 播出表给出「推荐更新日」和「播出状态」。

    - 还没播的下一集优先（airing）：那天去站点最容易抓到免费种。
    - 整季已播完（如 Doctor X 12/12）：拿最后一集的播出日兜底（finished），
      不然「推荐更新」永远挂着红色的「未设置」，用户不知道该盯哪天。
    - TMDB 一个日期都没给（unknown）：留空，界面写「每天守候」，照常按天跑。
    """
    air = air or {}
    nxt = str(air.get("next_air_date") or "")
    last = str(air.get("last_air_date") or "")
    if nxt:
        return nxt, "airing"
    if last:
        return last, "finished"
    return "", "unknown"


# 「订阅区间是否播完」缓存口径版本：老缓存按整季算，升级后要重算一次
AIR_SCOPE_VERSION = 2


def _last_aired_day(scoped: list[dict], today: str) -> str:
    days = [str(r.get("air_date") or "")[:10] for r in scoped
            if str(r.get("air_date") or "")[:10] <= today]
    return max(days) if days else ""


def air_scope_state(sub: dict, air: dict, today: str = "") -> dict:
    """按订阅的集数区间 [ep_start, ep_end] 判断「我订阅的这些集」播完没有。

    用户规则（2026-12-21）：完结规格变通 / 卡片「已完成」只看**我订阅的区间**是否
    全部播完（对应表单里那句「已全部播完」），不能拿整季或整季包的完结状态顶替。
    例：订阅 280-338 的《完美世界》，第 289 集 12-31 才播 → 没播完，不变通；
    订阅 1-36 的《古风风华录》全部播完 → 才允许变通。
    整季还有别的集没播、但不在订阅区间内，也算「我订阅的这部分已播完」。

    返回 ``{"done": bool, "next_ep": int|None, "next_air_date": str,
    "last_air_date": str}``。
    """
    air = air or {}
    start = int(sub.get("ep_start") or 0) or 1
    end = int(sub.get("ep_end") or 0) or int(sub.get("total_eps") or 0) or 0
    today = today or date.today().isoformat()
    eps = [r for r in (air.get("eps") or []) if r.get("ep") and r.get("air_date")]
    scoped = [r for r in eps
              if int(r["ep"]) >= start and (not end or int(r["ep"]) <= end)]
    future = sorted((r for r in scoped if str(r["air_date"])[:10] > today),
                    key=lambda r: (str(r["air_date"])[:10], int(r["ep"])))
    if future:
        return {"done": False, "next_ep": int(future[0]["ep"]),
                "next_air_date": str(future[0]["air_date"])[:10],
                "last_air_date": _last_aired_day(scoped, today)}
    nxt = air.get("next_ep")
    nxt_date = str(air.get("next_air_date") or "")[:10]
    in_scope = bool(nxt) and int(nxt) >= start and (not end or int(nxt) <= end)
    if nxt and nxt_date > today and in_scope:
        return {"done": False, "next_ep": int(nxt), "next_air_date": nxt_date,
                "last_air_date": _last_aired_day(scoped, today)}
    if not scoped:
        # 播出表里没有一集落在订阅区间：判断不了「区间已播完」，保守当没完结，
        # 不启用完结变通（宁可严格按主规则等，也不能误判成完结放宽规格）。
        return {"done": False, "next_ep": None, "next_air_date": "",
                "last_air_date": ""}
    # 用户明确填了 ep_end：TMDB 播出表里连 ep_end 这一集都还没排到（已知最大集号
    # 小于 ep_end），说明订阅的区间后面还有没播/没公布的集（如完美世界订阅到 338，
    # TMDB 目前只排到 290）——不能当「我订阅的这几集已播完」，保守不变通。
    if sub.get("ep_end"):
        known_max = max(int(r["ep"]) for r in eps)
        if known_max < end:
            return {"done": False, "next_ep": None, "next_air_date": "",
                    "last_air_date": _last_aired_day(scoped, today)}
    return {"done": True, "next_ep": None, "next_air_date": "",
            "last_air_date": _last_aired_day(scoped, today)}


def episode_scope(sub: dict) -> dict:
    """订阅的集数区间：从第几集到第几集、一共几集、已下几集、还差几集。

    分母取「区间集数」而不是整季总集数：订阅《仙逆》165-200 时，
    卡片该显示「3/36」，不是「5/200」——200 是整季的总集数，跟这次任务无关。
    """
    # 电影没有集数：TMDB 给的 total_eps 是 1，照算就会得出「区间 1 集、还差 1 集」，
    # 卡片上挂一句「待补 1 集」并画一条永远填不满的进度条——电影就一集，没有「下次」。
    if (sub.get("kind") or "series") == "movie":
        return {"start": 0, "end": 0, "total": 0, "done": 0, "high": 0, "left": 0}
    start = int(sub.get("ep_start") or 0) or 1
    end = int(sub.get("ep_end") or 0) or int(sub.get("total_eps") or 0) or 0
    span = end - start + 1 if (end and end >= start) else 0
    done = sorted({int(x) for x in (sub.get("delivered_eps") or [])})
    in_scope = [ep for ep in done if ep >= start and (not end or ep <= end)]
    return {
        "start": start,
        "end": end,
        "total": span,
        "done": len(in_scope),
        # 区间内已下的最高集号 = 「下到第几集」。用户从中间开始订阅（如 10-30），
        # 只看「已下 12 集」看不出进度下到哪了，这个数字才直观。
        "high": in_scope[-1] if in_scope else 0,
        "left": max(0, span - len(in_scope)) if span else 0,
    }


def search_keyword(sub: dict) -> str:
    """站点搜索用的关键词：订阅名称本身。

    第几部不进关键词——很多站点的标题写法不统一，进关键词反而搜不到东西；
    季/部改在结果侧用 parse_season 过滤。
    """
    return str(sub.get("name") or "").strip()


def episode_progress(sub: dict) -> str:
    """补搜进度，例如「已下 3 集 / 共 36 集 · 下一个第 168 集」。

    不用「3/36」这种斜杠写法：和日期（11/21）长得一样，用户会看混。
    """
    if (sub.get("kind") or "series") == "movie":
        return "电影 · 下到即止"
    sc = episode_scope(sub)
    if not sc["done"]:
        return f"第 {sc['start']} 集起，一集一集补"
    nxt = next_episode(sub)
    if nxt is None:
        return (f"区间已补齐（共 {sc['total']} 集）" if sc["total"]
                else f"已下 {sc['done']} 集")
    total_text = f" / 共 {sc['total']} 集" if sc["total"] else ""
    return f"已下 {sc['done']} 集{total_text} · 下一个第 {nxt} 集"


def parse_episode(title: str) -> int | None:
    for pattern in EPISODE_PATTERNS:
        m = pattern.search(title or "")
        if m:
            num = int(m.group(1))
            if 1 <= num <= 999:
                return num
    return None


def parse_episode_in_range(title: str, ep_start: int | None = None,
                           ep_end: int | None = None,
                           total_eps: int | None = None) -> int | None:
    """带区间校正的集号解析：修「S01E2026」这种年份粘在集号后面被认成第 202 集。

    站点标题经常把年份直接贴在集号后面、中间不带空格：
    ``A Good Day to Ascend S01E2026 1080p``（实际是第 26 集 + 2026 年）。
    正则 ``S\\d{1,2}E(\\d{1,3})`` 会贪婪地先吃到 ``202``，于是目标第 26 集
    被判成「关键词/集数不符」，站点明明有资源却一直等——用户反馈的正是这种。

    这里只在「解析出的集号明显超出订阅区间」时才退化：把数字串的前缀逐位去掉，
    取第一个落回区间内的后缀（``2026`` → ``026`` → 26）。区间内解析出来的
    结果一律不动，避免把真正的第 202 集改坏。
    """
    text = str(title or "")
    plain = parse_episode(text)
    try:
        lo = int(ep_start or 0) or 1
        hi = int(ep_end or 0) or int(total_eps or 0) or 0
    except (TypeError, ValueError):
        return plain
    # 区间不清楚、或集号本来就在区间里：保持原样
    if not hi or (plain is not None and plain <= hi):
        return plain
    # 只在 SxxEyy / 第N集 这种「明确单集」格式上退化，裸数字规则容易误伤。
    # 注意 EPISODE_PATTERNS 里是 \d{1,3}，遇到 S01E2026 只会吃到 202，
    # 所以这里用宽松正则重新抓完整数字串，再按「区间上限的位数」截后缀。
    width = len(str(hi))
    loose = (
        re.compile(r"[sS]\d{1,2}[eE](\d+)"),
        re.compile(r"[eE][pP]?(\d+)"),
        re.compile(r"第\s*(\d+)\s*[集话話]"),
    )
    for pattern in loose:
        m = pattern.search(text)
        if not m:
            continue
        raw = m.group(1)
        if len(raw) <= width:
            break
        # 2026 → 26（区间 1-30）：集号 + 年份粘连时取等长后缀；
        # 落在区间内才认，否则按原值，不把真正的第 202 集改坏。
        try:
            num = int(raw[-width:])
        except (TypeError, ValueError):
            break
        if lo <= num <= hi:
            return num
        break
    return plain


_RES_LABELS = {"4k": "4K", "1080p": "1080p", "720p": "720p", "480p": "480p"}


def resolution_of(attrs: dict | None) -> str:
    """把 attrs 里的分辨率集合转成一行可读文本：['4k'] → '4K'。"""
    values = (attrs or {}).get("resolutions") or []
    out: list[str] = []
    for value in values:
        text = _RES_LABELS.get(str(value).lower(), str(value))
        if text and text not in out:
            out.append(text)
    return " / ".join(out)


def match_title(
    title: str,
    include_words: str,
    exclude_words: str,
    ep_start: int | None = None,
    ep_end: int | None = None,
    kind: str = "series",
    season: int | None = None,
    target_ep: int | Iterable[int] | None = None,
) -> tuple[bool, int | None]:
    """包含词全部命中、排除词一个都不命中、季/集数落在范围内。

    target_ep 有值时只认这几集（追更时是「已播未下的那几集」）。
    同一天连播两集时传 [2, 3]，一轮就能把两集都挑出来，不用等两轮。
    """
    low = (title or "").lower()
    # 中文剧名 vs 英文原名：很多站点用中文名能搜到，但种子标题只写英文原名
    # （如订阅「古乐风华录」→ 站点返回 "The Melody of Love S01E26 2160p"）。
    # MP 导入时把剧名放进 include，若硬性要求中文词出现在纯英文标题里，
    # 整季几十条种子会被判「关键词/集数不符」，all_rows 为空，规格变通和
    # 跨站点救助全都拿不到候选，出现「站点明明有资源却一条不下」。
    # 规则：纯中文包含词 + 标题完全无 CJK 时跳过该词（站点搜索已保证相关性）；
    # 标题有中文、或包含词是英文/数字时照旧严格校验，不误伤真正的关键词过滤。
    title_has_cjk = bool(re.search(r"[\u4e00-\u9fff]", title or ""))
    for word in split_words(include_words):
        if not word:
            continue
        word_is_cjk = bool(re.search(r"[\u4e00-\u9fff]", word))
        if word_is_cjk and not title_has_cjk:
            continue
        if word not in low:
            return False, None
    for word in split_words(exclude_words):
        if word in low:
            return False, None
    if kind == "movie":
        return True, None
    # 带区间解析：站点把年份贴在集号后面（S01E2026 = 第 26 集 + 2026 年）时
    # 会先被认成第 202 集，目标集永远对不上，站点有资源却一直「还没更新」。
    episode = parse_episode_in_range(title, ep_start, ep_end)
    if season is not None:
        found = parse_season(title)
        # 标题里能认出季/部且对不上，才排除；认不出的（纯集数命名）放行
        if found is not None and found != int(season):
            return False, episode
    if target_ep is not None:
        if isinstance(target_ep, int):
            wants = {target_ep}
        else:
            wants = {int(x) for x in target_ep}
        if episode not in wants:
            return False, episode
        return True, episode
    if ep_start is not None or ep_end is not None:
        if episode is None:
            return False, None
        if ep_start is not None and episode < ep_start:
            return False, episode
        if ep_end is not None and episode > ep_end:
            return False, episode
    return True, episode


def schedule_label(sub: dict) -> str:
    """把执行时间翻译成中文，明确「周几几点去勾选站点找资源」。

    recommend 模式：不固定星期几几点，按 TMDB 推荐更新日（recommend_date）起每天守候，
    避免错过免费种子；用户也可在「执行时间」里切回自定义每周指定星期。
    """
    mode = sub.get("schedule_mode", "recommend")
    time_text = sub.get("schedule_time") or "19:00"
    retry = int(sub.get("retry_interval") or 0)
    window = int(sub.get("retry_window") or 0)
    tail = f"；没更新就每 {retry} 分钟再搜，最多守 {window} 分钟" if retry and window else ""
    if mode == "interval":
        return f"每隔 {sub.get('schedule_interval') or 120} 分钟到勾选站点搜一次" + tail
    if mode == "recommend":
        rec = str(sub.get("recommend_date") or "")
        start = f"{rec} 起" if rec else "按 TMDB 推荐时间"
        return f"{start}，每天 {time_text} 到勾选站点搜资源" + tail
    weekday = sub.get("schedule_weekday") or "mon"
    names = {"mon": "周一", "tue": "周二", "wed": "周三", "thu": "周四",
             "fri": "周五", "sat": "周六", "sun": "周日"}
    if mode == "weekly":
        return f"每{names.get(weekday, '周一')} {time_text} 到勾选站点搜资源" + tail
    return f"每天 {time_text} 到勾选站点搜资源" + tail
