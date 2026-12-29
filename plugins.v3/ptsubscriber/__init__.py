"""PtSubscriber —— MoviePilot v3 插件：定时订阅下载面板。

补 MP 缺的两点：① 自己选周几/几点去指定站点搜资源；② 订阅规则简单直观。
站点、Cookie、下载器全部直接复用 MP，插件不维护第二份凭据。
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from fastapi import Body

from app.plugins import _PluginBase

try:
    from app.sdk.logging import logger
except ImportError:  # 兼容旧版宿主
    import logging

    logger = logging.getLogger("PtSubscriber")

from . import intercept, notify_image, remote, remote_ui, transferfix
from .core import (
    PACK_GAP_MIN,
    Store, candidate_group, cross_site_rescue, downloaded_spec, filter_candidates,
    gap_fill_text, pick_cross_site_fill, pick_for_episodes, pick_gap_fill,
    pref_from_attrs, pref_score, pref_summary, pref_text, pubdate_dt,
    pubdate_hhmm,
    row_episodes, sort_candidates, spec_readiness_text, spec_switch_plan,
)
from .meta import poster_url as meta_poster_url
from .meta import thumb as meta_thumb
from .meta import resolve as resolve_meta
from .meta import search as search_meta
from .meta import _match_rank as _meta_match_rank
from .meta import _en_similar as _meta_en_similar
from .meta import search_fast as search_meta_fast
from .meta import card as meta_card
from .meta import identify as meta_identify
from .meta import resolve_download_history as meta_resolve_download_history
from .meta import metainfo_identity as meta_metainfo_identity
from .meta import air_dates as meta_air_dates
from .meta import library_eps as meta_library_eps
from .meta import library_eps_checked as meta_library_eps_checked
from .meta import library_movie as meta_library_movie
from .meta import library_info as meta_library_info
from .meta import transferred_eps as meta_transferred_eps
# 下载历史（DownloadHistory）在提交下载时就写入，不能当「已入库」凭据；
# 只保留导入给仍在 patch 它的旧测试/排障脚本用，业务口径一律只认媒体库 + 转移历史。
from .meta import downloaded_eps as meta_downloaded_eps
from .meta import transfer_files as meta_transfer_files
from .meta import transfer_dest_files as meta_transfer_dest_files
from .meta import movie_transfer_record as meta_movie_transfer
from .models import (
    AIR_SCOPE_VERSION,
    air_scope_state,
    episode_coverage,
    episode_scope,
    looks_like_movie,
    next_episode,
    parse_episode,
    parse_season,
    recommend_from_air,
    resolution_of,
    resource_mismatch,
    schedule_label,
    search_keyword,
    short_title,
)
from .mp_adapter import MPBridge
from .rules import (RULE_OPTIONS, codec_swap_advice, fallback_advice, match_rules,
                    parse_fallbacks, parse_rules, rule_chain)

try:
    from app.core.config import settings as _settings
    TZ = getattr(_settings, "TZ", None) or "Asia/Shanghai"
except Exception:
    TZ = "Asia/Shanghai"

# 事件总线：V3 走 app.sdk.events，旧宿主回退 app.core.event；都没有（本机单测）时降级。
try:
    from app.sdk.events import eventmanager
except Exception:
    try:
        from app.core.event import eventmanager
    except Exception:
        eventmanager = None
try:
    from app.schemas.types import EventType
except Exception:
    EventType = None


def _register(etype):
    """注册事件响应；单测环境没有事件总线时退化为直接返回函数。"""
    if eventmanager is None or etype is None:
        return lambda func: func
    return eventmanager.register(etype)


# 装饰器表达式会在导入期求值，先抽出来判空，避免 EventType 为 None 时崩掉
_PLUGIN_ACTION_EVENT = getattr(EventType, "PluginAction", None) if EventType is not None else None
# 卡片按钮点下去会以 MessageAction 事件回到插件（宿主 app/chain/message.py 派发）
_MESSAGE_ACTION_EVENT = getattr(EventType, "MessageAction", None) if EventType is not None else None
# MP 探索页点「订阅」成功后，宿主会广播 SubscribeAdded（见 app/api/endpoints/subscribe.py
# 的 create_subscribe → SubscribeChain().async_add()）。插件监听它，就能把用户在探索页
# 点的订阅自动转投成插件订阅，不用再手动进插件「从 MP 导入」。
_SUBSCRIBE_ADDED_EVENT = getattr(EventType, "SubscribeAdded", None) if EventType is not None else None
# MP 整理入库完成会广播 TransferComplete（app/chain/transfer.py 的 __post_transfer），
# 事件数据 {meta, mediainfo, transferinfo}。插件监听它做「实时入库通知」：
# 插件订阅的内容带「订阅推送」标记，非订阅内容只在用户开了开关时才推。
_TRANSFER_COMPLETE_EVENT = getattr(EventType, "TransferComplete", None) if EventType is not None else None


class PluginDataBackend:
    """把 _PluginBase.save_data / get_data 包装成 Store 的存储接口。"""

    def __init__(self, plugin: "PtSubscriber") -> None:
        self.plugin = plugin

    def load(self, key: str, default: Any = None) -> Any:
        try:
            value = self.plugin.get_data(key=key)
        except Exception:
            value = None
        return value if value is not None else default

    def save(self, key: str, value: Any) -> None:
        self.plugin.save_data(key=key, value=value)


def _recommend_start(sub: dict, tz: str):
    """recommend 模式的锚点：recommend_date 那天 HH:MM（本地时区）。

    用户没定星期几几点（schedule_mode=recommend）时，按 TMDB 推荐更新时间当天开始
    每天守候，避免错过免费种子；日期填错/过期就返回 None，退回普通每天。
    """
    from datetime import datetime

    text = str(sub.get("recommend_date") or "")
    if len(text) < 10:
        return None
    try:
        hour, minute = (int(x) for x in str(sub.get("schedule_time") or "19:00").split(":"))
        tzinfo = None
        try:
            from zoneinfo import ZoneInfo

            tzinfo = ZoneInfo(tz)
        except Exception:  # noqa: BLE001 - 老环境没 zoneinfo 就按本地
            pass
        return datetime(int(text[:4]), int(text[5:7]), int(text[8:10]), hour, minute, tzinfo=tzinfo)
    except (ValueError, TypeError):
        return None


def _parse_dt(text, now):
    """把 "2026-11-21 20:00:00" 这类本地时间串解析成带时区的 datetime；解析不了返回 None。"""
    from datetime import datetime

    raw = str(text or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=now.tzinfo)
        except (ValueError, TypeError):
            continue
    return None


_WEEKDAY_INDEX = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def _hit_extra(row: dict) -> dict:
    """下载记录多留点种子自带的信息：站点 / 分辨率 / 集数 / 编码 / 字幕 / 大小 / 发布等。

    「已下载资源」以前只记标题、站点、分辨率、集数，手动下载甚至连这些都没记。
    这里统一从种子对象里能拿到的都带上（没有的字段省略），界面展开后能核对
    下的到底是哪条种子；订阅提交、找资源手动下载、远程直下三处都走这里。
    """
    data = row if isinstance(row, dict) else {}
    attrs = data.get("attrs") if isinstance(data.get("attrs"), dict) else {}
    try:
        ep = int(data.get("episode")) if data.get("episode") not in (None, "") else None
    except (TypeError, ValueError):
        ep = None
    try:
        eps = sorted({int(x) for x in (data.get("episodes") or [])
                      if str(x).strip() not in ("", "None")})
    except (TypeError, ValueError):
        eps = []
    # 多集打包（「第23-24集」/ S01E17-E19 / 三集合集）的覆盖范围以识别结果为准：
    # filter_candidates 只把第一集塞进 ``episode``（17），照抄会记成「只下了第17集」。
    try:
        span = remote_ui.row_ep_span(data)
    except Exception:  # noqa: BLE001 - 记录缺字段不影响下载
        span = None
    if span:
        lo, hi = span
        if lo != hi:
            ep, eps = None, list(range(lo, hi + 1))
        else:
            ep, eps = lo, []
    res = resolution_of(attrs) or str(data.get("resolution") or "")
    spec = pref_text(pref_from_attrs(attrs))
    if res and res not in spec:
        spec = f"{spec} · {res}" if spec else res
    badges = [str(b).strip() for b in (data.get("badges") or [])
              if str(b or "").strip()][:12]
    out: dict[str, Any] = {
        "site": str(data.get("site") or data.get("domain") or ""),
        "domain": str(data.get("domain") or ""),
        "resolution": res,
        "attrs": attrs,
        "spec": spec,
        "episode": ep,
        "episodes": eps,
        "pack": bool(data.get("pack") or len(eps) > 1),
        "badges": badges,
        "size_gb": data.get("size_gb"),
        "pubdate": str(data.get("pubdate") or ""),
        "seeders": data.get("seeders"),
        "peers": data.get("peers"),
        "page_url": str(data.get("page_url") or ""),
        "original_title": str(data.get("original_title") or ""),
        "description": str(data.get("description") or "")[:240],
    }
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}


def _num_or_none(v) -> Optional[int]:
    """把任意种子人数转成非负整数；读不出 / 坏值返回 None。"""
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return None
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n if n >= 0 else None


def _seed_peer_text(seeders, peers) -> str:
    """种子做种 / 下载人数文本：``做种 12 · 下载 3``；都没读到返回空串。

    ``peers`` 是站点给的「下载中人数」（leechers）；个别站点把 peers 当总数，
    扣掉 seeders 才是下载人数（不扣也行，多数站点 peers 就是下载数）。
    """
    s = _num_or_none(seeders)
    p = _num_or_none(peers)
    if s is None and p is None:
        return ""
    bits = []
    if s is not None:
        bits.append(f"做种 {s}")
    if p is not None:
        bits.append(f"下载 {p}")
    return " · ".join(bits)


def _ep_numbers(eps) -> list[int]:
    """把任意集号集合整理成升序去重的正整数列表（坏值直接忽略）。"""
    out: set[int] = set()
    for x in eps or []:
        try:
            n = int(x)
        except (TypeError, ValueError):
            continue
        if n > 0:
            out.add(n)
    return sorted(out)


def _ep_seq_text(eps) -> str:
    """集号文本：升序排，连续 3 个及以上才收成「1~3」，有缺号就逐个列出来。

    例：{1,2,3,5} → 「1~3、5」（缺第 4 集一眼可见）；{280..338} → 「280~338」。
    """
    nums = _ep_numbers(eps)
    if not nums:
        return ""
    parts: list[str] = []
    i = 0
    while i < len(nums):
        j = i
        while j + 1 < len(nums) and nums[j + 1] == nums[j] + 1:
            j += 1
        if j - i >= 2:
            parts.append(f"{nums[i]}~{nums[j]}")
        else:
            parts.extend(str(n) for n in nums[i:j + 1])
        i = j + 1
    return "、".join(parts)


def _ep_gap_text(eps) -> str:
    """最小集号到最大集号之间缺的集，如「缺第 4 集」；没缺返回空串。"""
    nums = _ep_numbers(eps)
    if len(nums) < 2:
        return ""
    have = set(nums)
    missing = [n for n in range(nums[0], nums[-1] + 1) if n not in have]
    if not missing:
        return ""
    text = _ep_seq_text(missing)
    return f"缺第 {text} 集"


def _notify_item_key(item: dict):
    """通知/记录里的资源行排序键：按集号升序，整季包按覆盖的最小集算。"""
    eps = _ep_numbers((item.get("episodes") or []) or
                      ([item.get("episode")] if item.get("episode") is not None else []))
    return (eps[0] if eps else 10 ** 9, str(item.get("title") or ""))


def last_fire_time(sub: dict, now, last_at=None):
    """这条订阅「最近一次本该执行」的时间点（<= now）。

    用来判断开机时有没有错过计划：APScheduler 用的是内存调度器，NAS 关机、断网、
    MP 重启期间到点的 cron 不会补跑，重启后从下一个计划时间才开始，
    于是「昨晚该下的集」就彻底漏掉了。拿它和日志里的上次运行时间比对就能发现。
    """
    from datetime import timedelta

    mode = sub.get("schedule_mode", "recommend")
    if mode == "interval":
        # 间隔模式没有固定时间点：上次跑过之后隔了一个间隔就该跑，超时即视为错过
        base = last_at or _parse_dt(sub.get("created_at"), now)
        if base is None:
            return None
        return base + timedelta(minutes=max(5, int(sub.get("schedule_interval") or 120)))
    try:
        hour, minute = (int(x) for x in str(sub.get("schedule_time") or "19:00").split(":"))
    except (TypeError, ValueError):
        hour, minute = 19, 0
    fire = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if mode == "weekly":
        key = str(sub.get("schedule_weekday") or "mon").lower()[:3]
        fire -= timedelta(days=(fire.weekday() - _WEEKDAY_INDEX.get(key, 0)) % 7)
        if fire > now:
            fire -= timedelta(days=7)
    elif fire > now:
        fire -= timedelta(days=1)
    # 注意：recommend 模式不看 recommend_date 这个锚点。
    # 锚点取的是 TMDB 的「下一集播出日」，一旦台账落后（该下没下），锚点会被推到
    # 更晚的那一集，照它判断就会认为「还没开始守候」而永远不补（《仙逆》真机案例：
    # 已播到 168、水位 167，锚点却是 169 的 11-29）。有没有东西可补交给
    # _need_catchup 按节目表判断，这里只给「最近该跑的时间」。
    return fire


def build_trigger(sub: dict, tz: str):
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger

    mode = sub.get("schedule_mode", "recommend")
    if mode == "interval":
        return IntervalTrigger(minutes=max(5, int(sub.get("schedule_interval") or 120)), timezone=tz)
    hour, minute = (int(x) for x in str(sub.get("schedule_time") or "19:00").split(":"))
    start = _recommend_start(sub, tz) if mode == "recommend" else None
    if mode == "weekly":
        return CronTrigger(day_of_week=sub.get("schedule_weekday") or "mon",
                           hour=hour, minute=minute, start_date=start, timezone=tz)
    return CronTrigger(hour=hour, minute=minute, start_date=start, timezone=tz)


CALIBRATE_MAX_AGE_HOURS = 48


def pick_calibrated_time(pubdates, schedule_mode: str, current: str, now=None) -> str:
    """按本轮下到种子的发布时间，算出下一次该几点去下载（返回 HH:MM 或空串）。

    用户规则：这次 19:00 去下，种子其实 18:00 就发布了 → 下次提前到 18:00 守候；
    下次 18:00 去下，种子 18:30 发布 → 再顺延到 18:30；发布时间和设定时间一致就保持。
    就这么简单——直接把下载时间对齐到种子实际发布时刻，不做额外提前量。

    - interval 模式没有固定时间点，跳过；
    - 一次下多条时取最早发布的那个（出种越早，越该早点去等）；
    - 发布时间只有日期、解析不出时分时跳过，免得把时间改坏；
    - v1.10.91：``now`` 给定时只认最近 CALIBRATE_MAX_AGE_HOURS 小时内发布的种子。
      几年前的老整季包（如 2023-07-07 15:49 发的 1-118 集）发布时间和本周更新时刻
      毫无关系，拿它校准会把守候时间改到 15:49，白白错过后面的更新；
    - 算出来和现在一样就返回空串，调用方据此不重建 job（省一次写盘/调度抖动）。
    """
    if str(schedule_mode or "") == "interval":
        return ""
    times: list[str] = []
    for x in (pubdates or []):
        if now is not None:
            dt = pubdate_dt(x)
            if dt is None:
                continue
            now_naive = now.replace(tzinfo=None) if getattr(now, "tzinfo", None) else now
            age_h = (now_naive - dt).total_seconds() / 3600.0
            if age_h > CALIBRATE_MAX_AGE_HOURS or age_h < -6:
                continue
        t = pubdate_hhmm(x)
        if t:
            times.append(t)
    if not times:
        return ""
    new = sorted(times)[0]
    return "" if new == str(current or "").strip() else new


# ---- 资源名精准匹配（排序用） ------------------------------------------------
# 搜「天下第一」时 PT 站会混进《天下第一剑》《天下第一楼》《安居·又名天下第一难》
# 这类同名前缀/同名的杂项。下面先把「片名」归一化，再按命中精度分层排序。
_EP_WORDS_RE = re.compile(
    r"(?:全|第|共)?\d{1,4}\s*(?:集|话|期|季)|S\d{1,2}\s*E?\d{1,3}"
    r"|\bEP?\s*\d{1,3}\b|全集|全季|全\d+集|第\d+季|第\d+季?集|第\d+集",
    re.I)
_YEAR_RE = re.compile(r"[（(]\s*(?:19|20)\d{2}\s*[）)]|\b(?:19|20)\d{2}\s*版?\b")
_PURE_PATTERN = (
    r"(?:\d{3,4}p|2160p|bluray|blu-ray|bdrip|webdl|webrip|x26[45]|h\.?26[45]"
    r"|hevc|avc|1080|720|480|4k|2k|hdr|sdr|remux|bd|web|\d+bit"
    r"|简繁|简中|繁中|国语|粤语|双语|中字|字幕|修复|重制|高码|完结|高清|蓝光"
    r"|全集|全季|全\d+集|第?\d{1,3}集|第?\d{1,2}季|S\d{1,2}E?\d{1,3}|EP?\d{1,3}"
    r"|[0-9]+)")
_PURE_SUFFIX_RE = re.compile(r"^(?:" + _PURE_PATTERN + r")$", re.I)
_PURE_HEAD_RE = re.compile(r"^(?:" + _PURE_PATTERN + r")", re.I)
_FOREIGN_WORDS = re.compile(r"[剑楼传记录史志侠之篇外传前传后传上下部]|又名|别名")
# 只认这些「版本词」当尾巴。以前是「任意 1-4 个汉字都吞掉」，
# 结果《天下第一拳》《天下第一情》都被判成同一部，列表里混着排、分隔线也画错。
_PURE_CJK_WORDS = tuple(sorted((
    "国语配音", "中文字幕", "特效字幕", "简繁字幕", "双语字幕", "导演剪辑版",
    "国语中字", "简繁中字", "国配", "国语", "粤语", "中字", "字幕", "简繁",
    "简中", "繁中", "双语", "无字", "生肉", "合集", "完结", "修复版", "重制版",
    "加长版", "未删减", "收藏版", "典藏版", "高清", "超清", "蓝光", "原盘",
    "内封", "内嵌", "无水印", "带评论", "含花絮", "国语版", "粤语版", "普通话",
    "英语", "日语", "韩语", "泰语",
), key=len, reverse=True))


def _norm_name(s: str) -> str:
    """归一化片名：去年份/版本括号、集数季词、非文字符号，统一小写。"""
    s = str(s or "")
    s = _YEAR_RE.sub("", s)
    s = _EP_WORDS_RE.sub("", s)
    s = re.sub(r"[^\w\u4e00-\u9fff]+", "", s)
    return s.lower()


# 自添种子名里要剥掉的噪音段：发布组方括号、分辨率、编码、集数季词、站点标签等。
# 原则：
#  - 短纯字母词（TS/HD/DV/NF 等）必须带 \b 词边界，避免误吃片名里的 ts/hd/dv；
#  - EP/E 集数原子带 (?<![A-Za-z0-9]) 前导边界，避免把 Love.2160p / Timescape 里的
#    「e+分辨率数字」误吃成集数（这正是「识别不出」刷屏的根因之一）；
#  - 音轨编码+声道（AAC2.0 / DDP5.1 / FLAC.2.0 / DD2.0）整体吃掉，不留 2.0/0 残留；
#  - 发布组白名单尽量收全，避免 HMAX/NF/ADE/Baha/HQ/DV 等污染搜索词。
_TORRENT_NOISE_ATOMS = (
    # 年份
    r"(?:19|20)\d{2}",
    # 季/集：显式 SxxExx、Sxx+集数、纯季、EPxx / E xx、集数词
    r"S\d{1,2}\s*E\d{1,3}", r"S\d{1,2}\s+\d{1,3}(?!\d)",
    r"S\d{1,2}(?!\d)(?=[\s.\-]|$)", r"(?<![A-Za-z0-9])E[Pp]?\s*\d{1,3}(?![0-9])",
    r"(?:全|第)?\d{1,4}\s*(?:集|话|期|季)", r"第\d+季", r"全集|全季",
    # 分辨率 / 来源
    r"\d{3,4}[pi]", r"2160p|4k|uhd|bluray|blu-ray|bdrip|webdl|webrip|hdrip",
    # 编码
    r"x26[45]|h\.?26[45]|hevc|avc|hdr|sdr|remux|10bit|8bit", r"\d+bit",
    # 中文配音/字种/版本
    r"简繁|简中|繁中|国语|粤语|双语|中字|字幕|国粤|内封|内嵌|无水印|无字",
    r"修复|重制|高码|完结|高清|蓝光|原盘|合集|剧场版|完结篇|第?\d+集",
    r"国语中字|简繁中字|双语字幕|中文字幕|特效字幕",
    # 封装格式（带边界，避免误吃片名里的 ts/hd）
    r"\bWEB-DL\b|\bWEBRip\b|\bBluRay\b|\bHDRip\b|\bDVDRip\b|\bHDTV\b|\bTS\b|\bHD\b",
    r"\bHMAX\b|\bWEB\b|\bIMAX\b",
    # 编码缩写（带边界）
    r"\bx26[45]\b|\bh\.?26[45]\b|\bHEVC\b|\bAVC\b|\b10bit\b|\b8bit\b|\bh265\b|\bh264\b",
    # 音轨：编码+声道整体（AAC2.0 / DDP5.1 / FLAC.2.0 / DD2.0 / DTS-HD）
    r"\b(?:aac|ac3|eac3|flac|dts|ddp|dd|truehd|atmos|dolby)[\s._\-]?\d+\.\d\b",
    r"\btruehd\b|\batmos\b|\bdolby\s*atmos\b|\bdolby\b|\bdts[\-\.]?hd\b|\bdts\b",
    r"\baac\b|\bac3\b|\beac3\b|\bflac\b",
    # v1.10.138：多声道+音轨词（5.1.4Audio / 5.1Audio / 2.0CH / 4Audio）——DTS.5.1.4Audio-ADE
    # 这类怪编码，普通音轨正则只吃掉 DTS.5.1，剩「4Audio-ADE」残留污染搜索词导致刮不出。
    r"\d+(?:\.\d+)*(?:Audio|CH|声道)\b",
    r"(?<![A-Za-z0-9])(?:Audio|声道)(?:[\s._\-]+[A-Za-z]{1,6})?\b",
    # 发布组 / 站点标签（词边界精确，收全常见站点）
    r"\btx\b|\bhhweb\b|\badweb\b|\bcmct\b|\bhds\b|\bchd\b|\bfrds\b|\bhhd\b|"
    r"\bade\b|\bnf\b|\bbaha\b|\bhq\b|\bdv\b|\bhmax\b|\bweb\b|\bwebdl\b|\bwebrip\b|"
    r"\bhdrip\b|\bbluray\b|\bdvdrip\b|\bhdtv\b|\bts\b|\bhd\b|\buhd\b",
    # 发布组缩写 字母+数字（如 X264 / H265 / AAC2，带边界避免误伤片名里的英文单词）
    r"(?<![A-Za-z0-9])[A-Za-z]{1,3}\d{1,3}(?:[A-Za-z]\d{1,3})?(?![0-9])",
)
_TORRENT_NOISE_RE = re.compile(
    r"[\s._\-]+".join(r"(?:{})".format(a) for a in _TORRENT_NOISE_ATOMS), re.I)


def _clean_torrent_name(name: str) -> str:
    """从自添种子名里提炼「可搜片名骨架」。

    逐个剥掉发布组方括号（[FRDS]）、年份、分辨率、编码、季集词、站点标签等噪音，
    尽量留下中/英文片名主体供 TMDB 搜索。找不到骨架就返回原样（去掉扩展名）。
    """
    s = str(name or "").strip()
    # 去掉文件扩展名
    s = re.sub(r"\.[A-Za-z0-9]{1,4}$", "", s).strip()
    # 剥掉 [发布组] / (发布组) 方括号内容（不含中文的，如 [FRDS] / (1080p)）
    s = re.sub(r"[\[(【（][^\]\u4e00-\u9fff]{0,40}[\]）】)]", " ", s)
    # 剥掉中文噪音方括号：[新] / [修复] / [国语中字] / [合集] 等
    s = re.sub(
        r"[\[(【（]\s*(?:新|修复|重置|完整|高清|蓝光|国语|粤语|中字|字幕|双语|无字)\s*[\]）】]",
        " ", s)
    # 逐个剥噪音（年份/分辨率/编码/季集词/字种等），独立原子逐个去掉，
    # 而不是 _TORRENT_NOISE_RE 那种要求整段连续的全串匹配（那种匹配不上零散噪音）。
    for atom in _TORRENT_NOISE_ATOMS:
        if atom.startswith(r"(?:19|20)\d{2}"):
            # 年份也剥：留最干净可搜的片名（TMDB 同名候选会由 search 完全同名重排）
            s = re.sub(r"[\s._\-]+(?:19|20)\d{2}(?=$|[\s._\-])", " ", s, flags=re.I)
            continue
        s = re.sub(r"[\s._\-]*" + atom + r"[\s._\-]*", " ", s, flags=re.I)
    # 去掉纯符号与多余空白
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", " ", s).strip()
    return re.sub(r"\s+", " ", s).strip()


def _search_first_meta(title: str) -> tuple[int, str, int, str]:
    """按干净片名骨架去 TMDB 搜第一个**真正同名**的命中：返回 ``(tmdb_id, kind, season, ident)``。

    先搜剧集再搜电影（自添种子以剧集居多）；对每个候选用 ``_match_rank`` 做匹配度
    硬门槛，**只接受与搜索词同名/含同名的候选**（rank ≤ 2），完全无关的（rank=3，
    即 TMDB 模糊搜出来但根本不是这一部）直接跳过——避免副标题/清理词模糊时误取
    别的影片导致刮错。骨架为空或搜不到返回 ``(0, "series", 0, "")``。
    """
    if not str(title or "").strip():
        return 0, "series", 0, ""
    for kind in ("series", "movie"):
        try:
            rows = search_meta(title, kind, limit=3) or []
        except Exception:  # noqa: BLE001 - 宿主 TMDB 不可用就换下一类
            rows = []
        for row in rows:
            tid = 0
            try:
                tid = int(row.get("tmdb_id") or row.get("id") or 0)
            except (TypeError, ValueError):
                tid = 0
            if not tid:
                continue
            # 候选类型与当前轮次必须一致：_search_rows 对任何 kind 都混搜 TV+Movie，
            # 若不校验，series 轮会把「搜到的电影候选」当成剧集返回（电影被当剧集刮）。
            # row 无 kind 字段（旧测试桩）时不强制，靠 _match_rank 兜底。
            row_kind = str(row.get("kind") or "").strip()
            if row_kind and row_kind != kind:
                continue
            # 候选实际片名：真实接口返回 meta_title，测试桩用 title/name，两者兼容
            cand = str(row.get("meta_title") or row.get("title") or row.get("name") or "").strip()
            if not cand:
                continue
            # 候选的英文/日文原名（站点种子常写英文名，中文名搜不到时拿它兜底）
            orig = str(row.get("original_title") or "").strip()
            # 候选的别名表（also_known_as：alternative_titles + translations 所有语种译名）。
            # 2026 新片 TMDB 的 title/original_title 常是日文，真正的英文译名只挂在
            # 别名表里——英文种子骨架只有靠它才能救回。
            aliases = row.get("aliases") or []
            if isinstance(aliases, str):
                aliases = [aliases]
            # 匹配度硬门槛：拒绝完全无关的候选（rank=3），防误认别的影片。
            # v1.10.142：搜索词是**英文骨架**时，_match_rank 要求字符串严格相等/
            # 包含，但英文种子骨架 vs TMDB 官方英文名（original_title）往往词序不同、
            # 用词略异（Doraemon...Undersea.Devil vs Nobita's New Great Demon），
            # 严格比对会误判「无关」→ 英文种子名的片子永远认不出。改按关键词集合
            # 近似匹配（_en_similar，跨语言也拿 original_title 比）；中文搜索词仍用
            # 严格 _match_rank（防副标题模糊误认）。含中文的搜索词才走严格比对。
            try:
                if any("\u4e00" <= ch <= "\u9fff" for ch in title):
                    if _meta_match_rank(cand, title) > 2:
                        continue
                else:
                    # 纯英文搜索词：候选中文名用 original_title（英文原名）比，
                    # 候选英文名直接用原词比；都取不到再用候选名兜底。
                    # v1.10.143：真实 TMDB 该片 original_title 是**日文**（英文本地化
                    # 名在 title/别名表里），只比 orig or cand 仍匹配不上 → 加别名表
                    # 兜底：meta_title / original_title / aliases 任一 _en_similar 命中
                    # 即接受（真正的 also_known_as 兜底）。
                    hit = _meta_en_similar(title, cand)
                    if not hit and orig:
                        hit = _meta_en_similar(title, orig)
                    if not hit:
                        hit = any(_meta_en_similar(title, str(a)) for a in aliases)
                    if not hit:
                        continue
            except Exception:  # noqa: BLE001 - 匹配度算不出来就保守放行（靠排序兜底）
                pass
            try:
                season = int(row.get("season") or 0)
            except (TypeError, ValueError):
                season = 0
            return tid, kind, season, cand
    return 0, "series", 0, ""


def _is_pure_suffix(rest: str) -> bool:
    """去掉片名后剩下的尾巴是否为「纯版本/封装词」——是则视为同一部。

    例如「1080pwebdl」「国语中字1080p」都是同一部的封装/配音/字种，
    算 tier0；而「剑」「楼」这类是真正的异名，算 tier1。
    """
    if not rest:
        return True
    if _PURE_SUFFIX_RE.fullmatch(rest):
        return True
    if _FOREIGN_WORDS.search(rest):
        return False
    # 再逐个吞噬已知版本词，能全部吞掉才算纯封装尾巴。
    # 这里必须用白名单：任意中文都吞会把「拳」「情」「丑」这类异名吃掉。
    while rest:
        m = _PURE_HEAD_RE.match(rest)
        if m and m.end() > 0:
            rest = rest[m.end():]
            continue
        hit = next((w for w in _PURE_CJK_WORDS if rest.startswith(w)), None)
        if hit:
            rest = rest[len(hit):]
            continue
        return False
    return True


def _rest_is_same(rest: str) -> bool:
    """片名后面的尾巴是不是「同一部」的附加信息。

    只看尾巴里的中文：纯英文/数字（英文原名、年份、S01、1080p、-FRDS 组名）
    一律算同一部；出现中文才可能是另一部作品（天下第一**剑** / 天下第一**楼**），
    再由 `_is_pure_suffix` 区分「全35集 / 国语中字」这种版本词。
    """
    if not rest:
        return True
    cjk = re.sub(r"[^\u4e00-\u9fff]", "", rest)
    if not cjk:
        return True
    return _is_pure_suffix(cjk)


def _name_tier(core: str, title: str) -> int:
    """命中精度分层：0=完全同名 1=标题含片名 2=片名含标题 3=勉强沾边。"""
    if not core:
        return 3
    t = _norm_name(title)
    if not t:
        return 3
    if core == t:
        return 0
    if t.startswith(core) or t.endswith(core):
        rest = t[len(core):] if t.startswith(core) else t[: len(t) - len(core)]
        return 0 if _is_pure_suffix(rest) else 1
    if core in t:
        return 1
    if t in core:
        return 2
    return 3


# 资源规则是硬要求：写 1080p 就只下 1080p，写 H.265 就只下 H.265。
# 曾经有过「立即执行时放宽规格」的做法，结果给用户下了 4K，已经撤掉。
# 0 命中时宁可不下载，把站点实际有什么写进记录和通知，由用户决定改不改规则。


class PtSubscriber(_PluginBase):
    plugin_name = "定时订阅下载"
    plugin_desc = "默认按 TMDB 推荐更新时间自动到指定站点搜资源（也可自选每天/每周指定星期几点），按详细规则下载到指定容器；自动对接 TMDB，按片名、年份、剧集/电影、集数逐项比对，只把真正这部排在最前，并把每集播出日列成表；读媒体库只补没入库的集，已下过的（含删掉的）不重下。聊天入口不用打斜杠，先说清是「下这一次」还是「一直追」：「收 天下第一 织梦」＝只找资源，列出来回序号就直接下，不建订阅（「查」「查资源」「找资源」「直接下载」同义）；「订阅 天下第一 观众 1080P 周一5:30」＝挂定时订阅、到点自动补。列资源时每条最多三行（片名 / 年份·集数·清晰度·体积·做种 / 主演与压制规格），同名作品（天下第一 2005 剧集 / 1983 电影 / 2021 新版）看年份和演员就能分清；不带站点时先按 TMDB 列同名作品认片，回序号再全站搜，中文名搜不到会自动换原名；片名后带年份（收 天下第一 2005 织梦）就只搜那一年。订阅那边：只发「订阅 天才女友」先列同名作品（带年份/集数/题材/一句简介），回序号后再选「从第几集 / 哪些站 / 多久刷一次」，回「确定」立刻补搜并把能下的资源列出来让你挑；找资源那一屏回「订阅」也能转成追更。只接管收/查/订阅/找资源这类下单话，问媒体库、问评分照旧交给宿主智能体；TMDB 没收录也不拦，直接按资源名搜站点。斜杠命令 /ptsub、/ptfind、/ptlist 一样可用。聊天排版按渠道能力分两版：飞书/TG/Slack 这类能渲染 Markdown 的，资源一行一条、订阅一张表、能点的动作直接给按钮（点按钮等于回那串文字）；QQ 这类正文会被宿主持平的，走 QQ 专属版——一条资源最多三行（片名 / 参数 / 主演·规格），一页 10 条，标题吃满整行、翻页多长都不会被手机折成三行；微信等其余纯文本渠道走纯文本版。"
    plugin_version = "1.10.158"
    # 实时入库通知聚合窗口（秒）：MP 刮削完成会逐集触发事件、集号到达顺序随机，
    # 攒一小会儿按集号升序合并成一条推，避免 22、19、17、26 这样乱序刷屏。
    IMPORT_BATCH_WAIT = 15.0
    plugin_author = "wzy"
    plugin_config_prefix = "ptsubscriber_"
    plugin_order = 90
    auth_level = 1

    def __init__(self) -> None:
        super().__init__()
        self._enabled = True
        self._max_results = 50
        self._ingest_downloaders: set[str] = set()
        self._scheduler = None
        # 每轮重试的运行时状态：{订阅 id: {started: 首次开搜时间戳, tries: 已重试次数}}
        self._retry_state: Dict[str, Dict[str, Any]] = {}
        # 远程「列候选→回序号」的进行中状态：{key: {name, kind, candidates, at}}
        self._pending: Dict[str, Dict[str, Any]] = {}
        # 远程「列资源→回序号直下」的进行中状态：{key: {name, token, rows, at}}
        self._pending_dl: Dict[str, Dict[str, Any]] = {}
        # 远程「看过订阅列表→回序号看详情」：{key: {ids: [订阅 id...], at}}
        self._pending_subs: Dict[str, Dict[str, Any]] = {}
        # 远程「删除订阅」的待确认：{key: 订阅 id}
        self._pending_del: Dict[str, str] = {}
        # 远程「是否刮削入库」的待确认：{key: {hit_key, name, tmdb_id, hash, path,
        # kind, season, downloader, src, at}}
        self._pending_ingest: Dict[str, Dict[str, Any]] = {}
        # 「刮削入库确认」提醒的限频：{hit_key: 上次发确认消息时间戳}，防刷屏
        self._ingest_ask_notified: Dict[str, float] = {}
        # 自添（自己往下载器加的种子、不在插件台账里）的刮削入库追踪：
        # {hash: {name, downloader, save_path, ready_at, tmdb_id, kind, season, asked}}
        self._selfadd_pending: Dict[str, Dict[str, Any]] = {}
        # v1.10.145：完成时间读不到的「未知老自添」（TR 做种中任务 done_date 缺失）
        # 不追踪（不解析 TMDB / 不通知），用本集合去重避免反复扫。{hash: 首次看到时间}
        self._selfadd_unknown_seen: Dict[str, float] = {}
        # v1.10.152：自添追踪持久化状态（backend key=selfadd_state）：
        # {hash: {..., "state": "confirmed"|"done"}}。重启后不重复发确认 /
        # 已入库的不再进待入库、不再重复通知。首次用到时从 backend 懒加载。
        self._selfadd_state_cache: Optional[Dict[str, Dict[str, Any]]] = None
        # v1.10.153：自添「见过下载中」持久化台账（backend key=selfadd_seen）：
        # {hash: 首次见到它在下载中(done=False)的时间戳}。只有插件亲眼读到过下载中的
        # 种子，之后下完才记成自添进待入库；首次扫描就已下完的老种子不记录。
        self._selfadd_seen_cache: Optional[Dict[str, float]] = None
        # 「要不要用 4K 替代」告知的限频：{订阅 id: 上次通知时间戳}
        self._fallback_notified: Dict[str, float] = {}
        # 完结变通改过规格的告知：{订阅 id: 切换到的规格}，同规格只推一条
        self._switch_notified: Dict[str, str] = {}
        # 实时入库通知主开关：默认关，用户手动开。开启后 MP 刮削完成进媒体库都推：
        # 插件订阅的带「订阅推送｜」标记，非订阅的不带。v1.10.102 起统管订阅+非订阅。
        self._notify_library_push = False
        # 已通过 TransferComplete 事件推过入库的 (tmdb_id, season, "ep1,ep2") 集，
        # 轮询 _sync_library 不再重推，避免事件 + 巡检各推一遍。值=推送时间戳。
        self._transfer_notified: Dict[tuple, float] = {}
        # 实时入库通知的聚合缓冲：{batch_key: {eps, title, ...}} + 各自定时器
        self._import_pending: Dict[tuple, Dict[str, Any]] = {}
        self._import_timers: Dict[tuple, threading.Timer] = {}
        self._import_lock = threading.RLock()
        self.store: Store = Store(PluginDataBackend(self))
        self.bridge = MPBridge(logger)

    # ------------------------------------------------------------ 生命周期
    def init_plugin(self, config: Optional[dict] = None) -> None:
        self.stop_service()
        cfg = config or {}
        self._enabled = bool(cfg.get("enabled", True))
        self._max_results = max(10, min(200, int(cfg.get("max_results") or 50)))
        self._qq_image_proxy = bool(cfg.get("qq_image_proxy", True))
        # v1.10.146：自动入库提醒按下载器过滤。勾选的下载器才自动刮削入库；
        # 保种用 / 路径不同的下载器不勾就不刮削。留空 = 所有下载器都自动刮削（老行为）。
        raw_dl = cfg.get("ingest_downloaders") or []
        if isinstance(raw_dl, str):
            raw_dl = [raw_dl]
        self._ingest_downloaders = {str(x).strip() for x in raw_dl if str(x).strip()}
        # v1.10.102：入库刮削推送统管主开关，默认关（订阅+非订阅都关，用户自己开）。
        # 老版本只有「非订阅内容入库通知」(notify_library_other) 且默认关；若老用户
        # 曾把那个打开，主开关继承为开，避免升级后他想要的非订阅推送突然没了。
        self._notify_library_push = bool(cfg.get("notify_library_push",
                                                 cfg.get("notify_library_other", False)))
        # 接管 MP 探索页的「订阅」：开启后，探索页点订阅自动复制成插件订阅，
        # 并可顺手删掉 MP 那条，这样用户就只走插件订阅，不用再碰 MP 自带的。
        # 默认开启（装了这个插件就是为了走插件订阅）；老用户若显式关过则保持关闭。
        self._capture_mp = bool(cfg.get("capture_mp_subscribe", True))
        self._capture_mp_delete = bool(cfg.get("capture_mp_delete", True))
        # 首次升级到「接管默认开启」版本时，把两个开关持久化为开启，让升级用户也默认走插件订阅。
        # 之后用户想关就关（迁移标记已写入，不会被重置）。
        self._migrate_capture_defaults(cfg)
        self.store = Store(PluginDataBackend(self))
        self.bridge = MPBridge(logger)
        # v1.10.137：待入库 / 下载中「部署日截止点」。
        # 下载中和待入库只关注「本版插件更新/安装当天起」的数据；部署日之前就已
        # 下完 / 一直没入库的老数据（做种中任务永远在下载器里，对账不清）不再显示、
        # 也不再自动刮削。仍在下载中的不受影响（后续还会更新，不能取消变没）。
        # 用 backend 持久化「本版本部署日」，插件重启 / 版本更新都不会重置回退。
        self._init_ingest_cutoff()
        # 老订阅里插件早/上一版默认的 03:00、20:00 统一搬到晚上 19:00（自己定过时间的模式不动）
        try:
            fixed = self.store.migrate_evening_default()
            if fixed:
                logger.info(f"[{self.plugin_name}] {fixed} 条订阅的默认执行时间统一改为 19:00")
        except Exception as exc:  # noqa: BLE001 - 迁移失败不影响启动
            logger.debug(f"[{self.plugin_name}] 执行时间迁移跳过：{type(exc).__name__}: {exc}")
        # 「每天」是老默认值，现在默认是「按 TMDB 推荐时间」，顺手把老订阅搬过去
        try:
            moved = self.store.migrate_daily_to_recommend()
            if moved:
                logger.info(f"[{self.plugin_name}] {moved} 条订阅的执行模式改为「按 TMDB 推荐时间」")
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[{self.plugin_name}] 执行模式迁移跳过：{type(exc).__name__}: {exc}")
        # 智能体工具靠模块级引用拿插件实例；重载后指向新实例
        try:
            remote.plugin_ref = self
        except Exception:
            pass
        if not self._enabled:
            notify_image.uninstall()
            return
        self._self_check()
        # QQ 入库通知的图片改用官方素材库引用：换公网域名解决不了破图，
        # 因为 QQ 开放平台要自己下载转存公网图。只处理图片 URL，不动正文/别的渠道。
        if self._qq_image_proxy:
            try:
                notify_image.install()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[{self.plugin_name}] QQ 图片代理启用失败：{type(exc).__name__}: {exc}")
        else:
            notify_image.uninstall()
        # 接管聊天渠道里的普通中文消息（「订阅 X」「1」），否则会被 MP 原生订阅链抢先
        try:
            ok = intercept.install(self.remote_intercept_text)
            logger.info(f"[{self.plugin_name}] 聊天文本接管："
                        + ("已启用（订阅 / 找资源 / 回序号都由插件处理）" if ok else "未启用"))
        except Exception as exc:  # noqa: BLE001 - 接管失败也要能正常用斜杠命令
            logger.warning(f"[{self.plugin_name}] 聊天文本接管失败：{type(exc).__name__}: {exc}")
        try:
            from apscheduler.schedulers.background import BackgroundScheduler

            self._scheduler = BackgroundScheduler(timezone=TZ)
            self._rebuild_jobs()
            self._scheduler.start()
            logger.info(f"[{self.plugin_name}] 已启动，{len(self._scheduler.get_jobs())} 条订阅计划")
            # 关机/断网/重启会丢掉到点的计划：开机 75 秒后先扫一遍补上，之后每 30 分钟巡检
            self._install_catchup_jobs()
            # 入库状态也要自己跟上：下载完 → 转移 → 媒体库同步有十几分钟延迟，
            # 界面不能等用户手动点「同步海报」才刷新
            self._install_lib_job()
            # 整理不对（失败 / 认成别的片）也要自己回头：MP 只自动重试「失败」，
            # 认错片的记录在它那儿是「成功」，不盯就永远停在下载中
            self._install_fix_job()
            # 下载满 N 小时自动删除种子任务和视频文件（默认关，固定设置/订阅里开）
            self._install_auto_delete_job()
            # 下载器下完 1 分钟内还没入库（目录监控要等 10~20 分钟）→ 主动触发整理刮削
            self._install_ingest_job()
        except Exception as exc:
            logger.error(f"[{self.plugin_name}] 调度器启动失败：{type(exc).__name__}: {exc}")
            self._scheduler = None

    def _migrate_capture_defaults(self, cfg: dict) -> None:
        """首次升级到「接管默认开启」版本时，把两个开关持久化为开启。

        老版本（≤1.10.84）里这两个开关默认是 False；用户升级到默认开启的版本后，
        若配置里存的是 False（旧默认被保存过），就一次性改回 True，让升级用户也
        默认走插件订阅。迁移标记写入后，用户想关就关，不会被再次重置。
        """
        try:
            if self.get_data(key="_capture_default_migrated"):
                return
            new_cfg = dict(cfg)
            dirty = False
            for key in ("capture_mp_subscribe", "capture_mp_delete"):
                if not new_cfg.get(key, True):
                    new_cfg[key] = True
                    dirty = True
            if dirty:
                self.update_config(new_cfg)
                self._capture_mp = bool(new_cfg.get("capture_mp_subscribe", True))
                self._capture_mp_delete = bool(new_cfg.get("capture_mp_delete", True))
            self.save_data(key="_capture_default_migrated", value=True)
        except Exception as exc:  # noqa: BLE001 - 迁移失败不影响启动
            logger.debug(f"[{self.plugin_name}] 接管开关默认迁移跳过：{type(exc).__name__}: {exc}")

    def _self_check(self) -> None:
        """在 MP 主进程内自检数据源（此时启动组合根已就绪），只记数量不记凭据。"""
        parts: list[str] = []
        try:
            parts.append(f"站点 {len(self.bridge.list_sites())} 个")
        except Exception as exc:
            parts.append(f"站点读取失败 {type(exc).__name__}: {str(exc)[:80]}")
        try:
            names = [d["name"] for d in self.bridge.list_downloaders()]
            parts.append(f"下载器 {len(names)} 个 [{', '.join(names)}]")
        except Exception as exc:
            parts.append(f"下载器读取失败 {type(exc).__name__}: {str(exc)[:80]}")
        try:
            indexers = self.bridge._indexers()
            parts.append(f"索引器 {len(indexers)} 条")
        except Exception as exc:  # noqa: BLE001
            parts.append(f"索引读取失败 {type(exc).__name__}: {str(exc)[:80]}")
        logger.info(f"[{self.plugin_name}] 数据源自检：" + "；".join(parts))
        for line in self._index_diag():
            logger.info(f"[{self.plugin_name}] {line}")

    def _index_diag(self) -> list[str]:
        """排障：MP 用户认证级别 + 索引器/站点数量（只打数量与状态，不含凭据）。"""
        out: list[str] = []
        try:
            indexers = self.bridge._indexers()
            sites = self.bridge.list_sites()
            level = self.bridge.auth_level()
        except Exception as exc:  # noqa: BLE001
            return [f"索引诊断失败 {type(exc).__name__}: {str(exc)[:120]}"]
        out.append(f"用户认证级别 {level}（≥2 才可搜）；索引器 {len(indexers)} 条；站点 {len(sites)} 个")
        if level == -1:
            out.append("用户认证级别读取失败（不影响搜索，交由 MP 判断）")
        elif level < 2:
            out.append("MP 系统级用户认证未通过：站点功能被临时禁用，搜索会返回空。"
                       "这是「站点认证好了却搜不了」的真正原因")
        mt = [s for s in sites if "m-team" in str(s.get("domain") or "").lower()]
        if mt:
            s = mt[0]
            out.append(f"馒头 sid={s.get('sid')} active={s.get('is_active')} "
                       f"认证={'有' if s.get('has_auth') else '无'}")
        return out

    def stop_service(self) -> None:
        try:
            intercept.uninstall()
        except Exception:  # noqa: BLE001 - 还原失败不影响停服
            pass
        try:
            notify_image.uninstall()
        except Exception:  # noqa: BLE001
            pass
        if self._scheduler:
            try:
                self._scheduler.shutdown(wait=False)
            except Exception:
                pass
            self._scheduler = None
        self._retry_state.clear()
        self._pending.clear()
        self._pending_dl.clear()
        # 停服前把还攒着的入库通知发掉，别因为聚合窗口丢消息
        try:
            self._flush_import_batches()
        except Exception:  # noqa: BLE001 - 停服阶段不因推送失败中断
            pass

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_render_mode() -> Tuple[str, Optional[str]]:
        return "vue", "dist/assets"

    def get_sidebar_nav(self) -> List[Dict[str, Any]]:
        """左侧导航三个入口：任务墙 + 找资源 + 运行记录。

        找资源 / 运行记录以前只是插件页里的 tab（或得先点进插件页再切），现在各自
        独立成一页：nav_key=search / logs 进去只渲染对应面板（前端 AppPage 按
        navKey 分支，联邦入口 ./AppPageLogs 单独暴露，避免白页）。
        """
        if not self.get_state():
            return []
        return [
            {
                "nav_key": "main",
                "title": "定时订阅下载",
                "icon": "mdi-download-box",
                "section": "subscribe",
                "permission": "subscribe",
                "order": 20,
            },
            {
                "nav_key": "search",
                "title": "找资源",
                "icon": "mdi-magnify",
                "section": "subscribe",
                "permission": "subscribe",
                "order": 21,
            },
            {
                "nav_key": "logs",
                "title": "运行记录",
                "icon": "mdi-history",
                "section": "subscribe",
                "permission": "subscribe",
                "order": 22,
            },
        ]

    def get_form(self) -> Tuple[Optional[List[dict]], Dict[str, Any]]:
        form = [
            {
                "name": "enabled", "label": "启用插件", "type": "switch",
                "default": True, "help": "关闭后所有订阅与远程指令都停用。",
            },
            # ---- 固定设置：探索页订阅接管（装了这个插件就是为了走插件订阅）----
            {
                "name": "capture_mp_subscribe", "label": "接管探索页的「订阅」", "type": "switch",
                "default": True,
                "help": "开启后，在 MoviePilot 探索页点「订阅」时，插件会自动把这条订阅复制成本插件订阅（站点/分辨率/包含词/总集数照搬），你就不用再手动进插件「从 MP 导入」。关闭则完全不动 MP 自带订阅，两边互不影响。默认开启。",
            },
            {
                "name": "capture_mp_delete", "label": "接管后删除 MP 那条订阅", "type": "switch",
                "default": True,
                "help": "配合上方「接管探索页的订阅」使用：复制进插件成功后，顺手把 MoviePilot 自带的那条删掉，避免插件和 MP 各下一遍。关闭则 MP 里保留原订阅。默认开启。",
            },
            {
                "type": "divider", "name": "ptsub_capture_divider",
            },
            # ---- 通用设置 ----
            {
                "name": "max_results", "label": "每站最多抓多少条", "type": "number",
                "default": 50, "help": "站点搜索时每个站点最多取多少条资源，10-200。",
            },
            {
                "name": "qq_image_proxy", "label": "QQ 通知图片走官方素材库", "type": "switch",
                "default": True,
                "help": "QQ 的 Markdown 图片由开放平台去下载转存公网 URL，TMDB 图床在它那侧常拉不到，只剩破图。开启后插件把图片上传到 QQ 官方素材库，通知里改用 qqbot-media:// 引用（发送时由平台转存，不依赖外部网络）；同一张图会缓存复用。上传失败时才回退到 media.themoviedb.org 域名。",
            },
            # ---- 自动入库提醒：按下载器过滤（保种用下载器不刮削）----
            {"type": "divider", "name": "ptsub_ingest_divider"},
            {
                "name": "ingest_downloaders", "label": "启用自动入库的下载器", "type": "select",
                "multiple": True,
                "options": self._ingest_dl_options(),
                "default": [],
                "help": "只有勾选的下载器下载完成才会自动刮削入库；保种用、不需要刮削的下载器不要勾选（如路径不同、只做种的）。留空 = 所有下载器都自动刮削（默认，老行为）。手动点「手动刮削入库」不受此限制，仍会按你点的那条触发。",
            },
        ]
        return form, {
            "enabled": self._enabled, "max_results": self._max_results,
            "qq_image_proxy": self._qq_image_proxy,
            "capture_mp_subscribe": self._capture_mp,
            "capture_mp_delete": self._capture_mp_delete,
            "ingest_downloaders": sorted(self._ingest_downloaders),
        }

    def _ingest_dl_options(self) -> list[dict]:
        """「启用自动入库的下载器」多选项：列出所有下载器。MP 宿主不可用时返回空。"""
        try:
            return [{"value": d["id"], "name": f"{d['name']}（{d['type']}）"}
                    for d in self.bridge.list_downloaders()]
        except Exception as exc:  # noqa: BLE001 - 拿不到下载器列表就留空，不挡表单
            logger.debug(f"[{self.plugin_name}] 读取下载器列表失败：{type(exc).__name__}: {exc}")
            return []

    def get_page(self) -> Optional[List[dict]]:
        return None

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        """注册远程命令（QQ / 微信 / TG 里直接发，穿透到插件，不走 MP 自带订阅）。

        /ptsub  片名 站点 清晰度 周期 → 一条建订阅（如：天下第一 观众 1080P 周一5:30）
        /ptfind 片名 站点 清晰度 → 只找资源直接下发下载器，不建订阅
        /ptlist      → 看自己有哪些订阅、下到第几集
        """
        try:
            event_type = EventType.PluginAction
        except Exception:
            event_type = None
        return [
            {
                "cmd": "/ptsub",
                "event": event_type,
                "desc": "订阅（定时订阅下载插件）",
                "category": "订阅",
                "data": {"action": "ptsub_subscribe"},
            },
            {
                "cmd": "/ptfind",
                "event": event_type,
                "desc": "找资源直接下载（不订阅）",
                "category": "下载",
                "data": {"action": "ptsub_find"},
            },
            {
                "cmd": "/ptlist",
                "event": event_type,
                "desc": "我的订阅与进度",
                "category": "订阅",
                "data": {"action": "ptsub_list"},
            },
        ]

    def get_agent_tools(self) -> List[Any]:
        """注册智能助手工具：说「订阅片名」「找资源下载」即可，不经 MP 自带订阅。"""
        try:
            return remote.build_agent_tools()
        except Exception as err:  # noqa: BLE001 - 智能助手不可用不影响插件其它功能
            logger.debug(f"{self.plugin_name}：智能助手工具不可用：{err}")
            return []

    @_register(_PLUGIN_ACTION_EVENT)
    def command_action(self, event: Any) -> None:
        """QQ / TG / 微信等渠道的远程命令：event_data["arg_str"] 是片名或序号。"""
        event_data = (event.event_data or {}) if event is not None else {}
        action = str(event_data.get("action") or "")
        if action not in ("ptsub_subscribe", "ptsub_find", "ptsub_list"):
            return
        channel = event_data.get("channel")
        source = event_data.get("source")
        user = event_data.get("user")
        arg = str(event_data.get("arg_str") or "").strip()
        self._run_remote_command(arg, channel, source, user, action=action)

    @_register(_MESSAGE_ACTION_EVENT)
    def message_action(self, event: Any) -> None:
        """卡片按钮回调：点一下「3」就等于用户回了「3」。

        宿主的 ``_dispatch_plugin_callback`` 会把 ``[PLUGIN]插件名|内容`` 拆开，
        用 MessageAction 事件把内容送回插件（见 ``app/chain/message.py``），
        所以按钮和手打数字走的是同一条处理链，不存在「按钮一套、文字一套」的分叉。

        按钮回调没有 username；按钮对应的那屏如果已经过期（超过了 30 分钟），
        就明确说一句「过期了」，而不是让用户对着没反应的按钮反复点。
        """
        data = (event.event_data or {}) if event is not None else {}
        if str(data.get("plugin_id") or "") != self.__class__.__name__:
            return
        text = str(data.get("text") or "").strip()
        # plugin_input 是宿主「等下一条文本输入」的内部事件，不是本插件的按钮
        if not text or text.startswith("plugin_input"):
            return
        channel = data.get("channel")
        source = data.get("source")
        userid = data.get("userid")
        logger.info(f"[{self.plugin_name}] 卡片按钮：{text!r}"
                    f"（channel={channel} source={source} user={userid}）")
        try:
            handled = self.remote_intercept_text(
                channel=channel, source=source, userid=userid, text=text)
        except Exception as exc:  # noqa: BLE001 - 回调失败不能把事件总线搞挂
            logger.warning(f"[{self.plugin_name}] 按钮回调处理失败：{type(exc).__name__}: {exc}")
            handled = False
        if not handled:
            self._remote_post(channel, source, userid,
                              "这个按钮对应的那一步已经过期了。\n"
                              "发「订阅列表」看订阅，或发「收 片名」重新搜资源。",
                              username="")

    @_register(_SUBSCRIBE_ADDED_EVENT)
    def on_mp_subscribe_added(self, event: Any) -> None:
        """探索页点「订阅」后，把这条 MP 订阅自动复制成插件订阅。

        MP 的 ``create_subscribe``（app/api/endpoints/subscribe.py）在
        ``SubscribeChain().async_add()`` 成功后广播 ``EventType.SubscribeAdded``，
        事件数据是 ``{"subscribe_id": sid, "username": ..., "mediainfo": {...}}``。
        这里只有开了「接管探索页的订阅」才动手：按 subscribe_id 直查那条订阅行，
        用和「从 MP 导入」同一套字段映射复制成插件订阅；开启「接管后删除」时
        顺手把 MP 那条删掉，避免插件和 MP 各下一遍。
        """
        # 开关关着（或没开插件）：完全不插手，MP 自带订阅照常工作
        if not getattr(self, "_capture_mp", False):
            return
        data = (event.event_data or {}) if event is not None else {}
        try:
            sid = int(data.get("subscribe_id") or 0)
        except (TypeError, ValueError):
            sid = 0
        if sid <= 0:
            return
        try:
            self._import_one_mp_sub(sid, remove=self._capture_mp_delete)
        except Exception as exc:  # noqa: BLE001 - 接管失败不能把事件总线搞挂
            logger.warning(f"[{self.plugin_name}] 接管探索页订阅 {sid} 失败："
                           f"{type(exc).__name__}: {exc}")

    # ------------------------------------------------------------ 实时入库通知
    def _sub_match_by_tmdb(self, tmdb_id: int, season: int | None,
                           is_movie: bool) -> dict | None:
        """按 TMDB ID 找插件订阅：电影按 tmdb_id，剧集按 tmdb_id + 季（没写季则任意）。"""
        if not tmdb_id:
            return None
        for s in self.store.subs():
            if int(s.get("tmdb_id") or 0) != tmdb_id:
                continue
            kind = str(s.get("kind") or "series")
            if is_movie:
                if kind == "movie":
                    return s
            else:
                if kind != "movie" and (season is None or int(s.get("season") or 0) in (0, season)):
                    return s
        return None

    def _transfer_key(self, tmdb_id: int, season: int | None, eps: list[int]) -> tuple:
        """去重键：同一部/同一季同一批集短时间内只推一次。"""
        ep_str = ",".join(str(int(x)) for x in sorted(set(eps)))
        return (int(tmdb_id), int(season or 0), ep_str)

    def _already_transfer_notified(self, key: tuple, ttl: float = 1800.0) -> bool:
        """这个 (tmdb_id, season, eps) 是否刚通过事件推过（TTL 内）。"""
        last = self._transfer_notified.get(key)
        if last is None:
            return False
        import time
        return (time.time() - last) < ttl

    def _mark_transfer_notified(self, key: tuple) -> None:
        import time
        self._transfer_notified[key] = time.time()
        # 防止无限增长：只留最近 200 个
        if len(self._transfer_notified) > 200:
            now = time.time()
            for k in sorted(self._transfer_notified, key=lambda x: self._transfer_notified[x]):
                if len(self._transfer_notified) <= 200:
                    break
                if now - self._transfer_notified[k] > 3600:
                    self._transfer_notified.pop(k, None)

    # ------------------------------------------------- 模块来源账本（v1.10.153）
    # 需求：待入库 / 入库通知的来源必须区分 订阅 / 收资源 / 自添——
    #   订阅 = 订阅模块触发下载的；收资源 = 「找资源 / 收资源（QQ 远程直下）」模块触发的；
    #   只有**没有任何模块提交记录**的才是自添。
    # 不能靠下载器里自己加的标签/分类（用户手动加也带标签，容易出错），也不能因为
    # 台账 hits 被清理 / hash 缺失就把订阅、收资源误判成自添。所以模块提交时在这里
    # 单独记一笔账（backend key=origin_state），后面分类全部以它兜底。
    _ORIGIN_STATE_KEY = "origin_state"
    _ORIGIN_BACKFILL_KEY = "origin_backfill_v1"
    ORIGIN_STATE_LIMIT = 2000

    @staticmethod
    def _down_hash(hit: Any) -> str:
        """从台账 / 账本记录里取种子 hash（小写）；没有返回空串。"""
        if not isinstance(hit, dict):
            return ""
        for f in ("hash", "download_hash", "torrent_hash"):
            v = str(hit.get(f) or "").strip().lower()
            if v:
                return v
        return ""

    def _origin_state(self) -> Dict[str, Dict[str, Any]]:
        """读取模块提交来源账本（backend key=origin_state），内存缓存一份。

        结构：``{hash: {hash, source, sub_id, name, sub, tmdb_id, kind, season, at}}``；
        ``source`` 取 ``订阅``（有 sub_id）或 ``收资源``（找资源 / QQ 远程直下）。
        """
        cache = getattr(self, "_origin_state_cache", None)
        if isinstance(cache, dict):
            return cache
        out: Dict[str, Dict[str, Any]] = {}
        try:
            raw = self.store.backend.load(self._ORIGIN_STATE_KEY, {})
        except Exception as exc:  # noqa: BLE001 - 读不到按空账本
            logger.debug(f"[{self.plugin_name}] 来源账本读取失败：{type(exc).__name__}: {exc}")
            raw = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                hh = str(k or "").strip().lower()
                if hh and isinstance(v, dict):
                    out[hh] = dict(v)
        self._origin_state_cache = out
        return out

    def _origin_state_save(self) -> None:
        """写回来源账本（只保留最近 ``ORIGIN_STATE_LIMIT`` 条）。"""
        state = getattr(self, "_origin_state_cache", None)
        if not isinstance(state, dict):
            return
        limit = int(getattr(self, "ORIGIN_STATE_LIMIT", 2000) or 2000)
        if len(state) > limit:
            keys = sorted(state, key=lambda k: str((state.get(k) or {}).get("at") or ""))
            for k in keys[: len(keys) - limit]:
                state.pop(k, None)
        try:
            self.store.backend.save(self._ORIGIN_STATE_KEY, state)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[{self.plugin_name}] 来源账本写入失败：{type(exc).__name__}: {exc}")

    def _origin_record_of(self, hit: dict, source: str = "") -> Optional[dict]:
        """台账 / 提交信息 → 账本记录（不落盘）。"""
        if not isinstance(hit, dict):
            return None
        hh = self._down_hash(hit)
        if not hh:
            return None
        sub_id = str(hit.get("sub_id") or "").strip()
        src = str(source or "").strip()
        if src not in ("订阅", "收资源"):
            src = "订阅" if sub_id else "收资源"
        try:
            tid = int(hit.get("tmdb_id") or 0)
        except (TypeError, ValueError):
            tid = 0
        name = ""
        for f in ("show", "name", "sub", "title"):
            raw = str(hit.get(f) or "").strip()
            if raw and raw not in ("手动下载", "远程直下", "订阅先手"):
                name = raw
                break
        if not name:
            name = str(hit.get("sub") or hit.get("name") or "").strip()
        return {
            "hash": hh,
            "source": src,
            "sub_id": sub_id,
            "name": name,
            "sub": str(hit.get("sub") or "").strip(),
            "tmdb_id": tid,
            "kind": "movie" if str(hit.get("kind") or "") == "movie" else "series",
            "season": hit.get("season"),
            "path": str(hit.get("path") or "").strip(),
            "downloader": str(hit.get("downloader") or "").strip(),
            # v1.10.157：整理记录 match 兜底要用的种子名 / 原始种子标题（MP 整理记录
            # 里 download_hash 为空时只能靠目录名匹配）
            "torrent": str(hit.get("original_title") or hit.get("torrent_name") or "").strip(),
            "title": str(hit.get("title") or "").strip(),
            "at": self._now_text(),
        }

    def _record_origin(self, hit: dict, source: str = "") -> None:
        """模块提交下载（订阅 / 找资源 / QQ 远程直下）时记一笔来源账本。"""
        try:
            self._ensure_origin_backfill()
        except Exception:  # noqa: BLE001 - 回填失败不影响本次记账
            pass
        rec = self._origin_record_of(hit, source)
        if not rec:
            return
        state = self._origin_state()
        prev = state.get(rec["hash"]) or {}
        if isinstance(prev, dict) and prev.get("source") in ("订阅", "收资源"):
            # 同一条种子多次提交：订阅优先（订阅追更提交过就按订阅算）
            if prev.get("source") == "订阅" or rec["source"] != "订阅":
                rec["at"] = str(prev.get("at") or rec["at"])
                rec["source"] = str(prev.get("source") or rec["source"])
                if not rec.get("sub_id"):
                    rec["sub_id"] = str(prev.get("sub_id") or "")
                if not rec.get("name"):
                    rec["name"] = str(prev.get("name") or "")
                if not rec.get("tmdb_id"):
                    rec["tmdb_id"] = prev.get("tmdb_id") or 0
                if rec.get("season") in (None, ""):
                    rec["season"] = prev.get("season")
                if not rec.get("path"):
                    rec["path"] = str(prev.get("path") or "")
                if not rec.get("downloader"):
                    rec["downloader"] = str(prev.get("downloader") or "")
                if not rec.get("torrent"):
                    rec["torrent"] = str(prev.get("torrent") or "")
                if not rec.get("title"):
                    rec["title"] = str(prev.get("title") or "")
        state[rec["hash"]] = rec
        self._origin_state_save()

    def _ensure_origin_backfill(self) -> None:
        """升级时从现有台账 hits 回填来源账本（一次性；之后新提交都走 _record_origin）。"""
        try:
            done = str(self.store.backend.load(self._ORIGIN_BACKFILL_KEY, "") or "")
        except Exception:  # noqa: BLE001
            done = ""
        if done == "1":
            return
        state = self._origin_state()
        changed = False
        try:
            hits = self.store.hits()
        except Exception:  # noqa: BLE001
            hits = []
        for hit in hits or []:
            if not isinstance(hit, dict):
                continue
            hh = self._down_hash(hit)
            if not hh or hh in state:
                continue
            rec = self._origin_record_of(hit)
            if rec:
                rec["at"] = str(hit.get("at") or rec.get("at") or "")
                state[hh] = rec
                changed = True
        if changed:
            self._origin_state_save()
        try:
            self.store.backend.save(self._ORIGIN_BACKFILL_KEY, "1")
        except Exception:  # noqa: BLE001
            pass

    def _origin_source_of(self, hit: dict,
                          origin_state: Optional[dict] = None) -> str:
        """台账记录的来源标签：优先来源账本，退台账 sub_id 判断。"""
        if origin_state is None:
            try:
                self._ensure_origin_backfill()
            except Exception:  # noqa: BLE001
                pass
            origin_state = self._origin_state()
        hh = self._down_hash(hit)
        rec = (origin_state or {}).get(hh) if hh else None
        if isinstance(rec, dict) and str(rec.get("source") or "") in ("订阅", "收资源"):
            return str(rec["source"])
        return "订阅" if str((hit or {}).get("sub_id") or "").strip() else "收资源"

    def _import_origin(self, tmdb_id: int, title: str, sub: dict | None,
                       hits: list[dict] | None = None,
                       download_hash: str = "") -> tuple[str, str]:
        """入库通知的来源三分类：订阅 / 收资源 / 自添。

        - 订阅：插件订阅自动追更入库的（有匹配订阅）；
        - 收资源：找资源页手动下载、QQ「收 片名」远程直下（模块提交记录里有，没挂订阅）；
        - 自添：自己往下载器里加种子，MP 整理入库的（模块提交记录里根本没有这条）。
        v1.10.153：来源以插件各模块的提交记录账本（origin_state，订阅 add_hit / 找资源
        api_download / QQ 收资源 _dl_submit 时写入）兜底，不依赖下载器自己加的标签；
        台账 hits 被清理了也仍按账本分类。返回 ``(标签, 显示名)``。
        """
        name = str(title or "").strip()
        if sub and (sub.get("tmdb_id") or sub.get("name")):
            return "订阅", str(sub.get("name") or name).strip() or name
        if hits is None:
            try:
                hits = self.store.hits()
            except Exception:  # noqa: BLE001 - 读不到台账就当自添
                hits = []
        try:
            self._ensure_origin_backfill()
        except Exception:  # noqa: BLE001 - 账本读不到不影响分类
            pass
        origin_state = self._origin_state()
        hh = str(download_hash or "").strip().lower()
        # 1) 下载 hash 命中台账 / 模块来源账本：直接定订阅 / 收资源（台账被清也算）
        if hh:
            for hit in hits or []:
                if not isinstance(hit, dict):
                    continue
                if str(hit.get("status") or "submitted") != "submitted":
                    continue
                hit_hash = ""
                for f in ("hash", "download_hash", "torrent_hash"):
                    v = str(hit.get(f) or "").strip().lower()
                    if v:
                        hit_hash = v
                        break
                if hit_hash != hh:
                    continue
                if str(hit.get("sub_id") or "").strip():
                    return "订阅", str(hit.get("sub") or name).strip() or name
                return "收资源", name
            rec = origin_state.get(hh)
            if isinstance(rec, dict):
                src = str(rec.get("source") or "")
                rname = str(rec.get("name") or rec.get("show") or name).strip() or name
                if src == "订阅":
                    return "订阅", rname
                if src == "收资源":
                    return "收资源", rname
        try:
            tid = int(tmdb_id or 0)
        except (TypeError, ValueError):
            tid = 0
        want = _norm_name(name) if name else ""
        for hit in hits or []:
            if not isinstance(hit, dict):
                continue
            if str(hit.get("status") or "submitted") != "submitted":
                continue
            try:
                htid = int(hit.get("tmdb_id") or 0)
            except (TypeError, ValueError):
                htid = 0
            same = bool(tid and htid and tid == htid)
            if not same and want:
                for key in ("show", "sub", "title"):
                    raw = str(hit.get(key) or "").strip()
                    if not raw or raw in ("手动下载", "远程直下", "订阅先手"):
                        continue
                    if _norm_name(raw) == want:
                        same = True
                        break
            if not same:
                continue
            if str(hit.get("sub_id") or "").strip():
                # 订阅提交过（订阅后来删了也算订阅来源）
                return "订阅", str(hit.get("sub") or name).strip() or name
            return "收资源", name
        # 2) 台账里没有了：用模块来源账本按 TMDB / 片名兜底（避免误判自添）
        for rec in origin_state.values():
            if not isinstance(rec, dict):
                continue
            src = str(rec.get("source") or "")
            if src not in ("订阅", "收资源"):
                continue
            try:
                rtid = int(rec.get("tmdb_id") or 0)
            except (TypeError, ValueError):
                rtid = 0
            same = bool(tid and rtid and tid == rtid)
            if not same and want:
                for key in ("name", "show", "title"):
                    raw = str(rec.get(key) or "").strip()
                    if not raw or raw in ("手动下载", "远程直下", "订阅先手"):
                        continue
                    if _norm_name(raw) == want:
                        same = True
                        break
            if not same:
                continue
            rname = str(rec.get("name") or rec.get("show") or name).strip() or name
            return ("订阅" if src == "订阅" else "收资源"), rname
        return "自添", name

    def _build_library_event_message(self, *, tmdb_id: int, title: str, year: str,
                                     kind: str, season: int | None, eps: list[int],
                                     dest: str, sub: dict | None,
                                     download_hash: str = "") -> tuple[str, str]:
        """拼一条「实时入库」通知（事件驱动）。

        ``sub`` 非空表示属于插件订阅 → 标题前加「订阅推送」标记；为空则不带。
        精简格式：来源（订阅 / 收资源 / 自添）/ 集数或类型 / 状态 / 入库路径 / 时间。
        """
        now = self._now_text()
        origin, origin_name = self._import_origin(
            tmdb_id, title, sub, download_hash=download_hash)
        prefix = "订阅推送｜" if origin == "订阅" else ""
        ep_text = ""
        if kind == "movie":
            ep_text = "类型：电影"
        elif eps:
            # 聚合窗口里的集只是这一小批到达的；之前窗口已推过的集不在其中，
            # 所以这里不标「缺第 x 集」（那会把已入库的集误报成缺）。
            ep_text = f"集数：第 {_ep_seq_text(eps)} 集"
        lines = [f"{origin}：{origin_name}"]
        if ep_text:
            lines.append(ep_text)
        lines.append("状态：已入库（刮削完成）")
        if dest:
            lines.append(f"文件：{self._short_path(dest)}")
        lines.append(f"入库时间：{now}")
        head = f"✅ 已入库｜{title}"
        if kind == "movie":
            head += "（电影）"
        elif eps:
            # 多集合并推时标题也按集号升序（第 17、19、22、25、26 集）
            head += f" 第 {_ep_seq_text(sorted(set(eps)))} 集"
        return f"{prefix}{head}", "\n".join(lines)

    def _queue_import_event(self, batch_key: tuple, payload: dict) -> None:
        """把一条入库事件放进聚合缓冲，窗口到期后合并推送。"""
        with self._import_lock:
            item = self._import_pending.get(batch_key)
            if item is None:
                item = {"eps": set()}
                self._import_pending[batch_key] = item
                timer = threading.Timer(self.IMPORT_BATCH_WAIT,
                                        self._flush_import_batch, args=(batch_key,))
                timer.daemon = True
                self._import_timers[batch_key] = timer
                timer.start()
            item.update({k: v for k, v in payload.items() if k != "eps"})
            item["eps"].update(payload.get("eps") or [])

    def _flush_import_batch(self, batch_key: tuple) -> None:
        """聚合窗口到期：把攒下的集按集号升序合成一条推送。"""
        with self._import_lock:
            item = self._import_pending.pop(batch_key, None)
            self._import_timers.pop(batch_key, None)
        if not item:
            return
        eps = sorted({int(x) for x in (item.get("eps") or [])})
        try:
            title, text = self._build_library_event_message(
                tmdb_id=int(item.get("tmdb_id") or 0),
                title=str(item.get("title") or ""),
                year=str(item.get("year") or ""),
                kind=str(item.get("kind") or "series"),
                season=item.get("season"), eps=eps,
                dest=str(item.get("dest") or ""), sub=item.get("sub"),
                download_hash=str(item.get("download_hash") or ""))
            self._notify(title, text)
        except Exception as exc:  # noqa: BLE001 - 推送失败不能搞挂事件总线/定时器
            logger.warning(f"[{self.plugin_name}] 实时入库通知失败"
                           f"（{item.get('title')}）：{type(exc).__name__}: {exc}")

    def _flush_import_batches(self) -> None:
        """立刻把攒着的入库通知全部发出（停服 / 测试用）。"""
        with self._import_lock:
            keys = list(self._import_pending)
            for timer in list(self._import_timers.values()):
                try:
                    timer.cancel()
                except Exception:  # noqa: BLE001
                    pass
            self._import_timers.clear()
        for key in keys:
            self._flush_import_batch(key)

    @staticmethod
    def _transfer_hash(tinfo: Any) -> str:
        """从整理事件 transferinfo 里取种子 hash（小写）；取不到返回空串。"""
        if isinstance(tinfo, dict):
            for key in ("download_hash", "hash", "downloadhash"):
                v = str(tinfo.get(key) or "").strip().lower()
                if v:
                    return v
            return ""
        for key in ("download_hash", "hash", "downloadhash"):
            try:
                v = str(getattr(tinfo, key, "") or "").strip().lower()
            except Exception:  # noqa: BLE001 - 属性访问异常按没有
                v = ""
            if v:
                return v
        return ""

    def _selfadd_handle_transfer(self, *, tmdb_id: int, kind: str, season: int = 0,
                                 title: str = "", tinfo: Any = None,
                                 sub: Optional[dict] = None) -> int:
        """整理入库事件 → 把对应自添种子持久化记成「入库完毕」（v1.10.152）。

        匹配优先级：事件里的下载 hash 命中在追踪的自添；其次同一 TMDB 身份 / 类型
        （剧集同季）的在追踪自添；最后：事件来源判定为「自添」（订阅 / 收资源台账里
        都没这条）且带下载 hash、且这条种子**经过插件记录过**（见过下载中 / 在追踪 /
        已确认）时直接补记一条已完成。返回标记条数。
        """
        try:
            tmdb_id = int(tmdb_id or 0)
        except (TypeError, ValueError):
            tmdb_id = 0
        kind = "movie" if str(kind) == "movie" else "series"
        try:
            season = int(season or 0)
        except (TypeError, ValueError):
            season = 0
        th = self._transfer_hash(tinfo)
        state = self._selfadd_state()
        pending = self._selfadd_pending
        cands = set(pending.keys()) | {
            k for k, v in state.items()
            if isinstance(v, dict) and str(v.get("state") or "") == "confirmed"}
        marked = 0
        for hh in cands:
            prev = state.get(hh) or {}
            if str(prev.get("state") or "") == "done":
                continue
            st = pending.get(hh) or {}
            matched = bool(th and th == hh)
            if not matched and tmdb_id:
                tid = self._selfadd_int(st.get("tmdb_id") or prev.get("tmdb_id"))
                skind = str(st.get("kind") or prev.get("kind") or "series")
                matched = bool(tid and tid == tmdb_id and skind == kind)
                if matched and kind != "movie":
                    sseason = self._selfadd_int(st.get("season") or prev.get("season"))
                    if season and sseason and season != sseason:
                        matched = False
            if not matched:
                continue
            merged = dict(prev)
            for k, v in st.items():
                if v not in (None, "", 0, False) or k in ("tmdb_id", "season"):
                    merged[k] = v
            if prev.get("path") and not merged.get("save_path"):
                merged["save_path"] = prev.get("path")
            merged["name"] = str(merged.get("name") or title or "")
            if tmdb_id:
                merged["tmdb_id"] = tmdb_id
            merged["kind"] = kind
            if season:
                merged["season"] = season
            self._mark_selfadd_done(hh, merged, name=title)
            marked += 1
        if not marked and th and tmdb_id:
            # v1.10.153：只有经过插件读取记录过的自添（见过下载中 / 在追踪 / 已确认）
            # 才补记「入库完毕」；没记录过的（原先就在下载器里下完的老种子）不记。
            try:
                recorded = bool(self._selfadd_is_recorded(th, state.get(th)))
            except Exception:  # noqa: BLE001
                recorded = th in pending or th in state
            if not recorded:
                return marked
            try:
                origin, _ = self._import_origin(tmdb_id, title, sub,
                                                download_hash=th)
            except Exception:  # noqa: BLE001
                origin = ""
            if origin == "自添" and th not in state:
                self._mark_selfadd_done(th, {
                    "name": title, "tmdb_id": tmdb_id, "kind": kind,
                    "season": season, "downloader": "", "save_path": "",
                }, name=title)
                marked += 1
        return marked

    def _sync_ingest_on_transfer(self, *, tmdb_id: int, kind: str, season: int = 0,
                                 eps: Optional[list] = None, title: str = "",
                                 download_hash: str = "",
                                 sub: Optional[dict] = None) -> int:
        """整理入库完成 → 同步「待入库」台账与订阅的已入库状态（v1.10.153）。

        用户诉求：入库通知都提示「已入库（刮削完成）」了，待入库里的对应记录、
        对应刮削 / 媒体库状态也要一起更新——完成的立刻移出待入库，下次不再和
        「没刮削入库」的混在一起重复通知 / 重复刮削。

        - 台账 hits：按下载 hash（或 TMDB + 类型 + 季）匹配未入库的提交，电影记
          ``landed=True``，剧集把本次入库的集并入 ``landed_eps``（只增不减）；
        - 订阅：剧集把集号并入 ``library_eps`` 并 ``mark_delivered``，标
          ``lib_synced`` / ``lib_at``；电影记 ``lib_in=True / lib_synced=True /
          lib_notified=True``；
        - 清掉对应的待确认 / 已提醒标记，避免已完成的再出现在确认流程里。
        返回本次同步改动的条数。
        """
        try:
            tmdb_id = int(tmdb_id or 0)
        except (TypeError, ValueError):
            tmdb_id = 0
        kind = "movie" if str(kind or "") == "movie" else "series"
        try:
            season = int(season or 0)
        except (TypeError, ValueError):
            season = 0
        ep_set: set[int] = set()
        for e in (eps or []):
            try:
                e = int(e)
            except (TypeError, ValueError):
                continue
            if e > 0:
                ep_set.add(e)
        th = str(download_hash or "").strip().lower()
        want_title = _norm_name(title) if title else ""
        now_text = self._now_text()
        changed = 0
        matched_sub_ids: list[str] = []
        # 1) 台账 hits：对应提交标已入库
        try:
            hits = self.store.hits()
        except Exception:  # noqa: BLE001 - 台账读不到不影响订阅同步
            hits = []
        if hits:
            updated: list[dict] = []
            hits_changed = False
            for hit in hits:
                if not isinstance(hit, dict):
                    updated.append(hit)
                    continue
                if (str(hit.get("status") or "submitted") != "submitted"
                        or self._hit_is_landed(hit)):
                    updated.append(hit)
                    continue
                h = self._down_hash(hit)
                matched = bool(th and h and th == h)
                hkind = "movie" if str(hit.get("kind") or "") == "movie" else "series"
                if not matched and tmdb_id:
                    try:
                        htid = int(hit.get("tmdb_id") or 0)
                    except (TypeError, ValueError):
                        htid = 0
                    if htid and htid == tmdb_id and hkind == kind:
                        if kind == "movie":
                            matched = True
                        else:
                            raw_s = hit.get("season")
                            try:
                                hs = int(raw_s) if raw_s not in (None, "") else 0
                            except (TypeError, ValueError):
                                hs = 0
                            matched = (not hs or not season or hs == season)
                if not matched and not tmdb_id and want_title and hkind == kind:
                    for f in ("show", "sub"):
                        raw = str(hit.get(f) or "").strip()
                        if not raw or raw in ("手动下载", "远程直下", "订阅先手"):
                            continue
                        if _norm_name(raw) == want_title:
                            matched = True
                            break
                if not matched:
                    updated.append(hit)
                    continue
                new_hit = dict(hit)
                if hkind == "movie" or kind == "movie":
                    new_hit["landed"] = True
                else:
                    all_eps = _ep_numbers(hit.get("all_eps") or []) or self._hit_eps(hit)
                    if not all_eps and ep_set:
                        all_eps = sorted(ep_set)
                    if ep_set:
                        mark = sorted(set(ep_set) & set(all_eps)) if all_eps else sorted(ep_set)
                    else:
                        # 事件没带集号：只覆盖一集的提交能确定就是它；多集先不动等对账
                        mark = list(all_eps) if len(all_eps) == 1 else []
                    if not mark:
                        updated.append(hit)
                        continue
                    landed = sorted(set(_ep_numbers(hit.get("landed_eps") or [])) | set(mark))
                    new_hit["landed_eps"] = landed
                    new_hit["all_eps"] = all_eps
                    if len(landed) == 1:
                        new_hit["episode"] = landed[0]
                        new_hit["episodes"] = []
                    else:
                        new_hit["episode"] = None
                        new_hit["episodes"] = landed
                    new_hit["pack"] = len(landed) > 1
                new_hit["landed_at"] = now_text
                updated.append(new_hit)
                hits_changed = True
                changed += 1
                sid_hit = str(hit.get("sub_id") or "").strip()
                if sid_hit and sid_hit not in matched_sub_ids:
                    matched_sub_ids.append(sid_hit)
                hk = str(hit.get("dedup_key") or hit.get("hash") or hit.get("path") or "")
                if hk:
                    self._ingest_ask_notified.pop(hk, None)
                    self._pending_ingest.pop(hk, None)
            if hits_changed:
                try:
                    self.store.save_hits(updated)
                except Exception as exc:  # noqa: BLE001
                    logger.info(f"[{self.plugin_name}] 入库同步台账写回失败："
                                f"{type(exc).__name__}: {exc}")
        # 2) 订阅状态同步（事件匹配到的订阅；没有则看命中台账挂的订阅）
        subs_to_sync: list[dict] = []
        if isinstance(sub, dict) and str(sub.get("id") or "").strip():
            subs_to_sync.append(sub)
        elif matched_sub_ids:
            for sid_hit in matched_sub_ids[:3]:
                try:
                    got_sub = self.store.get_sub(sid_hit)
                except Exception:  # noqa: BLE001
                    got_sub = None
                if isinstance(got_sub, dict) and got_sub:
                    subs_to_sync.append(got_sub)
        for sub_row in subs_to_sync:
            sid = str(sub_row.get("id") or "").strip()
            if not sid:
                continue
            try:
                cur = self.store.get_sub(sid) or sub_row
            except Exception:  # noqa: BLE001
                cur = sub_row
            try:
                if kind == "movie" or str(cur.get("kind") or "series") == "movie":
                    fields = {"lib_in": True, "lib_synced": True,
                              "lib_notified": True, "lib_at": now_text}
                    if not cur.get("lib_in") or not cur.get("lib_synced") \
                            or not cur.get("lib_notified") or cur.get("lib_at") != now_text:
                        self.store.set_sub_fields(sid, **fields)
                        changed += 1
                else:
                    cur_lib = sorted({int(x) for x in (cur.get("library_eps") or [])})
                    merged = sorted(set(cur_lib) | ep_set) if ep_set else cur_lib
                    fields: dict = {"lib_synced": True, "lib_at": now_text}
                    if merged != cur_lib:
                        fields["library_eps"] = merged
                    if (fields.get("library_eps") is not None
                            or not cur.get("lib_synced") or cur.get("lib_at") != now_text):
                        self.store.set_sub_fields(sid, **fields)
                        changed += 1
                    if ep_set:
                        self.store.mark_delivered(sid, sorted(ep_set))
            except Exception as exc:  # noqa: BLE001 - 单条订阅同步失败不影响其它
                logger.debug(f"[{self.plugin_name}] 入库同步订阅状态失败："
                             f"{type(exc).__name__}: {exc}")
        return changed

    @_register(_TRANSFER_COMPLETE_EVENT)
    def on_transfer_complete(self, event: Any) -> None:
        """MP 整理入库完成（刮削后进媒体库）的实时通知。

        事件数据来自 app/chain/transfer.py：{meta, mediainfo, transferinfo}。
        v1.10.102 起由主开关「入库刮削推送」统管，默认关（订阅+非订阅都关）：
        - 主开关关着：一律不推；
        - 主开关开着：属于本插件订阅的内容推 + 标题前加「订阅推送｜」，
          非订阅内容也推但不加标记。
        同一批集短时间内不重复推（事件 + 轮询各来一遍只推一次）。
        """
        data = (event.event_data or {}) if event is not None else {}
        media = data.get("mediainfo") or {}
        meta = data.get("meta") or {}
        tinfo = data.get("transferinfo") or {}
        try:
            tmdb_id = int(getattr(media, "tmdb_id", 0) or 0)
        except (TypeError, ValueError):
            tmdb_id = 0
        if not tmdb_id:
            return
        title = str(getattr(media, "title", "") or getattr(media, "original_title", "") or "").strip()
        if not title:
            if isinstance(meta, dict):
                title = str(meta.get("title") or meta.get("name") or "").strip()
            else:
                title = str(getattr(meta, "title", "") or getattr(meta, "name", "") or "").strip()
        year = str(getattr(media, "year", "") or "").strip()
        mtype = getattr(media, "type", None)
        mtype_s = str(mtype.value if hasattr(mtype, "value") else mtype or "")
        is_movie = mtype_s in ("电影", "MOVIE", "movie")
        try:
            season = int(getattr(media, "season", 0) or 0)
        except (TypeError, ValueError):
            season = 0
        if is_movie:
            season = None
        # 集数：优先 meta.episode_list / episode，再试 transferinfo
        eps: list[int] = []
        raw_eps = None
        if isinstance(meta, dict):
            raw_eps = meta.get("episode_list") or meta.get("episodes")
        else:
            raw_eps = getattr(meta, "episode_list", None) or getattr(meta, "episodes", None)
        for e in (raw_eps or []):
            try:
                eps.append(int(e))
            except (TypeError, ValueError):
                continue
        if not eps:
            if isinstance(meta, dict):
                ep = meta.get("episode") or 0
            else:
                ep = getattr(meta, "episode", 0) or 0
            try:
                ep = int(ep)
                if ep > 0:
                    eps.append(ep)
            except (TypeError, ValueError):
                pass
        if not eps and not is_movie:
            eps = []
        dest = ""
        if isinstance(tinfo, dict):
            dest = str(tinfo.get("target_path") or tinfo.get("path") or "")
        else:
            dest = str(getattr(tinfo, "target_path", "") or getattr(tinfo, "path", "") or "")

        # 属于插件订阅？
        sub = self._sub_match_by_tmdb(tmdb_id, season, is_movie)
        # v1.10.153：整理入库事件里的下载 hash（台账 / 来源账本 / 自添全部按它对上）
        th = self._transfer_hash(tinfo)
        # v1.10.152：整理入库完成——不管推送开不开，都把自添种子记为「入库完毕」
        # （及时移出待入库，之后不再发确认 / 提醒）。
        try:
            self._selfadd_handle_transfer(
                tmdb_id=tmdb_id, kind="movie" if is_movie else "series",
                season=season or 0, title=title, tinfo=tinfo, sub=sub)
        except Exception as exc:  # noqa: BLE001 - 自添记账失败不能搞挂入库通知
            logger.debug(f"[{self.plugin_name}] 自添入库事件记账跳过：{type(exc).__name__}: {exc}")
        # v1.10.153：入库完成 → 同步待入库台账（landed / landed_eps，立刻移出待入库）
        # 与订阅媒体库状态（library_eps / delivered_eps / lib_synced），已经入库的
        # 不再混在「没刮削入库」里重复通知 / 重复刮削。
        try:
            self._sync_ingest_on_transfer(
                tmdb_id=tmdb_id, kind="movie" if is_movie else "series",
                season=season or 0, eps=eps, title=title,
                download_hash=th, sub=sub)
        except Exception as exc:  # noqa: BLE001 - 状态同步失败不能搞挂入库通知
            logger.debug(f"[{self.plugin_name}] 入库状态同步跳过：{type(exc).__name__}: {exc}")
        # 入库刮削推送主开关（默认关）：关着就一律不推（订阅和非订阅都不推）
        if not self._notify_library_push:
            return
        key = self._transfer_key(tmdb_id, season, eps)
        if self._already_transfer_notified(key):
            return
        if sub and not sub.get("notify", True):
            return
        # 入队聚合：同一部/同一季短窗口内到达的集合并成一条按集号升序推送。
        # 去重同时按批和按单集各记一份：巡检 _sync_library 可能是多集一批，
        # 逐集比对时才认得出这些集事件已经推过了，不会再来一遍。
        self._mark_transfer_notified(key)
        for ep in eps:
            self._mark_transfer_notified(self._transfer_key(tmdb_id, season, [ep]))
        batch_key = (int(tmdb_id), int(season or 0), "movie" if is_movie else "series")
        self._queue_import_event(batch_key, {
            "tmdb_id": tmdb_id, "title": title, "year": year,
            "kind": "movie" if is_movie else "series", "season": season,
            "eps": eps, "dest": dest, "sub": sub, "download_hash": th,
        })

    def get_service(self) -> Optional[List[dict]]:
        # 每条订阅独立计划，用插件自有调度器动态增删，不占用宿主公共服务表。
        return None

    def get_api(self) -> List[Dict[str, Any]]:
        # 动态插件路由默认 auth="apikey"，校验的是 API_TOKEN；本 NAS 上 API_TOKEN 为空，
        # 因此必须显式声明 bear，走宿主登录态 JWT（与 BrushFlow / CourseOrganizer 一致）。
        # 宿主前端注入的 api 实例会自动携带 Authorization: Bearer <jwt>。
        routes = [
            {"path": "/options", "endpoint": self.api_options, "methods": ["GET"], "summary": "站点/下载器/规则选项"},
            {"path": "/subs", "endpoint": self.api_subs, "methods": ["GET"], "summary": "订阅列表"},
            {"path": "/logs", "endpoint": self.api_logs, "methods": ["GET"], "summary": "运行日志与命中"},
            {"path": "/ingest/now", "endpoint": self.api_ingest_now, "methods": ["POST"], "summary": "手动刮削入库（兜底：按订阅 TMDB 身份立即触发整理）"},
            {"path": "/ingest/batch", "endpoint": self.api_ingest_batch, "methods": ["POST"], "summary": "待入库批量手动刮削入库（发确认消息，回「确认入库」或 是/确认/好的/确定 按身份入库）"},
            {"path": "/probe", "endpoint": self.api_probe, "methods": ["GET"], "summary": "自检"},
            {"path": "/debug", "endpoint": self.api_debug, "methods": ["GET"], "summary": "临时排障：下载器配置与任务"},
            {"path": "/meta/refresh", "endpoint": self.api_meta_refresh, "methods": ["POST"], "summary": "同步海报与总集数"},
            {"path": "/meta/search", "endpoint": self.api_meta_search, "methods": ["GET"], "summary": "按名字查 TMDB 候选"},
            {"path": "/meta/advance", "endpoint": self.api_meta_advance, "methods": ["GET"], "summary": "TMDB 下一集播出日期与媒体库已入库集数"},
            {"path": "/mp/subs", "endpoint": self.api_mp_subs, "methods": ["GET"], "summary": "列出 MoviePilot 自带订阅，供导入"},
            {"path": "/mp/import", "endpoint": self.api_mp_import, "methods": ["POST"], "summary": "把 MP 自带订阅导入本插件（可同时删除 MP 里的）"},
            {"path": "/mp/delete", "endpoint": self.api_mp_delete, "methods": ["POST"], "summary": "删除 MoviePilot 自带的订阅"},
            {"path": "/notify/test", "endpoint": self.api_notify_test, "methods": ["POST"], "summary": "发送测试通知"},
            {"path": "/notify/import-toggle", "endpoint": self.api_notify_import_toggle, "methods": ["POST"], "summary": "开关「入库刮削推送」（实时入库通知主开关，默认关）"},
            {"path": "/downloaders/test", "endpoint": self.api_downloader_test, "methods": ["GET"], "summary": "测试下载器连接"},
            {"path": "/sub", "endpoint": self.api_sub_save, "methods": ["POST"], "summary": "新增或修改订阅"},
            {"path": "/sub/delete", "endpoint": self.api_sub_delete, "methods": ["POST"], "summary": "删除订阅"},
            {"path": "/sub/toggle", "endpoint": self.api_sub_toggle, "methods": ["POST"], "summary": "启用或停用订阅"},
            {"path": "/sub/archive", "endpoint": self.api_sub_archive, "methods": ["POST"], "summary": "移入「已完结」或恢复回「订阅中」"},
            {"path": "/sub/reset", "endpoint": self.api_sub_reset, "methods": ["POST"], "summary": "清空已下载集数台账"},
            {"path": "/sub/run", "endpoint": self.api_sub_run, "methods": ["POST"], "summary": "立即试运行"},
            {"path": "/search", "endpoint": self.api_search, "methods": ["POST"], "summary": "按站点搜索资源"},
            {"path": "/download", "endpoint": self.api_download, "methods": ["POST"], "summary": "提交种子到下载器"},
            {"path": "/pref/clear", "endpoint": self.api_pref_clear, "methods": ["POST"], "summary": "清空站点资源偏好"},
            {"path": "/defaults", "endpoint": self.api_defaults_save, "methods": ["POST"], "summary": "保存新建订阅的默认站点与规则"},
        ]
        for route in routes:
            route["auth"] = "bear"
        return routes

    # ------------------------------------------------------------ 调度
    def _gap_eps(self, sub: dict) -> list[int]:
        """「已完结」订阅里真正从没下过的集（删过的不算，delivered_eps 只增不减）。"""
        sc = episode_scope(sub)
        if not sc["total"] or sc["left"] <= 0:
            return []
        done = {int(x) for x in (sub.get("delivered_eps") or [])}
        return [ep for ep in range(sc["start"], sc["end"] + 1) if ep not in done]

    def _remove_gap_job(self, sid: str) -> None:
        if self._scheduler:
            try:
                self._scheduler.remove_job(f"gap:{sid}")
            except Exception:
                pass

    def _add_gap_job(self, sub: dict) -> None:
        """归档但还缺集：挂一个低频补齐任务，补完由 _gap_run 自己摘掉。"""
        if not self._scheduler:
            return
        from apscheduler.triggers.interval import IntervalTrigger

        sid = str(sub.get("id") or "")
        if not sid:
            return
        try:
            self._scheduler.add_job(
                self._gap_run, IntervalTrigger(minutes=self.GAP_INTERVAL_MINUTES, timezone=TZ),
                args=[sid], id=f"gap:{sid}", name=f"完结补缺：{sub.get('name')}",
                replace_existing=True, max_instances=1, coalesce=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{self.plugin_name}] 完结补缺任务注册失败：{type(exc).__name__}: {exc}")

    def _gap_run(self, sid: str) -> None:
        sub = self.store.get_sub(sid)
        if not sub or not sub.get("enabled"):
            self._remove_gap_job(sid)
            return
        # 归档的、或已播完但还没归档（区间还缺集）的都走补缺：
        # 缺口直接按区间里从没下过的集算，不依赖节目表逐集等。
        gaps = (self._gap_eps(sub)
                if (sub.get("archived") or self._season_finished(sub)) else [])
        if not gaps:
            self._remove_gap_job(sid)
            # 缺口都下过了，顺手归档（区间全下过 + TMDB 已播完才生效，不满足会原样返回）
            try:
                self._maybe_archive(sub)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[{self.plugin_name}] 补缺完成归档检查跳过：{type(exc).__name__}: {exc}")
            return
        ok, why = self._downloader_ready(sub)
        if not ok:
            logger.info(f"[{self.plugin_name}] 完结补缺暂缓：{sub.get('name')} 的下载器{why}，下轮再试")
            return
        self._run_sub(sid, reason="完结补缺")

    def _gap_boot(self) -> None:
        """插件启动后先扫一遍：不用等 30 分钟才发现有「已完结还缺集」的订阅。"""
        try:
            for sub in self.store.subs():
                if sub.get("archived") and sub.get("enabled") and self._gap_eps(sub):
                    self._gap_run(str(sub.get("id") or ""))
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[{self.plugin_name}] 完结补缺开机自检跳过：{type(exc).__name__}: {exc}")

    @staticmethod
    def _last_pick_hint(hits: list[dict], sid: str) -> tuple[str, str, str]:
        """上一条实际下到的站点 + 发布组 + 分辨率：让跨轮的种子格式保持一致。

        ``add_hit`` 用 insert(0)，hits 是最新在前，所以正序第一条就是上一次。
        分辨率也一起记住：这条订阅一直在下 1080p，就别下一轮突然混进 4K。
        """
        for h in (hits or []):
            if str(h.get("sub_id") or "") != sid or h.get("status") != "submitted":
                continue
            site = str(h.get("domain") or h.get("site") or "").strip().lower()
            res = str(h.get("resolution") or "").strip().lower()
            spec = "4k" if ("4k" in res or "2160" in res) else (
                "1080p" if "1080" in res else ("720p" if "720" in res else ""))
            return site, candidate_group({"title": str(h.get("title") or "")}), spec
        return "", "", ""

    @staticmethod
    def _allow_pack(sub: dict) -> bool:
        """「优先整季包」总开关：允许不允许考虑整季包 / 分季打包。

        这里只读用户的开关，不再因为「库里已有单集」就一律拒绝——
        值不值得下这个包要按「这个包能补多少集」算，那是候选级的事，
        在 ``filter_candidates`` 里逐条判断（见 PACK_GAP_MIN）。
        以前在这里一刀切，凡人修仙传这种「1-200 有分季打包、201 之后才是分集」
        的剧，只要下过一集单集就再也下不了打包季，0 命中死等。
        """
        return bool(sub.get("pack_first", True))

    @staticmethod
    def _season_finished(sub: dict, reason: str = "") -> bool:
        """我订阅的这段集数是不是「全部播完了」（只看台账里已有的缓存，不打 TMDB）。

        v1.10.92：口径改成「按订阅区间 [ep_start, ep_end] 判断」——
        ``air_done`` / ``air_state`` 由 :func:`air_scope_state` 按订阅区间算好缓存，
        只有 TMDB 播出表里订阅区间已经没有未播的集，才算完结。整季还有别的集没播
        不影响「我订阅的这部分已播完」；反过来整季包/整季完结也不能顶替我订阅的区间
        （订阅 280-338、第 289 集 12-31 才播 → 追更中，不做规格变通）。
        完结变通只在完结后生效：新剧追更时站点当场更新的种子本来就是完整的，
        严格按订阅规则下，绝不因为别的规格集数多就变规则。
        """
        if (sub.get("kind") or "series") == "movie":
            # 电影没有「追更」阶段：按已完结处理，保留原有的替代规则降级；
            # 规格切换 / 同组补集都有 not is_movie 保护，不会作用到电影上。
            return True
        if sub.get("archived") or str(reason or "") == "完结补缺":
            return True
        if sub.get("air_done") is True:
            return True
        # recommend_from_air 给的状态：airing / finished / unknown
        return str(sub.get("air_state") or "").strip().lower() in ("finished", "ended", "完结")

    def _rebuild_jobs(self) -> None:
        if not self._scheduler:
            return
        for job in list(self._scheduler.get_jobs()):
            if job.id.startswith(("sub:", "retry:", "gap:")):
                try:
                    self._scheduler.remove_job(job.id)
                except Exception:
                    pass
        self._retry_state.clear()
        for sub in self.store.subs():
            if not sub.get("enabled"):
                continue
            # 已完结 = 不再追更守候，但区间里还缺集时仍按低频把缺口补上；
            # 「看完删了别自己下回来」由 delivered_eps（只增不减）保证。
            if sub.get("archived"):
                if self._gap_eps(sub):
                    self._add_gap_job(sub)
                continue
            # 已播完但区间还缺集（未归档）：除了原计划，另挂「完结补缺」低频任务，
            # 站内一出种下一轮就自动补上，不用干等第二天/下一次计划时间。
            if ((sub.get("kind") or "series") != "movie"
                    and self._season_finished(sub) and self._gap_eps(sub)):
                self._add_gap_job(sub)
            try:
                trigger = build_trigger(sub, TZ)
                job = self._scheduler.add_job(
                    self._run_sub, trigger, args=[sub["id"]],
                    id=f"sub:{sub['id']}", name=f"补搜：{sub['name']}",
                    replace_existing=True, max_instances=1, coalesce=True,
                )
                # APScheduler 在调度器启动前是「待定任务」，此时读 next_run_time
                # 会抛 AttributeError，所以用 getattr 兜底（下次执行时间在 api_subs 里补）
                run_at = getattr(job, "next_run_time", None)
                if run_at:
                    self.store.set_next_run(sub["id"], run_at.strftime("%Y-%m-%d %H:%M"))
            except Exception as exc:
                logger.warning(f"[{self.plugin_name}] 订阅 {sub.get('name')} 计划注册失败：{exc}")

    def _reschedule_sub_job(self, sid: str) -> None:
        """只重建这一条订阅的 cron job，让改过的 schedule_time 立即生效。

        不用 ``_rebuild_jobs``：那会连带清掉其它订阅正在进行的 retry 状态、
        把它们的下次执行时间也重置一遍。时间校准只动这一条。
        """
        if not self._scheduler:
            return
        sub = self.store.get_sub(sid)
        if not sub or not sub.get("enabled") or sub.get("archived"):
            return
        try:
            trigger = build_trigger(sub, TZ)
            job = self._scheduler.add_job(
                self._run_sub, trigger, args=[sid],
                id=f"sub:{sid}", name=f"补搜：{sub.get('name')}",
                replace_existing=True, max_instances=1, coalesce=True,
            )
            run_at = getattr(job, "next_run_time", None)
            if run_at:
                self.store.set_next_run(sid, run_at.strftime("%Y-%m-%d %H:%M"))
        except Exception as exc:
            logger.warning(f"[{self.plugin_name}] 订阅 {sub.get('name')} 校准后计划重建失败：{exc}")

    def _next_run_text(self, sid: str) -> str:
        """实时读调度器里的下次执行时间，读不到就返回空。"""
        if not self._scheduler or not sid:
            return ""
        try:
            job = self._scheduler.get_job(f"sub:{sid}")
            run_at = getattr(job, "next_run_time", None) if job else None
            return run_at.strftime("%Y-%m-%d %H:%M") if run_at else ""
        except Exception:
            return ""

    def _now_dt(self):
        """带时区的当前时间，用于排重试任务。"""
        from datetime import datetime

        try:
            from zoneinfo import ZoneInfo

            return datetime.now(ZoneInfo(TZ))
        except Exception:
            return datetime.now()

    def _schedule_retry(self, sid: str, sub: dict) -> str:
        """没搜到（还没更新）时排一次重试；超出窗口就降频巡检到当天结束。

        返回给日志用的说明文字。
        """
        interval = int(sub.get("retry_interval") or 0)
        window = int(sub.get("retry_window") or 0)
        if not self._scheduler or interval <= 0 or window <= 0:
            return "未开启重试"
        import time as _time

        state = self._retry_state.get(sid) or {"started": _time.time(), "tries": 0}
        self._retry_state[sid] = state
        # v1.10.90：已在「当日巡检」模式（窗口已耗尽）——不再 10 分钟一催，
        # 降频到 schedule_interval 分钟一巡，只巡到当天 23:59，保证站点晚出种
        # （用户反馈仙逆第 172 集 18:40 才发布、插件 09:51 守候失败后当天不再搜，
        # 只能手动执行才下到）当天能补上，不用干等第二天。
        if state.get("patrol"):
            return self._patrol_today(sid, sub, float(state.get("patrol_elapsed") or 0))
        elapsed = (_time.time() - state["started"]) / 60.0
        if elapsed + interval > window:
            # 窗口耗尽：清掉 10 分钟重试节奏，转入当日低频巡检
            state["patrol"] = True
            state["patrol_elapsed"] = elapsed
            return self._patrol_today(sid, sub, elapsed)
        state["tries"] += 1
        from datetime import timedelta

        run_at = self._now_dt() + timedelta(minutes=interval)
        try:
            self._scheduler.add_job(
                self._run_sub, "date", run_date=run_at, args=[sid],
                id=f"retry:{sid}", name=f"补搜重试：{sub.get('name')}",
                replace_existing=True, max_instances=1,
            )
        except Exception as exc:
            return f"排重试失败：{exc}"
        return f"{interval} 分钟后再搜（第 {state['tries']} 次重试，窗口共 {window} 分钟）"

    def _patrol_today(self, sid: str, sub: dict, elapsed: float) -> str:
        """重试窗口耗尽的当日低频巡检：每 schedule_interval 分钟一巡，巡到当天 23:59。

        站点常比预期晚几个小时才出种（用户反馈仙逆第 172 集实际 18:40 发布，
        插件 09:51 守候失败、重试窗口 120 分钟耗尽后当天不再搜，第二天才自动搜，
        用户只能手动「保存并执行」才下到）。窗口耗尽不再死等第二天，而是降频
        巡检到当天结束，保证晚发布的集当天能自动补上。已近午夜就等下次计划。
        """
        gap = max(30, int(sub.get("schedule_interval") or 120))
        from datetime import timedelta

        now = self._now_dt()
        run_at = now + timedelta(minutes=gap)
        # 当天结束 = 现在所在日期的 23:59；已近午夜或 gap 后跨天就不排，等下次计划
        end_of_day = now.replace(hour=23, minute=59, second=0, microsecond=0)
        if now >= end_of_day or run_at > end_of_day:
            self._retry_state.pop(sid, None)
            return f"已守候 {int(elapsed)} 分钟仍无更新，本轮结束，等下次计划"
        try:
            self._scheduler.add_job(
                self._run_sub, "date", run_date=run_at, args=[sid],
                id=f"retry:{sid}", name=f"当日巡检：{sub.get('name')}",
                replace_existing=True, max_instances=1,
            )
        except Exception as exc:
            self._retry_state.pop(sid, None)
            return f"排当日巡检失败：{exc}"
        return (f"已守候 {int(elapsed)} 分钟仍无更新，改 {gap} 分钟一巡到当天结束"
                f"（站点可能晚出种，当天会继续补）")

    # ------------------------------------------------- 错过的计划补跑
    # APScheduler 内存调度器不补跑：NAS 关机 / 断网 / 容器重启期间到点的计划
    # 就等于没跑过，重启后要从下一个计划时间才开始，昨晚该下的集就漏了。
    # 所以开机后先扫一遍「计划时间已过 + 那之后没跑过 + 确实有已播未下的集」，
    # 直接补跑；运行期间每 30 分钟再扫一次，网络恢复后几十分钟内就能补上。
    CATCHUP_MAX = 3      # 同一天同一订阅最多自动补 3 次，避免整天狂搜站点
    CATCHUP_GAP = 7200   # 跑过但没下到：至少隔 2 小时再补，不跟重试窗口打架

    def _install_catchup_jobs(self) -> None:
        """开机补偿（75 秒后，等 MP 站点/下载器就绪）+ 每 30 分钟巡检一次。"""
        if not self._scheduler:
            return
        from datetime import timedelta

        from apscheduler.triggers.interval import IntervalTrigger

        try:
            self._scheduler.add_job(
                self._catch_up_scan, "date",
                run_date=self._now_dt() + timedelta(seconds=75),
                kwargs={"boot": True}, id="catchup:boot",
                name="错过的计划：开机补跑", replace_existing=True, max_instances=1,
            )
            self._scheduler.add_job(
                self._catch_up_scan, IntervalTrigger(minutes=30, timezone=TZ),
                id="catchup:watch", name="错过的计划：定时巡检",
                replace_existing=True, max_instances=1, coalesce=True,
            )
        except Exception as exc:  # noqa: BLE001 - 装不上也不影响正常计划
            logger.warning(f"[{self.plugin_name}] 补跑巡检注册失败：{type(exc).__name__}: {exc}")

    def _catchup_state(self) -> dict:
        try:
            return dict(self.store.backend.load("catchup", {}) or {})
        except Exception:
            return {}

    def _catchup_used(self, sid: str, day: str) -> int:
        row = self._catchup_state().get(str(sid)) or {}
        return int(row.get("n") or 0) if str(row.get("day") or "") == day else 0

    def _catchup_mark(self, sid: str, day: str) -> None:
        state = self._catchup_state()
        row = state.get(str(sid)) or {}
        n = (int(row.get("n") or 0) + 1) if str(row.get("day") or "") == day else 1
        state[str(sid)] = {"day": day, "n": n}
        try:
            self.store.backend.save("catchup", state)
        except Exception:
            pass

    def _pending_episodes(self, sub: dict, now) -> List[int]:
        """已播出、但台账里还没下到的集号（升序），用来「一次把积压的都下完」。

        以前只盯 next_episode()（水位 +1），同一天连播两集（比如第 2、3 集都是 11/23）
        就得等两轮：下完第 2 集等 2 分钟接力，才轮到第 3 集；关机几天回来积了 5 集
        更要一轮一轮排队。这里一次性把「已播未下」全给出来，一轮全提交。

        只有节目表（TMDB）确认播过的才算，避免把还没播的集提前拉下来。
        查不到节目表 / 没填 tmdb_id 时返回空，调用方回退到 next_episode()，行为与以前一致。
        """
        if (sub.get("kind") or "series") == "movie":
            return []
        tmdb_id = sub.get("tmdb_id")
        if not tmdb_id:
            return []
        try:
            air = meta_air_dates(int(tmdb_id), sub.get("season")) or {}
        except Exception as exc:  # noqa: BLE001 - 查不到就按单集水位走
            logger.debug(f"[{self.plugin_name}] 查节目表失败：{type(exc).__name__}: {exc}")
            return []
        eps = air.get("eps") or []
        if not eps:
            return []
        # 下限：只从「区间内第一个还没下到的集」往后算（补缺口语义）。
        # 已下的集（含看完删掉、但下载/转移记录还在的）在 done 里会被跳过，
        # 不会重下；真正缺失的（如《大夏守墓人》1~6、14~18）会补上。
        floor = next_episode(sub)
        if floor is None:
            return []
        start = int(sub.get("ep_start") or 0) or 1
        end = int(sub.get("ep_end") or 0) or 0
        done = {int(x) for x in (sub.get("delivered_eps") or [])}
        today = now.strftime("%Y-%m-%d")
        try:
            fh, fm = (int(x) for x in str(sub.get("schedule_time") or "19:00").split(":"))
        except (TypeError, ValueError):
            fh, fm = 19, 0
        # 今天才播的集要等当天计划时间点之后才认：白天站点多半还没出种
        allow_today = now >= now.replace(hour=fh, minute=fm, second=0, microsecond=0)
        # 节目表确认「已播出」的最后一集：有日期且不晚于今天的最大集号。
        # TMDB 常漏记前面几集的 air_date（《大夏守墓人》只给了 20 之后的），
        # 但只要第 N 集都播了，第 N-1、N-2… 必然也播了，集号 <= last_ep 的都算已播。
        last_ep = int(air.get("last_ep") or 0)
        out: List[int] = []
        for ep in range(max(start, floor), (end or last_ep or floor) + 1):
            if ep in done or ep in out:
                continue
            if end and ep > end:
                continue
            # 节目表里有的集按播出日判断；没有日期的按「是否已到 last_ep」保守放行
            row = next((r for r in eps if int(r.get("ep") or 0) == ep), None)
            if row:
                day = str(row.get("air_date") or "")[:10]
                if day and (day < today or (day == today and allow_today)):
                    out.append(ep)
            elif last_ep and ep <= last_ep:
                # TMDB 漏记日期、但显然已播（第 last_ep 集都出了）：补
                out.append(ep)
        return sorted(out)

    def _no_new_episode_note(self, sub: dict, now) -> str:
        """追更中的订阅还没到更新日 → 返回「本次不搜」的说明；该搜就返回空串。

        用户规则：分集追更只在 TMDB 更新日（有新集播出的那天）才去站点找，
        其余日子（重播、停更周、刚下完等下一周）根本不去搜，省站点请求。
        判断依据只有节目表（TMDB）：
          - 有「已播、台账还没下」的集 → 去搜（正常追更 / 补漏）；
          - 下一集还没播（next_air_date 在未来）→ 跳过，不去站点；
          - 查不到节目表 / 没填 tmdb_id / 没有分集区间 → 不拦，宁可多搜一次也别漏。
        完结补缺（season_done / archived）、电影不走这里，各自逻辑照旧。
        """
        if (sub.get("kind") or "series") == "movie":
            return ""
        if sub.get("archived"):
            return ""
        if not (sub.get("ep_start") or sub.get("ep_end")):
            return ""
        tmdb_id = sub.get("tmdb_id")
        if not tmdb_id:
            return ""
        try:
            air = meta_air_dates(int(tmdb_id), sub.get("season")) or {}
        except Exception as exc:  # noqa: BLE001 - 查不到就按原计划搜
            logger.debug(f"[{self.plugin_name}] 更新日门控查节目表失败：{type(exc).__name__}: {exc}")
            return ""
        eps = air.get("eps") or []
        if not eps and not air.get("next_air_date"):
            return ""
        # 有已播未下的集（含今天到了计划时间点的）→ 该去站点找了
        if self._pending_episodes(sub, now):
            return ""
        nxt_ep = air.get("next_ep") or next_episode(sub)
        nxt_day = str(air.get("next_air_date") or "")[:10]
        if nxt_day:
            label = f"第 {nxt_ep} 集" if nxt_ep else "下一集"
            return f"{label} {nxt_day} 才播，未到更新日，本次不搜站点"
        if nxt_ep:
            return f"第 {nxt_ep} 集还没到播出时间，本次不搜站点"
        return "区间内已补齐，下一集还没排期，本次不搜站点"

    def _need_catchup(self, sub: dict, now) -> bool:
        """是不是真有「已经播出、但还没下到」的集？没有就别白搜一趟。

        节目表（TMDB）说新集已经播了、而台账的最高水位还没到那集，才算漏了。
        查不到节目表 / 没填 tmdb_id 时保守放行：宁可多搜一次，也别漏更新。

        「今天才播」的那集要等到当天计划时间（schedule_time）之后才认：
        站点一般是晚上才出种，白天就催只会空搜一趟（用户说的「别过早狂搜」）。
        昨天及更早播的照旧算数，所以关机错过的集第二天开机仍会补。
        """
        if (sub.get("kind") or "series") == "movie":
            # 已入库的电影没必要再补：补了也是立刻跳过，白留一条记录
            return not bool(sub.get("delivered_eps")) and not bool(sub.get("lib_in"))
        if next_episode(sub) is None:
            return False  # 区间内已经补齐
        if not (sub.get("ep_start") or sub.get("ep_end")):
            return True  # 补老剧（不逐集追更），有新资源就收
        tmdb_id = sub.get("tmdb_id")
        if not tmdb_id:
            return True
        try:
            air = meta_air_dates(int(tmdb_id), sub.get("season")) or {}
        except Exception as exc:  # noqa: BLE001 - 查不到就按计划跑一次
            logger.debug(f"[{self.plugin_name}] 补跑查节目表失败：{type(exc).__name__}: {exc}")
            return True
        today = now.strftime("%Y-%m-%d")
        try:
            fh, fm = (int(x) for x in str(sub.get("schedule_time") or "19:00").split(":"))
        except (TypeError, ValueError):
            fh, fm = 19, 0
        # 今天播的集，在计划时间点之前先不催：白天站点多半还没种。
        # 到点 cron 会正常跑；万一那天关机错过，第二天它已是「过去播的」，仍会补。
        allow_today = now >= now.replace(hour=fh, minute=fm, second=0, microsecond=0)
        eps = air.get("eps") or []
        aired = [int(e.get("ep") or 0) for e in eps
                 if e.get("ep") and e.get("air_date")
                 and (str(e["air_date"])[:10] < today
                      or (str(e["air_date"])[:10] == today and allow_today))]
        if not aired:
            # 节目表有集数据但一集都还没播（新剧还没开播），或今天才播还没到点
            # → 确实没得下，别白搜
            return not eps
        # 有「已播但台账还没下到」的集（含中间缺口）就算漏了。
        # 只看最高水位不够：《大夏守墓人》已播到 20、台账也下到 20，但 1~6、14~18
        # 从没下过，仍要补。真正下过（含看完删掉、转移记录还在）的集在 delivered_eps 里。
        done = {int(x) for x in (sub.get("delivered_eps") or [])}
        start = int(sub.get("ep_start") or 0) or 1
        end = int(sub.get("ep_end") or 0) or 0
        return any((ep not in done) and (not end or ep <= end)
                   for ep in aired if ep >= start)

    def _catch_up_scan(self, boot: bool = False) -> None:
        """扫一遍有没有「该跑没跑 / 跑了没下到」的订阅，有就排队补跑。

        两条触发路径：
          ① 计划时间已过，而那个时间点之后一条运行记录都没有（关机、断网、
             重启把 cron 丢了）——属于真·错过，立刻补；
          ② 那个时间点跑过，但确实还有「已播出没下到」的集，且距上次已经
             超过 2 小时（站点晚上才上资源、断网重试窗口过了才恢复）——补一次，
             同一天最多 3 次，避免站点一直没资源时整天狂搜。
        """
        if not self._scheduler:
            return
        now = self._now_dt()
        day = now.strftime("%Y-%m-%d")
        runs = self.store.last_runs()
        queued = 0
        for sub in self.store.subs():
            if not sub.get("enabled"):
                continue
            sid = str(sub.get("id") or "")
            if not sid:
                continue
            last = runs.get(sid) or runs.get("name:" + str(sub.get("name") or "")) or {}
            last_at = _parse_dt(last.get("at"), now)
            due = last_fire_time(sub, now, last_at)
            if due is None or now < due:
                continue  # 还没到该跑的时间
            created = _parse_dt(sub.get("created_at"), now)
            if created and created > due:
                continue  # 建订阅之前的时间点，不算错过
            if last_at and last_at >= due:
                # 这个时间点跑过：只有「确实还差集 + 隔了很久」才再补。
                # 上一轮是 error（多半是断网、站点连不上）就放宽到 20 分钟后再试，
                # 且不占每日次数，网络恢复后能自己接上，不用等一整天。
                #
                # 注意这里不再区分「开机那一次」：插件会被 MP 反复重载，重载会把
                # 30 分钟的巡检计时重置掉，只靠巡检很可能一直轮不到；而这条分支
                # 已经有「间隔 + 每日 3 次 + 确实有已播未下的集」三重限制，安全。
                status = str(last.get("status") or "")
                gap = 1200 if status == "error" else self.CATCHUP_GAP
                if (now - last_at).total_seconds() < gap:
                    continue
                if status != "error" and self._catchup_used(sid, day) >= self.CATCHUP_MAX:
                    continue
                if not self._need_catchup(sub, now):
                    continue
                if status != "error":
                    self._catchup_mark(sid, day)
            elif not self._need_catchup(sub, now):
                continue
            # 几条订阅错开几十秒，别同时打同一个站点
            self._schedule_catchup(sid, 30 + queued * 20, "开机补偿" if boot else "补漏", 3)
            queued += 1
        if queued:
            logger.info(f"[{self.plugin_name}] 有 {queued} 条订阅错过了计划时间，已排队补跑")

    def _schedule_catchup(self, sid: str, delay: int, note: str, remaining: int) -> bool:
        if not self._scheduler:
            return False
        from datetime import timedelta

        try:
            self._scheduler.add_job(
                self._catch_up_run, "date",
                run_date=self._now_dt() + timedelta(seconds=max(5, int(delay))),
                args=[sid, note, int(remaining)],
                id=f"catchup:{sid}", name=f"补跑：{note}",
                replace_existing=True, max_instances=1,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{self.plugin_name}] 补跑排队失败：{type(exc).__name__}: {exc}")
            return False
        return True

    # --------------------------------------------- 入库状态：媒体库 / 转移历史
    LIB_SYNC_MINUTES = 5   # 常驻巡检间隔：只查本地库，不发网络请求，5 分钟一次很轻

    def _sync_library(self, sub: dict) -> bool:
        """把一条订阅的「入库状态」对齐媒体库与转移历史，有变化才写盘。

        电影只看「媒体库里有没有这部」（没有记录时用转移成功兜底），剧集补已入库集数，
        并把「下到过」的集并进台账——删掉看过的集也不会被当成缺失重下。
        返回是否真的改动了数据，给定时巡检用来判断要不要记日志。
        """
        sid = str(sub.get("id") or "")
        try:
            tmdb_id = int(sub.get("tmdb_id") or 0)
        except (TypeError, ValueError):
            return False
        if not sid or not tmdb_id:
            return False
        changed = False
        if (sub.get("kind") or "series") == "movie":
            # 电影没有集数：只判「媒体库里有没有这条」，有就算已入库。
            # 返回 None 表示数据库这一轮没读上（MP 刚启动/库被锁），保持原状态别误判成没入库
            now_in = meta_library_movie(tmdb_id, sub.get("meta_title") or sub.get("name") or "",
                                        sub.get("year") or "")
            if now_in is None:
                return False
            now_in = bool(now_in)
            was_synced = bool(sub.get("lib_synced"))
            was_in = bool(sub.get("lib_in"))
            notify = False
            if now_in != was_in or not was_synced:
                fields: dict = {"lib_in": now_in, "lib_synced": True}
                if now_in and not was_in and was_synced and not sub.get("lib_notified"):
                    fields["lib_notified"] = True
                    notify = True
                elif now_in and not sub.get("lib_notified"):
                    # 首次对齐/升级时库里已经有的，只记基线不推历史入库
                    fields["lib_notified"] = True
                elif not now_in and sub.get("lib_notified"):
                    fields["lib_notified"] = False
                self.store.set_sub_fields(sid, **fields)
                changed = True
                if notify:
                    self._notify_movie_import(self.store.get_sub(sid) or sub)
            return changed
        season = sub.get("season")
        lib = sorted({int(x) for x in (meta_library_eps(tmdb_id, season) or [])})
        before = sorted({int(x) for x in (sub.get("library_eps") or [])})
        was_synced = bool(sub.get("lib_synced"))
        # 这次新进库的集 = 媒体库当前有、上次快照里没有的（首次对齐/清空进度期间不推）
        new_lib = sorted(set(lib) - set(before)) if was_synced else []
        if lib != before or not sub.get("lib_synced"):
            self.store.set_sub_fields(sid, library_eps=lib, lib_synced=True)
            changed = True
        hist = meta_transferred_eps(tmdb_id, season) or []
        # 只认入库证据（媒体库现存 ∪ 成功转移历史）。DownloadHistory 在提交下载时
        # 就由 MP / 插件写入，下载中删了任务记录也还在，不能当「下过」的凭据。
        done = {int(x) for x in (sub.get("delivered_eps") or [])}
        add = sorted({*lib, *hist} - done)
        # v1.10.93：用户点了「清空进度」= 从起始集重新补。此时别把媒体库里旧的
        # 下过集并回台账，否则下一轮目标立刻跳回旧进度（如 289）。直到这轮新下的集
        # 已经越过 reset_until（清空前旧水位的最高集号），才恢复正常媒体库检测。
        suppress_notify = False
        if sub.get("delivered_reset"):
            reset_until = int(sub.get("reset_until") or 0)
            if not reset_until or (done and max(done) >= reset_until):
                # 新下的集已越过旧水位：恢复媒体库检测
                self.store.set_sub_fields(sid, delivered_reset=False, reset_until=0)
            else:
                # 清空进度生效中：旧集不并回，等新下集越过旧水位
                add = []
                suppress_notify = True
        if add:
            self.store.mark_delivered(sid, add)
            changed = True
        if new_lib and not suppress_notify:
            cur = self.store.get_sub(sid) or sub
            eps = [ep for ep in new_lib if self._ep_in_scope(cur, ep)]
            if eps:
                # 事件（TransferComplete）已实时推过的集，轮询不再重推：
                # 逐集比对（事件按批 + 按单集都记过，巡检这里可能是一整批多集，
                # 拿整批 key 直接查会永远对不上导致重推）
                try:
                    tmdb_id = int(cur.get("tmdb_id") or 0)
                    season = cur.get("season")
                    eps = [ep for ep in eps
                           if not self._already_transfer_notified(
                               self._transfer_key(tmdb_id, season, [ep]))]
                except Exception:
                    pass
                if eps:
                    self._notify_imported_eps(cur, eps)
        return changed

    def _sync_libraries(self, note: str = "") -> int:
        """把所有订阅的入库状态对齐一次（含停用的：停用了也可能已经入库）。

        下载完成 → 做种 → 转移 → 媒体服务器同步，这一串走完 MP 才写进媒体库表，
        中间十几二十分钟很常见。界面不能等用户手动点「同步海报」才更新，所以常驻
        一个小时轻量巡检；只查本地数据库，不碰站点和下载器。
        """
        changed = 0
        air_left = 3   # 每轮最多问 3 条 TMDB：播出日往后翻，不打开页面也能自己走
        for sub in self.store.subs():
            sid = str(sub.get("id") or "")
            try:
                if self._sync_library(sub):
                    changed += 1
                # 用写盘后的最新状态去做后续事：否则旧快照的 library_eps 会让
                # _refresh_schedule_cache 把同一批新入库的集再判一遍、重复推送
                cur = self.store.get_sub(sid) or sub
                if air_left > 0 and self._air_stale(cur):
                    air_left -= 1
                    self._refresh_schedule_cache(cur)
                # 入库/播出状态都对齐之后再判一次：刚好下完、刚好播完的自动挪进「已完结」
                self._maybe_archive(self.store.get_sub(sid) or cur)
            except Exception as exc:  # noqa: BLE001 - 单条读不到不影响其它
                logger.debug(f"[{self.plugin_name}] 入库状态刷新失败"
                             f"（{sub.get('name')}）：{type(exc).__name__}: {exc}")
        if changed:
            logger.info(f"[{self.plugin_name}] 入库状态刷新{note}：{changed} 条订阅已更新")
        return changed

    def _install_lib_job(self) -> None:
        """装常驻巡检：启动 40 秒后先跑一遍，之后每 5 分钟一次。"""
        if not self._scheduler:
            return
        from datetime import timedelta

        from apscheduler.triggers.interval import IntervalTrigger

        try:
            self._scheduler.add_job(
                self._sync_libraries, "date",
                run_date=self._now_dt() + timedelta(seconds=40),
                id="libsync:boot", name="入库状态：开机对齐",
                replace_existing=True, max_instances=1,
            )
            self._scheduler.add_job(
                self._sync_libraries, IntervalTrigger(minutes=self.LIB_SYNC_MINUTES, timezone=TZ),
                id="libsync:watch", name="入库状态：定时巡检",
                replace_existing=True, max_instances=1, coalesce=True,
            )
        except Exception as exc:  # noqa: BLE001 - 装不上就只靠手动同步
            logger.warning(f"[{self.plugin_name}] 入库状态巡检注册失败：{type(exc).__name__}: {exc}")

    # ------------------------------------- 整理自检：认错片 / 整理失败 → 自动重新整理
    # 用户明确要的：「整理不对的时候自动重新整理」，不是再让他去整理记录里点重试。
    # MP 自己的自动重试只认 status=False；认错片（《空枪》→《V星入侵》）它是当成功
    # 存进历史的，永远不会回头，所以这两种都得插件自己盯。
    FIX_MINUTES = 5        # 巡检间隔：只读本地库，5 分钟一轮很轻
    FIX_GAP_MINUTES = 10   # 同一条两次重整至少隔 10 分钟：重整要清旧文件、再硬链
    FIX_FRESH_DAYS = 7     # 只盯最近 7 天的提交，老账不再翻
    FIX_MAX_TRIES = transferfix.MAX_FIX_TRIES
    FIX_MAX_PER_RUN = 2    # 一轮最多重整 2 条：一口气硬链 10 部会把 NAS IO 打满
    GAP_INTERVAL_MINUTES = 15  # 「已完结」但还缺集：每 15 分钟查一轮，补完就撤掉任务
    GAP_MAX_PER_RUN = 500      # 已播完的缺集一次全选提交（不再每轮只补 6 集），留个安全上限
    SUB_BG_WATCH_SECONDS = 250  # 「立即执行」后台轮次超过这个秒数还没结束 = 卡住，补发一条通知
    FALLBACK_NOTIFY_HOURS = 6  # 「站点只有 4K，要不要替代」同一订阅最多 6 小时推一次

    def _now_text(self) -> str:
        try:
            return self._now_dt().strftime("%Y-%m-%d %H:%M:%S")
        except Exception:  # noqa: BLE001 - 时间格式化不该让巡检挂掉
            return time.strftime("%Y-%m-%d %H:%M:%S")

    def _install_fix_job(self) -> None:
        """装整理自检：开机 100 秒后先跑一遍，之后每 5 分钟一次。"""
        if not self._scheduler:
            return
        from datetime import timedelta

        from apscheduler.triggers.interval import IntervalTrigger

        try:
            self._scheduler.add_job(
                self._auto_fix_transfers, "date",
                run_date=self._now_dt() + timedelta(seconds=100),
                id="fix:boot", name="整理自检：开机对齐",
                replace_existing=True, max_instances=1,
            )
            self._scheduler.add_job(
                self._gap_boot, "date",
                run_date=self._now_dt() + timedelta(seconds=110),
                id="gap:boot", name="完结补缺：开机对齐",
                replace_existing=True, max_instances=1,
            )
            self._scheduler.add_job(
                self._auto_fix_transfers, IntervalTrigger(minutes=self.FIX_MINUTES, timezone=TZ),
                id="fix:watch", name="整理自检：定时巡检",
                replace_existing=True, max_instances=1, coalesce=True,
            )
        except Exception as exc:  # noqa: BLE001 - 装不上只是少了自动重整
            logger.warning(f"[{self.plugin_name}] 整理自检注册失败：{type(exc).__name__}: {exc}")

    # ----------------------------------------------- 下载满 N 小时自动删除种子和视频文件
    AUTO_DELETE_MINUTES = 15        # 巡检间隔：只查台账 + 下载器，不动站点
    AUTO_DELETE_BOOT_SECONDS = 150  # 开机延后跑：等下载器/媒体库就绪
    AUTO_DELETE_DEFAULT_HOURS = 48
    AUTO_DELETE_MIN_HOURS = 1
    AUTO_DELETE_MAX_HOURS = 8760    # 最长一年，避免填错成天文数字

    def _install_auto_delete_job(self) -> None:
        """装自动删除巡检：开机 150 秒后先跑一遍，之后每 15 分钟一次。"""
        if not self._scheduler:
            return
        from datetime import timedelta

        from apscheduler.triggers.interval import IntervalTrigger

        try:
            self._scheduler.add_job(
                self._auto_delete_scan, "date",
                run_date=self._now_dt() + timedelta(seconds=self.AUTO_DELETE_BOOT_SECONDS),
                id="autodel:boot", name="自动删除：开机对齐",
                replace_existing=True, max_instances=1,
            )
            self._scheduler.add_job(
                self._auto_delete_scan, IntervalTrigger(minutes=self.AUTO_DELETE_MINUTES, timezone=TZ),
                id="autodel:watch", name="自动删除：定时巡检",
                replace_existing=True, max_instances=1, coalesce=True,
            )
        except Exception as exc:  # noqa: BLE001 - 装不上不影响其它巡检
            logger.warning(f"[{self.plugin_name}] 自动删除巡检注册失败：{type(exc).__name__}: {exc}")

    def _auto_delete_conf(self):
        """读固定设置里的「全局自动删除」开关和小时数 → (是否开启, 小时数)。"""
        try:
            d = self.store.defaults() or {}
        except Exception:  # noqa: BLE001 - 读不到按默认（关 / 48 小时）
            d = {}
        hours = d.get("auto_delete_hours", self.AUTO_DELETE_DEFAULT_HOURS)
        try:
            if isinstance(hours, bool):
                raise ValueError("bool")
            h = int(float(str(hours).strip()))
        except (TypeError, ValueError):
            h = self.AUTO_DELETE_DEFAULT_HOURS
        h = max(self.AUTO_DELETE_MIN_HOURS, min(self.AUTO_DELETE_MAX_HOURS, h))
        return bool(d.get("auto_delete")), h

    @staticmethod
    def _hit_time_dt(raw):
        """台账里的时间（YYYY-MM-DD HH:MM:SS，东八区）→ naive datetime；认不出返回 None。"""
        text = str(raw or "").strip().replace("T", " ")[:19]
        if not text:
            return None
        try:
            from datetime import datetime

            return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _ts_to_dt(raw):
        """下载器完成时间（Unix 秒 / 毫秒）→ naive datetime（东八区）；认不出返回 None。"""
        try:
            from datetime import datetime, timezone, timedelta
        except Exception:  # noqa: BLE001 - 导入失败返回 None
            return None
        try:
            ts = float(raw)
        except (TypeError, ValueError):
            return None
        if ts <= 0:
            return None
        # 毫秒级时间戳（13 位）转成秒
        if ts > 1e12:
            ts = ts / 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone(timedelta(hours=8))).replace(tzinfo=None)
        except (TypeError, ValueError, OSError):
            return None

    @staticmethod
    def _hit_ident(hit: dict) -> tuple[str, str, str]:
        """网络操作后把结果对回台账记录用的身份键。"""
        return (str(hit.get("dedup_key") or hit.get("hash") or hit.get("path") or ""),
                str(hit.get("hash") or ""),
                str(hit.get("at") or ""))

    def _auto_delete_library_files(self, hit: dict) -> list[str]:
        """删掉这条已入库下载在媒体库里的视频文件（整理记录 dest）。

        只删视频后缀的**文件**（目录不删，免得误删整季/整部）；下载目录那份
        由下载器的 delete_files=True 一起删。硬链时两份都删才能真正释放空间；
        删除失败只记日志，不影响台账清理标记。
        """
        try:
            tid = int(hit.get("tmdb_id") or 0)
        except (TypeError, ValueError):
            tid = 0
        eps = _ep_numbers(hit.get("landed_eps") or []) or _ep_numbers(hit.get("all_eps") or [])
        kind = "movie" if str(hit.get("kind") or "") == "movie" else "series"
        season = hit.get("season")
        if season not in (None, ""):
            try:
                season = int(season)
            except (TypeError, ValueError):
                season = None
        else:
            season = None
        try:
            paths = meta_transfer_dest_files(
                download_hash=str(hit.get("hash") or ""),
                path=str(hit.get("path") or ""),
                tmdb_id=tid, kind=kind, season=season, episodes=eps or None)
        except Exception as exc:  # noqa: BLE001 - 查不到就不删媒体库文件
            logger.debug(f"[{self.plugin_name}] 查整理目标文件失败：{type(exc).__name__}: {exc}")
            return []
        removed: list[str] = []
        for p in paths or []:
            p = str(p or "").strip()
            if not p:
                continue
            try:
                if os.path.isfile(p):
                    os.remove(p)
                    removed.append(p)
            except OSError as exc:
                logger.info(f"[{self.plugin_name}] 自动删除视频文件失败 {p}：{exc}")
        return removed

    def _auto_delete_scan(self) -> int:
        """下载满 N 小时自动删除：删下载器种子任务（连同文件）+ 入库后的视频文件。

        - 全局开关打开：订阅 / 找资源 / QQ 远程直下全部按下载时间（台账 at）起算；
        - 全局关闭：只删「订阅里单开了自动删除」的那几条订阅的记录；
        - 只动「已下载并确认入库」的记录：还在下载 / 等待刮削入库的不删；
        - 删完在台账上记 auto_deleted_at，永久台账（landed_eps / landed）一条不删，
          看后删了也不会重复下载。
        """
        global_on, hours = self._auto_delete_conf()
        try:
            hits = self.store.hits()
            subs = {str(s.get("id") or ""): s for s in self.store.subs()}
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[{self.plugin_name}] 自动删除读取台账失败：{type(exc).__name__}: {exc}")
            return 0
        if not hits:
            return 0
        if not global_on and not any(bool(s.get("auto_delete")) for s in subs.values()):
            return 0
        if not callable(getattr(self.bridge, "delete_torrents", None)):
            return 0
        try:
            now_dt = self._now_dt().replace(tzinfo=None)
        except Exception:  # noqa: BLE001
            return 0
        cands: list[dict] = []
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            if str(hit.get("status") or "submitted") != "submitted":
                continue
            if hit.get("auto_deleted_at"):
                continue
            if not self._hit_is_landed(hit):
                continue
            sid = str(hit.get("sub_id") or "")
            sub = subs.get(sid) or {}
            if not global_on and not bool(sub.get("auto_delete")):
                continue
            at = self._hit_time_dt(hit.get("at"))
            if at is None:
                continue
            if (now_dt - at).total_seconds() < hours * 3600:
                continue
            cands.append(hit)
        if not cands:
            return 0
        # 按下载器分组：一次把多个 hash 交给同一个下载器删，少打几次接口
        groups: dict[str, list[tuple[dict, str]]] = {}
        no_hash: list[dict] = []
        for hit in cands:
            h = str(hit.get("hash") or "").strip().lower()
            if not h:
                no_hash.append(hit)
                continue
            groups.setdefault(str(hit.get("downloader") or "").strip(), []).append((hit, h))
        resolved: dict[tuple[str, str, str], dict] = {}
        errors: list[str] = []
        for name, pairs in groups.items():
            hashes = list(dict.fromkeys(h for _, h in pairs))
            try:
                res = self.bridge.delete_torrents(hashes, downloader=name, delete_files=True)
            except Exception as exc:  # noqa: BLE001 - 删除失败下轮再试，不影响台账
                res = {"ok": False, "deleted": [], "absent": [],
                       "errors": [f"{type(exc).__name__}: {exc}"]}
            if not isinstance(res, dict):
                res = {"ok": False, "deleted": [], "absent": [],
                       "errors": ["下载器返回异常"]}
            done = {str(x or "").strip().lower() for x in (res.get("deleted") or [])}
            done |= {str(x or "").strip().lower() for x in (res.get("absent") or [])}
            msg = ("；".join(str(x) for x in (res.get("errors") or []))
                   or str(res.get("message") or "删除失败"))[:200]
            for hit, h in pairs:
                if h in done:
                    resolved[self._hit_ident(hit)] = {"ok": True}
                else:
                    resolved[self._hit_ident(hit)] = {"ok": False, "message": msg}
            if res.get("errors") and not done:
                errors.extend(str(x) for x in (res.get("errors") or [])[:2])
        for hit in no_hash:
            # 没有 hash 删不了下载器任务（多半早就没了），只清媒体库里的视频文件
            resolved[self._hit_ident(hit)] = {"ok": True,
                                              "note": "台账没有种子 hash，仅清理视频文件"}
        if not resolved:
            return 0
        try:
            fresh = self.store.hits()
        except Exception:  # noqa: BLE001
            return 0
        now_text = self._now_text()
        changed = 0
        deleted_count = 0
        failed_count = 0
        for hit in fresh:
            if not isinstance(hit, dict):
                continue
            res = resolved.get(self._hit_ident(hit))
            if not res:
                continue
            if not res.get("ok"):
                msg = str(res.get("message") or "删除失败")
                if (hit.get("auto_delete_state") != "failed"
                        or hit.get("auto_delete_message") != msg):
                    hit["auto_delete_state"] = "failed"
                    hit["auto_delete_tried_at"] = now_text
                    hit["auto_delete_message"] = msg
                    changed += 1
                failed_count += 1
                continue
            removed = self._auto_delete_library_files(hit)
            hit["auto_deleted_at"] = now_text
            hit["auto_delete_hours"] = hours
            hit["auto_delete_scope"] = "global" if global_on else "sub"
            hit["auto_delete_state"] = "done"
            hit["auto_delete_message"] = res.get("note") or (
                f"已删下载器任务并清理 {len(removed)} 个视频文件" if removed else "已删下载器任务")
            if removed:
                hit["auto_delete_files"] = len(removed)
            changed += 1
            deleted_count += 1
        if changed:
            try:
                self.store.save_hits(fresh)
            except Exception as exc:  # noqa: BLE001
                logger.info(f"[{self.plugin_name}] 自动删除结果写回失败：{type(exc).__name__}: {exc}")
                return 0
        if deleted_count:
            logger.info(f"[{self.plugin_name}] 自动删除完成 {deleted_count} 条"
                        f"（全局{'开' if global_on else '关'} · 满 {hours} 小时 · 永久台账保留）")
        if failed_count:
            logger.info(f"[{self.plugin_name}] 自动删除 {failed_count} 条失败，下轮重试："
                        + "；".join(errors)[:200])
        return deleted_count

    # ---------------------------------- 下载完 2 分钟内还没入库 → 主动触发整理刮削
    # 用户实测：种子下完了，MP 的目录监控要 10~20 分钟才轮到整理入库。这里自己盯
    # 下载器任务状态（done=True），下完 2 分钟还没入库就带订阅的 TMDB 身份走一次
    # 整理（manual_transfer，force，不靠种子名猜），30 秒一轮。
    INGEST_WATCH_SECONDS = 30        # 巡检间隔：只读台账 + 查一次下载器任务状态
    INGEST_BOOT_SECONDS = 90         # 开机延后：等下载器 / 目录监控就绪
    INGEST_GRACE_SECONDS = 120       # 下载器说下完后再等 2 分钟：还没入库才主动触发
    INGEST_FRESH_DAYS = 30           # 老数据也检查：30 天内提交过、还卡着没入库的都盯
    INGEST_MAX_TRIES = 4             # 同一条最多主动触发 4 次（间隔内不重复）
    INGEST_GAP_SECONDS = 180         # 两次触发至少隔 3 分钟（等上一次整理跑完）
    # v1.10.152：自添种子入库状态持久化 + 入库探测节流
    _SELFADD_STATE_KEY = "selfadd_state"
    SELFADD_DONE_LIMIT = 300         # 已入库的自添记录最多留 300 条（按最近时间）
    SELFADD_CHECK_GAP = 20           # 已下完的自添每 20 秒回读一次整理结果（及时移出待入库）
    # v1.10.153：自添「见过下载中」持久化台账（只有插件亲眼读到过下载中的种子，
    # 下完才记成自添；默认未选下载器时不读取任何下载器任务，也不记录）
    _SELFADD_SEEN_KEY = "selfadd_seen"
    SELFADD_SEEN_LIMIT = 2000        # 最多留 2000 条（按最近见过时间裁剪）

    def _install_ingest_job(self) -> None:
        """装「下载完马上触发整理」巡检：开机 90 秒后先跑一遍，之后每 30 秒一次。"""
        if not self._scheduler:
            return
        from datetime import timedelta

        from apscheduler.triggers.interval import IntervalTrigger

        try:
            self._scheduler.add_job(
                self._ingest_trigger_scan, "date",
                run_date=self._now_dt() + timedelta(seconds=self.INGEST_BOOT_SECONDS),
                id="ingest:boot", name="下载完成触发入库：开机对齐",
                replace_existing=True, max_instances=1,
            )
            self._scheduler.add_job(
                self._ingest_trigger_scan,
                IntervalTrigger(seconds=self.INGEST_WATCH_SECONDS, timezone=TZ),
                id="ingest:watch", name="下载完成触发入库：定时巡检",
                replace_existing=True, max_instances=1, coalesce=True,
            )
            # v1.10.134：自添种子追踪独立成 job，不再挂在 _ingest_trigger_scan 末尾。
            # 之前它被 _ingest_trigger_scan 的提前 return（下载器临时查不了就返回）跳过，
            # 导致 _selfadd_pending 长期为空，90 条自添「手动刮削入库」找不到记录。
            # 独立 job 用 task_full_rows 自行查询，不受台账触发流程的提前 return 影响。
            # v1.10.158：这个 30 秒巡检改成「入库状态自动同步」（_periodic_ingest_sync）：
            # 复用同一次下载器全量任务查询，顺带把自添追踪、来源账本 / 自添按 MP 整理记录
            # 补同步、台账对账一起跑掉 —— MP 新入库不用再手动打开插件页才刷新。
            self._scheduler.add_job(
                self._periodic_ingest_sync,
                IntervalTrigger(seconds=self.INGEST_WATCH_SECONDS, timezone=TZ),
                id="ingsync:watch", name="入库状态：自动同步",
                replace_existing=True, max_instances=1, coalesce=True,
            )
            self._scheduler.add_job(
                self._scan_selfadd_tasks, "date",
                run_date=self._now_dt() + timedelta(seconds=self.INGEST_BOOT_SECONDS),
                id="selfadd:boot", name="自添种子追踪：开机对齐",
                replace_existing=True, max_instances=1,
            )
            # v1.10.156：开机先补一次离线期间 MP 已入库的状态（不等 90/100 秒巡检）
            self._scheduler.add_job(
                self._post_offline_ingest_sync, "date",
                run_date=self._now_dt() + timedelta(seconds=25),
                id="ingsync:boot", name="入库状态：开机补同步",
                replace_existing=True, max_instances=1,
            )
        except Exception as exc:  # noqa: BLE001 - 装不上只是少了快速触发
            logger.warning(f"[{self.plugin_name}] 下载完成触发入库注册失败：{type(exc).__name__}: {exc}")

    def _ingest_trigger_scan(self) -> int:
        """下载器说下完了、目录监控还没扫到（实测要 10~20 分钟）→ 自动触发刮削入库。

        v1.10.129 起订阅 / 收资源不再发「是否刮削入库？」确认，**下载完 2 分钟还没入库
        就直接自动触发**（用户反馈确认流程太啰嗦）：入库地址交给 MP 设置目录，不依赖
        插件猜路径；触发失败自动重试（3 分钟限频，最多 ``INGEST_MAX_TRIES`` 次），
        次数用尽留给用户手动。只有**自添**种子（用户直接往下载器加的）仍走 QQ 互通确认。

        准入门槛和自动重整一样保守，但**老数据也要检查**：
        - 只碰 ``status=submitted``、还没入库、有 hash / path / TMDB 身份之一的台账；
          30 天内提交过的都算（含旧版本留下的、以前触发失败 / 自动重整放弃的）；
        - 下载器实时状态必须是 ready（done=True 才算「下载好了」；还在下、任务没了、
          查不了都不动，免得把没下完的提前硬整理）；
        - 第一次看到 ready 先记 ``ingest_ready_at``，等 ``INGEST_GRACE_SECONDS``（2 分钟）
          给目录监控抢先整理的机会；
        - 到点还没入库 → 自动触发（``_ingest_hit_now``，reset_tries=False 累计重试次数），
          ``pending``（MP 还在整理队列）不重复提交，``ok`` / ``failed`` / ``wrong`` 交给
          内部选路（强制重建 / 重整）；3 分钟内不连打（``INGEST_GAP_SECONDS``）；
        - 回读整理记录只为决定「要不要插手」：``failed`` / ``wrong`` 已放弃的也自动重整。
        返回本轮自动触发成功的条数。
        """
        try:
            hits = self.store.hits()
            subs = {str(s.get("id") or ""): s for s in self.store.subs()}
        except Exception as exc:  # noqa: BLE001 - 台账读不到下轮再来
            logger.debug(f"[{self.plugin_name}] 触发入库读取台账失败：{type(exc).__name__}: {exc}")
            return 0
        if not hits:
            return 0
        try:
            now_dt = self._now_dt().replace(tzinfo=None)
        except Exception:  # noqa: BLE001
            return 0
        now_text = self._now_text()
        # 自动重整 / 资源对不上：各有归属，快速触发不抢（ok/fixed 也盯：下完 2 分钟
        # 台账还没确认入库 = 整理记录说成功但实际没入库，提醒用户确认后强制重建一次）
        skip_fix = ("mismatch", "failed", "wrong", "retrying")
        cands: list[tuple[dict, dict, int, str, str]] = []
        # v1.10.151：固定设置里的「关注下载器」优先于插件设置（只刮削关注下载器）
        # v1.10.153：没勾关注下载器 = 不关注任何下载器 → 不自动刮削
        watch_dls = self._watch_downloaders()
        if not watch_dls:
            return 0
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            if str(hit.get("status") or "submitted") != "submitted":
                continue
            if self._hit_is_landed(hit) or hit.get("auto_deleted_at"):
                continue
            if hit.get("fix_state") in skip_fix:
                continue        # gave_up 不跳：老数据放弃的也要再兜一次
            if hit.get("ingest_state") in ("done", "gave_up"):
                continue
            h = str(hit.get("hash") or "").strip().lower()
            p = str(hit.get("path") or "").strip()
            sub = subs.get(str(hit.get("sub_id") or "")) or {}
            # v1.10.146：只自动刮削用户勾选「启用自动入库」的下载器；
            # 保种用 / 路径不同的下载器（如只做种）不自动刮削。
            # v1.10.153：没记下载器名 / 没勾也视为不关注。
            _dn = str(hit.get("downloader") or sub.get("downloader_id") or "").strip()
            if _dn not in watch_dls:
                continue
            try:
                tid = int(hit.get("tmdb_id") or sub.get("tmdb_id") or 0)
            except (TypeError, ValueError):
                tid = 0
            if not (h or p or tid):
                continue        # 什么身份都没有，认不出是哪条下载
            at = self._hit_time_dt(hit.get("at"))
            # v1.10.137：部署日之前提交的算老数据，不自动刮削（对账按宽限期清理）
            if at is not None:
                cutoff = self._ingest_cutoff_dt()
                if cutoff is not None and at < cutoff:
                    continue
                # 读不到部署日（旧插件升级前）：退回 30 天窗口兜底
                if cutoff is None and (
                        now_dt - at).total_seconds() > self.INGEST_FRESH_DAYS * 86400:
                    continue
            try:
                tries = int(hit.get("ingest_tries") or 0)
            except (TypeError, ValueError):
                tries = 0
            if tries >= self.INGEST_MAX_TRIES:
                continue
            cands.append((hit, sub, tid, h, p))
        if not cands:
            return 0
        states = self._task_state_map()
        if not states:
            return 0
        triggered = 0
        auto_cands: list[tuple[dict, dict]] = []
        for hit, sub, tid, h, p in cands:
            live = self._hit_live_state(hit, states)
            if live.get("state") != "ready":
                continue
            key = str(hit.get("dedup_key") or hit.get("hash") or hit.get("path") or "")
            if not key:
                continue
            ready_at = self._hit_time_dt(hit.get("ingest_ready_at"))
            if ready_at is None:
                # 第一次看到「下载器说下完了」：先记时间，下一轮再决定要不要出手
                self.store.update_hit(key, ingest_ready_at=now_text)
                continue
            if (now_dt - ready_at).total_seconds() < self.INGEST_GRACE_SECONDS:
                continue
            # v1.10.127：每个种子 / 全集「只发一次」确认，不再 30 分钟重复提醒；
            # 发过确认的（_ingest_ask_notified 里有）就交给用户回复，用户不理会就挂着。
            if key in self._ingest_ask_notified:
                continue
            last = self._hit_time_dt(hit.get("ingest_at"))
            if last is not None and (now_dt - last).total_seconds() < self.INGEST_GAP_SECONDS:
                continue
            kind = str(hit.get("kind") or sub.get("kind") or "series")
            info = transferfix.inspect(
                download_hash=h, path=p, tmdb_id=tid, kind=kind,
                since=self._fix_since(hit), hint=self._hit_episode_hint(hit),
            )
            state = str(info.get("state") or "none")
            if not tid:
                try:
                    tid = int(info.get("tmdb_id") or 0)
                except (TypeError, ValueError):
                    tid = 0
            if not tid:
                continue        # 认不出是哪部片：绝不按种子名猜
            retry_gave_up = (state in ("failed", "wrong")
                             and str(hit.get("fix_state") or "") == "gave_up")
            fix_state = str(hit.get("fix_state") or "")
            # 整理记录说成功、下载器下完 2 分钟了还没确认入库：强制重建一次
            force_rebuild = (state == "ok" and fix_state in ("ok", "fixed"))
            # v1.10.129：订阅/收资源不用问，到点自动触发刮削入库。
            # 门槛和原「发确认」一致：pending/none（没轮到整理）直接触发；
            # failed/wrong 已放弃的自动重整；ok 但没入库的强制重建。
            # 其余（成功 / 正在自动重整 / 资源对不上）交给 _auto_fix 或对账，不重复插手。
            if (state not in ("pending", "none")
                    and not retry_gave_up and not force_rebuild):
                continue        # 已经有整理记录（成功 / 正在自动重整 / 资源对不上）就不插手
            auto_cands.append((hit, sub))
        # 订阅/收资源下载完 2 分钟还没入库 → 自动触发刮削入库（不用问用户）。
        # 文件可能在 MP 扫描范围外，靠 _ingest_hit_now 内部源目录解析 + 强制重整兜底；
        # 入库地址交给 MP 设置目录，不依赖插件猜路径。
        for hit, sub in auto_cands:
            name = str(hit.get("sub") or sub.get("name") or "").strip() or "订阅"
            try:
                ok, msg = self._ingest_hit_now(hit, sub, reset_tries=False)
            except Exception as exc:  # noqa: BLE001 - 单条触发失败不拖垮其它候选
                logger.warning(f"[{self.plugin_name}] 「{name}」自动刮削入库异常："
                               f"{type(exc).__name__}: {exc}")
                ok, msg = False, f"{type(exc).__name__}: {exc}"
            if ok:
                triggered += 1
                logger.info(f"[{self.plugin_name}] 「{name}」下载器已下完 2 分钟还没入库，"
                            f"已自动触发刮削入库")
            else:
                logger.warning(f"[{self.plugin_name}] 「{name}」自动刮削入库未成功：{msg}")
        # v1.10.134：自添种子追踪已独立成定时任务（现为 ingsync:watch 自动同步，
        # 内含 _scan_selfadd_tasks），不再挂在本流程末尾。
        # 之前挂在这里会被上面的提前 return（下载器临时查不了就返回）跳过，
        # 导致 _selfadd_pending 长期为空，90 条自添「手动刮削入库」找不到记录。
        return triggered

    # ---------------------------------------------------------------- 自添种子追踪
    def _scan_selfadd_tasks(self, full: Optional[dict] = None) -> int:
        """追踪「自添」种子（用户自己往下载器加的、不在插件台账里）是否刮削入库。

        ``full`` 由调用方传入（``api_logs`` 已查过下载器全量详情时复用，不再重复查），
        传 ``None`` 时兜底自己查一遍（30 秒 ``ingsync:watch`` 自动同步会复用同一次查询）。

        从下载器读**全部**任务，任务 hash 不在插件台账任何 hits 的 hash 里 = 自添。
        对每个自添任务：
        - 下完（done=True）→ 记 ``ready_at``（首次），等 ``INGEST_GRACE_SECONDS``（2 分钟）
          给目录监控抢先整理的机会；
        - v1.10.152：下完的每 20 秒回读一次整理结果（``_selfadd_check_done``）：MP 目录监控
          / 手动确认一旦入库成功 → 持久化「入库完毕」，**立刻移出待入库**，之后不再确认、
          不再提醒（重启后也不重复）；只有还没入库的才继续确认 / 通知；
        - 到点还没入库 → 用 ``meta.search(清理后的种子名)`` 解析 TMDB 身份；解析成功就
          并入「是否刮削入库？」确认（``_ask_ingest_confirm``，key=hash，**只发一次**），
          用户回「确认入库」/「全部整理」才按解析出的身份触发刮削；解析不出片名就通知一次「认不出」；
        - 下载器任务消失（hash 不在下载器里了）但一直没确认入库 → QQ 互通提示
          「已移除但未见入库」（只提示一次），并从追踪里清掉；已入库的直接记完成；
        - 用户已确认（持久化 ``selfadd_state`` state=confirmed）→ 不再重复发确认，等入库。
        返回本轮自添发确认的条数。
        """
        try:
            hits = self.store.hits()
        except Exception as exc:  # noqa: BLE001 - 台账读不到下轮再来
            logger.debug(f"[{self.plugin_name}] 自添追踪读取台账失败：{type(exc).__name__}: {exc}")
            return 0
        known: set[str] = set()
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            hh_hit = self._down_hash(hit)
            if hh_hit:
                known.add(hh_hit)
        # v1.10.153：来源账本里有的 hash（模块提交过、台账可能被清）不是自添
        try:
            self._ensure_origin_backfill()
        except Exception:  # noqa: BLE001 - 回填失败不影响追踪
            pass
        try:
            known |= set(self._origin_state().keys())
        except Exception:  # noqa: BLE001 - 账本读不到按没有
            pass
        try:
            seen_map = self._selfadd_seen()
        except Exception:  # noqa: BLE001 - 已见台账读不到按空
            seen_map = {}
        done_map = self._selfadd_state()
        watch_dls = self._watch_downloaders()
        if not watch_dls:
            return 0        # v1.10.153：没勾「关注下载器」→ 不读取任何下载器任务
        if full is None:
            full = self._task_full_map()
        if not full:
            return 0
        try:
            now_dt = self._now_dt().replace(tzinfo=None)
        except Exception:  # noqa: BLE001
            now_dt = None
        try:
            now_ts = now_dt.timestamp() if now_dt is not None else 0.0
        except Exception:  # noqa: BLE001
            now_ts = 0.0
        # 本轮下载器里还能看到的 hash 集合（跨下载器并集）
        live_hashes: set[str] = set()
        ask_cands: list[tuple[dict, dict]] = []
        for dn, tasks in full.items():
            if not isinstance(tasks, dict):
                continue
            # v1.10.146：只追踪用户勾选「启用自动入库」的下载器；保种用下载器不刮削。
            # v1.10.151：固定设置里的「关注下载器」优先。
            # v1.10.153：没勾任何下载器 → 上面已返回 0。
            if dn not in watch_dls:
                continue
            for h, row in tasks.items():
                hh = str(h or "").strip().lower()
                if not hh:
                    continue
                live_hashes.add(hh)
                if hh in known:
                    continue        # 在插件台账 / 来源账本里 = 订阅 / 收资源，走主流程
                if str((done_map.get(hh) or {}).get("state") or "") == "done":
                    continue        # v1.10.152：已入库完毕 → 不再追踪、不再进待入库
                done = row.get("done")
                name = str(row.get("name") or "").strip()
                save_path = str(row.get("save_path") or "").strip()
                st = self._selfadd_pending.get(hh)
                if done is True:
                    # v1.10.153：只有插件记录过的（见过下载中 / 在追踪 / 已确认）才
                    # 记录；首次扫描就已下完的老种子直接跳过（不建 pending、不通知、
                    # 不记 unknown_seen），并清掉残留 pending。
                    if (hh not in seen_map and hh not in self._selfadd_pending
                            and not done_map.get(hh)):
                        self._selfadd_pending.pop(hh, None)
                        continue
                    # v1.10.138：部署日截止点过滤——本版更新/安装日之前就已下完的
                    # 老自添（做种中任务永远在下载器里，对账不清）不再进「自添追踪」，
                    # 也就不会再被发「刮削入库确认」、不再刷屏。与 _selfadd_download_rows
                    # 的显示过滤保持一致；还在下载中的不受影响（后续还会更新）。
                    # 优先用下载器真实完成时间（completed_at），拿不到退内存态 ready_at。
                    ready_at = self._ts_to_dt(row.get("completed_at"))
                    if ready_at is None:
                        ready_at = self._hit_time_dt((st or {}).get("ready_at"))
                    cutoff = self._ingest_cutoff_dt()
                    if cutoff is not None and ready_at is not None and ready_at < cutoff:
                        continue
                    if cutoff is None and ready_at is not None and now_dt is not None and (
                            now_dt - ready_at).total_seconds() > self.INGEST_FRESH_DAYS * 86400:
                        continue
                    # v1.10.145：完成时间读不到（TR 老任务 done_date 缺失 / 为 0）的
                    # 自添，无法证明是「新下完」，保守跳过——不解析 TMDB、不通知，
                    # 避免 8000+ 个老做种任务刷屏。真正新下的任务 TR 会报 done_date，
                    # 能读到；读不到的按未知老任务处理（gone 里也不追问）。
                    # 用 _selfadd_unknown_seen 去重，不占 _selfadd_pending（不累积）。
                    real_completed = self._ts_to_dt(row.get("completed_at"))
                    if real_completed is None:
                        if hh not in self._selfadd_unknown_seen:
                            self._selfadd_unknown_seen[hh] = now_ts
                        # 若之前误设为 pending（旧版），清掉不追踪
                        self._selfadd_pending.pop(hh, None)
                        continue
                    if st is None:
                        prev = done_map.get(hh) or {}
                        if str(prev.get("state") or "") == "confirmed":
                            # v1.10.152：重启后恢复「已确认」状态：不重复发确认，继续盯入库
                            st = {"name": name or str(prev.get("name") or ""),
                                  "downloader": dn or str(prev.get("downloader") or ""),
                                  "save_path": save_path or str(prev.get("path") or ""),
                                  "ready_at": ready_at or now_dt, "checked_at": 0.0,
                                  "tmdb_id": prev.get("tmdb_id") or 0,
                                  "kind": prev.get("kind") or "series",
                                  "season": prev.get("season") or 0,
                                  "resolved": bool(prev.get("tmdb_id")),
                                  "gone_notified": False, "no_id_notified": False,
                                  "confirmed": True}
                            self._selfadd_pending[hh] = st
                        else:
                            st = {"name": name, "downloader": dn, "save_path": save_path,
                                  "ready_at": now_dt, "checked_at": 0.0, "tmdb_id": 0,
                                  "kind": "series", "season": 0, "resolved": False,
                                  "gone_notified": False, "no_id_notified": False}
                            self._selfadd_pending[hh] = st
                            continue        # 第一次看到下完：先记时间
                    else:
                        if name:
                            st["name"] = name
                        if save_path:
                            st["save_path"] = save_path
                        if dn:
                            st["downloader"] = dn
                    if not st.get("ready_at"):
                        st["ready_at"] = ready_at or now_dt
                        continue
                    if now_dt is not None and st.get("ready_at") is not None:
                        try:
                            elapsed = (now_dt - st["ready_at"]).total_seconds()
                        except Exception:  # noqa: BLE001
                            elapsed = self.INGEST_GRACE_SECONDS + 1
                    else:
                        elapsed = self.INGEST_GRACE_SECONDS + 1
                    if elapsed < self.INGEST_GRACE_SECONDS:
                        continue        # 2 分钟宽限还没到，给目录监控机会
                    # v1.10.156：先回读整理结果（hash/path 就够，不依赖 TMDB 解析），
                    # 插件离线期间已被 MP 整理入库的直接记「入库完毕」移出待入库；
                    # 只有没入库的才继续解析身份 / 确认。20 秒节流，别每轮都查 DB。
                    last_chk = float(st.get("checked_at") or 0.0)
                    if now_ts - last_chk >= self.SELFADD_CHECK_GAP:
                        st["checked_at"] = now_ts
                        if self._selfadd_check_done(hh, st, name=name,
                                                    save_path=save_path):
                            continue
                    # 解析 TMDB 身份（只解析一次，成功或失败都记下来）
                    if not st.get("resolved"):
                        tid, kind, season, ident = self._selfadd_resolve(
                            str(st.get("name") or name or ""), hh)
                        st["tmdb_id"] = tid
                        st["kind"] = kind
                        st["season"] = season
                        st["resolved"] = True
                    if not st.get("tmdb_id"):
                        # 认不出是哪部片：只通知一次，不硬猜
                        if not st.get("no_id_notified"):
                            self._notify("自添入库识别",
                                         f"《{name}》已下载完成，但插件认不出这是哪部片，"
                                         f"无法自动刮削入库。你可以去插件页「下载中」手动指定。")
                            st["no_id_notified"] = True
                        continue
                    if st.get("confirmed"):
                        continue        # 已确认过（含重启恢复）：只等入库，不再发确认
                    # 已在待确认 / 已发过确认：交给用户回复，不重复提醒
                    if hh in self._pending_ingest or hh in self._ingest_ask_notified:
                        continue
                    ask_cands.append((self._selfadd_hit(hh, st), {}))
                else:
                    # v1.10.153：插件亲眼见过它在下载中 → 记入「已见」台账；
                    # 之后下完才按自添追踪 / 进待入库（首次看到就下完的不算）。
                    try:
                        if seen_map.get(hh) is None:
                            self._mark_selfadd_seen(hh)
                            seen_map[hh] = time.time()
                    except Exception:  # noqa: BLE001 - 记已见失败不拦追踪
                        pass
                    # 还没下完：更新名字/路径（可能下完时已知道），重置 ready 计时
                    if st is None:
                        st = {"name": name, "downloader": dn, "save_path": save_path,
                              "ready_at": 0, "checked_at": 0.0, "tmdb_id": 0,
                              "kind": "series", "season": 0, "resolved": False,
                              "gone_notified": False, "no_id_notified": False}
                        self._selfadd_pending[hh] = st
                    else:
                        if name:
                            st["name"] = name
                        if save_path:
                            st["save_path"] = save_path
                        st["ready_at"] = 0
        if ask_cands:
            self._ask_ingest_confirm(ask_cands)
        # 下载器里已经看不到的自添任务：判定是入库完结还是被删了没入库
        gone = [h for h, st in self._selfadd_pending.items() if h not in live_hashes]
        for hh in gone:
            st = self._selfadd_pending.get(hh) or {}
            if st.get("ready_at"):
                if self._selfadd_check_done(hh, st):
                    continue        # 已入库：记完成（入库完毕），不再提示
                if not st.get("confirmed") and not st.get("gone_notified"):
                    self._notify("自添入库检查",
                                 f"《{st.get('name') or hh}》已从下载器移除，但插件没看到它入库。"
                                 f"若确认已入库可忽略；否则去插件页「下载中」确认。")
                    st["gone_notified"] = True
            self._selfadd_pending.pop(hh, None)
        # v1.10.145：清理「未知老自添」里去下载器里已看不到的（任务真没了），
        # 避免 _selfadd_unknown_seen 无限累积；仍在下载器的做种任务保留。
        unknown_gone = [h for h in self._selfadd_unknown_seen if h not in live_hashes]
        for hh in unknown_gone:
            self._selfadd_unknown_seen.pop(hh, None)
        return len(ask_cands)

    # ------------------------------------------- 自添入库状态持久化（v1.10.152）
    def _selfadd_state(self) -> Dict[str, Dict[str, Any]]:
        """读取自添种子持久化状态（backend key=selfadd_state），内存缓存一份。

        结构：``{hash: {name, tmdb_id, kind, season, downloader, path, state,
        at, confirmed_at, done_at}}``；``state`` 取 ``confirmed``（已确认 / 手动
        触发，等入库）或 ``done``（已入库完毕）。
        """
        cache = getattr(self, "_selfadd_state_cache", None)
        if isinstance(cache, dict):
            return cache
        out: Dict[str, Dict[str, Any]] = {}
        try:
            raw = self.store.backend.load(self._SELFADD_STATE_KEY, {})
        except Exception as exc:  # noqa: BLE001 - 读不到按空表
            logger.debug(f"[{self.plugin_name}] 自添状态读取失败：{type(exc).__name__}: {exc}")
            raw = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                hh = str(k or "").strip().lower()
                if hh and isinstance(v, dict):
                    out[hh] = dict(v)
        self._selfadd_state_cache = out
        return out

    def _selfadd_state_save(self) -> None:
        """写回自添持久化状态（done 记录只保留最近 ``SELFADD_DONE_LIMIT`` 条）。"""
        state = getattr(self, "_selfadd_state_cache", None)
        if not isinstance(state, dict):
            return
        done_keys = [k for k, v in state.items()
                     if isinstance(v, dict) and str(v.get("state") or "") == "done"]
        limit = int(getattr(self, "SELFADD_DONE_LIMIT", 300) or 300)
        if len(done_keys) > limit:
            done_keys.sort(key=lambda k: str((state.get(k) or {}).get("done_at")
                                             or (state.get(k) or {}).get("at") or ""))
            for k in done_keys[: len(done_keys) - limit]:
                state.pop(k, None)
        try:
            self.store.backend.save(self._SELFADD_STATE_KEY, state)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[{self.plugin_name}] 自添状态写入失败：{type(exc).__name__}: {exc}")

    # ------------------------------------------- 「见过下载中」台账（v1.10.153）
    def _selfadd_seen(self) -> Dict[str, float]:
        """读取「插件亲眼见过下载中」的自添种子台账（backend key=selfadd_seen）。

        只记录插件读到过 ``done=False``（下载中）且不在台账 / 来源账本里的种子；
        它下完后才会被当成自添追踪 / 进待入库。首次扫描时就已下完的（原先就在
        下载器里的老种子）不在台账里 → 不记录、不通知、不显示。
        """
        cache = getattr(self, "_selfadd_seen_cache", None)
        if isinstance(cache, dict):
            return cache
        out: Dict[str, float] = {}
        try:
            raw = self.store.backend.load(self._SELFADD_SEEN_KEY, {})
        except Exception as exc:  # noqa: BLE001 - 读不到按空台账
            logger.debug(f"[{self.plugin_name}] 自添已见台账读取失败：{type(exc).__name__}: {exc}")
            raw = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                hh = str(k or "").strip().lower()
                if not hh:
                    continue
                try:
                    out[hh] = float(v or 0)
                except (TypeError, ValueError):
                    out[hh] = 0.0
        self._selfadd_seen_cache = out
        return out

    def _selfadd_seen_save(self) -> None:
        """写回「见过下载中」台账（超上限按最近时间裁剪）。"""
        seen = getattr(self, "_selfadd_seen_cache", None)
        if not isinstance(seen, dict):
            return
        limit = int(getattr(self, "SELFADD_SEEN_LIMIT", 2000) or 2000)
        if len(seen) > limit:
            for h in sorted(seen, key=lambda x: float(seen.get(x) or 0))[: len(seen) - limit]:
                seen.pop(h, None)
        try:
            self.store.backend.save(self._SELFADD_SEEN_KEY, seen)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[{self.plugin_name}] 自添已见台账写入失败：{type(exc).__name__}: {exc}")

    def _mark_selfadd_seen(self, hh: str) -> bool:
        """记一条「插件亲眼见过它在下载中」的自添种子；新记录返回 True。"""
        hh = str(hh or "").strip().lower()
        if not hh:
            return False
        seen = self._selfadd_seen()
        if hh in seen:
            return False
        seen[hh] = time.time()
        self._selfadd_seen_save()
        return True

    def _selfadd_is_recorded(self, hh: str, state_entry: Optional[dict] = None) -> bool:
        """这条 hash 是否经过插件记录过（见过下载中 / 在追踪 / 已确认·已记状态）。"""
        hh = str(hh or "").strip().lower()
        if not hh:
            return False
        if hh in self._selfadd_pending:
            return True
        if state_entry is None:
            try:
                state_entry = self._selfadd_state().get(hh) or {}
            except Exception:  # noqa: BLE001
                state_entry = {}
        if isinstance(state_entry, dict) and state_entry:
            return True
        try:
            return hh in self._selfadd_seen()
        except Exception:  # noqa: BLE001
            return hh in self._selfadd_pending

    @staticmethod
    def _selfadd_int(v, default: int = 0) -> int:
        try:
            return int(v or 0)
        except (TypeError, ValueError):
            return default

    def _mark_selfadd_confirmed(self, hh: str, entry: Optional[dict] = None,
                                st: Optional[dict] = None) -> None:
        """标记某条自添已确认刮削入库（持久化，重启后不再重复发确认）。"""
        hh = str(hh or "").strip().lower()
        if not hh:
            return
        entry = entry if isinstance(entry, dict) else {}
        st = st if isinstance(st, dict) else (self._selfadd_pending.get(hh) or {})
        state = self._selfadd_state()
        if str((state.get(hh) or {}).get("state") or "") == "done":
            return          # 已入库完毕，不再回退成 confirmed
        prev = state.get(hh) or {}
        state[hh] = {
            "hash": hh,
            "name": str(st.get("name") or entry.get("name") or prev.get("name") or ""),
            "tmdb_id": self._selfadd_int(st.get("tmdb_id") or entry.get("tmdb_id")
                                         or prev.get("tmdb_id")),
            "kind": str(st.get("kind") or entry.get("kind") or prev.get("kind") or "series"),
            "season": self._selfadd_int(st.get("season") or entry.get("season")
                                        or prev.get("season")),
            "downloader": str(st.get("downloader") or entry.get("downloader")
                              or prev.get("downloader") or ""),
            "path": str(st.get("save_path") or entry.get("path") or prev.get("path") or ""),
            "state": "confirmed",
            "at": str(prev.get("at") or self._now_text()),
            "confirmed_at": self._now_text(),
        }
        self._selfadd_state_save()

    def _mark_selfadd_done(self, hh: str, st: Optional[dict] = None,
                           name: str = "", save_path: str = "") -> None:
        """标记某条自添已入库完毕（持久化）：移出待入库、不再确认/提醒。"""
        hh = str(hh or "").strip().lower()
        if not hh:
            return
        st = st if isinstance(st, dict) else (self._selfadd_pending.get(hh) or {})
        state = self._selfadd_state()
        prev = state.get(hh) or {}
        done_at = self._now_text()
        state[hh] = {
            "hash": hh,
            "name": str(st.get("name") or name or prev.get("name") or ""),
            "tmdb_id": self._selfadd_int(st.get("tmdb_id") or prev.get("tmdb_id")),
            "kind": str(st.get("kind") or prev.get("kind") or "series"),
            "season": self._selfadd_int(st.get("season") or prev.get("season")),
            "downloader": str(st.get("downloader") or prev.get("downloader") or ""),
            "path": str(st.get("save_path") or save_path or prev.get("path") or ""),
            "state": "done",
            "at": str(prev.get("at") or done_at),
            "confirmed_at": str(prev.get("confirmed_at") or st.get("confirmed_at") or ""),
            "done_at": done_at,
        }
        self._selfadd_state_save()
        self._selfadd_pending.pop(hh, None)
        self._ingest_ask_notified.pop(hh, None)
        self._pending_ingest.pop(hh, None)
        logger.info(f"[{self.plugin_name}] 自添《{state[hh].get('name') or hh}》已入库完毕，"
                    f"移出待入库")

    def _selfadd_check_done(self, hh: str, st: Optional[dict] = None, *,
                            name: str = "", save_path: str = "") -> bool:
        """回读整理结果：已入库（state=ok）→ 持久化「入库完毕」并返回 True。"""
        hh = str(hh or "").strip().lower()
        st = st if isinstance(st, dict) else (self._selfadd_pending.get(hh) or {})
        if not hh or not st:
            return False
        try:
            info = transferfix.inspect(
                download_hash=hh,
                path=str(st.get("save_path") or save_path or ""),
                # v1.10.156：回读只为确认「MP 整理入库了没有」，不拿台账里可能
                # 写错/没解析出的 TMDB 身份去判认错（否则会一直不算入库）
                tmdb_id=0,
                kind=str(st.get("kind") or "series"),
                name=str(name or st.get("name") or ""),
            )
        except Exception as exc:  # noqa: BLE001 - 回读失败按没入库处理
            logger.debug(f"[{self.plugin_name}] 自添入库回读失败：{type(exc).__name__}: {exc}")
            return False
        info = info if isinstance(info, dict) else {}
        if not (info.get("succeeded") is True
                or str(info.get("state") or "") == "ok"):
            return False
        if not st.get("tmdb_id"):
            st["tmdb_id"] = self._selfadd_int(info.get("tmdb_id"))
        k = str(info.get("kind") or "")
        if k in ("movie", "series"):
            st["kind"] = k
        self._mark_selfadd_done(hh, st, name=name, save_path=save_path)
        return True

    def _selfadd_done_rows(self) -> list[dict]:
        """已入库完毕的自添种子（给界面「已下载资源」显示「入库完毕」）。"""
        state = self._selfadd_state()
        out: list[dict] = []
        for hh, rec in state.items():
            if not isinstance(rec, dict) or str(rec.get("state") or "") != "done":
                continue
            name = str(rec.get("name") or "")
            out.append({
                "dedup_key": hh, "hash": hh, "source": "自添",
                "name": name, "title": name, "show": name,
                "path": str(rec.get("path") or ""),
                "downloader": str(rec.get("downloader") or ""),
                "tmdb_id": self._selfadd_int(rec.get("tmdb_id")),
                "kind": str(rec.get("kind") or "series"),
                "at": str(rec.get("at") or rec.get("done_at") or ""),
                "done_at": str(rec.get("done_at") or ""),
                "status": "landed", "landed": True, "ingest_state": "done",
            })
        out.sort(key=lambda r: str(r.get("done_at") or r.get("at") or ""), reverse=True)
        return out

    @staticmethod
    def _selfadd_resolve(name: str, download_hash: str = "") -> tuple[int, str, int, str]:
        """按自添种子名解析 TMDB 身份：返回 ``(tmdb_id, kind, season, ident)``。

        四层识别，从最可信到兜底：
        1. 下载历史 ``media_id``（MP 提交/回写时已确认的可信 TMDB 身份）——最可靠，
           这正是 MP 硬链刮削能识别、我们靠种子名猜不出的那类种子名的正解；
        2. MP 内置 ``MetaInfo`` 提取的干净片名（复刻 MP 硬链刮削的识别）去搜 TMDB；
        3. 自研 ``_clean_torrent_name`` 清理后的骨架去搜 TMDB；
        4. 站点副标题兜底——下载历史里存的 ``torrent_description``（站点种子列表的
           中文副标题，比种子名干净得多），种子名刮不出/刮错时用它重新搜 TMDB。
           实机：Doraemon...x265.10bit.DTS.5.1.4Audio-ADE 清出骨架带残留，TMDB 搜不
           到；站点副标题「哆啦A梦：新·大雄的海底鬼岩城」一搜就中。
        全失败返回 ``(0, "series", 0, "")``。
        """
        subtitle = ""
        # 1) 下载历史反查（可信身份 + 站点副标题兜底）
        if str(download_hash or "").strip():
            try:
                h = meta_resolve_download_history(download_hash)
            except Exception:  # noqa: BLE001 - 反查失败不致命，退回按名搜
                h = {}
            subtitle = str(h.get("subtitle") or "").strip()
            if h.get("tmdb_id"):
                return (int(h["tmdb_id"]), str(h.get("kind") or "series"),
                        int(h.get("season") or 0), str(h.get("title") or ""))
        # 2) MP MetaInfo 识别（复刻 MP 硬链）
        try:
            mi = meta_metainfo_identity(name)
        except Exception:  # noqa: BLE001 - 宿主不可用就退回自研清理
            mi = {}
        for t in (mi.get("titles") or []):
            t = str(t or "").strip()
            if not t:
                continue
            tid, kind, season, ident = _search_first_meta(t)
            if tid:
                # 用 _search_first_meta 校验过的 kind 作准，**不要**用 mi.get("kind")
                # 覆盖：MP MetaInfo 对无季集标记的电影种子名常误判为 series
                # （Doraemon...Undersea.Devil 实为 movie 却被当 series），导致
                # trigger_ingest 按 TV 去识别 TMDB id 失败 →「未识别到媒体信息」。
                # _search_first_meta 的 kind 是命中的 TMDB 记录实际类型（row_kind
                # == kind 校验过），比文件名启发式更可信；season 仍取 MP 解析值。
                return tid, kind, int(mi.get("season") or season), ident
        # 3) 自研清理兜底
        tid, kind, season, ident = _search_first_meta(_clean_torrent_name(name))
        if tid:
            return tid, kind, season, ident
        # 4) 站点副标题兜底：种子名刮不出/刮错，用副标题重新刮（副标题里通常是干净中文名）
        if subtitle:
            tid, kind, season, ident = _search_first_meta(_clean_torrent_name(subtitle))
            if tid:
                return tid, kind, season, ident
            tid, kind, season, ident = _search_first_meta(subtitle)
            if tid:
                return tid, kind, season, ident
        return 0, "series", 0, ""

    @staticmethod
    def _selfadd_hit(hh: str, st: dict) -> dict:
        """自添追踪状态 → 合成一条 hit，喂给 ``_ask_ingest_confirm``（key=hash）。"""
        return {
            "dedup_key": hh, "hash": hh, "path": str(st.get("save_path") or ""),
            "sub": str(st.get("name") or ""), "tmdb_id": st.get("tmdb_id") or 0,
            "kind": st.get("kind") or "series", "season": st.get("season") or 0,
            "downloader": st.get("downloader") or "",
        }

    def _ingest_hit_now(self, hit: dict, sub: Optional[dict] = None,
                        reset_tries: bool = True) -> tuple[bool, str]:
        """对一条台账按订阅 TMDB 身份触发整理刮削（不等巡检，也不看下载器状态）。

        按整理记录现状选路：
        - ``pending`` / ``none``（还没轮到整理 / 没整理记录）→ 手动整理触发（force）；
          失败再用 ``reorganize=True`` 清旧记录强硬重整一次（老记录兜底）；
        - ``failed`` / ``wrong`` → 按记录重整；不行退回按订阅身份强制重建；
        - ``ok``（记录成功但台账一直没确认入库）→ 强制重整一次（先清旧记录 / 旧目标）。
        结果写回台账（manual_ingest_at / ingest_state / ingest_msg）。

        ``reset_tries=True``（默认）→ 清零自动巡检次数（用户手动确认触发的重置）；
        ``False``（自动触发路径）→ 累计次数，达到 ``INGEST_MAX_TRIES`` 后停止自动重试。
        """
        hit = hit if isinstance(hit, dict) else {}
        sub = sub if isinstance(sub, dict) else {}
        try:
            tid = int(hit.get("tmdb_id") or sub.get("tmdb_id") or 0)
        except (TypeError, ValueError):
            tid = 0
        h = str(hit.get("hash") or "").strip().lower()
        p = str(hit.get("path") or "").strip()
        kind = str(hit.get("kind") or sub.get("kind") or "series")
        kind = "movie" if kind == "movie" else "series"
        try:
            season = int(hit.get("season") or sub.get("season") or 0)
        except (TypeError, ValueError):
            season = 0
        dn = str(hit.get("downloader") or sub.get("downloader_id") or "")
        if not (tid or h or p):
            return False, "这条下载没记 TMDB / hash / 源目录，认不出是哪部片"
        info = transferfix.inspect(
            download_hash=h, path=p, tmdb_id=tid, kind=kind,
            since=self._fix_since(hit), hint=self._hit_episode_hint(hit),
        )
        if not tid:
            try:
                tid = int(info.get("tmdb_id") or 0)
            except (TypeError, ValueError):
                tid = 0
        if not tid:
            return False, "这条下载识别不出 TMDB 身份，没法按订阅身份整理（只能等目录监控或去整理记录里手动重试）"
        state = str(info.get("state") or "none")
        src = str(info.get("src") or p or "").strip()
        if state in ("failed", "wrong"):
            ok, msg = transferfix.reorganize(
                history_id=info.get("history_id"), src=src, tmdb_id=tid, kind=kind,
                season=season, download_hash=h, downloader=dn, state=state,
            )
            if not ok and src:
                ok2, msg2 = transferfix.trigger_ingest(
                    src=src, tmdb_id=tid, kind=kind, season=season,
                    download_hash=h, downloader=dn, reorganize=True,
                )
                if ok2:
                    ok, msg = ok2, msg2
                elif msg2:
                    msg = f"{msg}；强制重整也失败：{msg2}" if msg else msg2
        elif state == "ok":
            if not src:
                return False, "整理记录显示已成功入库，但找不到源目录；等媒体库刷新确认即可"
            ok, msg = transferfix.trigger_ingest(
                src=src, tmdb_id=tid, kind=kind, season=season,
                download_hash=h, downloader=dn, reorganize=True,
            )
        else:
            if not src:
                return False, "找不到这条下载的源目录（下载历史里也没有），可能文件被删了；刷新台账会自动清掉"
            ok, msg = transferfix.trigger_ingest(
                src=src, tmdb_id=tid, kind=kind, season=season,
                download_hash=h, downloader=dn,
            )
            if not ok:
                ok2, msg2 = transferfix.trigger_ingest(
                    src=src, tmdb_id=tid, kind=kind, season=season,
                    download_hash=h, downloader=dn, reorganize=True,
                )
                if ok2:
                    ok, msg = ok2, msg2
                elif msg2:
                    msg = f"{msg}；强制重整也失败：{msg2}" if msg else msg2
        msg = str(msg or "").strip()
        key = str(hit.get("dedup_key") or h or p or "")
        if key:
            try:
                tries = int(hit.get("ingest_tries") or 0)
            except (TypeError, ValueError):
                tries = 0
            if not reset_tries:
                tries += 1
            else:
                tries = 0
            self.store.update_hit(
                key, manual_ingest_at=self._now_text(),
                ingest_tries=tries, ingest_at=self._now_text(),
                ingest_state="triggered" if ok else "failed",
                ingest_msg=msg[:160], fix_tries=0, fix_state="",
            )
        if ok:
            logger.info(f"[{self.plugin_name}] 手动兜底：已按 TMDB {tid} 触发整理刮削"
                        f"（{src or '—'}）")
            return True, "已按订阅 TMDB 身份触发整理刮削，跑完自动入库；稍等片刻会从「下载中」消失" + (
                f"（{msg}）" if msg else "")
        return False, msg or "宿主没有接受这次整理请求"

    # ----------------------------------------------------- 刮削入库确认（QQ 互通兜底）
    # 用户实测：下载完自动触发整理失败，报「源目录不存在」。根因是文件不在 MP 的
    # 目录扫描监控范围内（或下载器没把目录配成监控），插件靠路径猜不靠谱。改为
    # 先发「是否刮削入库？」确认消息，用户回「确认入库」才触发——入库地址交给
    # MP 设置目录，不依赖插件猜路径；不回复 / 回「否」就不动。
    INGEST_ASK_TTL = 1800        # 确认消息的有效期（30 分钟内回复有效）
    INGEST_ASK_GAP = 1800        # 同一条 30 分钟内只发一次，防刷屏；自动巡检对已发过的不再重复提醒

    def _ask_ingest_confirm(self, cands) -> int:
        """发「是否刮削入库？」确认（广播所有通知渠道），支持**批量**，返回实际发出的条数。

        ``cands`` 是 ``(hit, sub)`` 列表（``sub`` 可为 ``{}``）。多条到点的**合并成一条**消息
        带编号（1. xxx / 2. xxx）一起发，用户回「1 确认」/「1 是」挑第 1 条入库；
        单条直接发。每条只发一次（30 分钟内不重复提醒，``INGEST_ASK_GAP`` 防同轮重复）。

        用户回「确认入库」才按订阅 TMDB 身份触发；入库地址用 MP 设置目录。
        不回复 / 回「否」就不动。返回本次真正发出去的条数（限频挡掉的不算）。
        """
        # 兼容：单个 hit dict 也接受（方便手动路径 / 测试），统一成 (hit, sub) 列表
        if isinstance(cands, dict):
            cands = [(cands, {})]
        elif cands and isinstance(cands[0], dict) and not isinstance(cands[0], tuple):
            cands = [(c, {}) for c in cands]
        now = self._now_ts()
        pending: list[dict] = []
        for hit, sub in cands:
            hit = hit if isinstance(hit, dict) else {}
            sub = sub if isinstance(sub, dict) else {}
            name = str(hit.get("sub") or sub.get("name") or "").strip() or "这条资源"
            try:
                tid = int(hit.get("tmdb_id") or sub.get("tmdb_id") or 0)
            except (TypeError, ValueError):
                tid = 0
            h = str(hit.get("hash") or "").strip()
            p = str(hit.get("path") or "").strip()
            key = str(hit.get("dedup_key") or h or p or "")
            if not key or not (tid or h or p):
                continue
            if now - self._ingest_ask_notified.get(key, 0) < self.INGEST_ASK_GAP:
                continue        # 这条刚发过（30 分钟内），跳过，避免同轮/刷屏重复
            self._ingest_ask_notified[key] = now
            pending.append({
                "hit_key": key, "name": name, "tmdb_id": tid, "hash": h, "path": p,
                "kind": str(hit.get("kind") or sub.get("kind") or "series"),
                "season": hit.get("season") or sub.get("season") or 0,
                "downloader": str(hit.get("downloader") or sub.get("downloader_id") or ""),
                "at": now,
            })
        if not pending:
            return 0
        # 待确认状态入库（供「确认入库」/「1 确认」回复时挑）
        for e in pending:
            self._pending_ingest[e["hit_key"]] = e
        if len(pending) == 1:
            e = pending[0]
            kind_cn = "电影" if str(e["kind"]) == "movie" else "剧集"
            text = (f"1. 《{e['name']}》({kind_cn})已下载完成，是否刮削入库？\n"
                    f"回「1」或「确认入库」（回「是」「确认」「好的」「确定」也行）我就按订阅的 TMDB 身份"
                    f"刮削入库（入库目录用 MoviePilot 设置里的目录）；\n不回复或回「否」就不动它。")
        else:
            lines = [f"有 {len(pending)} 部下载完成待刮削入库："]
            for i, e in enumerate(pending, 1):
                kind_cn = "电影" if str(e["kind"]) == "movie" else "剧集"
                lines.append(f"{i}. 《{e['name']}》({kind_cn})")
            lines.append("回「1」挑第 1 条入库（数字换别的），一次入多条回「1 3」；"
                         "或「确认入库 片名」；\n"
                         "要一次全入库就回「全部整理」，直接回「是」「确认」「好的」「确定」也一样；"
                         "入库目录用 MoviePilot 设置里的目录，不回复就不动它。")
            text = "\n".join(lines)
        ok = bool(self._notify("刮削入库确认", text).get("ok"))
        if ok:
            for e in pending:
                logger.info(f"[{self.plugin_name}] 已发刮削入库确认：《{e['name']}》"
                            f"（key={e['hit_key'][:40]}，TMDB {e['tmdb_id']}）")
            return len(pending)
        return 0

    def _ingest_confirm_entries(self, raw: str = "") -> list:
        """当前待确认的刮削入库条目；``raw`` 带片名时按片名过滤。"""
        self._pending_prune()
        now = self._now_ts()
        entries = [e for e in self._pending_ingest.values()
                   if now - (e.get("at") or 0) <= self.INGEST_ASK_TTL]
        needle = str(raw or "").strip().lower()
        if needle:
            entries = [e for e in entries if needle in str(e.get("name") or "").lower()]
        # 最新在前
        entries.sort(key=lambda e: e.get("at") or 0, reverse=True)
        return entries

    def _do_ingest_confirmed(self, entry: dict) -> tuple[bool, str]:
        """用户已确认：按订阅 TMDB 身份真正触发整理刮削（入库目录走 MP 设置目录）。

        复用 ``_ingest_hit_now`` 的完整选路（failed/wrong→重整、ok→强制重建、
        pending/none→手动整理），确认后把确认状态从待确认里清掉。
        """
        hit_key = str(entry.get("hit_key") or "")
        self._pending_ingest.pop(hit_key, None)
        # v1.10.152：自添种子确认入库 → 持久化「已确认」并**保留追踪**（继续盯入库，
        # 入库后记「入库完毕」移出待入库）。之前直接 pop 掉 pending，重启 / 下轮扫描
        # 又把 hash 当新自添重建 → 重复发确认；且 confirmed 状态丢失 → 误报「移除未入库」。
        hh = str(entry.get("hash") or "").strip().lower()
        state_map = self._selfadd_state()
        if hh and (hh in self._selfadd_pending or hh in state_map):
            sa = self._selfadd_pending.get(hh)
            if sa is None:
                sa = {
                    "name": str(entry.get("name") or (state_map.get(hh) or {}).get("name") or ""),
                    "downloader": str(entry.get("downloader")
                                      or (state_map.get(hh) or {}).get("downloader") or ""),
                    "save_path": str(entry.get("path")
                                     or (state_map.get(hh) or {}).get("path") or ""),
                    "ready_at": self._now_dt().replace(tzinfo=None),
                    "tmdb_id": entry.get("tmdb_id") or (state_map.get(hh) or {}).get("tmdb_id") or 0,
                    "kind": entry.get("kind") or (state_map.get(hh) or {}).get("kind") or "series",
                    "season": entry.get("season") or (state_map.get(hh) or {}).get("season") or 0,
                    "resolved": True, "gone_notified": False, "no_id_notified": False,
                }
            sa["confirmed"] = True
            self._selfadd_pending[hh] = sa
            self._mark_selfadd_confirmed(hh, entry, sa)
        # 用台账里的原始 hit + sub 重新走触发（_ingest_hit_now 内部会再查一次整理记录）
        hit = None
        sub = None
        try:
            for one in self.store.hits():
                if str(one.get("dedup_key") or one.get("hash") or one.get("path") or "") == hit_key:
                    hit = one
                    break
            if hit:
                sub = self.store.get_sub(str(hit.get("sub_id") or ""))
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{self.plugin_name}] 确认入库读取台账失败：{type(exc).__name__}: {exc}")
        if not hit:
            # 台账里已没有（被清理/入库后移除）：直接按确认时保存的信息触发
            return self._ingest_from_entry(entry)
        return self._ingest_hit_now(hit, sub)

    def _ingest_from_entry(self, entry: dict) -> tuple[bool, str]:
        """确认时台账已不在：用确认消息里存的字段直接触发整理。"""
        try:
            tid = int(entry.get("tmdb_id") or 0)
        except (TypeError, ValueError):
            tid = 0
        h = str(entry.get("hash") or "")
        p = str(entry.get("path") or "")
        kind = str(entry.get("kind") or "series")
        kind = "movie" if kind == "movie" else "series"
        try:
            season = int(entry.get("season") or 0)
        except (TypeError, ValueError):
            season = 0
        dn = str(entry.get("downloader") or "")
        if not tid:
            return False, "这条下载没记 TMDB 身份，没法按订阅身份整理"
        # 源目录可能不在扫描范围：先按监控根目录兜底解析，再交给 MP 设置目录入库
        src = str(entry.get("src") or p or "")
        ok, msg = transferfix.trigger_ingest(
            src=src, tmdb_id=tid, kind=kind, season=season,
            download_hash=h, downloader=dn,
        )
        if not ok:
            ok2, msg2 = transferfix.trigger_ingest(
                src=src, tmdb_id=tid, kind=kind, season=season,
                download_hash=h, downloader=dn, reorganize=True,
            )
            if ok2:
                ok, msg = ok2, msg2
            elif msg2:
                msg = f"{msg}；强制重整也失败：{msg2}" if msg else msg2
        return bool(ok), str(msg or "")

    def _ingest_confirm_reply(self, raw: str) -> Optional[str]:
        """处理「确认入库」的聊天回复；返回要回发的文案，不认识返回 None。

        v1.10.154：不再只认「确认入库」——直接回「是 / 确认 / 好的 / 确定」这类短确认词
        也算（单条、多条待确认共用）。多条挂起时裸确认直接一次全部入库，和「全部整理」
        一样，不用再挑；只想入其中一条仍可回「1 确认」或「确认入库 片名」。

        - 没有待确认 → 提示没有；
        - 唯一一条 → 直接触发；
        - 多条 → 裸确认全部触发；``确认入库 片名`` 按片名匹配触发。
        """
        body = str(raw or "").strip()
        # v1.10.155：支持直接回序号：1 / 2 / 1 3（或 1、3 / 1,3），对应编号挑条目
        idxs = self._ingest_pick_indices(body)
        if idxs:
            return (self._ingest_confirm_pick(idxs[0]) if len(idxs) == 1
                    else self._ingest_confirm_pick_many(idxs))
        ack = self._ingest_ack_rest(body)
        if ack is not None:
            needle = ack
        else:
            # 「确认入库 xxx」：body 里去掉动词后的片名
            needle = body
            for verb in ("确认入库", "刮削入库", "确认刮削", "入库"):
                if body == verb:
                    needle = ""
                    break
                if body.startswith(verb):
                    needle = body[len(verb):].strip()
                    break
        # v1.10.152：「确认入库 全部 / 所有」= 全部整理
        if re.sub(r"\s+", "", needle) in ("全部", "所有", "全都",
                                           "全部整理", "全部确认", "全部入库"):
            return self._ingest_confirm_all()
        entries = self._ingest_confirm_entries(needle)
        if not entries:
            return "当前没有待确认的刮削入库。下载完成后我会发「刮削入库确认」，回「1」或「确认入库」即可。"
        if len(entries) > 1 and not needle:
            # v1.10.154：多条挂起时裸确认（是 / 确认 / 好的 / 确定 / 确认入库）直接全部入库
            return self._ingest_confirm_all()
        entry = entries[0]
        ok, msg = self._do_ingest_confirmed(entry)
        name = str(entry.get("name") or "")
        if ok:
            logger.info(f"[{self.plugin_name}] 确认入库：《{name}》已按 TMDB "
                        f"{entry.get('tmdb_id')} 触发整理刮削")
            return f"已确认《{name}》刮削入库，跑完自动进媒体库；稍等片刻。"
        return f"《{name}》刮削入库没发起成功：{msg}。可以在插件页「下载中」手动再点一次。"

    def _ingest_confirm_batch(self, entries) -> str:
        """逐条触发一批待确认条目（订阅/收资源走台账身份，自添走解析出的 TMDB 身份），
        汇总成功 / 失败条数回给用户。"""
        ok_names: list[str] = []
        fails: list[str] = []
        for e in list(entries):
            name = str(e.get("name") or "这条资源")
            try:
                ok, msg = self._do_ingest_confirmed(e)
            except Exception as exc:  # noqa: BLE001 - 单条失败不拖累其它
                logger.warning(f"[{self.plugin_name}] 批量确认单条失败："
                               f"{type(exc).__name__}: {exc}")
                ok, msg = False, f"{type(exc).__name__}: {str(exc)[:80]}"
            if ok:
                ok_names.append(name)
                logger.info(f"[{self.plugin_name}] 批量确认：《{name}》已触发刮削入库")
            else:
                fails.append(f"《{name}》：{str(msg or '')[:60]}")
        total = len(entries)
        if not fails:
            return (f"已确认全部 {total} 条刮削入库（"
                    f"{'、'.join('《' + n + '》' for n in ok_names[:5])}"
                    f"{' 等' if len(ok_names) > 5 else ''}），"
                    f"跑完自动进媒体库；稍等片刻。")
        head = f"已确认 {len(ok_names)}/{total} 条刮削入库；{len(fails)} 条没发起成功："
        return head + "；".join(fails[:5]) + ("…" if len(fails) > 5 else "")

    def _ingest_confirm_all(self) -> Optional[str]:
        """「全部整理 / 全部确认」：把当前待确认的刮削入库**一次全部触发**。

        多条确认时不用一条一条回「1」「2」；全部交给 ``_ingest_confirm_batch``。
        """
        entries = self._ingest_confirm_entries()
        if not entries:
            return ("当前没有待确认的刮削入库。下载完成后我会发「刮削入库确认」，"
                    "回「1」或「确认入库」即可。")
        return self._ingest_confirm_batch(entries)

    def _ingest_confirm_pick_many(self, indices) -> Optional[str]:
        """v1.10.155：一次按序号挑多条（如「1 3」/「1、3」/「1,3」）确认入库。"""
        entries = self._ingest_confirm_entries()
        if not entries:
            return ("当前没有待确认的刮削入库。下载完成后我会发「刮削入库确认」，"
                    "回「1」或「确认入库」即可。")
        total = len(entries)
        picked = []
        for i in indices:
            if i < 1 or i > total:
                return f"只有 {total} 条待确认刮削入库，回 1~{total} 挑第几条（如「1」或「1 3」）。"
            if entries[i - 1] not in picked:
                picked.append(entries[i - 1])
        return self._ingest_confirm_batch(picked)

    def _ingest_confirm_pick(self, idx: int) -> Optional[str]:
        """按序号挑第 ``idx`` 条（1 起）刮削入库确认；越界 / 没有待确认返回提示。"""
        entries = self._ingest_confirm_entries()
        if not entries:
            return "当前没有待确认的刮削入库。下载完成后我会发「刮削入库确认」，回「1」或「确认入库」即可。"
        if idx < 1 or idx > len(entries):
            return f"只有 {len(entries)} 条待确认刮削入库，回 1~{len(entries)} 挑第几条（如「1」或「1 3」）。"
        entry = entries[idx - 1]
        ok, msg = self._do_ingest_confirmed(entry)
        name = str(entry.get("name") or "")
        if ok:
            logger.info(f"[{self.plugin_name}] 确认入库：第{idx}条《{name}》已按 TMDB "
                        f"{entry.get('tmdb_id')} 触发整理刮削")
            return f"已确认《{name}》刮削入库，跑完自动进媒体库；稍等片刻。"
        return f"《{name}》刮削入库没发起成功：{msg}。可以在插件页「下载中」手动再点一次。"

    def _fix_since(self, hit: dict) -> str:
        """这条提交的前两天：老台账没 hash 时，按 TMDB 编号反查下载历史的起点。"""
        raw = str(hit.get("at") or "")[:19]
        try:
            from datetime import datetime, timedelta

            at = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
            return (at - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:  # noqa: BLE001
            return ""

    def _fix_too_soon(self, hit: dict) -> bool:
        """这条是不是刚重整过：重整本身要拷/链文件，太密会自己踩自己。"""
        raw = str(hit.get("fix_at") or "").strip()
        if not raw:
            return False
        try:
            from datetime import datetime

            last = datetime.strptime(raw[:19], "%Y-%m-%d %H:%M:%S")
            now = self._now_dt().replace(tzinfo=None)
            return (now - last).total_seconds() / 60 < self.FIX_GAP_MINUTES
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _hit_episode_hint(hit: dict) -> str:
        """从台账的资源名里取集号（E04），用来在同一目录下锁定那条整理记录。"""
        import re

        m = re.search(r"(?i)E(\d{1,3})", str(hit.get("title") or ""))
        try:
            return f"E{int(m.group(1)):02d}" if m else ""
        except (TypeError, ValueError):
            return ""

    def _auto_fix_transfers(self) -> int:
        """回读提交过的下载：整理失败、或整理成别的片，按订阅身份自动重整。

        身份永远用订阅自己的 TMDB 编号，不再让 MP 拿种子名猜；同一条最多
        ``FIX_MAX_TRIES`` 次，成功/放弃都会推一条通知，不刷屏。
        """
        try:
            self._reconcile_hits()
        except Exception as exc:  # noqa: BLE001 - 台账对账失败不影响整理自检
            logger.debug(f"[{self.plugin_name}] 已下载记录自动清理跳过：{type(exc).__name__}: {exc}")
        try:
            hits = self.store.hits()
            subs = {str(s.get("id") or ""): s for s in self.store.subs()}
        except Exception as exc:  # noqa: BLE001 - 台账读不到就下轮再来
            logger.debug(f"[{self.plugin_name}] 整理自检读取台账失败：{type(exc).__name__}: {exc}")
            return 0
        if not hits:
            return 0  # 订阅台账可以为空：订阅删掉后已提交的下载仍要被自检盯上
        # 写不回次数的台账（连 dedup_key / hash / path 都没有）：本次运行不再碰，
        # 否则它会每 5 分钟重整一次，永远到不了上限
        deny = self.__dict__.get("_fix_unwritable")
        if deny is None:
            deny = self.__dict__["_fix_unwritable"] = set()
        from datetime import timedelta

        try:
            cut = (self._now_dt() - timedelta(days=self.FIX_FRESH_DAYS)).strftime("%Y-%m-%d %H:%M")
        except Exception:  # noqa: BLE001
            cut = ""
        fixed = 0
        for hit in hits:
            if hit.get("status") != "submitted":
                continue
            if hit.get("fix_state") in ("ok", "fixed", "gave_up", "gone", "mismatch"):
                continue
            at = str(hit.get("at") or "")[:16]
            if cut and at and at < cut:
                continue
            # 订阅可能已经被删/归档（实测「天赋」就是这样）：身份优先用台账里
            # 自带的 TMDB ID，台账没写就由 inspect 从 DownloadHistory 反查。
            sub = subs.get(str(hit.get("sub_id") or ""))
            try:
                tid = int(hit.get("tmdb_id") or (sub or {}).get("tmdb_id") or 0)
            except (TypeError, ValueError):
                tid = 0
            h = str(hit.get("hash") or "")
            p = str(hit.get("path") or "")
            # 台账必须有一个能写回去的键：没有键就记不住「重整过几次」，
            # 那这条会被每 5 分钟重整一次没有尽头，索性不动它
            key = str(hit.get("dedup_key") or h or p or "")
            if not key or key in deny:
                continue
            name = str(hit.get("sub") or (sub or {}).get("name") or "").strip() or "订阅"
            kind = hit.get("kind") or (sub or {}).get("kind") or "series"
            info = transferfix.inspect(download_hash=h, path=p, tmdb_id=tid, kind=kind,
                                       since=self._fix_since(hit),
                                       hint=self._hit_episode_hint(hit))
            if not tid:
                try:
                    tid = int(info.get("tmdb_id") or 0)
                except (TypeError, ValueError):
                    tid = 0
            state = info.get("state")
            if state == "ok":
                if hit.get("fix_state") in ("failed", "wrong"):
                    self.store.add_log({
                        "sub": name, "sub_id": str((sub or {}).get("id") or ""),
                        "target": f"整理已修正：{info.get('title') or name}",
                        "status": "ok", "submitted": 0,
                        "message": "已按订阅的 TMDB 身份重新整理，这次入库正确",
                    })
                if not hit.get("fix_state"):
                    # 第一次就读到「对」：记一笔就不再反复查库，台账轻一点
                    self.store.update_hit(key, fix_state="ok")
                elif hit.get("fix_state") in ("failed", "wrong", "retrying"):
                    self.store.update_hit(key, fix_state="fixed", fix_at=self._now_text())
                    logger.info(f"[{self.plugin_name}] 「{name}」整理已自动修正（TMDB {tid}）")
                    self._notify("✅ 整理已自动修正｜" + name,
                                 f"订阅：{name}\n"
                                 f"《{info.get('title') or (sub or {}).get('meta_title') or name}》"
                                 f"已按订阅的 TMDB {tid} 重新整理，这次进的是对的媒体库。\n"
                                 "卡片稍后会从「下载中」变成「已完成」。")
                continue
            if state not in ("failed", "wrong"):
                continue
            # 整理认错/失败时先拿种子名和订阅片名对一遍：名字差太多（实测订阅
            # 《完美世界》，下到的却是《完美世界剧场版 九劫焚天 第二部》）就不是
            # 同一部，不能按订阅身份硬重整进库，更不能当成这集已下。
            title_raw = str(hit.get("title") or "")
            off = ""
            for cand in (name, str((sub or {}).get("meta_title") or "")):
                if not cand:
                    continue
                why = resource_mismatch(title_raw, cand, kind)
                off = why
                if not why:
                    break
            if off:
                self.store.update_hit(key, fix_state="mismatch")
                logger.warning(f"[{self.plugin_name}] 「{name}」下载的资源不是订阅的那部，不重整：{off}")
                self.store.add_log({
                    "sub": name, "sub_id": str((sub or {}).get("id") or ""),
                    "target": f"资源对不上，未重整：{(title_raw or '未知资源')[:40]}",
                    "status": "error", "submitted": 0,
                    "message": f"{off}；没有按订阅身份硬重整，这条不算已下",
                })
                self._notify("⚠️ 下载的资源不是订阅的那部｜" + name,
                             f"订阅：{name}\n"
                             f"下载到的资源是《{title_raw or '未知资源'}》。\n"
                             f"{off}。\n"
                             f"没有按订阅身份硬整理（那样会把别的片当成《{name}》入库，"
                             "还记成这一集已下）；这条已标成「资源对不上」，不再自动重整。\n"
                             "请删掉这条下载和对应文件，下一轮会重新找对的资源。")
                continue
            tries = int(hit.get("fix_tries") or 0)
            if tries >= self.FIX_MAX_TRIES:
                if hit.get("fix_state") != "gave_up":
                    self.store.update_hit(key, fix_state="gave_up")
                    logger.warning(f"[{self.plugin_name}] 「{name}」自动重整 {tries} 次仍失败，停止重试")
                    self.store.add_log({
                        "sub": name, "sub_id": str((sub or {}).get("id") or ""),
                        "target": f"自动重整未成功：{info.get('title') or name}",
                        "status": "error", "submitted": 0,
                        "message": f"已尝试 {tries} 次仍未成功，需要手动看整理记录"
                                   f"（{info.get('errmsg') or '原因未知'}）",
                    })
                    self._notify("⚠️ 自动重新整理没成功｜" + name,
                                 f"订阅：{name}\n"
                                 f"已按订阅身份自动重整 {tries} 次仍未成功"
                                 f"（最近一次：{info.get('errmsg') or info.get('title') or '原因未知'}）。\n"
                                 "请到「整理记录」看这条的失败原因，必要时手动「重新生成计划」。")
                continue
            if self._fix_too_soon(hit):
                continue        # 上一轮可能还在拷文件，等下一轮
            if fixed >= self.FIX_MAX_PER_RUN:
                # 剩下的留给下一轮（5 分钟后）：硬链很吃 IO，不在一轮里扎堆
                logger.debug(f"[{self.plugin_name}] 本轮已重整 {fixed} 条，其余下轮继续")
                break
            ok, msg = transferfix.reorganize(
                history_id=info.get("history_id"), src=str(info.get("src") or p or ""),
                tmdb_id=tid, kind=kind, season=int((sub or {}).get("season") or 0),
                download_hash=h,
                downloader=str(hit.get("downloader") or (sub or {}).get("downloader_id") or ""),
                state=state,
            )
            if not self.store.update_hit(key, fix_tries=tries + 1, fix_at=self._now_text(),
                                         fix_state="wrong" if state == "wrong" else "failed"):
                # 次数写不回去 = 上限失效，这条会被无限重整：本次运行直接拉黑
                deny.add(key)
                logger.warning(f"[{self.plugin_name}] 「{name}」重整次数写不回台账"
                               f"（key={key[:40]}），本次运行不再自动重整它")
            fixed += 1
            if state == "wrong":
                got = str(info.get("title") or "别的片")
                if info.get("media_id"):
                    got += f"（TMDB {info['media_id']}）"
                logger.warning(f"[{self.plugin_name}] 「{name}」整理认错：{got} → 按 TMDB {tid} 自动重整")
                self.store.add_log({
                    "sub": name, "sub_id": str((sub or {}).get("id") or ""),
                    "target": f"整理认错：{got}",
                    "status": "fixing", "submitted": 0,
                    "message": f"MP 认成了《{got}》，已按订阅 TMDB {tid} 自动重新整理",
                })
                if tries == 0:
                    self._notify("🔧 整理认错了，已自动重整｜" + name,
                                 f"订阅：{name}\n"
                                 f"MP 把这次下载认成了《{got}》，不是订阅的"
                                 f"《{(sub or {}).get('meta_title') or name}》。\n"
                                 f"已按订阅身份（TMDB {tid}）重新整理，不用你手动点重试。")
            else:
                logger.warning(f"[{self.plugin_name}] 「{name}」整理失败："
                               f"{info.get('errmsg') or '原因未知'} → 自动重整第 {tries + 1} 次")
                self.store.add_log({
                    "sub": name, "sub_id": str((sub or {}).get("id") or ""),
                    "target": f"整理失败：{info.get('title') or name}",
                    "status": "fixing", "submitted": 0,
                    "message": f"{info.get('errmsg') or '原因未知'}；已按订阅 TMDB {tid} 自动重整第 {tries + 1} 次",
                })
                if tries == 0:
                    self._notify("🔧 整理失败，已自动重整｜" + name,
                                 f"订阅：{name}\n"
                                 f"整理失败：{info.get('errmsg') or '原因未知'}。\n"
                                 f"已按订阅的 TMDB {tid} 自动重新整理（第 {tries + 1} 次），"
                                 "成功后会再通知你一次。")
            if not ok:
                logger.warning(f"[{self.plugin_name}] 「{name}」自动重整未发起：{msg}")
        return fixed

    def _downloader_ready(self, sub: dict) -> tuple[bool, str]:
        """补跑前先确认下载器实例在（刚开机时 qb / transmission 可能还没就绪）。

        只做不联网的检查（联网探测遇到掉线的下载器反而会卡住）：
        实例不存在就直接推后，实例在就交给下面带超时的执行去看结果。
        """
        try:
            from app.sdk.services import DownloaderHelper

            helper = DownloaderHelper()
            configs = helper.get_configs() or {}
            name = str(sub.get("downloader_id") or "")
            if not name:
                name = next((n for n, c in configs.items()
                             if bool(getattr(c, "default", False))), "") or next(iter(configs), "")
            if not name:
                return True, ""  # 一条都没配：交给提交环节报错更准确
            service = helper.get_service(name=name)
            if not service or not getattr(service, "instance", None):
                return False, f"「{name}」还没就绪"
            return True, ""
        except Exception as exc:  # noqa: BLE001 - 检查本身出错就不拦
            logger.debug(f"[{self.plugin_name}] 下载器预检跳过：{type(exc).__name__}: {exc}")
            return True, ""

    def _catch_up_run(self, sid: str, note: str = "补漏", remaining: int = 1) -> None:
        """补跑一轮；关机几天积了好几集时，一轮会把已播未下的一起下，还差再排下一轮。"""
        sub = self.store.get_sub(sid)
        if not sub or not sub.get("enabled"):
            return
        ok, why = self._downloader_ready(sub)
        if not ok:
            # 开机时下载器还没起来：别硬提交（会卡住），10 分钟后再来
            logger.info(f"[{self.plugin_name}] 补跑暂缓：{sub.get('name')} 的下载器{why}，10 分钟后再试")
            self._schedule_catchup(sid, 600, note, remaining)
            return
        before = {int(x) for x in (sub.get("delivered_eps") or [])}
        logger.info(f"[{self.plugin_name}] {note}：{sub.get('name')} 立刻补跑一轮")
        # 提交环节偶发卡死（下载器掉线、种子站没响应）时至少能留下一条记录并改期重试，
        # 不然这一轮会一直挂着，日志里永远看不到结果。
        done = threading.Event()

        def _work() -> None:
            try:
                self._run_sub(sid, reason=note)
            finally:
                done.set()

        threading.Thread(target=_work, name=f"ptsub-catchup-{sid}", daemon=True).start()
        if not done.wait(timeout=600):
            logger.warning(f"[{self.plugin_name}] 补跑超时（10 分钟没有结果）：{sub.get('name')}，"
                           f"多半是下载器或站点没响应，30 分钟后再试")
            self._schedule_catchup(sid, 1800, note, remaining)
            return
        if remaining <= 1:
            return
        after_sub = self.store.get_sub(sid) or {}
        after = {int(x) for x in (after_sub.get("delivered_eps") or [])}
        # 一轮已经能把已播未下的都提交上去；还剩下的多半是站点还没出种，间隔 2 分钟再试一轮
        if after - before and self._need_catchup(after_sub, self._now_dt()):
            self._schedule_catchup(sid, 120, note, remaining - 1)

    def _run_sub(self, sid: str, force: bool = False, reason: str = "") -> None:
        """补搜一轮：把「已播出、还没下到」的集一次都提交，没下到的等重试。

        以前只盯 next_episode()（水位 +1），同一天连播两集要分两轮才补齐，
        现在按 TMDB 播出表把已播未下的一起给出来，一轮全下。

        force=True 表示手动「立即执行」：即使订阅处于停用状态也照样跑一轮。
        reason 非空表示这轮是「开机补偿 / 补漏」触发的，日志里会标出来。
        """
        sub = self.store.get_sub(sid)
        if not sub or (not sub.get("enabled") and not force):
            return
        # 已完结归档：不再追更守候，但区间里还有真实缺口时仍按低频补齐。
        # 「看完删了别自己下回来」不受影响：delivered_eps 只增不减，删过的集不算缺口。
        if sub.get("archived") and not self._gap_eps(sub):
            return
        domains = sub.get("site_ids") or []
        keyword = search_keyword(sub)
        is_movie = (sub.get("kind") or "series") == "movie"
        # 补搜前先对齐媒体库 + 转移历史：真正「下到过」的集直接算已下，只增不减。
        # 关键是两条来源：
        #   ① 媒体库当前存量（library_eps）——现在还在库里的；
        #   ② 下载/转移历史（transferred_eps）——下到过、后来看完删掉的也在里面。
        # 只查媒体库是不够的：用户删掉的集不在库里，但转移历史记得住，
        # 否则「看完删了的集」会被当成缺失反复重下（用户反馈过的严重问题）。
        if sub.get("tmdb_id"):
            try:
                self._sync_library(sub)
                sub = self.store.get_sub(sid) or sub
                # v1.10.92：播出状态按订阅区间重算——老缓存（按整季算）或已过期的
                # 先对齐，完结规格变通才不会误开/误关（只认「我订阅的这几集播完没有」）
                if not is_movie and self._air_stale(sub):
                    sub = self._refresh_schedule_cache(sub)
            except Exception as exc:  # noqa: BLE001 - 媒体库/历史读不到不影响补搜
                logger.debug(f"[{self.plugin_name}] 补搜前读媒体库/转移历史失败：{type(exc).__name__}: {exc}")
        # 已播完（含已归档）的订阅：缺口直接按「区间里从没下过的集」算，
        # 不看节目表逐集等——完结了还有没下完的，能补的集这轮一次全选提交。
        season_done = self._season_finished(sub, reason)
        gap_eps = (self._gap_eps(sub)
                   if (not is_movie and (sub.get("archived") or season_done)) else [])
        # 填了集数区间就按集补（追更场景）；没填就一次把命中的都收下来（补老剧）
        one_by_one = (not is_movie) and (
            bool(sub.get("ep_start") or sub.get("ep_end")) or bool(gap_eps))
        # 同一天连播两集（或关机几天积了几集）不能只盯水位 +1，否则一轮只下一集、
        # 剩下的靠 2 分钟接力一轮一轮排队。这里先把「节目表确认播过、台账还没下」的集
        # 一次拿全，一轮全提交；节目表查不到时退回单集水位，行为和以前一致。
        targets: List[int] = self._pending_episodes(sub, self._now_dt()) if one_by_one else []
        pending_eps = list(targets)  # 节目表确认「已播未下」的集；空 = 还没到更新日
        if gap_eps:
            # 完结补缺：区间里没下过的集全部排进这一轮，站内已出的种一次全提交
            # （以前每轮最多只补 6 集、还要等 30 分钟一轮，16 集要拖一个多小时）。
            targets = gap_eps[:self.GAP_MAX_PER_RUN]
            one_by_one = True
        elif one_by_one and not targets:
            nxt = next_episode(sub)
            if nxt is not None:
                targets = [nxt]
        # 在途集：已提交、还没入库、但下载器里任务还在的集——不算已下，但也不能
        # 当缺集再挑另一条种重复提交。下载器查不了 / 认不出在途 → 照旧按缺集补。
        inflight: set[int] = set()
        inflight_skipped: List[int] = []
        if not is_movie and targets:
            try:
                inflight = self._inflight_eps(sub)
            except Exception as exc:  # noqa: BLE001 - 判不出在途就按平常补，别卡住
                logger.debug(f"[{self.plugin_name}] 在途集判断跳过：{type(exc).__name__}: {exc}")
                inflight = set()
            if inflight:
                inflight_skipped = [ep for ep in targets if ep in inflight]
                if inflight_skipped:
                    targets = [ep for ep in targets if ep not in inflight]
                    pending_eps = [ep for ep in pending_eps if ep not in inflight]
        shown_targets = targets or inflight_skipped
        target = shown_targets[0] if shown_targets else None
        target_text = _ep_seq_text(shown_targets) if shown_targets else ""
        entry: dict[str, Any] = {
            "sub_id": sid, "sub": sub.get("name"), "sites": len(domains), "keyword": keyword,
            # 非计划时间触发的补跑，日志里标一下，方便核对「昨晚漏的今天补上了」
            "note": reason,
            "target": ("电影" if is_movie else
                       (f"第 {target_text} 集" if shown_targets
                        else ("全部未下集" if not one_by_one else "已补齐"))),
            "found": 0, "submitted": 0, "status": "ok", "message": "",
            # 手动「立即执行」标记：没下到时也要回一条通知，不能只写运行记录
            "force": bool(force),
            # 完结变通总开关（旧名 auto_fill 兼容老数据）：默认开，运行记录里留痕
            "season_switch": bool(sub.get("season_switch", sub.get("auto_fill", True))),
            "auto_fill": bool(sub.get("season_switch", sub.get("auto_fill", True))),
            "season_done": self._season_finished(sub, reason),
            # 明细：站点 / 分辨率 / 集数 / 每条资源，运行记录里直接展示
            "site": "", "resolution": "", "episode": "", "items": [],
        }
        if inflight_skipped and not targets:
            # 要补的集全都在下载器里下着（任务还在、还没入库）：先不重复搜/下
            entry.update(
                status="inflight",
                message=(f"第 {_ep_seq_text(inflight_skipped)} 集已提交，任务还在下载器 / 待入库，"
                         "先不重复下（入库后算已下载；任务删了下一轮自动补）"))
            self._finish(sub, entry)
            return
        if inflight_skipped:
            entry["inflight_eps"] = sorted(set(inflight_skipped))
        # 更新日门控：追更中的订阅只在 TMDB 更新日（有新集已播）才去站点找，
        # 没到更新日直接跳过——不搜站点、不推通知，只留一条记录说明下次哪天播。
        if (not force and not gap_eps and one_by_one
                and not pending_eps):
            skip_note = self._no_new_episode_note(sub, self._now_dt())
            if skip_note:
                entry.update(status="skip", message=skip_note)
                self._finish(sub, entry)
                return
        if not domains:
            entry.update(status="skipped", message="未勾选站点")
            self._finish(sub, entry)
            return
        # 电影就一集：下过一轮就不再重复搜。
        #   · 已入库 → 直接归档进「已完结」，之后连计划任务都不会再跑；
        #   · 已提交还在下载 / 等整理 → 也跳过，别把同一部电影下第二遍。
        # 想换版本时用顶部「找资源」手动挑一条，比让计划任务盲搜更准。
        if is_movie:
            if sub.get("lib_in"):
                self._retry_state.pop(sid, None)
                self._cancel_retry(sid)
                archived = self._maybe_archive(self.store.get_sub(sid) or sub)
                entry.update(status="skipped",
                             message=("媒体库里已经有这部电影，已移入「已完结」，不会再下第二次"
                                      if archived else
                                      "媒体库里已经有这部电影，不再重复下载（想换版本用「找资源」手动挑一条）"))
                self._finish(sub, entry)
                return
            if self._dl_state(self.store.get_sub(sid) or sub) == "downloading":
                self._retry_state.pop(sid, None)
                self._cancel_retry(sid)
                entry.update(status="skipped",
                             message="上一轮已经提交，正在下载 / 等待入库，电影只下一轮，不重复再搜")
                self._finish(sub, entry)
                return
        if one_by_one and not targets:
            self._retry_state.pop(sid, None)
            self._cancel_retry(sid)
            entry.update(status="skipped", message="订阅集数已全部下完，无需补搜")
            self._finish(sub, entry)
            # 区间下完、TMDB 也播完了：顺手挪进「已完结」，之后不再调度
            self._maybe_archive(self.store.get_sub(sid) or sub)
            return
        try:
            # v1.10.89：订阅补搜放宽搜索上限（主搜索 ≥120、站点直搜 ≥300），
            # 多版本剧集（1080p / 4K HDR / 4K DV…）几百条时，目标集常被条数上限
            # 挤到后面，用户反馈「主要站点明明有资源却没发现」。加大上限把缺的集
            # 捞回来；_targets_in_truncated_tail 仍会在目标集被截断时再补到 800。
            result = self.bridge.search(domains, keyword, max(self._max_results, 120))
            # 订阅补搜也要看站点「浏览」里能收到的资源：v1.10.71 只给找资源
            # 预览加了直搜，定时补搜仍只走 search_by_title，结果就是站点有资源
            # 却记「搜到 50 条都不符合当前规则」继续等待。合并后关键词 / 季 /
            # 集数 / 规则 / 去重照常严格，只是把上游漏掉的候选补回来，规格变通
            # 与跨站点救助也能算到它们。电影已经在前面单独跳过，追更不受影响。
            if not is_movie:
                self._merge_site_browse(result, domains, keyword,
                                        max(self._max_results, 300))
                # 站内明明有资源却总是不下：浏览直搜默认只取前 120 条，多版本剧集
                # （1080p / 4K HDR / 4K DV…）会把更早的集挤到上限之后。目标里有比
                # 「结果里最新集」更早的缺集时，把上限拉大再翻一遍，把缺的集捞回来。
                if (one_by_one and targets
                        and self._targets_in_truncated_tail(result["items"], sub, targets)):
                    self._merge_site_browse(result, domains, keyword,
                                            max(self._max_results, 800))
            # 优先 1、替代 2：主规则 0 命中时依次用替代规则再筛一遍。
            # 规格仍是硬要求——替代规则必须用户自己配（例如主 1080p / 替代 4K），
            # 插件绝不擅自放宽。这样「老是在等待」时记录里能看出卡在哪一层。
            season_switch = bool(entry["season_switch"])
            season_done = bool(entry["season_done"])
            chain = rule_chain(sub)
            if not season_switch or not season_done:
                # 关掉开关、或还在追更（新剧不变）：严格按主规则，
                # 连老订阅里存过的替代规则层也不降级
                chain = chain[:1]
            hit_keys = self.store.hit_keys()
            passed: list[dict] = []
            rejected: list[dict] = []
            main_rejected: list[dict] = []
            used_label, used_rules = "主规则", chain[0][1]
            layer_notes: list[str] = []
            fill_rows: list[dict] = []
            done_eps = {int(x) for x in (sub.get("delivered_eps") or [])}
            # 整季包优先只在「库里还没有单集」时生效；已有单集就只补缺集，不重下整季包
            allow_pack = (not is_movie) and self._allow_pack(sub)

            def _drop_inflight(rows: list[dict]) -> list[dict]:
                """盖到在途集的候选（单集或整季包）这轮不提交，免得同一集下两遍。"""
                if not inflight:
                    return rows
                return [x for x in rows if not (row_episodes(x) & inflight)]

            for label, rs in chain:
                p, r = filter_candidates(sub, result["items"], hit_keys,
                                         target_ep=(targets or None), rules_override=rs,
                                         allow_pack=allow_pack)
                # 补老剧（没填集数区间）也要跳过台账里下过的集：
                # 否则把 1-10 删了腾空间，下一轮又会把 1-10 重新下回来
                if not one_by_one and not is_movie and done_eps:
                    p = [x for x in p
                         if not (x.get("episode") and int(x["episode"]) in done_eps)]
                p = _drop_inflight(p)
                if label == "主规则":
                    main_rejected = r
                if p:
                    # 规则 1（第一个命中的层）是主批次，规格严格按它来；
                    # 后面命中的层只留作「剩 1、2 集」时的同组补齐池，不参与主批次排序。
                    if not fill_rows:
                        passed, rejected, used_label, used_rules = p, r, label, rs
                    fill_rows.extend(p)
                else:
                    layer_notes.append(f"{label}（{rs.summary()}）0 命中")
            passed = _drop_inflight(passed)
            fill_rows = _drop_inflight(fill_rows)
            entry["rules_used"] = used_label
            entry["rules_summary"] = used_rules.summary()
            # 只提交严格符合规则的资源。曾经为了「点了立即执行必须下到点东西」
            # 在 0 命中时放宽到「片名对、只是规格不符」，结果用户规则写的是
            # 1080p·H.265，实际给他下了 4K —— 规格是硬要求，宁可不下载也不能下错版本。
            # 0 命中时把站点有什么、为什么被挡写清楚，让人自己决定要不要改规则。
            passed = sort_candidates(passed, self.store.prefs())
            # ---- 全季完结变通：主规则规格的种子不全，就切到集数全的规格 ----
            # 只在这一季完结 + 开关打开时做；新剧追更完全不进这段，严格按规则下。
            all_rows: list[dict] = []
            spec_switch: dict | None = None
            if season_switch and season_done and not is_movie and targets:
                # 用空规则（不限规格）把站点结果再筛一遍：关键词/季/集数仍校验，
                # 整季包照常识别，于是 1080p / 4K 各齐不齐一眼就能算出来。
                all_rows, _ = filter_candidates(
                    sub, result["items"], hit_keys, rules_override={},
                    target_ep=targets, allow_pack=allow_pack)
                all_rows = _drop_inflight(all_rows)
                rule_res = [str(x).lower() for x in (chain[0][1].resolutions or [])]
                main_spec = ("4k" if "4k" in rule_res else
                             ("1080p" if "1080p" in rule_res else ""))
                spec_switch = spec_switch_plan(all_rows, passed, targets, main_spec=main_spec)
                if spec_switch:
                    passed = sort_candidates(spec_switch["rows"], self.store.prefs())
                    entry["spec_switch"] = spec_switch["text"]
                    entry["spec_switch_spec"] = spec_switch["spec"]
            # ---- 完结 + 多站点救助：主规则连同规格变通都 0 命中时 ----
            # v1.10.68 把跨站点补齐放在「if not passed: return」之后，主站点确实
            # 没符合规则的种时直接 return，跨站点补齐永远走不到——用户新增了站点
            # 却还是苦苦等待就是栽在这里。补在 return 之前：只要别的订阅站点有
            # 同一部剧的 1080p / 4K 资源，就先下下来，不用一直等主规格。
            # 规格顺序：历史已下规格 → 订阅规则规格 → 4K / 1080p 兜底。
            # 追更 / 单站点 / 关开关 / 电影一律不进这段，严格按订阅规则下载。
            if (season_switch and season_done and targets and not is_movie
                    and len(domains) > 1 and not passed):
                rule_res = [str(x).lower() for x in (chain[0][1].resolutions or [])]
                sub_spec = ("4k" if "4k" in rule_res else
                            ("1080p" if "1080p" in rule_res else ""))
                _, _, pref_spec = self._last_pick_hint(self.store.hits(), sid)
                rescue_rows, rescue_text = cross_site_rescue(
                    all_rows, targets, specs=(pref_spec, sub_spec, "4k", "1080p"))
                rescue_rows = _drop_inflight(rescue_rows)
                if rescue_rows:
                    passed = sort_candidates(rescue_rows, self.store.prefs())
                    entry["cross_site_fill"] = rescue_text
            entry["found"] = len(passed)
            # 先过滤一遍各规格齐不齐全：1080p 差几集、4K 差几集，写进运行记录，
            # 选种器也按这张表挑「同一种规格」先下，避免 1080p / 4K 混着下刮削成两条。
            spec_text = spec_readiness_text(passed, targets) if (targets and not is_movie) else ""
            entry["spec_readiness"] = spec_text
            entry["pack_first"] = bool(allow_pack)
            if not passed:
                if force:
                    # 立即执行不进入守候窗口：用户点一次就跑一次，别的订阅照常按计划走。
                    # 以前这里会排 10 分钟重试、占 120 分钟窗口，看起来像「被别的任务占用」。
                    self._retry_state.pop(sid, None)
                    self._cancel_retry(sid)
                    wait = "本次为立即执行，不进入守候；要再试请再点一次「立即执行」"
                else:
                    wait = self._schedule_retry(sid, sub)
                level = self.bridge.auth_level()
                auth_note = ("（MP 用户认证临时未通过，站点功能被禁用，会自动重试）"
                             if 0 <= level < 2 else "")
                # 把「站点到底搜到了哪几集」写进记录：用户说「明明有第 2 集却没下」时，
                # 一眼能分清是站点没种、还是集号/规则/去重把它挡掉了。
                seen = sorted({ep for ep in (
                    parse_episode(str(it.get("title") or it.get("display_title") or ""))
                    for it in (result.get("items") or [])) if ep})
                seen_note = ""
                if seen:
                    head = "、".join(str(e) for e in seen[:12]) + ("…" if len(seen) > 12 else "")
                    want = f"第 {target_text} 集" if targets else "目标集"
                    # 只把「真的出现在搜到的结果里」的目标集说成被规则/去重挡掉；
                    # 目标集压根没搜到时别乱说，免得和「站点搜到 12 集以后」自相矛盾。
                    hit = sorted({int(x) for x in (targets or []) if int(x) in seen})
                    if hit:
                        hit_text = ("、".join(str(e) for e in hit[:12])
                                    + ("…" if len(hit) > 12 else ""))
                        seen_note = (f"；站点搜到第 {hit_text} 集但被规则/去重挡掉了"
                                     f"（本次共搜到第 {head} 集）")
                    else:
                        seen_note = f"；站点只搜到第 {head} 集，没有{want}"
                # 搜到资源却被规则挡掉：写清「几条、什么规格」，别让用户以为站点没资源。
                # 用户实测「空枪」时站点有 4 条，记录却只写「电影还没更新」，看不出原因。
                total = len(result.get("items") or [])
                if total:
                    # 截断必须保住集号：以前硬切 28 字，把
                    # "Renegade Immortal S01 2023 172" 切成 "…2023 1"、
                    # "A Good Day to Ascend S01E2026" 切成 "…S01E202"，
                    # 记录里就成了「第 1 集 / 第 202 集 关键词/集数不符」——
                    # 用户看到的标题和实际种子对不上，自然觉得逻辑有问题。
                    brief = "；".join(
                        f"{short_title(r.get('title'))}（{r.get('reason') or '不符'}）"
                        for r in (main_rejected or rejected)[:3])
                    seen_note += f"；站点搜到 {total} 条，都不符合当前规则：{brief}"
                    entry["items"] = [
                        {"title": r.get("title"), "reason": r.get("reason"),
                         "resolution": resolution_of(r.get("attrs"))}
                        for r in (main_rejected or rejected)[:5]
                    ]
                # 「为什么老是在等待」：把规则链每一层的结果和站点实际规格写清楚，
                # 并给一句明确的替代建议（例如站点只有 4K、主规则限 1080p）。
                advice = fallback_advice(main_rejected, used_rules if used_label == "主规则" else chain[0][1])
                entry["fallback_advice"] = advice
                entry["fallback_layers"] = layer_notes
                entry["fallback_count"] = len(chain) - 1
                if layer_notes:
                    seen_note += "；规则链：" + "、".join(layer_notes)
                if advice:
                    seen_note += f"；{advice}"
                    if not season_switch:
                        seen_note += "；完结变通已关闭，严格按主规则等待"
                    elif not season_done:
                        seen_note += "；订阅的集数还没全部播完，严格按主规则等待（全部播完才做规格变通）"
                    elif len(chain) > 1:
                        seen_note += "；已配置替代规则但仍无匹配"
                    else:
                        seen_note += "；完结变通已开启但仍无匹配，继续等待"
                # v1.10.95：分辨率×编码错位（如 1080p 全 H.264、H.265 全 4K）导致主规则
                # 永远无命中时，自动把编码换成目标分辨率下站点实际有的那种，保留分辨率
                # 优先（用户反馈：下次再出现这种错位，发消息通知 + 自动调换默认 1080p 为主）。
                # 只对「主规则」生效，且同一对 (from,to) 只自动换一次，不重复打扰。
                swap = None
                if used_label == "主规则":
                    try:
                        swap = codec_swap_advice(main_rejected, chain[0][1])
                    except Exception:
                        swap = None
                if swap:
                    done = list(sub.get("codec_auto_done") or [])
                    key = f"{swap['from']}->{swap['to']}"
                    if key not in done:
                        new_rules = dict(sub.get("rules") or {})
                        new_rules["codecs"] = [swap["to"]]
                        new_rules["resolutions"] = [
                            str(x).lower() for x in (chain[0][1].resolutions or [])]
                        self.store.set_sub_fields(
                            sid, rules=new_rules,
                            codec_auto_done=sorted([*done, key]))
                        swap_note = (f"；已自动将编码 {swap['from'].upper()} 调为 "
                                     f"{swap['label']}（保留 "
                                     f"{'/'.join(str(x) for x in new_rules['resolutions'])} 优先，"
                                     f"因为目标分辨率下只有 {swap['label']}），下一轮按新规则补搜")
                        seen_note += swap_note
                        entry["codec_auto_swapped"] = swap_note.strip("；")
                        # 手动「立即执行」0 命中后自动换了规则：马上再排一轮，让新规则
                        # 尽快生效下到，不用用户再点一次；后台守候轮次照常按新规则跑。
                        if force and self._scheduler:
                            self._schedule_retry(sid, sub)
                        # 本轮没下到种子：只记运行记录，不单发通知（下到种子时结果通知会带上）
                # 搜索本身失败/超时（站点认证挂起、MP 搜索链抛错）必须写进记录：
                # 以前 errors 被丢掉，日志只剩「还没更新」，分不清是站点没种还是压根没搜成。
                errs = [str((e or {}).get("message") or "").strip()
                        for e in (result.get("errors") or []) if (e or {}).get("message")]
                if errs:
                    seen_note += "；搜索异常：" + "；".join(dict.fromkeys(errs))[:220]
                # 没下到时也要说清各规格齐不齐全：是 1080p 差 2 集、还是 4K 全齐但被规则挡了
                if spec_text:
                    seen_note += f"；{spec_text}"
                # 整季包 / 分季打包被挡时把原因说清：是补不足（只差一两集，
                # 交给单集更划算），还是用户关掉了「优先整季包」。
                if not allow_pack and (done_eps or (sub.get("library_eps") or [])):
                    seen_note += "；「优先整季包」已关闭，本轮只按单集补缺"
                blocked_pack = [r for r in (main_rejected or rejected)
                                if r.get("pack") and r.get("reason")]
                if blocked_pack and allow_pack:
                    why = str(blocked_pack[0].get("reason") or "")
                    if "交给单集" in why:
                        seen_note += (f"；站点有 {len(blocked_pack)} 个整季包，"
                                      f"但每个只能补 {PACK_GAP_MIN} 集以内，"
                                      f"按单集补齐更省（不重下已入库的集）")
                    elif "不含待补集" in why:
                        seen_note += f"；站点有 {len(blocked_pack)} 个整季包，但都不含当前待补集"
                    elif "体积" in why:
                        seen_note += (f"；站点有 {len(blocked_pack)} 个整季包，"
                                      f"但体积和集数对不上（像电影/单集），没下")
                # v1.10.95：手动「立即执行」也把「下一集哪天播」写进记录。以前 force
                # 绕过了更新日门控，立即执行 0 命中只写「还没更新」，看不出下一集何时播；
                # 现在补一句「第 289 集 2026-12-31 才播」，和自动守候的「未到更新日」口径一致，
                # 用户一看就知道哪天去站点等。仅当目标集确实还没播时才写。
                if force and not is_movie:
                    try:
                        air_note = self._no_new_episode_note(sub, self._now_dt())
                    except Exception:
                        air_note = ""
                    if air_note:
                        seen_note += f"；{air_note}"
                entry.update(status="waiting", site=self._site_names(domains),
                             message=f"{entry['target']}还没更新{auth_note}{seen_note}；{wait}")
                # 已播完却还缺集：挂上「完结补缺」低频任务，站内一出种下一轮自动补，
                # 不用等第二天的计划时间。
                if not is_movie and targets and self._season_finished(sub, reason):
                    self._add_gap_job(sub)
                self._finish(sub, entry)
                # 没下到种子只写运行记录，不推「等待原因」刷屏；等真下载时随结果通知告知。
                return
            # 一轮挑选：免费/官种优先 → 收敛到单站点 → 发布组尽量统一。
            # 只排序不筛，规格已在 filter_candidates 里硬筛过，不会下错版本；
            # 上次实际下到的站点/发布组作为延续基准，跨轮格式也保持一致。
            pref_site, pref_group, pref_spec = self._last_pick_hint(self.store.hits(), sid)
            picks = pick_for_episodes(
                passed, targets or [],
                prefs=self.store.prefs(), prefer_site=pref_site, prefer_group=pref_group,
                prefer_spec=pref_spec, prefer_pack=allow_pack,
                limit=(max(1, len(targets)) if one_by_one else (1 if is_movie else 5)),
            )
            if not picks:
                # 兜底也不许把「已有单集」时本该跳过的整季包再捡回来
                spare = [r for r in passed if allow_pack or not r.get("pack")]
                picks = spare[:1]
            # 主批次下完只剩 ≤3 集：从上面那份「不限规格」的站点数据里，
            # 按同一发布组用 1080p / 4K 把零头补齐（完结变通的第二段）。
            # 追更时 all_rows 为空、这段不介入，严格按主规则下载。
            pick_groups = [candidate_group(r) for r in picks if candidate_group(r)]
            pick_sites = [str(r.get("domain") or r.get("site") or "").strip().lower()
                          for r in picks]
            group_hint = (max(set(pick_groups), key=pick_groups.count)
                          if pick_groups else pref_group)
            site_hint = (max(set(pick_sites), key=pick_sites.count)
                         if pick_sites else pref_site)
            # 老订阅里配过的替代规则层也并进来，兼容旧数据；开关关掉 / 追更时都不碰
            fill_on = bool(season_switch and season_done and targets
                           and not is_movie and group_hint)
            fill_picks = (pick_gap_fill(picks, targets or [],
                                        fill_rows=(all_rows + fill_rows),
                                        prefer_site=site_hint, prefer_group=group_hint)
                          if fill_on else [])
            if fill_picks:
                picks = picks + fill_picks
                entry["gap_fill"] = gap_fill_text(fill_picks, targets)
            # ---- 完结跨站点补齐：主站点实在没种，去别的站点按「已下规格」补 ----
            # 默认仍收敛到同一站点、同一发布组；只有主站点确实没有缺口集的同规格
            # 资源时，才按已下载规格（4K→4K、1080p→1080p）跨站点补齐，不苦等。
            # 追更 / 未完结 / 单站点 / 电影都不进这段，严格按主规则下载。
            cross_text = ""
            main_spec = downloaded_spec(picks)
            cross_on = bool(season_switch and season_done and targets
                            and not is_movie and len(domains) > 1)
            if cross_on and main_spec:
                cross_picks, cross_text = pick_cross_site_fill(
                    picks, targets or [], fill_rows=(all_rows + fill_rows),
                    prefer_site=site_hint, fill_spec=main_spec)
                if cross_picks:
                    picks = picks + cross_picks
                    entry["cross_site_fill"] = cross_text
            # 把订阅认准的 TMDB 身份随下载一起交给 MP：以前直连下载器只写
            # save_path/tag，下载历史是空的，整理时只能靠 `Gift 2026` 这种
            # 英文种子名重认，结果把《天赋》硬链成另一部《礼物 (2026)》。
            eps_by_key: dict[str, list[int]] = {}
            wanted_set = {int(x) for x in targets}
            for pick in picks:
                # 整季包一条盖住多集：下载历史里要把覆盖的集都记上，
                # 否则整理/回读只认得一条，台账也只写 1 集，后面会把其它集重下。
                covered = sorted(row_episodes(pick) & wanted_set) if wanted_set else []
                if covered and pick.get("key"):
                    eps_by_key.setdefault(str(pick["key"]), []).extend(covered)
            media = {
                "tmdb_id": sub.get("tmdb_id"),
                "meta_title": sub.get("meta_title") or sub.get("name"),
                "name": sub.get("name"),
                "year": sub.get("year"),
                "kind": sub.get("kind") or "series",
                "season": sub.get("season"),
                "poster_path": sub.get("poster_path"),
            }
            submit = self.bridge.submit(
                result["token"], [p["key"] for p in picks],
                sub.get("downloader_id") or "", sub.get("qb_category") or "",
                sub.get("save_path") or "",
                media=media, episodes_by_key=eps_by_key,
            )
            ok_map = {r["key"]: r for r in submit.get("results", []) if r.get("ok")}
            done_eps: list[int] = []
            titles: list[str] = []
            details: list[dict] = []
            pubdates: list[str] = []  # 本轮下到的种子发布时间，用来校准下一次的下载时间
            for pick in picks:
                row = ok_map.get(pick["key"])
                if not row:
                    continue
                res = resolution_of(pick.get("attrs"))
                site = pick.get("site") or pick.get("domain") or ""
                title = pick.get("display_title") or pick.get("title") or ""
                hit_row = {
                    "sub_id": sid, "sub": sub.get("name"),
                    "dedup_key": pick.get("key", ""),
                    "title": title,
                    "save_path": sub.get("save_path") or "",
                    "downloader": submit.get("downloader"),
                    "hash": row.get("hash", ""),
                    # 源目录：整理自检按它找整理记录（认错片时凭它重新整理）
                    "path": row.get("path", ""),
                    # 身份随台账走：订阅后来被删了，自检仍能按这个 TMDB ID 判认错
                    "tmdb_id": sub.get("tmdb_id") or 0,
                    "kind": sub.get("kind") or "series",
                    "season": sub.get("season"),
                    "status": "submitted",
                    # 站点 / 分辨率 / 集数 / 编码 / 字幕 / 大小 / 发布时间等
                    **_hit_extra(pick),
                }
                self.store.add_hit(hit_row)
                try:
                    # v1.10.153：订阅模块提交 → 记来源账本（待入库来源分类兜底）
                    self._record_origin(hit_row, "订阅")
                except Exception as exc:  # noqa: BLE001 - 记账失败不影响提交
                    logger.debug(f"[{self.plugin_name}] 来源账本记录失败："
                                 f"{type(exc).__name__}: {exc}")
                # 记住这个站这次下的资源类型（编码/分辨率/字幕）：下次同站同集多版本时优先它
                self.store.remember_pref(pick.get("domain") or site, pick.get("attrs"), title)
                covered = row_episodes(pick)
                if wanted_set:
                    done_eps.extend(sorted(covered & wanted_set))
                elif pick.get("episode") is not None:
                    done_eps.append(int(pick["episode"]))
                titles.append(title)
                pub = str(pick.get("pubdate") or "").strip()
                # 整季包的发布时间是打包时间，不是「这集几点更新」，不参与校准
                if pub and not pick.get("pack"):
                    pubdates.append(pub)
                details.append({"title": title, "site": site, "resolution": res,
                                "episode": pick.get("episode"),
                                "episodes": pick.get("episodes") or [],
                                "pack": bool(pick.get("pack")),
                                "size_gb": pick.get("size_gb"), "pubdate": pub,
                                "seeders": pick.get("seeders"), "peers": pick.get("peers")})
            done_eps = sorted(set(done_eps))
            # 资源行按集号升序排（整季包按覆盖的最小集算），1、2、3… 一眼看清
            details.sort(key=_notify_item_key)
            entry["submitted"] = len(titles)
            entry["items"] = details
            entry["site"] = "、".join(dict.fromkeys(d["site"] for d in details if d["site"]))
            entry["resolution"] = " / ".join(dict.fromkeys(d["resolution"] for d in details if d["resolution"]))
            entry["episode"] = ("第 " + _ep_seq_text(done_eps) + " 集"
                                if done_eps else ("电影" if is_movie else ""))
            if done_eps:
                self.store.mark_delivered(sid, done_eps)
            if titles:
                self._retry_state.pop(sid, None)
                self._cancel_retry(sid)
                cur = self.store.get_sub(sid) or sub
                # 按这次下到的种子发布时间，自动校准下一次的下载时间点。
                # 例：19:00 去下、种子 18:00 就发了 → 下次提前到 18:00 守候；
                # 再下到 18:30 发的 → 顺延到 18:30。只动这一条订阅，不动别的。
                # 电影没有「下一集」，下完这一条就结束了，校准时间毫无意义，直接跳过。
                new_time = ("" if is_movie else
                            pick_calibrated_time(
                                pubdates, cur.get("schedule_mode") or "",
                                cur.get("schedule_time") or "", now=self._now_dt()))
                if new_time:
                    old_time = str(cur.get("schedule_time") or "")
                    self.store.set_sub_fields(sid, schedule_time=new_time)
                    cur = self.store.get_sub(sid) or cur
                    self._reschedule_sub_job(sid)
                    entry["time_calibrated"] = f"{old_time} → {new_time}"
                # 这一轮下完后再看还剩哪些没下到：已播完的按区间缺口算（不依赖节目表），
                # 追更中的按「已播未下」算。剩下的多半是站点还没出种，稍后自动再补。
                if one_by_one and not is_movie and (
                        cur.get("archived") or self._season_finished(cur, reason)):
                    left = self._gap_eps(cur)
                else:
                    left = self._pending_episodes(cur, self._now_dt()) if one_by_one else []
                nxt = next_episode(cur) if not is_movie else None
                # 已播完却还有缺集：补缺任务一直在，站内一出种 15 分钟内自动补上，
                # 不用再等第二天的计划时间。
                if left and not is_movie and (
                        cur.get("archived") or self._season_finished(cur, reason)):
                    self._add_gap_job(cur)
                # 补跑触发的那一轮（reason 非空）自带接力，这里不重复排，避免两个 job 抢同一集。
                chained = False
                if one_by_one and left and not reason and not force:
                    chained = self._schedule_catchup(sid, 120, "追更接续", min(3, len(left)))
                left_eps = _ep_numbers(left)
                entry["done_eps"] = done_eps
                entry["left_eps"] = left_eps
                head = f"已提交 {len(titles)} 条"
                if done_eps:
                    head += f"（共 {len(done_eps)} 集：第 {_ep_seq_text(done_eps)} 集）"
                if chained and left_eps:
                    tail = (f"；还差第 {_ep_seq_text(left_eps)} 集"
                            f"（{len(left_eps)} 集），2 分钟后自动补")
                elif left_eps:
                    tail = (f"；还差第 {_ep_seq_text(left_eps)} 集"
                            f"（{len(left_eps)} 集），下一轮自动补")
                elif is_movie:
                    # 电影只有这一轮：没有「下一集」，也没有「下次检查」。
                    # 提交完就等下载 + 入库，入库后由 _check_movie_import 自动归档。
                    tail = "；电影只下这一轮，入库后自动进「已完结」"
                else:
                    tail = (f"；下一集等第 {nxt} 集" if nxt
                            else ("；区间内已补齐" if one_by_one else ""))
                # v1.10.86：结果通知精简。以前这里拼「：种子名截断 + 规格齐全度」，
                # 通知里资源行已经写了完整种子名与规格，结果行再重复一遍全是废话。
                # 现在只留「已提交 N 条 + 剩余状态」，种子名/规格信息看上面的资源行。
                entry["message"] = (f"{head}" + tail
                                    + (f"；{entry['spec_switch']}" if entry.get("spec_switch") else "")
                                    + (f"；{entry['cross_site_fill']}" if entry.get("cross_site_fill")
                                       else (f"；{entry['gap_fill']}" if entry.get("gap_fill") else "")))
                if is_movie:
                    self._schedule_movie_check(sid)
            else:
                msg = (submit.get("results") or [{}])[0].get("message") or "下载器未接受"
                wait = self._schedule_retry(sid, sub)
                entry.update(status="waiting", message=f"提交失败：{msg}；{wait}")
        except Exception as exc:
            entry.update(status="error", message=f"{type(exc).__name__}: {str(exc)[:160]}")
            logger.error(f"[{self.plugin_name}] 补搜 {sub.get('name')} 失败：{entry['message']}")
        self._finish(sub, entry)

    # ------------------------------------------------------- 记录 + 通知
    def _finish(self, sub: dict, entry: dict) -> None:
        """落一条运行记录，需要的话顺手推一条 MP 通知。"""
        if entry.get("note") and entry.get("message"):
            entry["message"] = f"【{entry['note']}】{entry['message']}"
        self.store.add_log(entry)
        try:
            self._notify_result(sub, entry)
            if entry.get("spec_switch") and entry.get("submitted"):
                self._notify_spec_switch(sub, entry)
        except Exception as exc:  # 通知失败绝不影响补搜本身
            logger.warning(f"[{self.plugin_name}] 通知发送失败：{type(exc).__name__}: {exc}")

    def _site_names(self, site_ids: list) -> str:
        """站点 id / 域名 → MP 里的站点中文名，日志和通知里看着更直观。"""
        if not site_ids:
            return ""
        try:
            sites = self.bridge.list_sites()
            by_sid = {int(s.get("sid") or 0): s.get("name") for s in sites}
            by_domain = {s.get("domain"): s.get("name") for s in sites}
        except Exception:
            by_sid, by_domain = {}, {}
        names = []
        for x in site_ids:
            if isinstance(x, int):
                names.append(str(by_sid.get(x) or x))
            else:
                names.append(str(by_domain.get(x) or x))
        head = "、".join(names[:3])
        return head + (f" 等 {len(names)} 个" if len(names) > 3 else "")

    def _notify(self, title: str, text: str) -> dict:
        """走 MP 的通知链路（设置 → 通知 里配的 QQ / 微信 / TG / 飞书等）。"""
        post = getattr(self, "post_message", None)
        if not post:
            return {"ok": False, "message": "当前 MP 版本不支持插件通知（缺少 post_message）"}
        mtype = None
        try:
            from app.schemas.types import MessageType

            mtype = MessageType.Plugin
        except Exception:  # 宿主没这个枚举时退回默认场景
            mtype = None
        try:
            post(mtype=mtype, title=title, text=text)
        except Exception as exc:
            logger.warning(f"[{self.plugin_name}] post_message 失败：{type(exc).__name__}: {exc}")
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:160]}"}
        return {"ok": True}

    def _notify_long(self, title: str, lines: list[str], limit: int = 600) -> bool:
        """内容太长时按行分批发（一次提交十几条资源，一条消息会被渠道截掉）。

        短内容仍是一条消息，行为不变；超过 ``limit`` 字就拆成多条，标题带
        「（1/3）」这样的序号，每条都在渠道的正文上限内，一条不少。
        """
        rows = [str(x) for x in (lines or []) if str(x)]
        if not rows:
            return False
        joined = "\n".join(rows)
        if len(joined) <= limit:
            return bool(self._notify(title, joined).get("ok"))
        # 分页标记（「（1/3）」）也算在单条长度里，拆行时先把这点留出来
        eff = max(120, limit - 16)
        pages: list[list[str]] = []
        cur: list[str] = []
        size = 0
        for row in rows:
            add = len(row) + (1 if cur else 0)
            if cur and size + add > eff:
                pages.append(cur)
                cur, size = [], 0
                add = len(row)
            cur.append(row)
            size += add
        if cur:
            pages.append(cur)
        total = len(pages)
        ok = True
        for i, page in enumerate(pages, 1):
            body = "\n".join(page)
            if total > 1:
                body = f"（{i}/{total}）\n{body}"
            res = self._notify(title, body)
            ok = (bool(res.get("ok")) if isinstance(res, dict) else True) and ok
        return ok

    # ------------------------------------------------- 入库通知：刮削完成按集分条推
    # 之前只有电影在「下载后回读」那条路径会推一次入库通知，剧集完全没推；
    # 用户看着媒体库已经刮削好了，却收不到任何消息。现在只要媒体库快照里
    # 出现新入库的集，就按集一条条推（一条消息只讲一集，带集名、媒体库、文件、
    # 来源种子规格、入库时间、进度），首次对齐 / 清空进度期间不推历史集。
    @staticmethod
    def _ep_in_scope(sub: dict, ep: int) -> bool:
        if (sub.get("kind") or "series") == "movie":
            return True
        try:
            ep = int(ep)
        except (TypeError, ValueError):
            return False
        sc = episode_scope(sub)
        start = sc["start"] or 1
        end = sc["end"] or 0
        return ep >= start and (not end or ep <= end)

    @staticmethod
    def _short_path(path: str, limit: int = 110) -> str:
        text = str(path or "").strip()
        if len(text) <= limit:
            return text
        return "…" + text[-(limit - 1):]

    @staticmethod
    def _hit_for_episode(hits: list[dict], sid: str, ep: int) -> dict | None:
        """台账里找这一集对应的最近一次提交（整季包按覆盖集数展开匹配）。"""
        for hit in hits or []:
            if str(hit.get("sub_id") or "") != str(sid):
                continue
            if hit.get("status") != "submitted":
                continue
            eps: set[int] = set()
            raw = hit.get("episode")
            if raw not in (None, ""):
                try:
                    eps.add(int(raw))
                except (TypeError, ValueError):
                    pass
            for x in hit.get("episodes") or []:
                try:
                    eps.add(int(x))
                except (TypeError, ValueError):
                    continue
            if int(ep) in eps:
                return hit
        return None

    @staticmethod
    def _hit_line(hit: dict) -> str:
        title = str(hit.get("title") or "").strip()
        bits: list[str] = []
        if hit.get("resolution"):
            bits.append(str(hit["resolution"]))
        if hit.get("site"):
            bits.append(str(hit["site"]))
        if hit.get("size_gb"):
            bits.append(f"{hit['size_gb']} GB")
        return title + (f"（{' · '.join(bits)}）" if bits else "")

    def _episode_titles(self, sub: dict) -> dict[int, str]:
        """取 TMDB 这一季每集的标题（查不到就空，不耽误推送）。"""
        try:
            tmdb_id = int(sub.get("tmdb_id") or 0)
        except (TypeError, ValueError):
            return {}
        if not tmdb_id:
            return {}
        try:
            air = meta_air_dates(tmdb_id, sub.get("season")) or {}
        except Exception as exc:  # noqa: BLE001 - 标题只是锦上添花
            logger.debug(f"[{self.plugin_name}] 读取集标题失败：{type(exc).__name__}: {exc}")
            return {}
        out: dict[int, str] = {}
        for row in air.get("eps") or []:
            if not isinstance(row, dict):
                continue
            try:
                ep = int(row.get("ep") or 0)
            except (TypeError, ValueError):
                continue
            name = str(row.get("name") or "").strip()
            if ep and name:
                out[ep] = name[:60]
        return out

    def _library_label(self, loc: dict) -> str:
        parts: list[str] = []
        for key in ("servers", "libraries"):
            vals = (loc or {}).get(key) or []
            if vals and str(vals[0]).strip():
                parts.append(str(vals[0]).strip())
        return " · ".join(parts)

    def _import_message(self, sub: dict, ep: int, *, titles: dict, files: dict, loc: dict,
                        lib_label: str, got: int, now: str,
                        hits: list | None = None) -> tuple[str, str]:
        """拼一条「已入库」通知的标题和正文（真实推送和手动示例共用同一套格式）。

        v1.10.100 起按用户反馈精简：只留订阅/集数/状态/资源/入库时间，
        不再带媒体库、文件路径、进度这些次要字段——消息短一截，一眼看得完。
        """
        sid = str(sub.get("id") or "")
        name = str(sub.get("name") or "")
        ep_name = titles.get(ep) or ""
        ep_text = f"第 {ep} 集" + (f" · {ep_name}" if ep_name else "")
        info = files.get(ep) or {}
        hit = self._hit_for_episode(self.store.hits() if hits is None else hits, sid, ep)
        lines = [
            f"订阅：{name}",
            f"集数：{ep_text}",
            "状态：已入库（刮削完成）",
        ]
        if hit:
            lines.append(f"资源：{self._hit_line(hit)}")
        lines.append(f"入库时间：{str(info.get('date') or '').strip() or now}")
        return f"✅ 已入库｜{name} 第 {ep} 集", "\n".join(lines)

    def _notify_imported_eps(self, sub: dict, eps: list[int]) -> None:
        """每条新入库的集单独推一条消息（带这集的入库信息）。"""
        if not sub or not eps or not sub.get("notify", True):
            return
        hits = self.store.hits()
        titles = self._episode_titles(sub)
        try:
            files = meta_transfer_files(int(sub.get("tmdb_id") or 0), sub.get("season")) or {}
        except Exception:  # noqa: BLE001 - 读不到整理记录只少一行
            files = {}
        now = self._now_text()
        for raw_ep in sorted(set(int(x) for x in eps)):
            title, text = self._import_message(
                sub, int(raw_ep), titles=titles, files=files, loc={},
                lib_label="", got=0, now=now, hits=hits)
            self._notify(title, text)

    def _sample_import_message(self, payload: dict | None = None) -> tuple[str, str]:
        """手动推一条「已入库」示例：用手头订阅的真实片名/集数，只读不改数据。"""
        payload = payload or {}
        now = self._now_text()
        sub = None
        sid = str(payload.get("sid") or "")
        if sid:
            sub = self.store.get_sub(sid)
        if not sub:
            series = [s for s in self.store.subs() if (s.get("kind") or "series") != "movie"]
            sub = (next((s for s in series if (s.get("library_eps") or [])), None)
                   or (series[0] if series else None))
        if not sub:
            lines = [
                "订阅：示例剧集",
                "集数：第 12 集",
                "状态：已入库（刮削完成）",
                "资源：示例剧集 第12集 1080p（1080p · 示例站点 · 0.42 GB）",
                f"入库时间：{now}",
            ]
            return "✅ 已入库｜示例剧集 第 12 集（示例）", "\n".join(lines)
        sc = episode_scope(sub)
        start, end = sc["start"] or 1, sc["end"] or 0
        lib = sorted({int(x) for x in (sub.get("library_eps") or [])
                      if str(x).strip().isdigit() and int(x) >= start
                      and (not end or int(x) <= end)})
        if lib:
            ep = lib[-1]
        else:
            done = sorted({int(x) for x in (sub.get("delivered_eps") or [])
                           if str(x).strip().isdigit()})
            ep = done[-1] if done else int(start)
        titles = self._episode_titles(sub)
        try:
            files = meta_transfer_files(int(sub.get("tmdb_id") or 0), sub.get("season")) or {}
        except Exception:  # noqa: BLE001
            files = {}
        title, text = self._import_message(
            sub, ep, titles=titles, files=files, loc={},
            lib_label="", got=len(lib), now=now)
        return (title + "（示例）",
                text + "\n说明：这是手动示例推送，真实入库时会按同样格式每集一条。")

    def _notify_movie_import(self, sub: dict) -> None:
        """电影入库也按同样格式推一条（精简：订阅 / 类型 / 状态 / 资源 / 时间）。"""
        if not sub or not sub.get("notify", True):
            return
        sid = str(sub.get("id") or "")
        name = str(sub.get("name") or "")
        hit = None
        for h in self.store.hits() or []:
            if (str(h.get("sub_id") or "") == sid and h.get("status") == "submitted"
                    and (h.get("kind") == "movie" or h.get("episode") in (None, ""))):
                hit = h
                break
        try:
            info = meta_movie_transfer(int(sub.get("tmdb_id") or 0)) or {}
        except Exception:  # noqa: BLE001
            info = {}
        lines = [f"订阅：{name}", "类型：电影", "状态：已入库（刮削完成）"]
        if hit:
            lines.append(f"资源：{self._hit_line(hit)}")
        lines.append(f"入库时间：{str(info.get('date') or '').strip() or self._now_text()}")
        lines.append("结果：已移入「已完结」，不会重复下载")
        self._notify(f"✅ 已入库｜{name}（电影）", "\n".join(lines))

    def _notify_result(self, sub: dict, entry: dict) -> None:
        """只推有意义的结果：下到了 / 出错了。没更新那种每 10 分钟一次的不推，免得刷屏。"""
        if not sub.get("notify", True):
            return
        submitted = int(entry.get("submitted") or 0)
        is_error = entry.get("status") == "error"
        # 手动「立即执行」没下到也要回一条：用户点完就在等结果，
        # 只写进运行记录他会以为「点了没反应」。
        manual_wait = bool(entry.get("force")) and not submitted and not is_error
        if not submitted and not is_error and not manual_wait:
            return
        head = ("✅ 已提交下载" if submitted
                else ("⚠️ 补搜出错" if is_error else "⚠️ 立即执行没下到"))
        lines = [
            f"订阅：{sub.get('name')}",
            f"目标：{entry.get('target') or '—'}",
        ]
        if entry.get("site"):
            lines.append(f"站点：{entry['site']}")
        # 按替代规则下的：通知里必须说清楚，不然用户会以为规则失效又下了 4K
        if entry.get("rules_used") and entry["rules_used"] != "主规则":
            lines.append(f"规则：主规则未命中，按{entry['rules_used']}"
                         f"（{entry.get('rules_summary') or '不限资源'}）下载")
        if entry.get("cross_site_fill"):
            lines.append(f"补齐：{entry['cross_site_fill']}")
        elif entry.get("gap_fill"):
            lines.append(f"补齐：{entry['gap_fill']}")
        # v1.10.86：成功提交时不写「规格齐全度」——那是选种器内部诊断，
        # 用户要的是种子名+规格+站点常规信息，资源行已经写清了。没下到时
        # 才保留（等待场景用户需要看清是 1080p 差 2 集还是 4K 全齐被挡）。
        if entry.get("spec_readiness") and not submitted:
            lines.append(f"规格：{entry['spec_readiness']}")
        # 每条提交的资源都列出来：以前只列前 3 条，用户反馈一次下 9 集时
        # 消息里只看到 3 条，以为只下了 3 条。太长由 _notify_long 分多条补全发送。
        for item in sorted(entry.get("items") or [], key=_notify_item_key):
            eps = _ep_numbers(item.get("episodes") or [])
            if item.get("pack") and len(eps) > 1:
                # 整季包：升序写范围；中间有缺号就逐个列出并标明缺哪集
                gap = _ep_gap_text(eps)
                pack_text = (f"整季包 第 {_ep_seq_text(eps)} 集"
                             + (f"（{gap}）" if gap else ""))
            else:
                pack_text = (f"第 {item['episode']} 集" if item.get("episode") else "")
            bits = [b for b in [
                pack_text or (f"第 {item['episode']} 集" if item.get("episode") else ""),
                item.get("resolution") or "",
                item.get("site") or "",
                f"{item['size_gb']} GB" if item.get("size_gb") else "",
                _seed_peer_text(item.get("seeders"), item.get("peers")),
                item.get("reason") or "",
            ] if b]
            lines.append(f"资源：{item.get('title') or ''}" + (f"（{' · '.join(bits)}）" if bits else ""))
        # 种子发布时间：一眼看清这次下的是几点发出来的（MP 原生下载通知也有这一行）
        pub = next((str(it.get("pubdate") or "").strip()
                    for it in (entry.get("items") or []) if it.get("pubdate")), "")
        if pub:
            lines.append(f"发布时间：{pub}")
        if entry.get("time_calibrated"):
            lines.append(f"下载时间已自动校准：{entry['time_calibrated']}（下次按新时间守候）")
        if entry.get("message"):
            # v1.10.89：结果行贴 message（成功提交时本就是精简的「已提交 1 条；
            # 下一集等第 X 集」；立即执行没下到时是完整诊断，用户主动点了想看原因）。
            # 不再另起 fallback_advice 块重复「替代建议/仍在追更」（message 已含）。
            lines.append(f"结果：{entry['message']}")
        if (sub.get("kind") or "series") == "movie":
            # 电影就一集，没有「下次检查」：写个时间只会让人以为明天还会再下一遍
            lines.append("说明：电影只有一集，下载入库后自动移入「已完结」，不再定时检查")
        else:
            nxt = self._next_check_text(str(sub.get("id") or ""))
            if nxt:
                lines.append(f"下次检查：{nxt}")
        self._notify_long(f"{head}｜{sub.get('name')}", lines)

    def _notify_spec_switch(self, sub: dict, entry: dict) -> None:
        """完结变通改了下载规格：简短告知下载了多少集、还差多少集站点没有。

        不再重复解释变通原理（结果通知里已有一句「完结变通：…」）；同一订阅
        切到同一规格只推一条，避免每轮补搜刷屏。
        """
        if not sub.get("notify", True):
            return
        sid = str(sub.get("id") or "")
        spec = str(entry.get("spec_switch_spec") or "")
        if sid and self._switch_notified.get(sid) == spec:
            return
        if sid:
            self._switch_notified[sid] = spec
        done = _ep_numbers(entry.get("done_eps") or [])
        left = _ep_numbers(entry.get("left_eps") or [])
        lines = [f"订阅：{sub.get('name')}"]
        if done:
            lines.append(f"已下载：第 {_ep_seq_text(done)} 集（{len(done)} 集）")
        else:
            lines.append(f"已下载：{int(entry.get('submitted') or 0)} 条")
        if left:
            lines.append(f"还差：第 {_ep_seq_text(left)} 集（{len(left)} 集，站点暂无）")
        else:
            lines.append("还差：0 集")
        self._notify(f"🔀 完结变通｜{sub.get('name')}", "\n".join(lines))

    def _next_check_text(self, sid: str) -> str:
        """把调度器里的下次执行时间写成「2026-12-06 19:00（周日）」。

        用户要的是「下完这一条，下一次什么时候来搜」——光写「下一集等第 52 集」
        只知道等哪集，不知道几点会去搜，所以这里补一行具体时间；订阅已完结、
        停用或读不到计划时返回空，不硬编一个假的。
        """
        raw = self._next_run_text(sid)
        if not raw:
            return ""
        try:
            from datetime import datetime

            dt = datetime.strptime(raw, "%Y-%m-%d %H:%M")
            week = "一二三四五六日"[dt.weekday()]
            return f"{dt.strftime('%Y-%m-%d %H:%M')}（周{week}）"
        except Exception:  # noqa: BLE001 - 时间格式不对就原样给
            return raw

    def _cancel_retry(self, sid: str) -> None:
        if not self._scheduler:
            return
        try:
            self._scheduler.remove_job(f"retry:{sid}")
        except Exception:
            pass

    # ------------------------------------------------------- TMDB 元数据
    @staticmethod
    def _air_patch(air: dict, sub: dict | None = None, today: str = "") -> dict:
        """把 TMDB 播出表压成三个字段：下一集、下一集播出日、这一季播完没有。

        ``air_done`` 只有在「TMDB 这一季已经没有未播的集」时才给 True，前端据此才敢
        写「已完成」；只要 TMDB 还挂着下一集，就老老实实显示那一集的播出日。
        用户的原话是「tm说完成了才是完成了」——本地下载台账只说明我们下过哪些集，
        说明不了这部剧还有没有续集。

        v1.10.92：传了 ``sub`` 就按订阅区间 [ep_start, ep_end] 算（见
        :func:`air_scope_state`）——完结规格变通只看我订阅的这几集播完没有，
        不能拿整季 / 整季包的完结状态顶替；不传 ``sub`` 保持老的整季口径。
        """
        if not air:
            return {}
        if sub is not None and (sub.get("kind") or "series") != "movie":
            st = air_scope_state(sub, air, today)
            return {"air_done": bool(st["done"]),
                    "air_next_ep": int(st["next_ep"]) if st["next_ep"] else "",
                    "air_next_date": str(st["next_air_date"] or st["last_air_date"] or ""),
                    "air_scope_v": AIR_SCOPE_VERSION}
        if air.get("next_ep"):
            return {"air_done": False,
                    "air_next_ep": int(air["next_ep"]),
                    "air_next_date": str(air.get("next_air_date") or "")}
        if air.get("last_air_date"):
            # 整季已播完：没有下一集了，日期留最后一集的播出日备查
            return {"air_done": True, "air_next_ep": "", "air_next_date": str(air["last_air_date"])}
        return {}

    def _maybe_archive(self, sub: dict) -> bool:
        """区间已下完、且 TMDB 这一季也播完了，就把订阅挪进「已完结」。

        归档是持久标记：归档后不进调度器、_run_sub 直接返回，所以用户看完把文件删了，
        既不会重新下载，也不会因为库里集数变少而掉回「订阅中」。要重下得先在界面上恢复。
        电影：媒体库已入库即归档。
        """
        if not sub or sub.get("archived"):
            return False
        sid = str(sub.get("id") or "")
        if not sid:
            return False
        if (sub.get("kind") or "series") == "movie":
            if not sub.get("lib_in"):
                return False
        else:
            sc = episode_scope(sub)
            if not sc["total"] or sc["done"] < sc["total"]:
                return False
            # TMDB 还挂着「落在订阅区间里」的下一集，说明还没播完，先不归档
            next_ep = int(sub.get("air_next_ep") or 0)
            in_scope = (next_ep > 0 and next_ep >= sc["start"]
                        and (not sc["end"] or next_ep <= sc["end"]))
            if sub.get("air_done") is not True and in_scope:
                return False
        self.store.set_archived(sid, True)
        # 只摘掉这一条的定时任务，不动其它订阅（别在运行中的 job 里重建整张表）
        if self._scheduler:
            try:
                self._scheduler.remove_job(f"sub:{sid}")
            except Exception:
                pass
        logger.info(f"[{self.plugin_name}] 「{sub.get('name')}」区间已下完且 TMDB 已播完，移入「已完结」")
        return True

    # ------------------------------------------------- 卡片状态：下载中 / 已完成
    # 用户要的是「回读确认在下载了就显示下载中，完成了就显示完成」：
    # 卡片不只要能看「还差几集」，还要看得出这一轮到底有没有动起来。
    DL_FRESH_HOURS = 72   # 「下载中」只认最近 3 天提交的：下载器删了任务也不会永远挂着

    def _dl_hits(self, hits: list[dict], sid: str, sub: dict) -> list[dict]:
        """这条订阅最近提交、还没确认入库的下载记录。"""
        from datetime import timedelta

        try:
            cut = (self._now_dt() - timedelta(hours=self.DL_FRESH_HOURS)).strftime("%Y-%m-%d %H:%M")
        except Exception:  # noqa: BLE001 - 时间算不出来就不过滤
            cut = ""
        out: list[dict] = []
        lib = {int(x) for x in (sub.get("library_eps") or [])}
        for hit in hits or []:
            if str(hit.get("sub_id") or "") != str(sid):
                continue
            if hit.get("status") != "submitted":
                continue
            at = str(hit.get("at") or "")[:16]
            if cut and at and at < cut:
                continue
            ep = hit.get("episode")
            if ep is not None:
                try:
                    if int(ep) in lib:
                        continue      # 这一集已经在媒体库里了，这单下完了
                except (TypeError, ValueError):
                    pass
            out.append(hit)
        return out

    def _dl_state(self, sub: dict, hits: list[dict] | None = None) -> str:
        """卡片状态：``downloading`` 有下载在跑，``done`` 已完成，空串表示没在动。

        只看本插件自己的提交台账 + 媒体库存量，不额外打 TMDB / 数据库：
        提交过、但那一集（电影是整部）还没进媒体库，就是「下载中」。
        """
        if not sub or sub.get("archived"):
            return ""
        sid = str(sub.get("id") or "")
        if (sub.get("kind") or "series") == "movie":
            if sub.get("lib_in"):
                return "done"
            return "downloading" if self._dl_hits(hits if hits is not None else self.store.hits(),
                                                  sid, sub) else ""
        pend = self._dl_hits(hits if hits is not None else self.store.hits(), sid, sub)
        for hit in pend:
            if hit.get("episode") is None:
                continue   # 补老剧那种整包提交没有集号，判断不了就按「没在动」
            return "downloading"
        return ""

    def _schedule_movie_check(self, sid: str, delay: int = 60) -> None:
        """电影提交后回读媒体库：入库了就归档，没入库过 5 分钟再看。"""
        if not self._scheduler:
            return
        from datetime import timedelta

        try:
            self._scheduler.add_job(
                self._check_movie_import, "date",
                run_date=self._now_dt() + timedelta(seconds=delay),
                args=[sid, 0], id=f"moviecheck:{sid}",
                name="电影入库检查", replace_existing=True, max_instances=1,
            )
        except Exception as exc:  # noqa: BLE001 - 排不上也不影响下载
            logger.debug(f"[{self.plugin_name}] 电影入库检查排程失败：{type(exc).__name__}: {exc}")

    def _check_movie_import(self, sid: str, tries: int = 0) -> None:
        """电影只有一轮：入库了就自动进「已完结」，没入库就等下一轮再看。

        电影的「已完成」唯一标准是媒体库里有没有这部，而 MP 是下载完才转移、
        转移完才同步媒体库，所以下完那一刻还得回读一次，不能等人打开页面才更新。
        """
        sub = self.store.get_sub(sid)
        if not sub or sub.get("archived") or (sub.get("kind") or "series") != "movie":
            return
        try:
            self._refresh_schedule_cache(sub)
        except Exception as exc:  # noqa: BLE001 - 读不到媒体库下轮再试
            logger.debug(f"[{self.plugin_name}] 电影入库回读失败：{type(exc).__name__}: {exc}")
        cur = self.store.get_sub(sid) or sub
        if cur.get("lib_in"):
            # 入库通知已由 _refresh_schedule_cache 在 lib_in 首次变 True 时发过；
            # 这里只负责归档，避免同一次入库被两条通知重复打扰。
            self._maybe_archive(cur)
            return
        if tries >= 12 or not self._scheduler:
            return       # 一小时还没入库就不再盯，等用户打开页面时再看
        from datetime import timedelta

        try:
            self._scheduler.add_job(
                self._check_movie_import, "date",
                run_date=self._now_dt() + timedelta(minutes=5),
                args=[sid, tries + 1], id=f"moviecheck:{sid}",
                name="电影入库检查", replace_existing=True, max_instances=1,
            )
        except Exception:  # noqa: BLE001
            pass

    def _air_stale(self, sub: dict) -> bool:
        """播出日缓存过期没有：从没查过、还是「下一集」的日期已经过去了。

        「过去」指严格早于今天：播出当天仍显示当天，等第二天再往后翻一集，
        不然一到 00:00 就把「今晚 19:00 要下」换成下周的日期了。
        v1.10.92：老缓存是按整季算的（没有 air_scope_v），要重算一次，改成按订阅区间。
        """
        if not sub.get("tmdb_id") or (sub.get("kind") or "series") == "movie":
            return False
        if not sub.get("air_state") or not (sub.get("recommend_date") or "").strip():
            return True
        if int(sub.get("air_scope_v") or 0) < AIR_SCOPE_VERSION:
            return True
        cached = str(sub.get("air_next_date") or "")[:10]
        if sub.get("air_done"):
            return False
        if not cached:
            return False
        return cached < self._now_dt().strftime("%Y-%m-%d")

    def _refresh_schedule_cache(self, sub: dict) -> dict:
        """保存后把「媒体库已入库集数」缓存到订阅（卡片显示用），
        并给空的推荐更新日补上 TMDB 下一集播出日期（默认值，用户可改）。

        已删掉看过的集（如 1-10）不会回头重下：台账 delivered_eps 记的是「下到过」，
        删除只影响 media 库展示，不影响补搜目标。
        任何一步读不到都当没这回事，绝不影响订阅本身。
        """
        sid = str(sub.get("id") or "")
        if not sid:
            return sub
        from datetime import datetime as _dt
        try:
            # 用最新落库状态做对比：调用方传进来的可能是更新前的旧快照，
            # 拿旧快照比会把已经同步过的新入库集再算一遍、重复推送。
            sub = self.store.get_sub(sid) or sub
            lib: list[int] = []
            notify_eps: list[int] = []
            notify_movie = False
            if sub.get("tmdb_id") and (sub.get("kind") or "series") == "movie":
                # 电影只看媒体库有没有这条记录（没有季集可数）
                now_in = bool(meta_library_movie(int(sub["tmdb_id"])))
                was_synced = bool(sub.get("lib_synced"))
                was_in = bool(sub.get("lib_in"))
                patch = {"lib_in": now_in, "lib_synced": True,
                         "lib_at": _dt.now().strftime("%Y-%m-%d %H:%M:%S")}
                if now_in and not was_in and was_synced and not sub.get("lib_notified"):
                    patch["lib_notified"] = True
                    notify_movie = True
                elif now_in and not sub.get("lib_notified"):
                    # 首次对齐/升级时库里已经有的：只记基线，不推历史入库
                    patch["lib_notified"] = True
                elif not now_in:
                    patch["lib_notified"] = False
                self.store.set_sub_fields(sid, **patch)
                sub = self.store.get_sub(sid) or sub
                if notify_movie:
                    self._notify_movie_import(sub)
            elif sub.get("tmdb_id"):
                tmdb_id = int(sub["tmdb_id"])
                season = sub.get("season")
                lib = meta_library_eps(tmdb_id, season) or []
                before = sorted({int(x) for x in (sub.get("library_eps") or [])})
                was_synced = bool(sub.get("lib_synced"))
                new_lib = sorted(set(int(x) for x in lib) - set(before)) if was_synced else []
                # 已删掉看过的集也要算「下到过」：转移历史（真入库过）记得住，
                # 只查媒体库当前存量会把删掉的集当成缺失又下一遍。下载历史在提交
                # 时就写入了，下载中删掉的种子也在里面，不能当入库凭据。
                hist = meta_transferred_eps(tmdb_id, season) or []
                delivered = sorted({*lib, *hist})
                # v1.10.93：用户点了「清空进度」= 从起始集重新补。此时别把媒体库里
                # 旧的下过集并回台账，否则下一轮目标立刻跳回旧进度（如 289）。
                # 直到这轮新下的集已经越过 reset_until（清空前旧水位的最高集号），
                # 才恢复正常媒体库检测，避免旧集回头重下时又误判成「已完成」。
                suppress_notify = False
                if sub.get("delivered_reset"):
                    reset_until = int(sub.get("reset_until") or 0)
                    cur = {int(x) for x in (sub.get("delivered_eps") or []) if x}
                    if not reset_until or (cur and max(cur) >= reset_until):
                        # 新下的集已越过旧水位：恢复媒体库检测
                        self.store.set_sub_fields(sid, delivered_reset=False,
                                                  reset_until=0)
                    else:
                        # 清空进度生效中：旧集不并回，等新下集越过旧水位
                        delivered = []
                        suppress_notify = True
                if delivered:
                    self.store.mark_delivered(sid, delivered)
                self.store.set_sub_fields(sid, library_eps=lib, lib_synced=True,
                                          lib_at=_dt.now().strftime("%Y-%m-%d %H:%M:%S"))
                sub = self.store.get_sub(sid) or sub
                if new_lib and not suppress_notify:
                    notify_eps = [ep for ep in new_lib if self._ep_in_scope(sub, ep)]
            if notify_eps:
                # 事件（TransferComplete）已实时推过的这批集，这里不再重推
                try:
                    key = self._transfer_key(int(sub.get("tmdb_id") or 0),
                                             sub.get("season"), notify_eps)
                    if self._already_transfer_notified(key):
                        notify_eps = []
                except Exception:
                    pass
            if notify_eps:
                self._notify_imported_eps(sub, notify_eps)
            # TMDB 播出日：没查过 / 缓存的「下一集」日期已经过去，就重新打一次 TMDB。
            # 以前只在没 air_state 时查一次，导致日期永远冻在第一次查到的那集上。
            if self._air_stale(sub):
                air = meta_air_dates(int(sub["tmdb_id"]), sub.get("season")) or {}
                # 一个日期都没查到：保留原缓存别冲掉（否则会把已有的「已完成」写成 unknown）
                if not air:
                    return self.store.get_sub(sid) or sub
                today = self._now_dt().strftime("%Y-%m-%d")
                # v1.10.92：按「订阅区间」算完结状态——我订阅的这几集播完没有，
                # 不拿整季的完结状态顶替（见 air_scope_state）
                st = air_scope_state(sub, air, today)
                if st["done"]:
                    state = "finished"
                elif st["next_ep"]:
                    state = "airing"
                else:
                    state = "unknown"
                rec = st["next_air_date"] or st["last_air_date"]
                if not rec:
                    rec, state2 = recommend_from_air(air)
                    if state == "unknown":
                        state = state2
                patch: dict = {"air_state": state, **self._air_patch(air, sub, today)}
                if rec and not (sub.get("recommend_date") or "").strip():
                    patch["recommend_date"] = rec
                self.store.set_sub_fields(sid, **patch)
            return self.store.get_sub(sid) or sub
        except Exception as exc:  # noqa: BLE001 - 读不到媒体库/TMDB 不影响订阅
            logger.debug(f"[{self.plugin_name}] 刷新媒体库缓存失败：{type(exc).__name__}: {exc}")
            return sub

    def _meta_stale(self, sub: dict, old: dict | None) -> bool:
        """名字/季/类型变了，或还没查到过海报，就重新查一次 TMDB。"""
        if not sub.get("poster_path"):
            return True
        if not old:
            return False
        return (str(old.get("name") or "") != str(sub.get("name") or "")
                or old.get("season") != sub.get("season")
                or str(old.get("kind") or "") != str(sub.get("kind") or "series"))

    def _fill_meta(self, sub: dict, tmdb_id: int | None = None) -> dict:
        """查海报/年份/总集数；查不到就原样返回，不影响订阅本身。

        前端点选过候选时会带上 tmdb_id，按 ID 取详情，不再按名字猜。
        """
        try:
            meta = resolve_meta(sub.get("name") or "", sub.get("kind") or "series",
                                sub.get("season"), tmdb_id)
        except Exception as exc:
            logger.warning(f"[{self.plugin_name}] TMDB 元数据失败：{type(exc).__name__}: {exc}")
            return sub
        if not meta:
            return sub
        return self.store.set_meta(str(sub.get("id") or ""), meta) or sub

    # ------------------------------------------------------------ API
    def api_options(self) -> dict:
        try:
            sites = self.bridge.list_sites()
            downloaders = self.bridge.list_downloaders()
            searchable = self.bridge.searchable_domains()
            for site in sites:
                site["searchable"] = (not searchable) or site["domain"].lower() in searchable
            # 保存目录下拉的历史：最近填过的 → 各订阅用过的 → 下载器默认目录
            paths: list[str] = []
            for path in self.store.save_paths():
                if path not in paths:
                    paths.append(path)
            for sub in self.store.subs():
                path = str(sub.get("save_path") or "").strip()
                if path and path not in paths:
                    paths.append(path)
            for dl in downloaders:
                path = str(dl.get("save_path") or "").strip()
                if path and path not in paths:
                    paths.append(path)
            # 上次真正用过的目录：订阅和「直接下载」都拿它当默认值，
            # 只有一个目录就静默带上，多个目录由前端弹出来让用户选。
            recent = [str(p).strip() for p in self.store.save_paths() if str(p).strip()]
            default_path = recent[0] if recent else ""
            if not default_path:
                default_path = next((str(dl.get("save_path") or "").strip()
                                     for dl in downloaders
                                     if str(dl.get("save_path") or "").strip()), "")
            return {"ok": True, "sites": sites, "downloaders": downloaders,
                    "rule_options": RULE_OPTIONS, "defaults": self.store.defaults(),
                    "timezone": TZ,
                    "notify_library_push": self._notify_library_push,
                    "save_paths": paths[:20], "default_save_path": default_path,
                    "scheduler_running": bool(self._scheduler and self._scheduler.running)}
        except Exception as exc:
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:200]}"}

    def api_subs(self) -> dict:
        # 打开列表时顺手做一次「每天 → 按 TMDB 推荐时间」的搬家：老订阅不用等重启，
        # 下次进表单默认就落在推荐模式上。只在本进程第一次调用时跑，之后不再动数据。
        if not getattr(self, "_mode_migrated", False):
            self._mode_migrated = True
            try:
                moved = self.store.migrate_daily_to_recommend()
                if moved:
                    logger.info(f"[{self.plugin_name}] {moved} 条订阅的执行模式改为「按 TMDB 推荐时间」")
                    self._rebuild_jobs()
            except Exception as exc:  # noqa: BLE001 - 迁移失败不能影响列表加载
                logger.debug(f"[{self.plugin_name}] 执行模式迁移失败：{type(exc).__name__}: {exc}")
        # 老订阅升级上来还没跟媒体库对齐过（library_eps 空），或还没查过播出状态（air_state 空）：
        # 顺手补一次推荐更新日 + 媒体库集数。每次请求最多补 2 条，避免列表接口被 TMDB
        # 查询拖慢；补过一次就置位（查不到也记 unknown），不会每次打开页面都重查。
        try:
            # 「媒体库存量」要定期刷新：用户看完就删，库里的集会越来越少，
            # 只在首次同步一次的话卡片会一直挂着旧数字。每次请求最多刷 2 条、
            # 最久没刷过的优先，打开几次页面就陆续对齐，且只打 PG（TMDB 只在没查过时打）。
            from datetime import datetime as _dt
            now_ts = _dt.now()
            stale = []
            movies = []
            for s in self.store.subs():
                if not s.get("tmdb_id") or s.get("archived"):
                    continue
                raw = str(s.get("lib_at") or "")
                try:
                    age = (now_ts - _dt.strptime(raw, "%Y-%m-%d %H:%M:%S")).total_seconds()
                except (TypeError, ValueError):
                    age = 1e9   # 没有时间戳的当「很久没刷」
                if (s.get("kind") or "series") == "movie":
                    # 电影只有「入了没入」一个状态：下完转移进库就该立刻翻成已完成，
                    # 所以在订阅中的电影 2 分钟回读一次媒体库（每请求最多 1 条）。
                    if age > 120:
                        movies.append(s)
                    continue
                if not s.get("lib_synced") or not s.get("air_state"):
                    stale.append((0, s))
                    continue
                if age > 600:   # 10 分钟以上才重刷，避免刷新页面就重复查
                    stale.append((age, s))
            stale.sort(key=lambda x: -x[0])
            for _, sub in stale[:2]:
                self._refresh_schedule_cache(sub)
            for sub in movies[:1]:
                self._refresh_schedule_cache(sub)
        except Exception as exc:  # noqa: BLE001 - 补缓存失败不能影响列表加载
            logger.debug(f"[{self.plugin_name}] 列表接口补媒体库缓存失败：{type(exc).__name__}: {exc}")
        items = self.store.public_subs()
        hits = self.store.hits()
        # 下次执行时间直接问调度器，避免重启后库里存的是旧值
        for item in items:
            item["fallback_summary"] = " → ".join(rs.summary() for _, rs in rule_chain(item)[1:])
            text = self._next_run_text(item.get("id", ""))
            if text:
                item["next_run_at"] = text
            # 下一集播出日期 / 这一季播完没有：卡片右下角据此显示「下次真正下载的日子」
            # 或「已完成」。只有「一条都没查过」时才在这里现场补，补完立刻落库，
            # 免得前端 45 秒轮询一次就把 TMDB 打一遍；日期往后翻由 _air_stale 那条走缓存刷新。
            if (item.get("tmdb_id") and (item.get("kind") or "series") != "movie"
                    and not str(item.get("air_next_date") or "").strip()
                    and not item.get("air_done")):
                try:
                    air = meta_air_dates(int(item["tmdb_id"]), item.get("season")) or {}
                    patch = self._air_patch(air, item)
                    if patch:
                        item.update(patch)
                        if item.get("id"):
                            self.store.set_sub_fields(item["id"], **patch)
                except Exception as exc:  # noqa: BLE001 - 查不到就不改，绝不影响列表
                    logger.debug(f"[{self.plugin_name}] 下一集播出日兜底失败：{type(exc).__name__}: {exc}")
            # 打开列表时顺手判一次「是不是已经全下完、TMDB 也播完了」：
            # 满足就自动挪进「已完结」（只用缓存字段，不打 TMDB）
            if self._maybe_archive(item):
                item["archived"] = True
            # 卡片状态：提交过但还没进媒体库 = 下载中；入库了 = 已完成。
            # 电影归档后一律没有「下载中」，避免「已完结」里还挂着进度。
            item["dl_state"] = self._dl_state(item, hits)
        return {"ok": True, "items": items}

    def api_notify_test(self, payload: dict = Body(default={})) -> dict:
        """发一条测试通知，确认 MP 的通知渠道（QQ / 微信 / TG 等）通不通。

        ``payload.kind = "import"`` 时按「已入库」通知的真实格式推一条示例
        （用手头订阅的片名、集数、媒体库信息拼出来，只读不改数据）。
        """
        payload = payload or {}
        channels: list[str] = []
        try:
            from app.sdk.services import NotificationHelper

            channels = [str(x) for x in (NotificationHelper().get_configs() or {}).keys()]
        except Exception as exc:
            logger.warning(f"[{self.plugin_name}] 读取通知渠道失败：{type(exc).__name__}: {exc}")
        if str(payload.get("kind") or "").strip().lower() in ("import", "imported", "library"):
            title, text = self._sample_import_message(payload)
        else:
            title = "【定时订阅下载】通知测试"
            text = "收到这条说明 MP 的通知链路是通的，补搜到资源后会按同样方式推送。"
        result = self._notify(title, text)
        if not result.get("ok"):
            return {"ok": False, "channels": channels,
                    "message": result.get("message") or "发送失败"}
        if not channels:
            return {"ok": True, "channels": [],
                    "message": "已交给 MoviePilot，但 MP 里还没配置通知渠道（设置 → 通知）"}
        return {"ok": True, "channels": channels,
                "message": f"已推送，MP 通知渠道 {len(channels)} 个：" + "、".join(channels[:5])}

    def api_notify_import_toggle(self, payload: dict = Body(default={})) -> dict:
        """开关「入库刮削推送」实时通知主开关（默认关，订阅+非订阅都关，用户自己开）。

        从运行记录页顶栏开关调用：持久化到插件配置，插件重载后保持。
        ``payload.enabled`` 缺省时取反（前端拨一下就算切换）。
        """
        try:
            enabled = bool(payload.get("enabled", not self._notify_library_push))
            self._notify_library_push = enabled
            # 持久化：update_config 走宿主插件配置存储，重启后 init_plugin 读回
            self.update_config({"notify_library_push": enabled})
            logger.info(f"[{self.plugin_name}] 入库刮削推送主开关："
                        f"{'开启' if enabled else '关闭'}")
            return {"ok": True, "enabled": enabled,
                    "message": "已开启「入库刮削推送」：刮削完成进媒体库就实时推送"
                               "（插件订阅的带「订阅推送｜」，非订阅的不带）"
                               if enabled else "已关闭「入库刮削推送」：不再推送入库通知"}
        except Exception as exc:
            return {"ok": False, "enabled": self._notify_library_push,
                    "message": f"{type(exc).__name__}: {str(exc)[:160]}"}

    def api_downloader_test(self, name: str = "") -> dict:
        if not name:
            return {"ok": False, "message": "缺少下载器名称"}
        try:
            return self.bridge.test_downloader(name)
        except Exception as exc:
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:160]}"}

    def api_logs(self, live: int = 1) -> dict:
        # v1.10.150：给打开页面加了「快速路径」live=0。
        # 原先首屏 loading 要等 logs 里问下载器当前任务（每个下载器最多等 8 秒超时，
        # 且串行查 + 对账时还可能再查一遍）；某个下载器连不上时打开页面要等 20 秒才出水。
        # live=0 只读本地台账/日志（毫秒级），下载器实时状态复用最近一次查询缓存；
        # 前端首屏画完后再单独发 live=1 请求补「下载中」的实时进度，不卡首屏。
        try:
            live_on = bool(int(live))
        except (TypeError, ValueError):
            live_on = str(live if live is not None else "").strip().lower() not in (
                "", "0", "false", "no", "off")
        states: Optional[dict] = None
        full: Optional[dict] = None
        if live_on:
            # 1) 问下载器当前任务的实时状态（下载中 / 已下完 / 已不在）；
            # 2) 对一次账：只留下媒体库里真存着的集，下载器删了 / 没入库的旧记录自动清掉。
            # v1.10.131：只查**一次**下载器（task_full_rows 全量详情），「待入库 / 下载中」
            # 全部从这一份已读好的数据派生（_states_from_full），已下完的种子不再重复挂载。
            if callable(getattr(self.bridge, "task_full_rows", None)):
                try:
                    full = self._task_full_map()
                except Exception as exc:  # noqa: BLE001 - 状态拿不到不能影响日志加载
                    logger.debug(f"[{self.plugin_name}] 下载器任务详情读取跳过：{type(exc).__name__}: {exc}")
                    full = {}
                # 给 live=0 快速路径留一份最近结果（30 秒内复用，过期宁可先不显示）
                self._live_full_cache = (time.time(), full) if isinstance(full, dict) and full else (time.time(), None)
                if full:
                    states = self._states_from_full(full)
                else:
                    states = None   # 回退到 hash 探测 / 全部按未知处理
            try:
                self._reconcile_hits(states=states)
            except Exception as exc:  # noqa: BLE001 - 对账失败不能影响日志加载
                logger.debug(f"[{self.plugin_name}] 已下载记录自动清理跳过：{type(exc).__name__}: {exc}")
            # v1.10.134：打开页面顺手追踪一遍自添种子（复用刚查的下载器全量），
            # 让 _selfadd_pending 及时填充——否则「手动刮削入库」对这 90 条自添找不到记录。
            try:
                self._scan_selfadd_tasks(full=full)
            except Exception as exc:  # noqa: BLE001 - 自添追踪失败不能影响日志加载
                logger.debug(f"[{self.plugin_name}] 自添追踪跳过：{type(exc).__name__}: {exc}")
            # v1.10.156：打开页面时把离线期间 MP 已入库的来源账本行 / 自添补同步
            try:
                self._sync_origin_ingests(full=full)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[{self.plugin_name}] 来源账本补同步跳过：{type(exc).__name__}: {exc}")
            try:
                self._sweep_selfadd_done(full=full)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[{self.plugin_name}] 自添补同步跳过：{type(exc).__name__}: {exc}")
        else:
            # 快速路径：只用最近 30 秒内的下载器查询缓存算「下载中」，绝不碰下载器
            cache = getattr(self, "_live_full_cache", None)
            if cache:
                ts, cached_full = cache
                if cached_full and (time.time() - ts) < 30:
                    full = cached_full
                    states = self._states_from_full(full)
        hits = self.store.hits()
        downloading: list[dict] = []
        try:
            if live_on or states is not None:
                downloading = self._downloading_rows(hits, states or {})
                # 自添种子（不在插件台账、用户直接往下载器加的）也列进来，按来源分类；
                # 复用同一份 full（不再单独查一次下载器）；快速路径没缓存 full 就不算自添
                if full is not None:
                    try:
                        downloading += self._selfadd_download_rows(states, full)
                    except Exception as exc:  # noqa: BLE001 - 自添列表算不出不能影响下载中加载
                        logger.debug(f"[{self.plugin_name}] 自添下载列表计算跳过：{type(exc).__name__}: {exc}")
                # 下载器里已经下完、只等刮削整理的：立刻再对一次账，入库确认了就本轮
                # 直接从「下载中」挪进「已下载资源」（不等 5 分钟节流）
                if live_on and any(r.get("live_state") == "ready" for r in downloading):
                    self._reconcile_hits(force=True, states=states)
                    try:
                        self._sync_origin_ingests(full=full, force=True)
                    except Exception:  # noqa: BLE001
                        pass
                    hits = self.store.hits()
                    downloading = self._downloading_rows(hits, states or {})
                    if full is not None:
                        try:
                            downloading += self._selfadd_download_rows(states, full)
                        except Exception as exc:  # noqa: BLE001 - 同上
                            logger.debug(f"[{self.plugin_name}] 自添下载列表重算跳过：{type(exc).__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001 - 下载中列表算不出不能影响日志加载
            logger.debug(f"[{self.plugin_name}] 下载中列表计算跳过：{type(exc).__name__}: {exc}")
            downloading = []
        try:
            selfadd_done = self._selfadd_done_rows()
        except Exception as exc:  # noqa: BLE001 - 自添已入库列表算不出不能影响页面
            logger.debug(f"[{self.plugin_name}] 自添已入库列表计算跳过：{type(exc).__name__}: {exc}")
            selfadd_done = []
        return {"ok": True, "logs": self.store.logs(), "hits": hits,
                "downloading": downloading, "selfadd_done": selfadd_done,
                "live": live_on,
                "log_days": int(getattr(self.store, "log_days", 3) or 3)}

    def api_ingest_now(self, payload: dict = Body(default={})) -> dict:
        """「下载中 / 待入库」栏的「手动刮削入库」：**直接触发**整理刮削。

        v1.10.133 起手动路径不再发「是否刮削入库？」确认——用户已经在界面上点了
        「手动刮削入库」，这就是明确意图，直接按 TMDB 身份触发整理（``_ingest_hit_now``
        内部会 ``inspect`` 自动解析身份 / 源目录，入库地址交给 MP 设置目录）。
        自添种子 tmdb_id 没解析出来也能由 ``inspect`` 兜底补上，不再被挡。
        """
        payload = payload if isinstance(payload, dict) else {}
        key = str(payload.get("key") or payload.get("dedup_key") or "").strip()
        hv = str(payload.get("hash") or "").strip().lower()
        if not key and not hv:
            return {"ok": False, "message": "没带要处理的记录（key / hash）"}
        try:
            hits = self.store.hits()
        except Exception as exc:  # noqa: BLE001 - 台账读不到直接回错误
            return {"ok": False, "message": f"读取台账失败：{type(exc).__name__}: {str(exc)[:120]}"}
        hit = None
        for row in hits:
            if not isinstance(row, dict):
                continue
            rkey = str(row.get("dedup_key") or row.get("hash") or row.get("path") or "")
            rh = str(row.get("hash") or "").strip().lower()
            if (key and rkey == key) or (hv and rh == hv):
                hit = row
                break
        if hit is not None:
            try:
                sub = self.store.get_sub(str(hit.get("sub_id") or ""))
            except Exception:  # noqa: BLE001 - 订阅读不到还能靠台账里的身份
                sub = {}
            # 用户主动点了：清掉限频标记，确保这次一定触发
            hit_key = str(hit.get("dedup_key") or hit.get("hash") or hit.get("path") or "")
            if hit_key:
                self._ingest_ask_notified.pop(hit_key, None)
            try:
                ok, msg = self._ingest_hit_now(hit, sub)
            except Exception as exc:  # noqa: BLE001 - 触发失败要回给界面
                logger.warning(f"[{self.plugin_name}] 手动刮削触发失败：{type(exc).__name__}: {exc}")
                return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:160]}"}
            return {"ok": ok, "message": msg if ok else f"没触发成功：{msg}"}
        # 自添种子（不在插件台账）：直接按自添追踪 / 下载器名解析身份后触发，
        # tmdb_id 没解析出来交给 _ingest_hit_now 里的 inspect 兜底，不再挡。
        sa = self._selfadd_pending.get(hv) if hv else None
        if sa is not None:
            self._ingest_ask_notified.pop(hv, None)
            # 重启后宽限期内 tmdb_id 可能还是 0（自添追踪还没解析）——用户手动点
            # 「刮削入库」是明确意图，立即解析一次身份，别再报「识别不出 TMDB 身份」。
            if not sa.get("tmdb_id"):
                try:
                    _tid, _kind, _season, _ident = self._selfadd_resolve(
                        str(sa.get("name") or ""), hv)
                    if _tid:
                        sa["tmdb_id"] = _tid
                        sa["kind"] = _kind
                        sa["season"] = _season
                        sa["resolved"] = True
                except Exception as exc:  # noqa: BLE001 - 解析失败交给下面 inspect 兜底
                    logger.warning(f"[{self.plugin_name}] 自添手动解析身份失败："
                                   f"{type(exc).__name__}: {exc}")
            try:
                ok, msg = self._ingest_hit_now(self._selfadd_hit(hv, sa), {})
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[{self.plugin_name}] 自添手动刮削触发失败：{type(exc).__name__}: {exc}")
                return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:160]}"}
            name = str(sa.get("name") or "这条自添")
            if ok:
                sa["confirmed"] = True
                self._mark_selfadd_confirmed(hv, self._selfadd_hit(hv, sa), sa)
                return {"ok": True, "message": f"已触发《{name}》刮削入库；跑完自动入库，稍等会从「下载中」消失"}
            return {"ok": False, "message": f"《{name}》没触发成功：{msg}"}
        return {"ok": False,
                "message": "台账里找不到这条下载记录（可能已被对账清掉），下载器里也没这个自添任务"}

    def api_ingest_batch(self, payload: dict = Body(default={})) -> dict:
        """「待入库」顶部「手动刮削入库」：批量**直接触发**刮削入库（不逐条问）。

        v1.10.133 起手动路径不再发「是否刮削入库？」确认——用户已经在界面上点了
        「手动刮削入库」，这就是明确意图，逐条按 TMDB 身份触发整理（``_ingest_hit_now``
        内部 ``inspect`` 自动解析身份 / 源目录，入库地址交给 MP 设置目录）。
        接收 ``items``（``[{key, hash}]``，或 ``keys`` 数组兼容），逐条找台账 / 自添，
        找不到的跳过（可能已入库 / 被对账清掉）。返回成功 / 失败计数。单条也能用。
        """
        payload = payload if isinstance(payload, dict) else {}
        items = payload.get("items") or payload.get("keys") or []
        if not isinstance(items, list):
            items = [items]
        cands: list[tuple[dict, dict]] = []
        skipped: list[str] = []
        try:
            hits = self.store.hits()
        except Exception as exc:  # noqa: BLE001 - 台账读不到直接回错误
            return {"ok": False, "message": f"读取台账失败：{type(exc).__name__}: {str(exc)[:120]}"}
        try:
            subs = {str(s.get("id") or ""): s for s in self.store.subs()}
        except Exception:  # noqa: BLE001 - 订阅读不到还能靠台账里的身份
            subs = {}
        by_key: dict[str, dict] = {}
        for row in hits or []:
            if not isinstance(row, dict):
                continue
            rkey = str(row.get("dedup_key") or row.get("hash") or row.get("path") or "")
            if rkey:
                by_key[rkey] = row
            rh = str(row.get("hash") or "").strip().lower()
            if rh:
                by_key.setdefault(rh, row)
        seen: set[str] = set()
        for it in items or []:
            if isinstance(it, dict):
                key = str(it.get("key") or it.get("dedup_key") or "").strip()
                hv = str(it.get("hash") or "").strip().lower()
            else:
                key = str(it or "").strip()
                hv = ""
            if not key and not hv:
                continue
            hit = by_key.get(key) or by_key.get(hv)
            if hit is not None:
                sub = subs.get(str(hit.get("sub_id") or "")) or {}
                hk = str(hit.get("dedup_key") or hit.get("hash") or hit.get("path") or "")
                if hk and hk in seen:
                    continue
                seen.add(hk)
                cands.append((hit, sub))
                continue
            # 自添种子：直接按自添追踪触发，tmdb_id 没解析出来交给 inspect 兜底
            sa = self._selfadd_pending.get(hv) if hv else None
            if sa is not None:
                hk = str(sa.get("hash") or hv or "").strip().lower()
                if hk and hk in seen:
                    continue
                seen.add(hk)
                self._ingest_ask_notified.pop(hk, None)
                cands.append((self._selfadd_hit(hk, sa), {}))
            else:
                skipped.append(key or hv)
        if not cands:
            return {"ok": False,
                    "message": "没找到可处理的记录（可能已入库 / 被对账清掉 / 下载器里已没有这个任务）"}
        ok_cnt = 0
        fail_cnt = 0
        fails: list[str] = []
        for hit, sub in cands:
            try:
                ok, msg = self._ingest_hit_now(hit, sub)
            except Exception as exc:  # noqa: BLE001 - 单条失败不影响其它
                logger.warning(f"[{self.plugin_name}] 批量刮削单条失败：{type(exc).__name__}: {exc}")
                ok, msg = False, f"{type(exc).__name__}: {str(exc)[:80]}"
            if ok:
                ok_cnt += 1
                # v1.10.152：手动批量触发成功的自添 → 持久化「已确认」，不再发 QQ 确认
                hh = str(hit.get("hash") or "").strip().lower()
                if hh and hh in self._selfadd_pending:
                    sa = self._selfadd_pending[hh]
                    sa["confirmed"] = True
                    self._mark_selfadd_confirmed(hh, hit, sa)
            else:
                fail_cnt += 1
                name = str(hit.get("sub") or "这条资源")
                fails.append(f"《{name}》：{msg[:60]}")
        msg = f"已触发 {ok_cnt} 条刮削入库；跑完自动入库，稍等会从「下载中」消失"
        if fail_cnt:
            msg += f"；{fail_cnt} 条没触发成功"
            if fails:
                msg += "（" + "；".join(fails[:3]) + ("…" if len(fails) > 3 else "") + "）"
        if skipped:
            msg += f"；{len(skipped)} 条没找到可处理记录被跳过"
        return {"ok": ok_cnt > 0, "message": msg, "asked": ok_cnt,
                "skipped": len(skipped), "failed": fail_cnt}

    def api_probe(self) -> dict:
        """部署后自检：确认站点/下载器/调度器都通，便于排障。"""
        out: dict[str, Any] = {"ok": True, "enabled": self._enabled, "timezone": TZ}
        try:
            sites = self.bridge.list_sites()
            out["site_count"] = len(sites)
            out["active_site_count"] = sum(1 for s in sites if s.get("is_active"))
        except Exception as exc:
            out["site_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        try:
            out["downloaders"] = [d["name"] for d in self.bridge.list_downloaders()]
        except Exception as exc:
            out["downloader_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        try:
            out["searchable_count"] = len(self.bridge.searchable_domains())
        except Exception as exc:
            out["indexer_error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
        out["scheduler_running"] = bool(self._scheduler and self._scheduler.running)
        out["jobs"] = [j.id for j in (self._scheduler.get_jobs() if self._scheduler else [])]
        out["sub_count"] = len(self.store.subs())
        # QQ 图片链路自检：破图时先分清「补丁没装」还是「素材上传失败」
        try:
            out["qq_image"] = notify_image.status()
        except Exception as exc:  # noqa: BLE001
            out["qq_image"] = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        return out

    def api_debug(self) -> dict:
        """临时排障：导出下载器配置（host/path_mapping）与实时任务。"""
        from app.sdk.services import DownloaderHelper
        out: dict = {"ok": True}
        try:
            helper = DownloaderHelper()
            configs = helper.get_configs() or {}
            dlcfg = {}
            for name, conf in configs.items():
                cfg = conf.config if hasattr(conf, "config") else (conf.get("config") or {})
                dlcfg[name] = {
                    "type": str(getattr(conf, "type", "") or ""),
                    "default": bool(getattr(conf, "default", False)),
                    "host": str(cfg.get("host") or ""),
                    "username": str(cfg.get("username") or ""),
                    "save_path": str(cfg.get("save_path") or ""),
                    "category": str(cfg.get("category") or ""),
                    "path_mapping": cfg.get("path_mapping") or [],
                }
            out["downloader_configs"] = dlcfg
        except Exception as exc:
            out["downloader_config_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        # 逐下载器直接拿实例查任务，捕获真实异常
        per_dl = {}
        try:
            helper = DownloaderHelper()
            for name in (helper.get_configs() or {}).keys():
                try:
                    svc = helper.get_service(name=name)
                    inst = getattr(svc, "instance", None) if svc else None
                    if inst is None:
                        per_dl[name] = {"error": "instance None"}
                        continue
                    try:
                        raw = self.bridge._run_with_timeout(inst.get_torrents, 8.0, "查询下载器任务")
                        per_dl[name] = {}
                        is_tuple = isinstance(raw, tuple) and len(raw) == 2
                        if is_tuple:
                            raw, err = raw
                            per_dl[name]["tuple"] = True
                            per_dl[name]["err"] = str(err)[:100] if err else None
                        rows = list(raw) if raw is not None else []
                        per_dl[name]["rows"] = len(rows)
                        per_dl[name]["is_tuple"] = is_tuple
                        if rows:
                            r0 = rows[0]
                            if isinstance(r0, dict):
                                per_dl[name]["keys"] = sorted(r0.keys())[:25]
                                per_dl[name]["sample_hash"] = str(r0.get("hash") or r0.get("hashString") or "")[:20]
                            else:
                                per_dl[name]["row_type"] = type(r0).__name__
                                per_dl[name]["row_attrs"] = sorted([a for a in dir(r0) if not a.startswith("_")])[:25]
                                # 临时诊断：直接 getattr 关键字段原始值，看 TR 返回什么
                                raw_vals = {}
                                for f in ("hashString", "name", "labels", "done_date",
                                          "added_date", "download_dir", "seeders",
                                          "leechers", "peers", "doneDate", "addedDate"):
                                    try:
                                        raw_vals[f] = repr(getattr(r0, f, None))[:40]
                                    except Exception as exc:
                                        raw_vals[f] = f"<{type(exc).__name__}: {str(exc)[:30]}>"
                                per_dl[name]["raw_vals"] = raw_vals
                            # 逐 helper 测第一个 row，找抛异常的
                            helper_tests = {}
                            for hname, fn in [
                                ("_task_row_hash", self.bridge._task_row_hash),
                                ("_task_row_state", self.bridge._task_row_state),
                                ("_task_row_value_name", lambda r: self.bridge._task_row_value(r, ("name","title","torrent_name","name_string","display_name"))),
                                ("_task_row_value_save", lambda r: self.bridge._task_row_value(r, ("save_path","content_path","download_path","path"))),
                                ("_task_row_value_cat", lambda r: self.bridge._task_row_value(r, ("category","labels","tags"))),
                                ("_task_peer_count", lambda r: self.bridge._task_peer_count(r, ("num_complete","seeders","seed_count"), ("num_seeds",))),
                                ("_task_row_completed_at", self.bridge._task_row_completed_at),
                            ]:
                                try:
                                    v = fn(r0)
                                    helper_tests[hname] = {"ok": True, "val": str(v)[:30]}
                                except Exception as exc:
                                    helper_tests[hname] = {"ok": False, "err": f"{type(exc).__name__}: {str(exc)[:120]}"}
                            per_dl[name]["helper_tests"] = helper_tests
                            # 完整跑一遍 _task_full_rows_of，抓异常
                            try:
                                full = self.bridge._task_full_rows_of(inst)
                                per_dl[name]["task_full_rows_of"] = (None if full is None else len(full))
                            except Exception as exc:
                                per_dl[name]["task_full_rows_of_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                            try:
                                states = self.bridge._task_states_of(inst)
                                per_dl[name]["task_states_of"] = (None if states is None else len(states))
                            except Exception as exc:
                                per_dl[name]["task_states_of_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
                    except Exception as exc:
                        per_dl[name] = {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}
                except Exception as exc:
                    per_dl[name] = {"get_service_error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        except Exception as exc:
            out["per_dl_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        out["per_downloader"] = per_dl
        try:
            full = self._task_full_map()
            out["task_full"] = {k: (None if v is None else len(v)) for k, v in (full or {}).items()}
            out["task_full_sample"] = {}
            for k, v in (full or {}).items():
                if isinstance(v, dict):
                    items = list(v.items())[:3]
                    out["task_full_sample"][k] = [h for h, _ in items]
        except Exception as exc:
            out["task_full_error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        return out

    def api_meta_search(self, name: str = "", kind: str = "series") -> dict:
        """新建订阅时实时查 TMDB：列出同名作品的年份/类型/集数，供用户挑选。"""
        items = search_meta(name, kind or "series")
        return {"ok": True, "items": items,
                "message": "" if items else "TMDB 没找到同名作品，可以直接保存，之后在卡片上点「同步海报」再试"}

    def api_meta_advance(self, tmdb_id: int = 0, season: int | None = None) -> dict:
        """新建订阅的「下一步」信息：TMDB 下一集播出日期（推荐更新时间）+ 媒体库已入库集数。

        前端选中 TMDB 作品后调它一次，就能同时把「推荐哪天更新」和
        「媒体库里已经入库了哪几集」拿到手，补全其它集数用。
        """
        if not tmdb_id:
            return {"ok": True, "next_ep": None, "next_air_date": "",
                    "last_ep": None, "last_air_date": "", "eps": [], "library_eps": []}
        try:
            air = meta_air_dates(int(tmdb_id), season)
        except Exception as exc:
            logger.warning(f"[{self.plugin_name}] TMDB 播出日期失败：{type(exc).__name__}: {exc}")
            air = {}
        try:
            lib = meta_library_eps(int(tmdb_id), season)
        except Exception as exc:
            logger.warning(f"[{self.plugin_name}] 媒体库读取失败：{type(exc).__name__}: {exc}")
            lib = []
        try:
            hist = meta_transferred_eps(int(tmdb_id), season)
        except Exception as exc:
            logger.warning(f"[{self.plugin_name}] 转移历史读取失败：{type(exc).__name__}: {exc}")
            hist = []
        return {"ok": True,
                "next_ep": air.get("next_ep"), "next_air_date": air.get("next_air_date") or "",
                "last_ep": air.get("last_ep"), "last_air_date": air.get("last_air_date") or "",
                "eps": air.get("eps") or [], "library_eps": lib,
                # 真入库过（含已删）的集数合计：新建订阅时按这个提示从第几集补
                "delivered_eps": sorted({*lib, *hist})}

    def api_meta_refresh(self, payload: dict = Body(default={})) -> dict:
        """给所有订阅补/刷新 TMDB 海报与总集数；force=True 时连已有的也重查。

        顺手把「媒体库入库状态」也对齐一次：海报和入库是一件事的两半，
        用户点一次同步，看到的卡片就该是最新的（哪些已入库、哪些还没入库）。
        """
        force = bool((payload or {}).get("force"))
        updated = 0
        failed: list[str] = []
        for item in self.store.subs():
            if not force and item.get("poster_path"):
                continue
            meta = resolve_meta(item.get("name") or "", item.get("kind") or "series",
                                item.get("season"))
            if meta:
                fresh = self.store.set_meta(str(item.get("id") or ""), meta)
                self._refresh_schedule_cache(fresh or item)
                updated += 1
            else:
                failed.append(str(item.get("name") or ""))
        lib_changed = self._sync_libraries("（手动同步）")
        tail = (f"，{len(failed)} 条没认出来：{'、'.join(failed[:5])}" if failed else "")
        msg = f"已更新 {updated} 条海报"
        if lib_changed:
            msg += f"，入库状态刷新 {lib_changed} 条"
        return {"ok": True, "updated": updated, "failed": failed, "lib_changed": lib_changed,
                "message": msg + tail}

    # -------------------------------------------------- MP 自带订阅（导入 / 删除）
    # 用户原话：「mp 里面订阅了的弄一个可以复制到插件里面的，然后删除 mp 里面订阅的，这样方便点」。
    # 只做三件事：读 MP 的 subscribe 表 → 映射成本插件订阅落库 → 可选顺手删掉 MP 那条。
    _MP_KINDS = {"电影": "movie", "电视剧": "series"}
    _MP_STATES = {"R": "订阅中", "P": "待定", "S": "已暂停"}

    @staticmethod
    def _mp_site_ids(value: Any) -> list[int]:
        """MP 订阅的 sites 可能是 [34]、["34"] 或 '[34]' 字符串，统一成 int 列表。"""
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (TypeError, ValueError):
                value = [x for x in re.split(r"[,;\s]+", value) if x.strip()]
        out: list[int] = []
        for item in value or []:
            try:
                num = int(str(item).strip())
            except (TypeError, ValueError):
                continue
            if num > 0 and num not in out:
                out.append(num)
        return out

    @staticmethod
    def _mp_words(value: Any) -> str:
        """MP 的 include / exclude 是正则（如 (?=.*HHWEB)），只取字母数字词做包含匹配。"""
        words = [w for w in re.split(r"[^0-9A-Za-z\u4e00-\u9fff]+", str(value or ""))
                 if len(w) >= 2]
        return " ".join(dict.fromkeys(words))

    @staticmethod
    def _mp_rules(quality: Any, resolution: Any) -> dict:
        """MP 的画质正则翻译成本插件的多选规则：认得几个算几个，认不出就留空。"""
        text = f"{resolution or ''} {quality or ''}".lower()
        rules: dict[str, Any] = {}
        res = [v for v, keys in (("4k", ("2160", "4k", "uhd")), ("1080p", ("1080",)),
                                 ("720p", ("720",)), ("480p", ("480",)))
               if any(k in text for k in keys)]
        src = [v for v, keys in (("remux", ("remux",)),
                                 ("webdl", ("web-?dl", "webdl", "web-?rip", "webrip")),
                                 ("bluray", ("bluray", "blu-?ray", "bdrip")),
                                 ("hdtv", ("hdtv",)), ("dvd", ("dvd",)))
               if any(k in text for k in keys)]
        if res:
            rules["resolutions"] = res
        if src:
            rules["sources"] = src
        return rules

    def _mp_rows(self) -> list[Any]:
        """读 MP 自带订阅（subscribe 表）。

        优先直查库：`Subscribe.get_by_state` 就是 select 全表，不按用户过滤，
        结果最确定；官方 Oper 需要启动组合根配好事务执行器，读不到时再退回它。
        """
        try:
            from app.db import get_db
            from app.db import models as M

            db = next(get_db())
            return list(db.query(M.Subscribe).all())
        except Exception as exc:  # noqa: BLE001 - 老版本/表名不同再试 Oper
            logger.debug(f"[{self.plugin_name}] 直查 MP 订阅失败，改走 Oper：{type(exc).__name__}: {exc}")
        from app.db.oper.subscribe import SubscribeOper

        return list(SubscribeOper().list() or [])

    def _mp_site_map(self) -> dict[int, dict]:
        try:
            return {int(s["sid"]): s for s in self.bridge.list_sites() if s.get("sid")}
        except Exception:
            return {}

    def _mp_imported_map(self) -> dict[str, str]:
        """插件里已订阅的 TMDB ID → 插件订阅 id，用来给导入列表标「已导入」。"""
        out: dict[str, str] = {}
        for sub in self.store.subs():
            tid = str(sub.get("tmdb_id") or "")
            if tid:
                out[tid] = str(sub.get("id") or "")
        return out

    def _mp_item(self, row: Any, site_map: dict[int, dict],
                 imported: dict[str, str]) -> dict:
        """把一条 MP 订阅翻成前端能显示的扁平字典。"""
        def val(name: str, default: Any = "") -> Any:
            got = getattr(row, name, None)
            return default if got is None else got

        kind = self._MP_KINDS.get(str(val("type")), "series")
        tmdb_id = 0
        if str(val("media_source")).lower() in ("themoviedb", "tmdb"):
            try:
                tmdb_id = int(val("media_id", 0))
            except (TypeError, ValueError):
                tmdb_id = 0
        domains: list[str] = []
        names: list[str] = []
        for sid in self._mp_site_ids(val("sites", None)):
            site = site_map.get(sid) or {}
            domains.append(str(site.get("domain") or site.get("name") or sid))
            names.append(str(site.get("name") or site.get("domain") or sid))
        try:
            season = int(val("season", 0) or 0)
        except (TypeError, ValueError):
            season = 0
        state = str(val("state")).upper()
        try:
            total = int(val("total_episode", 0) or 0)
        except (TypeError, ValueError):
            total = 0
        try:
            start = int(val("start_episode", 0) or 0)
        except (TypeError, ValueError):
            start = 0
        try:
            lack = int(val("lack_episode", 0) or 0)
        except (TypeError, ValueError):
            lack = 0
        return {
            "id": int(val("id", 0) or 0),
            "name": str(val("name")).strip(),
            "year": str(val("year")),
            "kind": kind,
            "season": (season or 1) if kind == "series" else None,
            "tmdb_id": tmdb_id,
            "total_episode": total,
            "start_episode": start,
            "lack_episode": lack,
            "state": state,
            "state_text": self._MP_STATES.get(state, state or "未知"),
            "enabled": state == "R",
            "site_ids": domains,
            "site_names": names,
            "quality": str(val("quality")),
            "resolution": str(val("resolution")),
            "include": str(val("include")),
            "exclude": str(val("exclude")),
            "downloader": str(val("downloader")),
            "save_path": str(val("save_path")),
            "poster": str(val("poster")),
            "imported_id": imported.get(str(tmdb_id), "") if tmdb_id else "",
        }

    def api_mp_subs(self) -> dict:
        """列出 MP 自带订阅，标出插件里是否已经导入过（按 TMDB ID 判重）。"""
        try:
            rows = self._mp_rows()
        except Exception as exc:
            return {"ok": False, "items": [],
                    "message": f"读取 MP 订阅失败：{type(exc).__name__}: {str(exc)[:160]}"}
        site_map = self._mp_site_map()
        imported = self._mp_imported_map()
        items: list[dict] = []
        for row in rows:
            try:
                items.append(self._mp_item(row, site_map, imported))
            except Exception as exc:  # noqa: BLE001 - 单条脏数据不影响整表
                logger.debug(f"[{self.plugin_name}] 解析 MP 订阅失败：{type(exc).__name__}: {exc}")
        items.sort(key=lambda x: x["id"])
        return {"ok": True, "items": items,
                "message": "" if items else "MP 里没有订阅任务，不需要导入"}

    def api_mp_import(self, payload: dict = Body(default={})) -> dict:
        """把勾选的 MP 订阅复制成插件订阅；remove=True 时顺手删掉 MP 那条。"""
        data = payload or {}
        ids: list[int] = []
        for raw in data.get("ids") or []:
            try:
                num = int(str(raw).strip())
            except (TypeError, ValueError):
                continue
            if num > 0 and num not in ids:
                ids.append(num)
        if not ids:
            return {"ok": False, "message": "请先勾选要导入的 MP 订阅"}
        remove = bool(data.get("remove"))
        with_library = data.get("with_library") is not False
        try:
            rows = {int(getattr(r, "id", 0) or 0): r for r in self._mp_rows()}
        except Exception as exc:
            return {"ok": False,
                    "message": f"读取 MP 订阅失败：{type(exc).__name__}: {str(exc)[:160]}"}
        site_map = self._mp_site_map()
        imported, removed = 0, 0
        notes: list[str] = []
        for sid in ids:
            row = rows.get(sid)
            if row is None:
                notes.append(f"#{sid} MP 里已经没有了")
                continue
            ok, note = self._import_one_mp_sub(sid, row=row, site_map=site_map,
                                               remove=remove, with_library=with_library)
            if ok:
                imported += 1
                if remove:
                    removed += 1
            elif note:
                notes.append(note)
        self._rebuild_jobs()
        head = f"已导入 {imported} 条订阅"
        if remove:
            head += f"，并从 MP 删除 {removed} 条"
        if notes:
            head += "；" + "、".join(notes[:5])
        return {"ok": imported > 0, "imported": imported, "removed": removed,
                "notes": notes, "message": head if imported else (head or "没有可导入的订阅")}

    def _import_one_mp_sub(self, sid: int, *, row: Any = None,
                           site_map: dict | None = None, remove: bool = False,
                           with_library: bool = True) -> tuple[bool, str]:
        """把一条 MP 订阅（subscribe 表行）复制成插件订阅。返回 (成功, 备注)。

        供「从 MP 导入」和「接管探索页的订阅」两条路共用：字段映射、媒体库台账
        补全、TMDB 元数据、可选的删除 MP 那条，全在这里收口。
        """
        site_map = site_map if site_map is not None else self._mp_site_map()
        if row is None:
            try:
                row = next((r for r in self._mp_rows()
                            if int(getattr(r, "id", 0) or 0) == int(sid)), None)
            except Exception as exc:
                return False, f"#{sid} 读取 MP 订阅失败：{type(exc).__name__}"
        if row is None:
            return False, f"#{sid} MP 里已经没有了"
        try:
            item = self._mp_item(row, site_map, {})
        except Exception as exc:
            return False, f"#{sid} 解析失败：{type(exc).__name__}"
        if not item["name"]:
            return False, f"#{sid} 没有名字，跳过"
        # 固定设置兜底：MP 那条没设站点/规则时，套用「固定设置」里的默认站点与默认规则，
        # 避免导入后站点空着、规则全空，用户还得手动补。MP 设了就优先用 MP 的。
        defaults = self.store.defaults() or {}
        default_sites = [str(x) for x in (defaults.get("site_ids") or []) if str(x or "").strip()]
        default_rules = defaults.get("rules") or {}
        mp_sites = item["site_ids"] or []
        mp_rules = self._mp_rules(item["quality"], item["resolution"]) or {}
        body = {
            "name": item["name"],
            "kind": item["kind"],
            "season": item["season"],
            "site_ids": mp_sites or default_sites,
            # MP 的 start_episode 是「接下来要补的集」，语义和本插件的 ep_start 一致
            "ep_start": item["start_episode"] or 1,
            "ep_end": item["total_episode"] or None,
            "include_words": self._mp_words(item["include"]),
            "exclude_words": self._mp_words(item["exclude"]),
            "rules": mp_rules or default_rules,
            "downloader_id": item["downloader"] or "",
            "save_path": item["save_path"] or "",
            "notify": True,
            # 导入后自动启用：用户「复制过来」就是要它开始追，不再继承 MP 那条的停用状态
            "enabled": True,
        }
        try:
            sub = self.store.upsert_sub(body)
        except Exception as exc:
            return False, f"{item['name']} 落库失败：{str(exc)[:60]}"
        # 媒体库已入库 + 转移历史（真入库过，含已删）的集并进台账
        if with_library and item["tmdb_id"]:
            try:
                done = set(meta_library_eps(int(item["tmdb_id"]), item["season"]) or [])
                done.update(meta_transferred_eps(int(item["tmdb_id"]), item["season"]) or [])
                if done:
                    self.store.mark_delivered(str(sub.get("id") or ""), sorted(done))
            except Exception as exc:  # noqa: BLE001 - 媒体库读不到不影响导入
                logger.debug(f"[{self.plugin_name}] 导入时读媒体库/转移历史失败：{type(exc).__name__}: {exc}")
        try:
            sub2 = self._fill_meta(self.store.get_sub(str(sub.get("id") or "")) or sub,
                                   int(item["tmdb_id"]) or None)
            self._refresh_schedule_cache(sub2)
        except Exception:
            pass
        note = ""
        if remove and not self._mp_delete_one(sid):
            note = f"{item['name']} 已导入，但 MP 那条没删掉"
        return True, note

    def _mp_delete_one(self, sid: int) -> bool:
        """删 MP 那一条订阅：优先走官方 Oper（会维护缓存与一致性），失败再直删。"""
        try:
            from app.db.oper.subscribe import SubscribeOper

            SubscribeOper().delete(int(sid))
            return True
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[{self.plugin_name}] SubscribeOper 删除失败，改直删：{type(exc).__name__}: {exc}")
        try:
            from app.db import get_db
            from app.db import models as M

            db = next(get_db())
            hit = db.query(M.Subscribe).filter(M.Subscribe.id == int(sid)).delete()
            db.commit()
            return bool(hit)
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{self.plugin_name}] 删除 MP 订阅 {sid} 失败：{type(exc).__name__}: {exc}")
            return False

    def api_mp_delete(self, payload: dict = Body(default={})) -> dict:
        """只删 MP 里的订阅（不动插件）。"""
        ids: list[int] = []
        for raw in (payload or {}).get("ids") or []:
            try:
                num = int(str(raw).strip())
            except (TypeError, ValueError):
                continue
            if num > 0 and num not in ids:
                ids.append(num)
        if not ids:
            return {"ok": False, "message": "没有指定要删除的 MP 订阅", "removed": 0}
        done: list[int] = []
        failed: list[int] = []
        for sid in ids:
            ok = self._mp_delete_one(sid)
            (done if ok else failed).append(sid)
        text = f"已从 MP 删除 {len(done)} 条" if done else "删除失败"
        if failed:
            text += f"，{len(failed)} 条没删掉（#{'、#'.join(map(str, failed[:5]))}）"
        return {"ok": bool(done), "removed": len(done), "failed": failed,
                "message": text}

    def api_sub_save(self, payload: dict = Body(default={})) -> dict:
        try:
            payload = dict(payload or {})
            # 固定设置兜底：新建订阅（或老前端没传站点/规则）时带上默认站点与规则。
            # 已有订阅走 id 分支，完全不受固定设置影响。
            if not payload.get("id"):
                defaults = self.store.defaults()
                if not payload.get("site_ids") and defaults.get("site_ids"):
                    payload["site_ids"] = list(defaults["site_ids"])
                if payload.get("rules") is None and defaults.get("rules"):
                    payload["rules"] = dict(defaults["rules"])
            wanted_id = payload.get("tmdb_id")
            # 媒体库补全：前端带上「媒体库已入库集数」，并入台账，订阅只补缺失的
            library_eps = payload.pop("library_eps", None)
            old = self.store.get_sub(str(payload.get("id") or ""))
            sub = self.store.upsert_sub(payload)
            # 订阅里填的保存目录同样进历史：下次新建订阅/找资源直接下拉选
            self.store.remember_save_path(str(sub.get("save_path") or ""))
            if library_eps:
                try:
                    eps = [int(x) for x in library_eps if str(x).strip().isdigit()]
                    if eps:
                        sub = self.store.mark_delivered(str(sub.get("id") or ""), eps) or sub
                except (TypeError, ValueError):
                    pass
            if wanted_id:
                # 用户点选过候选：按 TMDB ID 取，避免同名再认错
                sub = self._fill_meta(sub, int(wanted_id))
            elif self._meta_stale(sub, old):
                # 新建或改了名字/季数时顺手查一次，卡片立刻就有海报和总集数
                sub = self._fill_meta(sub)
            # 缓存媒体库已入库集数 + 补默认推荐更新日（卡片 / 执行时间展示用）
            sub = self._refresh_schedule_cache(sub)
            self._rebuild_jobs()
            item = {**sub, "rules_summary": parse_rules(sub.get("rules")).summary()}
            item["fallback_summary"] = " → ".join(rs.summary() for _, rs in rule_chain(sub)[1:])
            item["done_eps"] = len(sub.get("delivered_eps") or [])
            item["poster_url"] = meta_poster_url(sub.get("poster_path"))
            return {"ok": True, "item": item}
        except (ValueError, TypeError) as exc:
            return {"ok": False, "message": str(exc)}
        except Exception as exc:
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:200]}"}

    def api_sub_delete(self, payload: dict = Body(default={})) -> dict:
        sid = str((payload or {}).get("id") or "")
        ok = self.store.delete_sub(sid)
        self._rebuild_jobs()
        return {"ok": ok, "message": "" if ok else "订阅不存在"}

    def api_sub_toggle(self, payload: dict = Body(default={})) -> dict:
        data = payload or {}
        item = self.store.set_enabled(str(data.get("id") or ""), bool(data.get("enabled")))
        self._rebuild_jobs()
        return {"ok": bool(item), "message": "" if item else "订阅不存在"}

    def api_sub_archive(self, payload: dict = Body(default={})) -> dict:
        """手动把订阅挪进「已完结」，或从「已完结」恢复回「订阅中」。

        自动归档只在「区间下完 + TMDB 播完」时发生；这里给用户一个手动阀门：
        想提前归档（不想再补了），或归档后想重新补，都能一键切换。
        """
        data = payload or {}
        sid = str(data.get("id") or "")
        archived = bool(data.get("archived", True))
        item = self.store.set_archived(sid, archived)
        if not item:
            return {"ok": False, "message": "订阅不存在"}
        self._retry_state.pop(sid, None)
        self._cancel_retry(sid)
        self._rebuild_jobs()
        gap = self._gap_eps(item) if archived else []
        return {"ok": True, "archived": archived,
                "message": (f"已移入「已完结」，还缺 {len(gap)} 集，会自动补齐后停止"
                            if gap else ("已移入「已完结」，不再补搜" if archived
                                         else "已恢复到「订阅中」，会按计划继续补搜"))}

    def api_sub_run(self, payload: dict = Body(default={})) -> dict:
        """立即试运行：放后台线程立即返回，避免同步搜索让前端超时误报失败。

        之前这里同步调 _run_sub，站点多/搜索慢时请求可能几十秒，浏览器或
        网关等不到响应就断开，页面提示「执行失败」，但服务端实际跑完并
        提交成功（用户反馈：点立即执行提示失败，实际却下下去了）。

        特别注意：绝不能把 store.logs()[0] 当「本轮结果」回给前端。后台线程才
        刚启动，日志里最新一条几乎必然是别的订阅上一轮的记录，弹窗会串台
        （用户反馈：新建「空枪」保存并执行，却弹出「第 23 集还没更新…」）。
        本轮真正的结果由 _run_sub 写日志并走订阅通知，这里只回执状态。
        """
        sid = str((payload or {}).get("id") or "")
        sub = self.store.get_sub(sid)
        if not sub:
            return {"ok": False, "message": "订阅不存在"}
        if sub.get("archived") and not self._gap_eps(sub):
            # 已完结且缺口已补齐：拦在这里给个明确提示，别让用户以为点了没用
            return {"ok": False,
                    "message": "这条订阅已完结且区间已补齐，无需再下载。要重下请先在「已完结」里点「恢复到订阅中」"}
        item = next((s for s in self.store.public_subs() if s.get("id") == sid), {})
        running = self._start_sub_bg(sid)
        if not running:
            return {"ok": True, "running": False, "name": sub.get("name") or "",
                    "message": "该订阅已在执行中，稍候按订阅通知看结果", "item": item}
        return {"ok": True, "running": True, "name": sub.get("name") or "",
                "message": "已在后台执行一轮，完成后会按订阅通知发送结果", "item": item}

    def api_sub_reset(self, payload: dict = Body(default={})) -> dict:
        """清空补搜进度，让订阅从起始集重新补。

        v1.10.93：以前只清 delivered_eps 台账，界面「已下载资源」和「运行记录」
        还留着旧的「280~338 已下 59 集」等残留，且 _sync_library 下一轮又会把
        媒体库里旧的下过集并回台账，目标立刻跳回 289，清空形同虚设
        （用户 12-21 反馈「点清空没有清空日志或者已下载的资源…一直在289徘徊」）。
        现在一并清掉「已下载资源」记录与运行记录，并置 delivered_reset 让
        _sync_library 在新下集越过旧水位前不并回旧集，真正从起始集重新补。
        """
        sid = str((payload or {}).get("id") or "")
        item = self.store.reset_delivered(sid)
        if not item:
            return {"ok": False, "message": "订阅不存在"}
        self.store.clear_hits_for_sub(sid)      # 清空这条订阅的「已下载资源」
        self.store.clear_logs_for_sub(sid)      # 清空这条订阅的「运行记录」
        self._retry_state.pop(sid, None)
        self._cancel_retry(sid)
        # 清空进度就是想重新补：顺手从「已完结」放回「订阅中」
        if item.get("archived"):
            self.store.set_archived(sid, False)
            self._rebuild_jobs()
        return {"ok": True, "message": "已清空补搜进度（含已下载资源与运行记录），之后从起始集重新补"}

    @staticmethod
    def _seen_eps(items: list[dict], sub: dict) -> set[int]:
        """结果里能认出来的集号（整季包按覆盖集数展开）。"""
        seen: set[int] = set()
        for it in items or []:
            if not isinstance(it, dict):
                continue
            text = f"{it.get('title') or ''} {it.get('description') or ''}"
            # 电影 / 剧场版不是剧集：不能把它的片名数字或「第二部」当成集号
            if looks_like_movie(text):
                continue
            pack, covered = episode_coverage(
                text, sub.get("ep_start"), sub.get("ep_end"), sub.get("total_eps"))
            if pack:
                # 整季包只按覆盖集数记；范围在订阅区间外（covered 为空）时不能
                # 退回 parse_episode，否则「第001-118集」会被认成一个单集号。
                if covered:
                    seen.update(int(x) for x in covered)
                continue
            ep = parse_episode(text)
            if ep:
                seen.add(int(ep))
        return seen

    @classmethod
    def _targets_in_truncated_tail(cls, items: list[dict], sub: dict,
                                   targets: Iterable[int]) -> bool:
        """待补集里是否有「比结果中最大集号更早、却没出现」的集。

        站点搜索按新到旧排，多版本剧集几百条时浏览只取前一批，更早的集会被
        条数上限截断；这种缺口要扩大翻页上限才能捞到。最新一集还没出种时
        （缺集号 > 已搜到的最大集号）不算截断，不深挖。
        """
        seen = cls._seen_eps(items, sub)
        if not seen:
            return False
        missing = [int(ep) for ep in (targets or []) if int(ep) not in seen]
        if not missing:
            return False
        return min(missing) < max(seen)

    def _merge_site_browse(self, result: dict, domains: list[str],
                           keyword: str, limit: int) -> int:
        """把站点「浏览」直搜结果并进一次搜索结果，共用同一个下载 token。

        SearchChain.search_by_title 要先认 TMDB 作品、再按作品信息与规则 / 促销
        过滤，站点里明明有的资源常被识别层筛掉（用户实测站点 179 条、插件只出
        一部分）。找资源预览与订阅补搜都要「站点能收到的资源」，所以额外按
        关键词直搜站点并去重合并；原始 TorrentInfo 并进 ``result["token"]`` 的
        缓存，下载时照常走 DownloadChain.download_torrent。返回新增条数。
        """
        browse = getattr(self.bridge, "browse", None)
        if not callable(browse):
            return 0
        try:
            extra = browse(domains, keyword, limit) or {}
        except Exception as exc:  # noqa: BLE001 - 直搜失败不影响主搜索结果
            logger.debug(f"[{self.plugin_name}] 站点直搜跳过：{type(exc).__name__}: {exc}")
            return 0
        if not isinstance(extra, dict):
            return 0
        errs = extra.get("errors")
        if isinstance(errs, list) and errs:
            result["errors"] = list(result.get("errors") or []) + errs
        extra_items = extra.get("items")
        if not isinstance(extra_items, list) or not extra_items:
            return 0
        raw_extra = extra.get("raw")
        cache = getattr(self.bridge, "cache", None)
        if isinstance(raw_extra, dict) and cache and hasattr(cache, "extend"):
            cache.extend(result.get("token", ""), raw_extra)
        seen = {it.get("key") for it in result["items"] if isinstance(it, dict)}
        added = 0
        for it in extra_items:
            if isinstance(it, dict) and it.get("key") not in seen:
                result["items"].append(it)
                seen.add(it.get("key"))
                added += 1
        return added

    def api_search(self, payload: dict = Body(default={})) -> dict:
        data = payload or {}
        try:
            domains = [str(x) for x in (data.get("domains") or []) if str(x).strip()]
            sub: dict[str, Any] = {}
            if data.get("sub_id"):
                sub = self.store.get_sub(str(data["sub_id"])) or {}
            if not domains:
                domains = sub.get("site_ids") or []
            if not domains:
                return {"ok": False, "message": "请先勾选要搜索的站点"}
            keyword = str(data.get("keyword") or "").strip()
            # 找资源是手动一页页看、要「条数全」：站点自带搜索能出上百条，
            # 而定时补搜的 _max_results 默认只有 50，拿来预览会漏掉大半。
            # 预览放开到更高上限（配置值不够就取 500），让站点搜到多少列多少；
            # 后台定时补搜仍用 _max_results，不拖慢自动任务。
            limit = self._max_results
            if data.get("preview"):
                limit = max(limit, 500)
            result = self.bridge.search(domains, keyword, limit)
            # 站点自带「浏览」能搜到的资源，search_by_title 常因 TMDB 识别 / 规则 /
            # 促销过滤漏掉（用户实测站点 179 条、插件只出一部分）。找资源是手动
            # 一页页挑，额外按关键词直搜站点，把站点里能收到的资源一并列出。
            if data.get("preview"):
                self._merge_site_browse(result, domains, keyword, limit)
            rules = data.get("rules")
            if rules is None:
                rules = sub.get("rules")
            known = set() if data.get("preview") else self.store.hit_keys()
            pseudo = {
                "include_words": data.get("include_words") or sub.get("include_words", ""),
                "exclude_words": data.get("exclude_words") or sub.get("exclude_words", ""),
                "ep_start": sub.get("ep_start"), "ep_end": sub.get("ep_end"),
                "season": sub.get("season"),
                "kind": sub.get("kind", "series"), "rules": rules,
            }
            passed, rejected = filter_candidates(pseudo, result["items"], known,
                                                 rules_override=rules)
            # 「找资源」也按同站上次用的规则排：手挑的时候第一眼看到的就是平时下惯的那种
            prefs = self.store.prefs()
            passed = sort_candidates(passed, prefs)
            return {"ok": True, "token": result["token"], "items": passed + rejected,
                    "passed": len(passed), "errors": result["errors"],
                    "pref": pref_summary(prefs, domains)}
        except Exception as exc:
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:200]}"}

    def api_download(self, payload: dict = Body(default={})) -> dict:
        data = payload or {}
        try:
            keys = [str(x) for x in (data.get("keys") or [])]
            if not keys:
                return {"ok": False, "message": "请先勾选资源"}
            result = self.bridge.submit(
                str(data.get("token") or ""), keys,
                str(data.get("downloader") or ""), str(data.get("category") or ""),
                str(data.get("save_path") or ""),
            )
            # 保存目录填过一次就记住：下次下拉直接选，省得手打（「观影」打成「观察」这种）
            self.store.remember_save_path(str(data.get("save_path") or ""))
            # 手动下载也要留痕 + 推通知：用户反馈过「找资源里下完了，QQ 一点动静没有」
            titles = data.get("titles") or {}
            # 前端顺手带上所选资源的 attrs：下完就记住这个站的编码/分辨率，下次同站优先
            detail = {str(it.get("key")): it for it in (data.get("items") or [])
                      if isinstance(it, dict)}
            src = str(data.get("sub") or "").strip() or "手动下载"
            # 找资源手动挑种子也要带上作品身份：后面「下载中 / 已下载资源」对账
            # 全靠 tmdb_id + kind + season 查媒体库有没有真入库，缺了就只能一直挂待入库。
            kind = "movie" if str(data.get("kind") or "") == "movie" else "series"
            try:
                tmdb_id = int(data.get("tmdb_id") or 0)
            except (TypeError, ValueError):
                tmdb_id = 0
            season = data.get("season")
            if kind == "movie" or season in (None, ""):
                season = None
            else:
                try:
                    season = int(season)
                except (TypeError, ValueError):
                    season = None
            show = str(data.get("show") or src or "").strip()
            accepted = []
            for row in result.get("results", []):
                if not row.get("ok"):
                    continue
                title = titles.get(row["key"]) or row["key"]
                accepted.append(title)
                extra = detail.get(str(row["key"])) or {}
                extra = dict(extra) if isinstance(extra, dict) else {}
                extra["title"] = title
                self.store.remember_pref(extra.get("domain") or extra.get("site"),
                                         extra.get("attrs"), title)
                # 手动下载以前只记标题/下载器/哈希，站点、分辨率、集数全丢了；
                # 找资源页会把种子信息一起带过来，统一走 _hit_extra 记全。
                row_season = season
                if row_season is None and kind != "movie":
                    # 没显式带季号就从种子标题里认（S02E05 / 第2季）：对账按季查媒体库
                    try:
                        row_season = parse_season(title)
                    except Exception:  # noqa: BLE001 - 认不出季就按全季并集查
                        row_season = None
                hit_row = {
                    "sub_id": str(data.get("sub_id") or ""), "sub": src,
                    "show": show, "tmdb_id": tmdb_id, "kind": kind,
                    "season": row_season,
                    "dedup_key": row["key"], "title": title,
                    "downloader": result.get("downloader"), "status": "submitted",
                    # 手动挑的也要能被整理自检盯上（认错片一样自动重整）
                    "hash": row.get("hash") or "", "path": row.get("path") or "",
                    **_hit_extra(extra),
                }
                self.store.add_hit(hit_row)
                try:
                    # v1.10.153：找资源 / 收资源模块提交 → 记来源账本
                    self._record_origin(hit_row)
                except Exception as exc:  # noqa: BLE001 - 记账失败不影响提交
                    logger.debug(f"[{self.plugin_name}] 来源账本记录失败："
                                 f"{type(exc).__name__}: {exc}")
            if accepted:
                lines = [f"来源：{src}",
                         f"下载器：{result.get('downloader') or '默认'}"]
                # 下几条就列几条（以前只列前 3 条）；太长自动分多条发完
                for title in accepted:
                    lines.append(f"资源：{title}")
                self._notify_long(f"✅ 已提交下载｜{src} {len(accepted)} 条", lines)
            return result
        except Exception as exc:
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:200]}"}

    def api_pref_clear(self) -> dict:
        """清空「同站按上次规则优先」的记忆，回到纯做种数排序。"""
        try:
            self.store.clear_prefs()
            return {"ok": True, "message": "已清空站点资源偏好"}
        except Exception as exc:
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:200]}"}

    def api_defaults_save(self, payload: dict = Body(default={})) -> dict:
        """保存「固定设置」：新建订阅默认用哪几个站点、什么资源规则。

        只写入插件数据，不改任何已有订阅；前端下一次新建订阅 / 打开找资源
        时把它当初始值，单个订阅里改了也只影响那一条。
        """
        try:
            data = self.store.save_defaults(payload or {})
            auto_text = (f" · 下载满 {data.get('auto_delete_hours')} 小时自动删除：开"
                         if data.get("auto_delete") else " · 下载超时自动删除：关")
            watch = data.get("watch_downloaders") or []
            watch_text = (" · 关注下载器：" + "、".join(watch)
                          if watch else " · 关注下载器：未勾选（不读取下载器任务）")
            return {"ok": True, "defaults": data,
                    "message": f"已保存常用站点 {len(data.get('fav_site_ids') or [])} 个"
                               f" · 默认自带 {len(data.get('site_ids') or [])} 个"
                               + auto_text + watch_text}
        except Exception as exc:
            return {"ok": False, "message": f"{type(exc).__name__}: {str(exc)[:200]}"}

    # --------------------------------------------- 远程入口（智能助手 / QQ / 微信等）
    @staticmethod
    def _remote_key(channel=None, source=None, user=None) -> str:
        """同一个聊天窗口的「选候选 / 选资源」状态按这个键隔离。"""
        return f"{channel}|{source}|{user}"

    @staticmethod
    def _norm_channel(channel):
        """渠道标识统一成宿主的 NotificationChannel 枚举。

        宿主的 ``supports_markdown`` 内部是 ``{枚举: 能力}`` 查表，直接塞字符串
        ``"feishu"`` 会永远查不到、一律返回 False——排版就白做了。消息链上传下来
        的一般已经是枚举，但 HTTP 上报/老宿主/自己拼的字符串也得认。
        """
        if channel is None:
            return None
        try:
            from app.schemas.notification import NotificationChannel as _NC
        except Exception:  # noqa: BLE001 - 老宿主没有这个枚举
            return channel
        if isinstance(channel, _NC):
            return channel
        raw = str(getattr(channel, "value", channel) or "").strip()
        low = raw.lower()
        if not low:
            return None
        for member in _NC:
            if low in (member.name.lower(), str(member.value).strip().lower()):
                return member
        return None  # 认不出来的渠道按纯文本发，别猜

    @classmethod
    def _chan_caps(cls, channel) -> Tuple[bool, bool]:
        """这个渠道能不能吃 Markdown 卡片 / 能不能带可点按钮。

        宿主把能力表放在 ``app/application/messaging/interaction``：飞书/TG/Slack 都
        支持「卡片 + 按钮」，QQ 只支持按钮，微信两个都不支持。拿不到就一律按纯文本，
        保证在任何宿主版本上都不会因为排版把消息发不出去。
        """
        try:
            from app.application.messaging.interaction import (
                supports_interaction_buttons, supports_markdown)

            chan = cls._norm_channel(channel)
            return bool(supports_markdown(chan)), bool(supports_interaction_buttons(chan))
        except Exception:  # noqa: BLE001 - 老宿主没有这套能力表
            return False, False

    def _reply_style(self, channel) -> str:
        """这次回复用哪一档排版：``md`` / ``qq`` / ``plain``。

        - QQ 走 ``qqbot.py``：正文是 Markdown 传输，但宿主 ``_escape_markdown`` 会把
          ``* _ [ ]`` 转义掉（``**加粗**`` 变成字面量）、表格也不渲染；唯一的加粗是
          「消息标题」那一行。所以 QQ 单独一档：标题当小标题、正文 ``｜`` 分列。
        - 飞书 / TG / Slack：完整 Markdown（卡片 / MarkdownV2）。
        - 其余（微信、WebPush……）：老样子纯文本。
        """
        chan = self._norm_channel(channel)
        if chan is not None:
            raw = str(getattr(chan, "value", chan) or "").strip().lower()
            if raw == "qq":
                return remote_ui.STYLE_QQ
        markdown, _ = self._chan_caps(chan)
        return remote_ui.STYLE_MD if markdown else remote_ui.STYLE_PLAIN

    @contextlib.contextmanager
    def _reply_scope(self, channel=None):
        """一次回复的排版上下文：决定渲染函数出哪一档排版。"""
        prev = remote_ui.begin_reply(style=self._reply_style(channel))
        try:
            yield
        finally:
            remote_ui.end_reply(prev)

    def _run_remote_command(self, arg: str, channel=None, source=None, user=None,
                            action: str = "ptsub_subscribe") -> None:
        """远程命令总入口：按 action 分发到订阅 / 找资源 / 列订阅。"""
        key = self._remote_key(channel, source, user)
        with self._reply_scope(channel):
            try:
                if action == "ptsub_list":
                    text = self._remote_list(key=key)
                elif action == "ptsub_find":
                    text = self.remote_find(arg, key=key)
                else:
                    text = self.remote_sub(arg, key=key)
            except Exception as exc:  # noqa: BLE001 - 远程入口不能把宿主拖崩
                logger.warning(f"[{self.plugin_name}] 远程命令处理失败：{type(exc).__name__}: {exc}")
                text = f"处理失败：{type(exc).__name__}: {str(exc)[:120]}"
            # 必须在 _reply_scope 里发：图片/按钮挂在本次回复的线程上下文上，
            # 出了 with 就已经还原了。
            self._remote_post(channel, source, user, text)

    def _remote_post(self, channel=None, source=None, user=None, text: str = "",
                     username=None, buttons=None) -> None:
        """把结果回发给触发入口（QQ / TG / 微信等），与 MP 原生交互回复完全一致。

        关键点（对照 ``app/chain/interaction.py`` 的原生回复）：

        - 正文走 ``title``：QQ / TG 等渠道按聊天消息渲染，``text`` 在部分渠道会被截断或折叠；
        - ``save_history=False``：这是交互回执，不该混进「设置 → 通知」历史；
        - 带上 ``username``：部分渠道按昵称展示；
        - 不附加插件页链接：避免在聊天里显示成一张通知卡片。

        失败时退回插件通知链路（``_PluginBase.post_message``），再失败只记日志，
        绝不影响业务本身。

        另外：渲染流程可能把「还要接着发的几条」挂在线程上下文的待发队列里
        （多部同名时一部一条、各带一张海报），这里先发主消息，再依次发队列。
        """
        if not text and not remote_ui.peek_outbox():
            return
        # 图片、按钮、待发队列都挂在本次回复的线程上下文里（认片屏的海报）。
        image = remote_ui.take_image()
        # 按钮由渲染流程挂在线程上下文里（例如资源列表的 1/2/3、订阅详情的三连操作）；
        # 只在这条主消息上取一次，队列里的卡片不重复取。
        rows = buttons if buttons is not None else remote_ui.take_buttons()
        queue = remote_ui.take_outbox()
        self._post_one(channel, source, user, text, username=username,
                       image=image, rows=rows)
        # 「多部同名」认片：主消息只是总述，后面一部一条接着发、各带自己的海报
        # （QQ 一条消息只能带一张图）。某条失败只记日志，不影响后面几条。
        for one in queue:
            self._post_one(channel, source, user, str(one.get("text") or ""),
                           username=username, image=str(one.get("image") or ""),
                           rows=None)

    def _post_one(self, channel=None, source=None, user=None, text: str = "",
                  username=None, image: str = "", rows=None) -> None:
        """真正发一条消息：首行当标题、其余当正文。"""
        if not text:
            return
        markdown, button_ok = self._chan_caps(channel)
        style = self._reply_style(channel)
        qq = style == remote_ui.STYLE_QQ
        # 按钮由渲染流程挂在线程上下文里（例如资源列表的 1/2/3、订阅详情的三连操作）；
        # 渠道不支持按钮就丢掉，文字里本来就写了「回 1」的用法，不影响可用性。
        #
        # QQ 要单独挡：宿主能力表写着 INLINE_BUTTONS / CALLBACK_QUERIES，但
        # ``modules/qqbot/module.py::post_message`` 根本没把 ``message.buttons`` 传给
        # ``send_msg``，也没有 INTERACTION_CREATE 处理器——挂上去既不会显示、点了也
        # 没人接。所以 QQ 一律不挂按钮，全靠正文里那句「回 1」。
        if not button_ok or qq:
            rows = None
        # 首行当标题、其余当正文。
        #
        # 关键：QQ / qqmsg 这类渠道会把 ``title`` 和 ``text`` 拼成
        # ``caption = f"*{title}*\n{text}"``。markdown 的 `*...*` 强调块一旦跨行，
        # 块内所有 `\n` 都会被折叠成空格——整份资源列表就挤成一大段（用户实测）。
        # 把正文挪到 text 字段后，正文落在 `*` 外面，`\n` 才按行渲染；标题也正好
        # 只占一行，不再重复正文。
        #
        # QQ 官方机器人（qqbot.py）则相反：标题被宿主包成 ``**粗体**`` 单独一段，
        # 正文里的 ``* _ [ ]`` 会被转义。所以 QQ 档的「标题行」就是它，其余全进正文。
        head, _, body = text.partition("\n")
        head = head.strip()
        body = body.strip("\n")
        # 行尾两个空格 = markdown 硬换行：即便渠道把普通 `\n` 折叠成空格，
        # 硬换行仍会断行；单行消息不受影响（body 为空时不加）。
        # 已经能渲染 Markdown 的渠道（飞书卡片等）保持原样——多出来的两个空格会
        # 在表格和列表末尾留下看不见的尾巴。QQ 没有表格，保留硬换行更保险
        # （这台机器人上已验证能按行显示）。
        if body and not markdown:
            body = body.replace("\n", "  \n")
        try:
            from app.schemas.message import Message as _Message

            kwargs = dict(channel=channel, source=source, userid=user, username=username,
                          title=head, text=body or None, save_history=False)
            if image:
                kwargs["image"] = image
            if rows:
                try:
                    self.chain.post_message(_Message(buttons=rows, **kwargs))
                except TypeError:  # 老宿主 Message 没有 buttons 字段
                    self.chain.post_message(_Message(**kwargs))
            else:
                self.chain.post_message(_Message(**kwargs))
            return
        except Exception as exc:  # noqa: BLE001 - 消息模型不可用时退回通知链路
            logger.debug(f"[{self.plugin_name}] 直发回复不可用，退回通知链路：{type(exc).__name__}: {exc}")
        try:
            kwargs = dict(channel=channel, source=source, userid=user, username=username,
                          title=head, text=body)
            if image:
                kwargs["image"] = image
            if rows:
                try:
                    self.post_message(buttons=rows, **kwargs)
                except TypeError:
                    self.post_message(**kwargs)
            else:
                self.post_message(**kwargs)
        except Exception as exc:  # noqa: BLE001 - 回执失败不影响订阅
            logger.warning(f"[{self.plugin_name}] 远程回复发送失败：{type(exc).__name__}: {exc}")

    # ------------------------------------------- 接管聊天渠道的普通文本（不带斜杠）
    def remote_intercept_text(self, channel=None, source=None, userid=None,
                              username: str = "", text: str = "") -> bool:
        """聊天渠道里的普通中文先给插件一次机会，返回 True 表示这条已处理。

        要接管的四类（都是聊天里最常见的说法）：

        - 「订阅 天才女友」「找资源 仙逆」：不用打斜杠，直接进插件流程
        - 「订阅列表」「我的订阅」：给一张订阅表 + 每条能做什么
        - 「1」「删除 1」「立即搜 2」：看详情 / 删 / 暂停 / 立即跑一轮
        - 列完候选后回「1」「1-3」，第二屏回「[从5集]」「[站点馒头]」「确定」

        其余聊天内容返回 False，原样交给宿主处理，行为与没装插件时一致。

        整段包在 ``_reply_scope`` 里：飞书这类能渲染卡片的渠道会走 Markdown 版排版并
        带按钮，QQ / 微信仍是纯文本——两套排版共用同一份业务逻辑。
        """
        with self._reply_scope(channel):
            return self._intercept_text(channel, source, userid, username, text)

    def _intercept_text(self, channel, source, userid, username: str, text: str) -> bool:
        raw = str(text or "").strip()
        if not raw or raw.startswith("/"):
            return False
        key = self._remote_key(channel, source, userid)
        self._pending_prune()
        logger.info(f"[{self.plugin_name}] 收到聊天文本：{raw!r}（channel={channel} source={source} user={userid}）")

        # 刚搜完资源，用户回「订阅」= 把这部改成追更，不能当成新一次订阅查询
        if self._pending_dl.get(key) and raw in ("订阅", "订阅它", "订阅这个", "追更", "改订阅"):
            self._remote_post(channel, source, userid, self.remote_dl_subscribe(key=key), username=username)
            return True

        # v1.10.152：「全部整理 / 全部确认 / 整理全部 / 确认全部」= 一次确认全部待入库
        if self._INGEST_ALL_RE.match(re.sub(r"\s+", "", raw)):
            reply = self._ingest_confirm_all()
            self._remote_post(channel, source, userid, reply, username=username)
            return True

        # 「确认入库 / 刮削入库 / 确认刮削 [片名]」：确认刮削入库确认（QQ 互通兜底）
        if self._INGEST_CONFIRM_RE.match(raw):
            reply = self._ingest_confirm_reply(raw)
            self._remote_post(channel, source, userid, reply, username=username)
            return True

        # v1.10.154：「是 / 确认 / 好的 / 确定」这类短确认词也确认刮削入库（多条一样，
        # 直接全入库）。只在确实有待确认条目、且当前不在订阅 / 找资源的待选对话里才接管：
        # 「确定」要留给订阅第二屏，普通聊天的「好的」「是」也不能被抢走。
        ack = self._ingest_ack_rest(raw)
        if ack is not None and not self._pending.get(key) and not self._pending_dl.get(key):
            ack_clean = re.sub(r"\s+", "", ack)
            if ack_clean in ("全部", "所有", "全都", "全部整理", "全部确认", "全部入库"):
                take = True
            elif ack:
                take = bool(self._ingest_confirm_entries(ack))
            else:
                take = bool(self._ingest_confirm_entries())
            if take:
                reply = self._ingest_confirm_reply(raw)
                self._remote_post(channel, source, userid, reply, username=username)
                return True

        # 「1 确认 / 1是 / 1.入库 / 1入库」：多条待确认刮削入库时按序号挑第几条。
        # 带「确认/是/入库/刮削」动词必然无歧义；裸数字只有当前真有待确认刮削才接管
        # （否则留给订阅列表/序号选择）。
        pick_idxs = self._ingest_pick_indices(raw)
        if pick_idxs:
            has_verb = bool(re.search(r"(?:确认|是|入库|刮削入库|刮削)\s*$",
                                      raw.strip().strip("。.!！")))
            has_ingest = bool(self._ingest_confirm_entries())
            has_sublist = bool(self._pending_subs.get(key))
            if has_verb or (has_ingest and not has_sublist):
                reply = (self._ingest_confirm_pick(pick_idxs[0]) if len(pick_idxs) == 1
                         else self._ingest_confirm_pick_many(pick_idxs))
                self._remote_post(channel, source, userid, reply, username=username)
                return True

        kind, rest = remote_ui.split_intent(raw)
        # 「订阅列表」以前会被当成片名「列表」去搜 TMDB，现在先认这个
        if kind == "list":
            self._remote_post(channel, source, userid, self._remote_list(key=key), username=username)
            return True
        # 「删除 1」「暂停 2」「立即搜 3」「确认删除 1」：订阅的日常操作
        acted = self._sub_op_text(raw, key)
        if acted:
            self._remote_post(channel, source, userid, acted, username=username)
            return True
        if kind:
            logger.info(f"[{self.plugin_name}] 识别为 {kind} 入口，片名={rest!r}，开始列候选")
            if not rest:
                self._remote_post(channel, source, userid, remote_ui.render_intent_hint(kind), username=username)
                return True
            try:
                text_out = (self.remote_find(rest, key=key) if kind == "find"
                            else self.remote_sub(rest, key=key))
            except Exception as exc:  # noqa: BLE001 - 出错也要接管，别让它掉回 MP 原生订阅
                logger.warning(f"[{self.plugin_name}] {kind} 处理失败：{type(exc).__name__}: {exc}")
                text_out = (f"处理「{raw}」时出错：{type(exc).__name__}: {str(exc)[:150]}\n"
                            f"可以再发一次，或用斜杠命令 /ptsub {rest}（不受此影响）。")
            self._remote_post(channel, source, userid, text_out, username=username)
            return True

        # 刚看过订阅列表：回数字 = 看这条的详情（列表页已经把候选/资源状态清掉了）
        listed = self._pending_subs.get(key)
        if listed and remote_ui.pick_rows(raw, len(listed.get("ids") or []), multi=False):
            idx = remote_ui.pick_rows(raw, len(listed["ids"]), multi=False)[0]
            self._remote_post(channel, source, userid, self._sub_detail_text(idx, key), username=username)
            return True

        pending = self._pending.get(key)
        if pending:
            logger.info(f"[{self.plugin_name}] 待选状态：stage={pending.get('stage')}，收到 {raw!r}")
            try:
                text_out = self._intercept_pending(pending, key, raw)
            except Exception as exc:  # noqa: BLE001 - 回序号出错也要接管，别掉回 MP 原生
                logger.warning(f"[{self.plugin_name}] 回序号处理失败：{type(exc).__name__}: {exc}")
                text_out = f"处理「{raw}」时出错：{type(exc).__name__}: {str(exc)[:120]}；发「取消」可重新开始。"
            if text_out is None:
                return False
            self._remote_post(channel, source, userid, text_out, username=username)
            return True

        dl = self._pending_dl.get(key)
        if dl:
            logger.info(f"[{self.plugin_name}] 待下资源状态，收到 {raw!r}")
            try:
                text_out = self._intercept_dl(dl, key, raw)
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[{self.plugin_name}] 资源选择处理失败：{type(exc).__name__}: {exc}")
                text_out = f"处理「{raw}」时出错：{type(exc).__name__}: {str(exc)[:120]}；发「取消」可重新开始。"
            if text_out is None:
                return False
            self._remote_post(channel, source, userid, text_out, username=username)
            return True
        return False

    # ---------------------------------------------------------- 订阅列表 / 单条操作
    # 「删除 1」「暂停 2」「立即搜 3」——数字是列表里显示的第几条，不是数据库 ID
    _SUB_OP_RE = re.compile(
        r"^(立即搜|马上搜|搜一轮|跑一轮|暂停|恢复|启用|停用|删除|删掉|确认删除)\s*第?\s*(\d{1,2})\s*条?$")
    # 「确认入库 [片名]」：刮削入库确认的回复。只认明确动词，不认裸「入库」（免得
    # 用户想搜「入库」被误接管）。片名可带「《》」或空格，都去掉首尾。
    _INGEST_CONFIRM_RE = re.compile(
        r"^(确认入库|刮削入库|确认刮削)\s*[《「]?\s*(.*?)\s*[》」]?\s*$")
    # 「1 确认 / 1是 / 1.入库 / 1、入库 / 1 入库 / 1」：多条待确认时按序号挑第几条刮削入库。
    # group(2) = 带不带动词（确认/是/入库/刮削）。裸数字只有待确认刮削在挂起时才接管，
    # 避免抢订阅列表/序号选择。
    _INGEST_PICK_RE = re.compile(
        r"^(?:第?\s*)?(\d{1,2})\s*[.、]?\s*条?\s*(确认|是|入库|刮削入库|刮削)?$")
    # v1.10.155：支持直接回序号挑条目，也支持一次多个（「1 2」「1,3」「1、3」「1和3」）。
    # 单个数字仍是原来的「1」「1 确认」「1.入库」「第2条」。
    _INGEST_PICK_LIST_RE = re.compile(
        r"^第?\s*(?P<nums>\d{1,2}(?:(?:\s*[,，、和及]\s*|\s+)\d{1,2})*)\s*条?"
        r"\s*[.、]?\s*(?:确认|是|入库|刮削入库|刮削)?$")

    @classmethod
    def _ingest_pick_indices(cls, raw: str) -> Optional[list]:
        """解析刮削入库确认的序号回复：不是序号返回 None；是则返回序号列表（1 起）。"""
        s = str(raw or "").strip().strip("。.!！~～ ")
        if not s:
            return None
        m = cls._INGEST_PICK_LIST_RE.match(s)
        if not m:
            return None
        return [int(x) for x in re.findall(r"\d{1,2}", m.group("nums"))]
    # v1.10.152：多条刮削入库确认时一次全整理。认「全部整理 / 全部确认 / 全部入库 /
    # 全部刮削入库 / 确认全部 / 整理全部 / 所有确认」等；不认裸「全部」（以免抢搜索）。
    _INGEST_ALL_RE = re.compile(
        r"^(?:全部|所有|全都)\s*(?:确认|整理|入库|刮削|刮削入库|确认入库|确认刮削|整理入库)"
        r"|^(?:确认|整理|入库|刮削)\s*(?:全部|所有)$")
    # v1.10.154：刮削入库确认的短确认词。用户原话：「不用这么死板，回复可以
    # （是 确认 好的 确定），多个种子确认回复也一样沿用」。
    _INGEST_ACK_RE = re.compile(
        r"^(?P<ack>确认入库|刮削入库|确认刮削|确认|确定|是的|是啊|是呀|是|"
        r"对的|对啊|对|好的|好滴|好嘞|好吧|好|嗯+|行吧|行|可以的|可以|没毛病|没问题|"
        r"okay|ok|yes|y)(?P<tail>.*)$",
        re.IGNORECASE,
    )
    _INGEST_ACK_PARTICLES = ("吧", "啊", "呀", "呢", "哦", "哈", "啦", "了", "滴", "嘛")

    @classmethod
    def _ingest_ack_rest(cls, raw: str) -> Optional[str]:
        """解析刮削入库确认的短回复：不是短确认词返回 None；裸确认返回 ``""``；
        「确认 片名」返回片名。

        「好的我看看」「确定吗」「是否可以」这种带后续话的普通聊天不算，避免误确认。
        """
        s = str(raw or "").strip().strip("。.!！~～？?，, ")
        if not s:
            return None
        m = cls._INGEST_ACK_RE.match(s)
        if not m:
            return None
        raw_tail = m.group("tail") or ""
        tail = raw_tail.strip()
        if not tail or tail in cls._INGEST_ACK_PARTICLES:
            return ""
        # 片名必须用空格 / 标点隔开；连着写的字当普通聊天（如「好的收到」「确定不改」）
        if not re.match(r"^[\s,，、:：]", raw_tail):
            return None
        return tail.lstrip(" ,，、:：").strip("《》「」\"'“” ,，、:：")

    def _sub_op_text(self, raw: str, key: str) -> Optional[str]:
        """订阅操作：认得出就执行并回详情，认不出返回 None。"""
        m = self._SUB_OP_RE.match(re.sub(r"\s+", "", str(raw or "")))
        if not m:
            return None
        verb, idx = m.group(1), int(m.group(2))
        subs = self._subs_for_ops(key)
        if not subs:
            return "还没有订阅。发「订阅 片名」挂一条。"
        if idx < 1 or idx > len(subs):
            return f"只有 {len(subs)} 条订阅，回 1~{len(subs)}。"
        sub = subs[idx - 1]
        sid = str(sub.get("id") or "")
        name = sub.get("name") or ""
        if verb in ("删除", "删掉"):
            # 删除是不可逆的：先问一次，确认了才动手，免得点错按钮把追更了几十集的订阅弄丢
            self._pending_del[key] = sid
            return f"要删除《{name}》吗？回「确认删除 {idx}」我就删；回别的就当我没问。"
        if verb == "确认删除":
            if self._pending_del.get(key) != sid:
                return f"先回「删除 {idx}」，我再问一次确认；没问过不删。"
            self._pending_del.pop(key, None)
            try:
                self.store.delete_sub(sid)
                self._rebuild_jobs()
            except Exception as exc:  # noqa: BLE001
                return f"删除失败：{type(exc).__name__}: {str(exc)[:120]}"
            logger.info(f"[{self.plugin_name}] 远程删除订阅 {name}({sid})")
            return f"已删除《{name}》。发「订阅列表」看剩下的，或「收 片名」重新找资源。"
        if verb in ("暂停", "停用", "恢复", "启用"):
            enabled = verb in ("恢复", "启用")
            try:
                self.store.set_enabled(sid, enabled)
                self._rebuild_jobs()
            except Exception as exc:  # noqa: BLE001
                return f"{'恢复' if enabled else '暂停'}失败：{type(exc).__name__}: {str(exc)[:120]}"
            head = f"已{'恢复' if enabled else '暂停'}《{name}》。\n"
            # 不能把刚才那份 subs 传进去：它是改动前取的快照，状态还是旧的，
            # 用户会看到「已暂停」下面跟着「暂停 2 · 订阅中」。让它重新读一遍。
            return head + self._sub_detail_text(idx, key)
        # 立即搜一轮
        try:
            ran = self._run_sub_bg(sid)
        except Exception as exc:  # noqa: BLE001
            return f"立即搜失败：{type(exc).__name__}: {str(exc)[:120]}"
        return f"《{name}》{ran}\n" + self._sub_detail_text(idx, key)

    def _subs_for_ops(self, key: str = "") -> List[dict]:
        """列表里显示的订阅（顺序 = 用户看到的序号）。

        优先用上次列表缓存的 id 顺序，保证「删除 2」删的就是屏幕上第 2 条；
        缓存过期（订阅被增删过）就退回当前订阅的自然顺序。
        """
        try:
            subs = self.store.public_subs()
        except Exception:  # noqa: BLE001
            return []
        ids = (self._pending_subs.get(key) or {}).get("ids") or []
        by_id = {str(s.get("id")): s for s in subs}
        picked = [by_id[i] for i in ids if i in by_id]
        return picked or subs[:10]

    def _menu_buttons(self) -> None:
        """「选集数/站点/刷新时间」那一屏的按钮：确定 / 取消。

        参数本身还得靠打字（「从5集」「站点馒头」），但「不改了，就按默认建」
        是最常见的收尾动作，给个按钮省一次输入。
        """
        pid = self.__class__.__name__
        remote_ui.set_buttons([[
            remote_ui.push_button(pid, "就按上面建", "确定"),
            remote_ui.push_button(pid, "取消", "取消"),
        ]])

    def _sub_detail_text(self, idx: int, key: str = "",
                         subs: Optional[List[dict]] = None) -> str:
        """第 idx 条订阅的详情（带按钮）。"""
        subs = subs or self._subs_for_ops(key)
        if not subs:
            return "还没有订阅。发「订阅 片名」挂一条。"
        if idx < 1 or idx > len(subs):
            return f"只有 {len(subs)} 条订阅，回 1~{len(subs)}。"
        sub = subs[idx - 1]
        remote_ui.set_buttons(remote_ui.buttons_for_sub_detail(
            idx, sub, self.__class__.__name__))
        return remote_ui.render_sub_detail(idx, sub, site_label=self._sub_site_label(sub))

    def _sub_site_label(self, sub: dict) -> str:
        """订阅用的站点：把域名翻成站名，最多列三个。"""
        ids = [str(x) for x in (sub.get("site_ids") or [])]
        if not ids:
            return "全部可搜站"
        try:
            sites = self.bridge.list_sites()
        except Exception:  # noqa: BLE001
            sites = []
        by_id = {str(s.get("id") or ""): str(s.get("name") or s.get("domain") or "")
                 for s in sites}
        names = [by_id.get(i) or i for i in ids if by_id.get(i) or i]
        if not names:
            return f"{len(ids)} 个站点"
        head = "、".join(names[:3])
        return head + (f" 等 {len(names)} 个" if len(names) > 3 else "")

    _CANCEL_WORDS = ("退出", "取消", "算了", "不了", "不要了", "q", "Q", "quit", "exit")

    def _intercept_pending(self, pending: Dict[str, Any], key: str,
                           raw: str) -> Optional[str]:
        """订阅流程里的第二/三步；返回 None 表示这条不该插件管。"""
        if raw in self._CANCEL_WORDS:
            self._pending.pop(key, None)
            return "已取消这次选择。要重来就发「订阅 片名」。"
        if pending.get("stage") == "opts":
            if remote_ui.is_confirm(raw):
                return self.remote_confirm(key)
            intent = remote_ui.parse_intent(raw, site_names=self._site_labels())
            known = any(intent.get(f) for f in (
                "ep_start", "ep_end", "sites", "schedule_mode", "pick"))
            if intent.get("name") and not known:
                return None  # 用户改主意说了别的片名，交给上层重新搜
            # 第二屏里又回了个数字 → 当成重选作品
            return self.remote_opt(raw, key=key)
        cands = pending.get("candidates") or []
        picks = remote_ui.pick_rows(raw, len(cands), multi=False)
        if picks:
            return self.remote_pick(picks[0], key=key)
        # 「1 从5集 站点馒头」/「[1] [从5集] [站点馒头]」：序号 + 参数一条带全，
        # 直接建订阅，省掉第二屏
        idx, rest = remote_ui.split_pick(raw)
        if idx is not None and 1 <= idx <= len(cands):
            opts = (remote_ui.parse_intent(rest, site_names=self._site_labels())
                    if rest else None)
            if opts is not None and not opts.get("sites"):
                # 「1 观众」这种整条只有一个裸站名：parse_intent 会把它当片名，
                # 这里按站点再认一次
                bare = remote_ui.extract_bare_sites(rest, self._site_labels())
                if bare:
                    opts["sites"] = bare
            return self.remote_pick(idx, key=key, opts=opts)
        intent = remote_ui.parse_intent(raw, site_names=self._site_labels())
        if any(intent.get(f) for f in ("ep_start", "ep_end", "sites", "schedule_mode")):
            return (f"先回序号告诉我要哪一部（1 ~ {len(cands)}），再说集数和站点。\n"
                    "也可以一条发：[2] [从5集] [站点馒头] [每天3:00]")
        return None

    def _intercept_dl(self, pending: Dict[str, Any], key: str,
                      raw: str) -> Optional[str]:
        """找资源流程里的回序号 / 转订阅；返回 None 表示这条不该插件管。"""
        preview_skip = ("不用", "不下了", "跳过", "先不下", "只订阅", "自动", "算了", "0")
        # 「订阅已建好、顺便列了资源」这一屏：回「不用」只是不现在下，订阅照旧挂着
        if pending.get("mode") == "preview" and raw in preview_skip:
            self._pending_dl.pop(key, None)
            return "好，只挂着订阅。到计划时间我自动搜并下发，不用再管。"
        if raw in self._CANCEL_WORDS:
            self._pending_dl.pop(key, None)
            return "已取消这次下载选择。要重搜就发「收 片名」。"
        if raw in ("订阅", "订阅它", "订阅这个", "追更", "改订阅"):
            return self.remote_dl_subscribe(key=key)
        # 翻页：一屏放不下时看后面的，序号全表连续，翻到哪页都能直接回数字
        if raw in ("下一页", "下页", "下一批", "更多", "再列", "继续", "后面的",
                   "后面", "往下翻", "下一条"):
            return self.remote_dl_page(key=key, delta=1)
        if raw in ("上一页", "上页", "上批", "往前翻", "前面"):
            return self.remote_dl_page(key=key, delta=-1)
        m = re.fullmatch(r"第?\s*([2-9]\d?)\s*[页屏]", raw)
        if m:
            return self.remote_dl_page(key=key, page=int(m.group(1)))
        # 认片屏回序号：待选的是 TMDB 候选不是资源行（以前拿资源行数去数 = 0 条，
        # 「1」「1 观众」全接不住掉回 MP 原生）；「1 观众」= 第 1 部 + 只搜观众站
        if pending.get("stage") == "tmdb":
            cands = pending.get("candidates") or []
            picks, _opts = remote_ui.parse_dl_reply(
                raw, len(cands), multi=False, site_names=self._site_labels())
            if picks or (len(cands) == 1 and remote_ui.is_affirm(raw)):
                return self.remote_dl_pick(raw, key=key)
            return None
        # QQ 分栏页：栏菜单回栏号 / 「下载1」整栏下；栏内回序号 / 「全」/「返回」
        if pending.get("lanes") is not None and pending.get("mode") != "preview":
            lanes = pending.get("lanes") or []
            lane_idx = pending.get("lane")
            if lane_idx is None:
                bare = str(raw or "").strip().strip("。.!！ ")
                picks, extra = remote_ui.parse_dl_reply(
                    raw, len(lanes), multi=False, site_names=self._site_labels())
                has_extra = bool(extra.get("sites") or extra.get("resolution")
                                 or extra.get("year"))
                if (remote_ui.parse_lane_cmd(raw, len(lanes))
                        or re.fullmatch(r"(?:打开|看)?\s*第?\s*(\d{1,2})\s*栏?", bare)
                        or remote_ui.is_lane_all(raw)
                        or (picks and has_extra)):
                    return self.remote_dl_pick(raw, key=key)
                return None
            try:
                lane_idx = int(lane_idx)
            except (TypeError, ValueError):
                lane_idx = -1
            lane = lanes[lane_idx] if 0 <= lane_idx < len(lanes) else {}
            lane_rows = list((lane or {}).get("rows") or [])
            if (remote_ui.is_lane_back(raw) or remote_ui.is_lane_all(raw)
                    or remote_ui.parse_lane_cmd(raw, len(lanes))):
                return self.remote_dl_pick(raw, key=key)
            picks, _opts = remote_ui.parse_dl_reply(
                raw, len(lane_rows), multi=True, site_names=self._site_labels())
            if picks or re.fullmatch(
                    r"[0-9\s,，、/+\-]+", str(raw or "").strip()):
                return self.remote_dl_pick(raw, key=key)
            return None
        rows = self._dl_rows(pending)
        picks, _opts = remote_ui.parse_dl_reply(
            raw, len(rows), multi=True, site_names=self._site_labels())
        if picks:
            return self.remote_dl_pick(raw, key=key)
        return None

    def _site_total(self) -> int:
        """可搜索站点数，用于第二屏写「全部 N 个可搜站」。"""
        try:
            return len(self._default_sites())
        except Exception:  # noqa: BLE001
            return 0

    @staticmethod
    def _default_plan_text() -> str:
        """新订阅的默认刷新计划（模型默认每天 19:00）。"""
        return "每天 19:00"

    # ------------------------------------------------------------------ /ptsub
    def remote_sub(self, arg: str, key: str = "") -> str:
        """`/ptsub ...` 的调度：选候选 / 列站点 / 看帮助 / 带参数建订阅。"""
        text = str(arg or "").strip()
        if text.lower() in ("help", "?", "？", "帮助", "用法"):
            return remote_ui.render_help()
        # 已经有待选/待定状态：这条消息就是那一步的回答（序号 / 参数 / 确定）
        pending = self._pending.get(key)
        if pending:
            handled = self._intercept_pending(pending, key, text)
            if handled is not None:
                return handled
        intent = remote_ui.parse_intent(text, site_names=self._site_labels())
        if intent.get("list_sites") and not intent.get("name"):
            return self._remote_sites_text()
        if intent.get("pick") is not None:
            return self.remote_pick(intent["pick"], key=key, opts=intent)
        name = intent.get("name") or ""
        if not name:
            return remote_ui.render_help()
        return self.remote_start(name, kind=intent.get("kind") or "series",
                                 key=key, opts=intent)

    def remote_start(self, name: str, kind: str = "series", key: str = "",
                     opts: Optional[Dict[str, Any]] = None) -> str:
        """第一步：解析片名，列 TMDB 同名候选；唯一候选或没候选就直接建。

        opts 里可以带「从第几集 / 哪些站点 / 几点刷新 / 立即执行」，
        候选确认后会原样带进订阅。
        """
        name = (name or "").strip()
        if not name:
            return ("没有收到片名。用法：/ptsub 片名；带参数例："
                    "/ptsub 天下第一 [从5集] [站点馒头] [立即]")
        opts = dict(opts or {})
        extra, msg = self._resolve_sites_or_msg(opts.get("sites") or [])
        if msg:
            return msg
        opts.update(extra)
        want_kind = "movie" if str(opts.get("kind") or kind) == "movie" else "series"

        self._pending_prune()
        try:
            items = search_meta_fast(name, want_kind) or []
        except Exception as exc:  # noqa: BLE001 - TMDB 挂了也要能建订阅
            logger.warning(f"[{self.plugin_name}] TMDB 快查失败：{type(exc).__name__}: {exc}")
            items = []
        cands = self._brief_candidates(items, name, want_kind)

        if not cands:
            # TMDB 没收录也别把用户卡在这儿：订阅先挂上，紧接着按资源名直接搜站点。
            # 名字打错（「天一第一」→「天下第一」）时站点也搜不到，再把怎么救写清楚。
            head = ("TMDB 没收录「%s」，不等它了——直接按资源名去站点搜（按%s）。"
                    % (name, self._kind_label(want_kind)))
            body = self._create_with_preview(
                name, want_kind, None, opts, key,
                miss_hint=("名字打错是最常见的原因（比如「天一第一」其实是「天下第一」）："
                           "再发一次「收 正确片名」就行；也可以把完整种子名发我——"
                           "「找资源 完整种子名」，我按资源名搜，不经过 TMDB。"))
            return head + "\n" + body
        # 只认出一部、且用户没带任何参数时，也走「选集数/站点/刷新时间」那一屏：
        # 订阅本来就要定这些，别替用户默默按默认建。
        if len(cands) == 1 and not self._has_explicit_opts(opts):
            c = cands[0]
            self._pending[key] = {
                "name": name, "kind": c["kind"], "candidates": cands,
                "chosen": c, "opts": opts, "stage": "opts", "at": self._now_ts(),
            }
            self._menu_buttons()
            return remote_ui.render_pick_menu(
                c, opts=opts, site_total=self._site_total(),
                plan_text=self._default_plan_text())
        if len(cands) == 1:
            c = cands[0]
            return self._create_with_preview(name, c["kind"], c["tmdb_id"], opts, key)

        self._pending[key] = {"name": name, "kind": want_kind,
                              "candidates": cands, "opts": opts, "at": self._now_ts()}
        remote_ui.set_buttons(remote_ui.buttons_for_candidates(
            len(cands), self.__class__.__name__))
        extra = self._opts_hint(opts)
        head = remote_ui.render_candidates(name, cands)
        return f"{head}\n{extra}" if extra else head

    def remote_pick(self, pick, key: str = "",
                    opts: Optional[Dict[str, Any]] = None,
                    ask: bool = True) -> str:
        """第二步：用户回了序号。

        什么参数都没带时先**不建订阅**，而是进入第二屏让用户选
        「从第几集开始 / 用哪些站 / 多久刷一次」——这正是用户要的
        「回 1 → 跳出去选集数和订阅时间」。
        如果用户在同一条消息里带了参数（「[1] [从5集] [站点馒头] [每天3:00]」），
        就直接按参数建，省一轮。
        """
        self._pending_prune()
        pending = self._pending.get(key)
        if not pending:
            return remote_ui.render_no_choice()
        try:
            idx = int(pick)
        except (TypeError, ValueError):
            return "序号无效，回数字就行（如 2）。"
        cands = pending.get("candidates") or []
        if idx < 1 or idx > len(cands):
            return f"序号超出范围（1 ~ {len(cands)}），重发一次吧。"
        c = cands[idx - 1]
        merged = dict(pending.get("opts") or {})
        for field, value in (opts or {}).items():
            if field in ("pick", "pick_end", "extra", "name", "candidates"):
                continue
            if value not in (None, [], "", False):
                merged[field] = value
        # 用户可能在「回序号」这条消息里才补参数（如「[2] [从7集] [站点馒头]」）
        if merged.get("sites"):
            extra, msg = self._resolve_sites_or_msg(merged["sites"])
            if msg:
                return msg
            merged.update(extra)
        explicit = self._has_explicit_opts(merged)
        if ask and not explicit:
            # 进入「选集数 / 站点 / 刷新时间」这一屏
            self._pending[key] = {
                "name": pending.get("name") or c["title"],
                "kind": c["kind"],
                "candidates": cands,
                "chosen": c,
                "opts": merged,
                "stage": "opts",
                "at": self._now_ts(),
            }
            self._menu_buttons()
            return remote_ui.render_pick_menu(
                c, opts=merged, site_total=self._site_total(),
                plan_text=self._default_plan_text())
        self._pending.pop(key, None)
        return self._create_with_preview(pending.get("name") or c["title"], c["kind"],
                                         c["tmdb_id"], merged, key)

    def remote_opt(self, text: str, key: str = "") -> str:
        """第二屏里改一项：集数 / 站点 / 刷新时间，累加到待建参数上。"""
        self._pending_prune()
        pending = self._pending.get(key)
        if not pending or pending.get("stage") != "opts":
            return remote_ui.render_no_choice()
        intent = remote_ui.parse_intent(text, site_names=self._site_labels())
        merged = dict(pending.get("opts") or {})
        cands = pending.get("candidates") or []
        # 顺手允许重选候选（如「3」）
        if intent.get("pick") is not None and not intent.get("name"):
            idx = int(intent["pick"])
            if idx < 1 or idx > len(cands):
                return f"序号超出范围（1 ~ {len(cands)}）。"
            pending["chosen"] = cands[idx - 1]
        before = dict(merged)
        for field in ("ep_start", "ep_end", "season", "schedule_mode",
                      "schedule_time", "schedule_interval", "schedule_weekday",
                      "resolution"):
            value = intent.get(field)
            if value not in (None, "", [], 0):
                merged[field] = value
        if intent.get("run_now"):
            merged["run_now"] = True
        if intent.get("sites"):
            extra, msg = self._resolve_sites_or_msg(intent["sites"])
            if msg:
                return msg
            merged.update(extra)
            merged["site_names"] = self._site_names(merged.get("site_ids") or [])
        if merged == before and pending.get("chosen") is not None and not intent.get("pick"):
            return ("没看出要改哪一项。回 [从5集] [站点馒头] [1080P] [每天3:00] "
                    "[每30分钟] 这类，或回「确定」直接建。\n"
                    + remote_ui.render_pick_menu(
                        pending.get("chosen") or {}, opts=merged,
                        site_total=self._site_total(), plan_text=self._default_plan_text()))
        pending["opts"] = merged
        pending["at"] = self._now_ts()
        self._pending[key] = pending
        return remote_ui.render_opts_state(
            pending.get("chosen") or {}, opts=merged,
            site_total=self._site_total(), plan_text=self._default_plan_text())

    def remote_confirm(self, key: str = "") -> str:
        """第二屏里回「确定」：按当前设置建订阅并立刻补搜一轮。"""
        self._pending_prune()
        pending = self._pending.get(key)
        if not pending or pending.get("stage") != "opts":
            return remote_ui.render_no_choice()
        chosen = pending.get("chosen") or {}
        opts = dict(pending.get("opts") or {})
        opts["run_now"] = True
        self._pending.pop(key, None)
        return self._create_with_preview(
            pending.get("name") or chosen.get("title") or "",
            chosen.get("kind") or pending.get("kind") or "series",
            chosen.get("tmdb_id"), opts, key)

    @staticmethod
    def _brief_candidates(items: List[dict], name: str, kind: str) -> List[dict]:
        """TMDB 结果 → 候选列表（去重、只留能认人的字段）。"""
        cands: List[dict] = []
        seen: set = set()
        for it in items or []:
            tid = it.get("tmdb_id")
            if not tid or int(tid) in seen:
                continue
            seen.add(int(tid))
            cands.append({
                "tmdb_id": int(tid),
                "kind": "series" if it.get("kind") == "series" else "movie",
                "title": it.get("meta_title") or name,
                # 原名：站点上很多种子只写英文/日文原名，中文名搜不到时拿它兜底
                "original_title": str(it.get("original_title") or ""),
                "year": str(it.get("year") or ""),
                "eps": int(it.get("total_eps") or 0),
                "is_anim": bool(it.get("is_anim")),
                # 题材 + 一句简介：同名作品光看年份分不清时，靠这两项认片
                "genres": [str(g) for g in (it.get("genres") or []) if str(g or "").strip()],
                "overview": str(it.get("overview") or ""),
                # 认片屏单片卡用的：海报、评分、地区、主演、集数/时长
                # 聊天里的海报统一用 w185：一条消息一张，500 宽的竖图太占屏
                "poster_url": meta_thumb(str(it.get("poster_url") or "")),
                "rating": str(it.get("rating") or ""),
                "country": str(it.get("country") or ""),
                "cast": [str(x) for x in (it.get("cast") or []) if str(x or "").strip()],
                "total_eps": int(it.get("total_eps") or 0) or int(it.get("eps") or 0),
                "runtime": int(it.get("runtime") or 0),
            })
        return cands

    @staticmethod
    def _has_explicit_opts(opts: Optional[Dict[str, Any]]) -> bool:
        """用户是否已经明确指定了集数 / 站点 / 分辨率 / 刷新计划中的任意一项。"""
        opts = dict(opts or {})
        return any(opts.get(f) for f in (
            "ep_start", "ep_end", "season", "site_ids", "resolution",
            "schedule_mode", "schedule_interval", "run_now",
        ))

    @staticmethod
    def _opts_hint(opts: Dict[str, Any]) -> str:
        """把已经带上的参数回显一行，避免用户以为自己没说上。"""
        bits: List[str] = []
        if opts.get("ep_start"):
            end = opts.get("ep_end")
            bits.append(f"第{opts['ep_start']}-{end}集" if end and end != opts["ep_start"]
                        else f"从第{opts['ep_start']}集起")
        if opts.get("site_ids"):
            bits.append(f"{len(opts['site_ids'])} 个站点")
        if opts.get("resolution"):
            bits.append(f"只要{str(opts['resolution']).upper()}")
        if opts.get("schedule_mode"):
            bits.append("立即执行" if opts.get("run_now") else "自定义时间")
        elif opts.get("run_now"):
            bits.append("建完立即跑一轮")
        return ("已带参数：" + " · ".join(bits)) if bits else ""

    # ------------------------------------------------------------------ /ptfind
    def remote_find(self, arg: str, key: str = "") -> str:
        """`/ptfind ...`：只找资源直接下发下载器，不建订阅。"""
        text = str(arg or "").strip()
        if text.lower() in ("help", "?", "？", "帮助", "用法"):
            return remote_ui.render_help()
        if text in ("订阅", "订阅它", "订阅这个", "就这个", "sub"):
            return self.remote_dl_subscribe(key=key)
        intent = remote_ui.parse_intent(text, site_names=self._site_labels())
        if intent.get("list_sites") and not intent.get("name"):
            return self._remote_sites_text()
        if intent.get("pick") is not None and not intent.get("name"):
            return self.remote_dl_pick(intent.get("extra") or "", key=key)
        name = intent.get("name") or ""
        if not name:
            return ("用法：收 片名 站点 —— 只找资源直接下载，不建订阅。\n"
                    "可加：收 天下第一 织梦 1080P / 收 天下第一 2005 织梦")
        return self.remote_dl_start(name, intent, key=key)

    def remote_dl_start(self, name: str, intent: Optional[Dict[str, Any]] = None,
                        key: str = "") -> str:
        """搜一轮资源，按「免费 → 同站习惯 → 做种」排序列出来，等用户回序号直下。

        带站点（``收 片名 观众``）是**单站快搜**：用户已经知道要去哪个站找，
        直接出结果最省事。
        不带站点是**全站搜**：先按 TMDB 认一次片再搜。十几个站一起搜的时候，
        片名一重名就把几部作品混在一屏里（《海绵宝宝》有 1999 剧集、2024 大电影、
        还有一堆剧场版），认片这一步把搜索词从「海绵宝宝」收窄成
        「海绵宝宝：拯救比奇堡」，回来的结果才对得上。
        """
        intent = dict(intent or {})
        if not (intent.get("sites") or []):
            return self._dl_tmdb_pick(name, intent, key)
        return self._dl_search(name, intent, key)

    def _dl_tmdb_pick(self, name: str, intent: Dict[str, Any], key: str) -> str:
        """全站搜之前的一步：列出 TMDB 同名作品，让用户点明是哪一部。"""
        want = "movie" if str(intent.get("kind") or "") == "movie" else "series"
        try:
            items = search_meta_fast(name, want) or []
        except Exception as exc:  # noqa: BLE001 - TMDB 挂了就退回直接搜
            logger.warning(f"[{self.plugin_name}] TMDB 认片失败：{type(exc).__name__}: {exc}")
            items = []
        cands = [c for c in self._brief_candidates(items, name, want) if c.get("title")]
        year = str(intent.get("year") or "").strip()
        if year:
            # 用户自己带了年份就只留那一年的候选，省得再挑
            same = [c for c in cands if str(c.get("year") or "") == year]
            if same:
                cands = same
        if not cands:
            # TMDB 没收录（新片、冷门、名字打错）：别把用户卡在认片上，直接搜
            return self._dl_search(name, intent, key,
                                   note="TMDB 没收录，直接按这个名字搜")
        if len(cands) == 1 and remote_ui.is_qq():
            # 只有一部时给「单片卡」：评分、地区、集数、主演、6 行简介。
            try:
                extra = meta_card(cands[0].get("tmdb_id"),
                                  cands[0].get("kind") or "series")
            except Exception as exc:  # noqa: BLE001 - 详情只是加分项
                logger.info(f"[{self.plugin_name}] 认片详情跳过：{type(exc).__name__}: {exc}")
                extra = {}
            self._merge_card(cands[0], extra)
        elif remote_ui.is_qq():
            # 多部同名：改「一条一部」逐条发，每部都补一次详情
            # （评分 / 地区 / 集数 / 主演 / 完整简介），简介放大到 6 行；
            # 认片屏不挂海报（QQ 素材库偶发破图），全靠这些字段认。
            for one in cands[:remote_ui.MAX_CANDIDATES]:
                try:
                    extra = meta_card(one.get("tmdb_id"), one.get("kind") or "series")
                except Exception as exc:  # noqa: BLE001 - 详情只是加分项
                    logger.info(f"[{self.plugin_name}] 认片详情跳过：{type(exc).__name__}: {exc}")
                    extra = {}
                self._merge_card(one, extra)
        self._pending_dl[key] = {
            "stage": "tmdb", "name": name, "candidates": cands,
            "intent": intent, "at": self._now_ts(),
        }
        remote_ui.set_buttons(remote_ui.buttons_for_candidates(
            len(cands), self.__class__.__name__))
        return remote_ui.render_title_pick(name, cands)

    @staticmethod
    def _merge_card(cand: Dict[str, Any], extra: Dict[str, Any]) -> None:
        """把详情补进候选；顺手补海报。

        搜索结果里 `poster_path` 偶尔是空的（TMDB 有些条目只挂在详情上），
        那种卡片发出来没有图，用户以为「坏了」。详情里有就补一张 w185 的。
        """
        for key, val in (extra or {}).items():
            if val:
                cand[key] = val
        if not cand.get("poster_url") and (extra or {}).get("poster_path"):
            cand["poster_url"] = meta_thumb(meta_poster_url(extra["poster_path"]))

    def _dl_pick_chosen(self, addr: str, key: str) -> str:
        """认片后回序号：拿这一部的标题去搜种子。

        回复可以带参数：「1 观众」= 认第 1 部 + 这次只搜观众站；「1 1080P」=
        只要 1080p；没写站点就用固定设置里的默认站点、没写清晰度就用固定设置
        里的默认规则（都由 ``_dl_search`` 兜底）。

        先中文名、再原名兜底——站点上不少种子只写 ``Saving Bikini Bottom``，
        中文名一条也搜不到，换原名就有了。
        """
        pending = self._pending_dl.get(key) or {}
        cands = pending.get("candidates") or []
        site_names = self._site_labels()
        picks, extra = remote_ui.parse_dl_reply(
            addr, len(cands), multi=False, site_names=site_names)
        if not picks and len(cands) == 1 and remote_ui.is_affirm(addr):
            # 只有一部时，「是 / 对 / 好」就是「第 1 部」，别逼用户改口说数字
            picks, extra = [1], {}
        if not picks:
            return f"序号无效（1 ~ {len(cands)}），回数字就行。"
        c = cands[picks[0] - 1]
        name = str(c.get("title") or pending.get("name") or "")
        keywords: List[str] = []
        for raw in (name, str(c.get("original_title") or "")):
            kw = search_keyword({"name": raw}) if raw else ""
            if kw and kw not in keywords:
                keywords.append(kw)
        intent = dict(pending.get("intent") or {})
        intent["kind"] = "movie" if str(c.get("kind") or "") == "movie" else "series"
        if extra.get("resolution"):
            intent["resolution"] = extra["resolution"]
        if extra.get("year"):
            intent["year"] = extra["year"]
        if extra.get("sites"):
            resolved, msg = self._resolve_sites_or_msg(extra["sites"])
            if msg:
                return msg
            intent["site_ids"] = list(resolved.get("site_ids") or [])
            intent["sites"] = list(extra["sites"])
        # 记下 1 代表的是哪部作品：后面「订阅」「重搜」都按这一部来
        intent["chosen"] = {"tmdb_id": c.get("tmdb_id"), "title": name,
                            "year": str(c.get("year") or ""), "kind": intent["kind"]}
        self._pending_dl.pop(key, None)
        # 认准的这部是动画还是真人，直接带给资源列表当分类标签
        tag_hint = {"kind": intent["kind"], "is_anim": bool(c.get("is_anim")),
                    "year": str(c.get("year") or "")}
        return self._dl_search(name, intent, key, keywords=keywords,
                               year_hint=str(c.get("year") or ""),
                               tag_hint=tag_hint)

    def _dl_search(self, name: str, intent: Dict[str, Any], key: str, *,
                   note: str = "", keywords: Optional[List[str]] = None,
                   year_hint: str = "",
                   tag_hint: Optional[Dict[str, Any]] = None) -> str:
        """真正搜站点并渲染资源页。``keywords`` 给了就按顺序试，谁先出结果用谁。"""
        intent = dict(intent or {})
        if intent.get("sites"):
            extra, msg = self._resolve_sites_or_msg(intent.get("sites") or [])
            if msg:
                return msg
            domains = list(extra.get("site_ids") or [])
        else:
            # 回复里没写站点（或上游已经解析好了 site_ids）→ 用固定设置里的默认站点
            domains = list(intent.get("site_ids") or [])
        if not domains:
            domains = self._default_sites()
        if not domains:
            return ("MP 里还没有启用任何站点：去 MoviePilot 站点页添加并启用站点，"
                    "然后重试。")
        keyword_list = [k for k in (keywords or [search_keyword({"name": name})]) if k]
        result: Dict[str, Any] = {}
        # 收资源是手动挑、要「全站条数全」：_max_results 默认 50 常把更早的集 /
        # 其他规格挤到上限外（用户反馈分栏只剩 13-24 集、后几集对不上）。这里
        # 把上限拉到 500，并把站点「浏览」直搜的结果并进来（search_by_title 会
        # 按 TMDB / 规则 / 促销过滤掉一批站点明明有的种子）。
        try:
            limit = max(int(self._max_results or 0), 500)
            for keyword in keyword_list:
                result = self.bridge.search(domains, keyword, limit)
                self._merge_site_browse(result, domains, keyword, limit)
                if result.get("items"):
                    break
        except Exception as exc:  # noqa: BLE001
            return f"搜索失败：{type(exc).__name__}: {str(exc)[:140]}"

        # 只按集数过滤，不套订阅规则：先把「标题/集数能对上」的资源全部留下，
        # 再按固定设置（回复里带了清晰度如「1 1080P」就按它，没带按默认规则）
        # 标出哪些是规则栏；不满足规则的「其它规则」栏也照样分栏列出来，
        # 想换 4K / H.264 时可以直接开栏下（以前这里直接滤掉，只剩一栏）。
        pseudo = {
            "include_words": "", "exclude_words": "",
            "ep_start": intent.get("ep_start"), "ep_end": intent.get("ep_end"),
            "season": intent.get("season"),
            "kind": "movie" if intent.get("kind") == "movie" else "series",
        }
        try:
            defaults = self.store.defaults() or {}
        except Exception:  # noqa: BLE001 - 读不到默认设置就不过滤
            defaults = {}
        rules_override = dict(defaults.get("rules") or {})
        if intent.get("resolution"):
            rules_override["resolutions"] = [str(intent["resolution"])]
        try:
            rules_obj = parse_rules(rules_override)
        except Exception:  # noqa: BLE001 - 规则坏了就按不限规则展示，别让收资源崩掉
            rules_obj = parse_rules({})
        passed, _ = filter_candidates(pseudo, result.get("items") or [], set(),
                                      rules_override={})
        rules_active = not rules_obj.is_empty()
        if rules_active:
            for r in passed:
                ok, why = match_rules(
                    r.get("attrs") or {}, rules_obj,
                    size_gb=r.get("size_gb"), seeders=r.get("seeders"),
                    grabs=r.get("grabs"))
                r["_rule_ok"] = bool(ok)
                if not ok:
                    r["_rule_why"] = why
        passed = self._rank_rows(name, passed, self.store.prefs())

        # 带了年份就只留那一年：同名作品（天下第一 2005 剧集 / 1983 电影）靠这一条分开
        year = str(intent.get("year") or "").strip()
        if year and passed:
            kept = [r for r in passed if remote_ui.row_year(r) == year]
            if not kept:
                have = [y for y in (remote_ui.row_year(r) for r in passed) if y]
                uniq = list(dict.fromkeys(have))[:5]
                return (f"「{name}」没搜到 {year} 年的资源。\n"
                        f"这次搜到的年份：{'/'.join(uniq) or '没标年份'}。\n"
                        f"去掉年份再搜一次（收 {name}）就能看到全部。")
            passed = kept
            note = (note + "\n" if note else "") + f"只列 {year} 年的资源"
        elif year_hint and passed:
            # TMDB 那一部的年份只用来**排序**，不做硬过滤：不少种子名里根本不写年份，
            # 硬筛会把它们全砍掉；排序则能把「同年 / 没标年」的排前面。
            passed.sort(key=lambda r: 0 if remote_ui.row_year(r) in ("", year_hint) else 1)

        if not passed:
            return (f"「{name}」没搜到可用资源。\n"
                    "换个片名写法，或去掉集数限制，或去插件页确认站点可搜索。\n"
                    "想让它按计划一直帮你追，就发「订阅 %s」挂个订阅。" % name
                    + self._search_fail_reason(result))

        # 分类标签的线索：认片带过来的最准；带站点直搜时补一次 TMDB 快查，
        # 否则动漫在站点里只报「电视剧」，列表分不清动画和真人剧。
        hint = dict(tag_hint or {})
        if not hint and remote_ui.is_qq():
            try:
                hint = meta_identify(name, "movie" if intent.get("kind") == "movie"
                                     else "series") or {}
            except Exception as exc:  # noqa: BLE001 - 认不出就退回站点分类
                logger.info(f"[{self.plugin_name}] 分类识别跳过：{type(exc).__name__}: {exc}")
                hint = {}
        # 「收 片名」按「分辨率 × 编码」分栏：先摆栏菜单（集数范围 + 缺集），
        # 回栏号再看这一栏从新到旧的全部种子。QQ / 飞书 / 微信统一用这一套；
        # 订阅预览（mode=preview）仍走原来的平铺列表。
        lanes = self._build_lanes(name, passed)
        if rules_active:
            # 规则栏（默认下载）排前，其它规则栏接后；栏上标出规则栏 / 其它规则
            for lane in lanes:
                lane["rule"] = bool(lane.get("rule", True))
                # 只有本片命中固定设置（或本次指定清晰度）的栏才算规则栏；
                # 不满足规则的规格栏、同名其他作品的栏都归「其它规则」
                ok = lane["rule"] and not lane.get("other")
                lane["rule_label"] = "规则栏" if ok else "其它规则"
            lanes = self._order_lanes(lanes)
        rows = [r for lane in lanes for r in lane["rows"]]
        pending = {"name": name, "token": result.get("token") or "",
                   "rows": rows, "all_rows": rows, "offset": 0,
                   "ep_start": intent.get("ep_start"),
                   "season": intent.get("season"),
                   "kind": intent.get("kind") or "series",
                   "year": year, "note": note, "hint": hint,
                   "chosen": dict(intent.get("chosen") or {}),
                   "errors": len(result.get("errors") or []),
                   "at": self._now_ts()}
        if lanes is not None:
            pending.update({"lanes": lanes, "lane": None, "lane_offset": 0})
        self._pending_dl[key] = pending
        return self._dl_text(pending, key)

    def _build_lanes(self, name: str, rows: list) -> list:
        """QQ 收资源分栏：本片和「标题对不上片名的同名其他作品」分开归栏。

        两边各自按「分辨率 × 编码」归栏、各自按集数去重，免得异名作品同集号的
        种子把本片的挤掉；其他作品的栏接在后面（菜单里画分隔线）。
        """
        cut = self._other_from(name, rows)
        if not cut:
            return remote_ui.build_lanes(rows)
        return (remote_ui.build_lanes(rows[:cut - 1])
                + remote_ui.build_lanes(rows[cut - 1:], other=True))

    @staticmethod
    def _order_lanes(lanes: list) -> list:
        """规则栏（默认下载）排前、其它规则栏接后；同名其他作品的栏始终在最后。"""
        main = [l for l in lanes if not l.get("other")]
        other = [l for l in lanes if l.get("other")]
        return ([l for l in main if l.get("rule", True)]
                + [l for l in main if not l.get("rule", True)]
                + [l for l in other if l.get("rule", True)]
                + [l for l in other if not l.get("rule", True)])

    @staticmethod
    def _hit_eps(hit: dict) -> list[int]:
        """一条下载台账记录覆盖的集号：先看记下的 episodes/episode，再从标题补认。"""
        eps = set(_ep_numbers(hit.get("episodes") or []))
        if hit.get("episode") not in (None, ""):
            eps.update(_ep_numbers([hit.get("episode")]))
        if not eps:
            try:
                span = remote_ui.row_ep_span(hit)
            except Exception:  # noqa: BLE001 - 老记录字段不全，认不出就当没有
                span = None
            if span:
                eps.update(range(span[0], span[1] + 1))
        return sorted(eps)

    def _mark_lane_done(self, name: str, lanes: list, *, tmdb_id: int = 0,
                        kind: str = "series", season: Optional[int] = None) -> None:
        """把「同一部片、下载完成并入库过」的集数写到栏上：已下 N 集 / 已下1-10集。

        口径统一为「真正入库过」（``landed_eps``）：
        - 台账里已经确认入库的集（``landed_eps``）永久算数——后来看完删了、
          换了硬盘也不缩水，因为「已下载过」这件事发生过，不该再下一遍；
        - 还没确认入库的提交（刚下完还在整理 / 下载器里删了没下完）不算，
          只把「台账 ∩ 当前媒体库」里确实在库的集当作入库确认；
        - 跨规格各算各的（4K / 1080p × H.265 / H.264 分开归栏），别的片不混入；
        - 没有台账、只有唯一规则栏时，直接按媒体库现存集数兜底。
        """
        for lane in lanes:
            lane.pop("done_short", None)
            lane.pop("done_text", None)
        core = _norm_name(name)
        if not core or not lanes or str(kind) == "movie":
            return
        try:
            hits = self.store.hits()
        except Exception as exc:  # noqa: BLE001 - 台账读不到就只看规则栏兜底
            logger.info(f"[{self.plugin_name}] 已下集数读台账跳过：{type(exc).__name__}: {exc}")
            hits = []
        mine: list[dict] = []
        for hit in hits:
            if str(hit.get("status") or "submitted") != "submitted":
                continue
            who = _norm_name(str(hit.get("show") or hit.get("sub") or ""))
            if who and who == core:
                mine.append(hit)
        # 只有「还没确认入库的提交」或「没有台账要兜底」时才需要查库
        need_lib = (not mine) or any(not hit.get("landed_eps") for hit in mine)
        # 入库证据 = 媒体库现存集 ∪ 转移历史（转移成功就进过库，删了记录仍在）
        lib_set: set[int] = set()
        if need_lib:
            try:
                tid = int(tmdb_id or 0)
            except (TypeError, ValueError):
                tid = 0
            if not tid:
                try:
                    info = meta_identify(name, kind) or {}
                    tid = int(info.get("tmdb_id") or 0)
                except Exception as exc:  # noqa: BLE001 - 认不出片就不查库
                    logger.info(f"[{self.plugin_name}] 已下集数识别跳过：{type(exc).__name__}: {exc}")
                    tid = 0
            if tid:
                try:
                    lib = meta_library_eps_checked(tid, season)
                except Exception as exc:  # noqa: BLE001 - 媒体库查不了就按没入库算
                    logger.info(f"[{self.plugin_name}] 已下集数读取媒体库跳过：{type(exc).__name__}: {exc}")
                    lib = None
                if lib:
                    lib_set = {int(x) for x in lib if int(x) > 0}
                try:
                    hist = meta_transferred_eps(tid, season) or []
                except Exception:  # noqa: BLE001 - 转移历史读不到就只用媒体库
                    hist = []
                lib_set |= {int(x) for x in hist if int(x) > 0}
        got: dict[tuple[str, str], set[int]] = {}
        for hit in mine:
            attrs = dict(hit.get("attrs") or {})
            if not attrs.get("resolutions") and hit.get("resolution"):
                attrs["resolutions"] = [hit.get("resolution")]
            res, codec, _tone = remote_ui._row_spec({
                "attrs": attrs,
                "title": hit.get("title") or "",
                "original_title": hit.get("original_title") or "",
                "description": hit.get("description") or "",
                "badges": hit.get("badges") or [],
            })
            eps = {int(x) for x in _ep_numbers(hit.get("landed_eps") or [])}
            if not eps and lib_set:
                # 老台账没 landed_eps：以当前库里还在的集作入库确认
                eps = set(self._hit_eps(hit)) & lib_set
            if eps:
                got.setdefault((res, codec), set()).update(eps)
        rule_lanes = [l for l in lanes if l.get("rule", True) and not l.get("other")]
        if not got and not mine and lib_set and len(rule_lanes) == 1:
            only = rule_lanes[0]
            got[(str(only.get("res") or ""), str(only.get("codec") or ""))] = set(lib_set)
        for lane in lanes:
            key = (str(lane.get("res") or ""), str(lane.get("codec") or ""))
            eps = got.get(key)
            if not eps:
                continue
            short = remote_ui.done_eps_label(eps, short=True)
            full = remote_ui.done_eps_label(eps)
            if short:
                lane["done_short"] = short
            if full:
                lane["done_text"] = full

    # 已提交多久还没进媒体库就视作失效提交（下载器里删了 / 没下完）：
    # 给正在下载的大包留足时间，过了宽限期自动从「已下载资源」台账清掉。
    HIT_LAND_GRACE_HOURS = 24

    def _watch_downloaders(self) -> set[str]:
        """「关注下载器」生效集合（v1.10.151 / 语义更新 v1.10.153）。

        「固定设置」里勾的优先——下载中 / 待入库只显示这些下载器里的种子，自动
        刮削入库也只针对它们；没勾时回退到插件设置「启用自动入库的下载器」；
        **两处都没勾 = 不关注任何下载器（空集）：不读取下载器任务、不显示 / 不追踪
        下载中和原先已下载完成的种子**（v1.10.153 用户诉求；老版本曾当「全部」）。
        """
        raw: object = []
        try:
            raw = (self.store.defaults() or {}).get("watch_downloaders") or []
        except Exception:  # noqa: BLE001 - 读不到固定设置就按插件设置来
            raw = []
        if isinstance(raw, str):
            raw = [raw]
        picked = {str(x).strip() for x in raw if str(x or "").strip()}
        return picked or set(self._ingest_downloaders)

    def _task_hash_sets(self) -> Dict[str, Optional[set[str]]]:
        """问下载器当前任务里的种子 hash（小写）→ {下载器名: 集合 | None}。

        None = 这个下载器查不了（没配置 / 连不上 / 超时 / 报错 / 接口不支持），
        调用方不能把「查不到」当成「任务被删了」；桥不支持或整体出错返回 {}。
        v1.10.153：只查「关注下载器」；没勾任何下载器 → 不查（返回 {}）。
        """
        watch = self._watch_downloaders()
        if not watch:
            return {}
        fn = getattr(self.bridge, "task_hashes", None)
        if not callable(fn):
            return {}
        try:
            try:
                res = fn(names=sorted(watch))
            except TypeError:
                res = fn()
        except Exception as exc:  # noqa: BLE001 - 下载器查不了就当未知
            logger.info(f"[{self.plugin_name}] 已下载台账查询下载器任务跳过："
                        f"{type(exc).__name__}: {exc}")
            return {}
        if not isinstance(res, dict):
            return {}
        out: Dict[str, Optional[set[str]]] = {}
        for key, val in res.items():
            if str(key) not in watch:
                continue
            if val is None:
                out[str(key)] = None
                continue
            try:
                out[str(key)] = {str(x).strip().lower() for x in val if str(x).strip()}
            except TypeError:
                out[str(key)] = None
        return out

    @staticmethod
    def _hit_task_state(hit: dict, sets: Dict[str, Optional[set[str]]]) -> Optional[bool]:
        """提交的种子还在下载器里吗？True=在 / False=已删 / None=查不了。"""
        h = str(hit.get("hash") or "").strip().lower()
        if not h:
            return None
        name = str(hit.get("downloader") or "").strip()
        if name:
            got = sets.get(name)
            if got is None:
                return None
            return h in got
        # 老记录没记下载器名：任一已配置下载器里有就算在；全查不了才算查不了
        known = [v for v in sets.values() if v is not None]
        if not known:
            return None
        return any(h in v for v in known)

    def _task_state_map(self) -> Dict[str, Optional[dict]]:
        """问下载器当前任务实时状态 → {下载器名: {hash: {"done","progress"}} | None}。

        ``None`` / 不在返回里的下载器 = 查不了（没配置 / 连不上 / 超时 / 报错），
        和 ``_task_hash_sets`` 一样不能当「任务被删了」。``done`` True = 下载器里
        已下完（做种 / 等待整理），False = 还在下载，None = 没读到进度。
        v1.10.153：只查「关注下载器」；没勾任何下载器 → 不查（返回 {}）。
        """
        watch = self._watch_downloaders()
        if not watch:
            return {}
        fn = getattr(self.bridge, "task_states", None)
        if not callable(fn):
            return {}
        try:
            try:
                res = fn(names=sorted(watch))
            except TypeError:
                res = fn()
        except Exception as exc:  # noqa: BLE001 - 查询失败按未知处理
            logger.info(f"[{self.plugin_name}] 下载器任务状态查询跳过："
                        f"{type(exc).__name__}: {exc}")
            return {}
        if not isinstance(res, dict):
            return {}
        out: Dict[str, Optional[dict]] = {}
        for key, val in res.items():
            if str(key) not in watch:
                continue
            if not isinstance(val, dict):
                out[str(key)] = None
                continue
            norm: Dict[str, dict] = {}
            for h, st in val.items():
                hh = str(h or "").strip().lower()
                if not hh:
                    continue
                st = st if isinstance(st, dict) else {}
                done = st.get("done")
                prog = st.get("progress")
                norm[hh] = {
                    "done": done if isinstance(done, bool) else None,
                    "progress": (int(prog) if isinstance(prog, (int, float))
                                 and not isinstance(prog, bool) else None),
                    "seeders": st.get("seeders"),
                    "leechers": st.get("leechers"),
                }
            out[str(key)] = norm
        return out

    @staticmethod
    def _hash_sets_of(states: Optional[dict]) -> Dict[str, Optional[set[str]]]:
        """任务状态映射 → 任务 hash 集合映射（对账复用同一轮探测，不再问一遍下载器）。"""
        if not isinstance(states, dict):
            return {}
        return {str(k): (None if v is None else set(v.keys()))
                for k, v in states.items()}

    @staticmethod
    def _states_from_full(full: Optional[dict]) -> Dict[str, Optional[dict]]:
        """从「任务全量详情」映射派生「任务状态」映射，避免再问一遍下载器。

        ``_task_full_map`` 返回的每行已含 ``done`` / ``progress`` / ``seeders`` /
        ``leechers``，与 ``_task_state_map`` 需要的字段一致；这里直接取子集，
        让「下载中 / 待入库」整屏只查询一次下载器，已下完的数据不再重复挂载。
        """
        if not isinstance(full, dict):
            return {}
        out: Dict[str, Optional[dict]] = {}
        for key, val in full.items():
            if not isinstance(val, dict):
                out[str(key)] = None
                continue
            norm: Dict[str, dict] = {}
            for h, st in val.items():
                hh = str(h or "").strip().lower()
                if not hh:
                    continue
                st = st if isinstance(st, dict) else {}
                norm[hh] = {
                    "done": st.get("done"),
                    "progress": st.get("progress"),
                    "seeders": st.get("seeders"),
                    "leechers": st.get("leechers"),
                    # v1.10.137：老数据按下载器真实完成时间判断（部署日截止点）
                    "completed_at": st.get("completed_at"),
                }
            out[str(key)] = norm
        return out

    def _task_full_map(self) -> Dict[str, Optional[dict]]:
        """问下载器当前全部任务（带种子名 / 保存路径 / 分类）。

        返回 ``{下载器名: {hash: {done, progress, name, save_path, category}} | None}``。
        读不到的下载器为 ``None``。用于「自添」识别：任务 hash 不在插件台账 / 来源
        账本里的种子才是自己往下载器加的，用 ``name`` 解析片名身份。
        v1.10.153：只查「关注下载器」；没勾任何下载器 → 不查（返回 {}），不读取
        下载中的任务，也不读取原先已下载完成的种子。
        """
        watch = self._watch_downloaders()
        if not watch:
            return {}
        fn = getattr(self.bridge, "task_full_rows", None)
        if not callable(fn):
            return {}
        try:
            try:
                res = fn(names=sorted(watch))
            except TypeError:
                res = fn()
        except Exception as exc:  # noqa: BLE001 - 查询失败按未知处理
            logger.info(f"[{self.plugin_name}] 下载器任务详情查询跳过："
                        f"{type(exc).__name__}: {exc}")
            return {}
        if not isinstance(res, dict):
            return {}
        out: Dict[str, Optional[dict]] = {}
        for key, val in res.items():
            if str(key) not in watch:
                continue
            if not isinstance(val, dict):
                out[str(key)] = None
                continue
            norm: Dict[str, dict] = {}
            for h, st in val.items():
                hh = str(h or "").strip().lower()
                if not hh:
                    continue
                st = st if isinstance(st, dict) else {}
                norm[hh] = {
                    "done": st.get("done") if isinstance(st.get("done"), bool) else None,
                    "progress": st.get("progress"),
                    "name": str(st.get("name") or "").strip(),
                    "save_path": str(st.get("save_path") or "").strip(),
                    "category": str(st.get("category") or "").strip(),
                    "seeders": st.get("seeders"),
                    "leechers": st.get("leechers"),
                    "completed_at": st.get("completed_at"),
                }
            out[str(key)] = norm
        return out

    @staticmethod
    def _hit_live_state(hit: dict, states: Optional[dict]) -> dict:
        """这条提交的种子此刻在下载器里的状态。

        返回 ``{"state", "progress", "seeders", "leechers"}``：``downloading`` 下载器明确说还在下；
        ``ready`` 下载器里已下完（做种 / 待整理），等刮削入库；``gone`` 下载器
        查得到但任务已不在；``unknown`` 没记 hash / 查不了 / 没返回进度。
        ``seeders`` / ``leechers`` 是实时做种 / 下载人数（读不出 None）。
        """
        h = str(hit.get("hash") or "").strip().lower()
        if not h or not isinstance(states, dict):
            return {"state": "unknown", "progress": None, "seeders": None,
                    "leechers": None, "completed_at": None}
        name = str(hit.get("downloader") or "").strip()
        row = None
        found = False
        if name:
            if name in states:
                m = states.get(name)
                if isinstance(m, dict):
                    found = True
                    row = m.get(h)
        else:
            known = [m for m in states.values() if isinstance(m, dict)]
            if known:
                found = True
                for m in known:
                    if h in m:
                        row = m[h]
                        break
        if not found:
            return {"state": "unknown", "progress": None, "seeders": None,
                    "leechers": None, "completed_at": None}
        if row is None:
            return {"state": "gone", "progress": None, "seeders": None,
                    "leechers": None, "completed_at": None}
        done = row.get("done") if isinstance(row, dict) else None
        prog = row.get("progress") if isinstance(row, dict) else None
        prog = prog if isinstance(prog, int) and not isinstance(prog, bool) else None
        seeders = row.get("seeders") if isinstance(row, dict) else None
        leechers = row.get("leechers") if isinstance(row, dict) else None
        completed_at = row.get("completed_at") if isinstance(row, dict) else None
        if done is True:
            return {"state": "ready", "progress": prog, "seeders": seeders,
                    "leechers": leechers, "completed_at": completed_at}
        if done is False:
            return {"state": "downloading", "progress": prog,
                    "seeders": seeders, "leechers": leechers, "completed_at": completed_at}
        return {"state": "unknown", "progress": prog, "seeders": seeders,
                "leechers": leechers, "completed_at": completed_at}

    @staticmethod
    def _hit_is_landed(hit: dict) -> bool:
        """这条台账是否已经确认入库过（电影 landed / 剧集 landed_eps 有集号）。"""
        return hit.get("landed") is True or bool(_ep_numbers(hit.get("landed_eps") or []))

    # ------------------------------------------------ 待入库「部署日截止点」过滤
    # v1.10.137：不再用「30 天滚动窗口」（_INGEST_FRESH_DAYS），改为「本版插件更新/
    # 安装当天」为截止点。部署日之前就已下完 / 一直没入库的老数据（做种中任务永远
    # 在下载器里，对账不清）不再反复进「待入库」被刮削；仍在下载中的不受影响。
    _INGEST_CUTOFF_KEY = "ingest_cutoff"   # backend 持久化键：本版本部署日（YYYY-MM-DD）

    def _init_ingest_cutoff(self) -> None:
        """记录「本版本部署日」：首次以某版本启动时把当天写进 backend，持久化保存。

        之后插件重启 / 再次更新都不会回退（只有版本变化才推进到新的一天）。
        写失败不影响启动——读不到时退回旧的 30 天窗口兜底。
        """
        try:
            today = self._now_text()[:10]   # YYYY-MM-DD（东八区）
            old = str(self.store.backend.load(self._INGEST_CUTOFF_KEY, "") or "").strip()[:10]
            # 旧值无效 / 比今天还晚（异常）→ 重写为今天；否则保持原部署日不动。
            if not old or old > today:
                self.store.backend.save(self._INGEST_CUTOFF_KEY, today)
        except Exception as exc:  # noqa: BLE001 - 部署日写不进就退回旧窗口
            logger.debug(f"[{self.plugin_name}] 部署日记录跳过：{type(exc).__name__}: {exc}")

    def _ingest_cutoff_dt(self):
        """「本版本部署日」的 00:00:00（naive datetime）；读不到返回 None。

        部署日之前已完成 / 已提交的数据算「老数据」：不显示、不再自动刮削。
        读不到（backend 异常 / 格式不对）返回 None，调用方退回旧逻辑保守处理。
        """
        try:
            text = str(self.store.backend.load(self._INGEST_CUTOFF_KEY, "") or "").strip()[:10]
        except Exception:  # noqa: BLE001 - 读不到就退回旧逻辑
            return None
        if not text:
            return None
        try:
            from datetime import datetime
            return datetime.strptime(text, "%Y-%m-%d")
        except (TypeError, ValueError):
            return None

    def _ingest_fresh(self, hit: dict, done_at=None) -> bool:
        """这条「待入库」种子还该显示 / 刮削吗（部署日之前的老数据不再刮削）。

        v1.10.137：以「本版插件更新/安装日」为截止点。**下载完成时间**（``done_at``，
        下载器真实 ``completed_at``）早于部署日的算老数据：不显示、也不再自动刮削；
        拿不到完成时间就退用提交时间 ``at`` 判断（更保守）。仍在下载中的不受影响
        （调用方只在 stage=ingest 时调这里）。

        ``done_at`` 由调用方从下载器 ``completed_at`` 解析后传入；没传就退用
        ``hit.at``。读不到时间保守算新鲜（不误伤新种子）。
        """
        at = None
        if done_at is not None:
            at = done_at
        else:
            at = self._hit_time_dt(hit.get("at"))
        cutoff = self._ingest_cutoff_dt()
        if cutoff is None:
            # 读不到部署日（旧插件升级前没有）：退回 30 天窗口，别误伤新种子
            if at is None:
                return True
            try:
                now_dt = self._now_dt().replace(tzinfo=None)
            except Exception:  # noqa: BLE001 - 时间算不出当新鲜处理
                return True
            return (now_dt - at).total_seconds() <= self.INGEST_FRESH_DAYS * 86400
        if at is None:
            return True
        # 部署日 00:00:00 之后完成的才算「新数据」；之前的下完老数据不显示
        return at >= cutoff

    def _downloading_rows(self, hits: list, states: Optional[dict]) -> list[dict]:
        """「下载中」栏数据：已提交未入库的记录 + 下载器实时状态。

        已入库的不进这栏（它们在「已下载资源」永久保存）；下载器明确查不到任务
        的也不进（下载中删了 = 既不算已下也不算在下载，下一轮对账会清掉台账）。
        每行带 ``stage``：``downloading``（下载器还在下）/ ``ingest``（已下完等待
        刮削入库 / 状态未知）——前端用它在「下载中」与「待入库」两处分配。

        v1.10.132：**待入库只留新鲜种子**。已下完 / 状态未知的记录超过
        ``INGEST_FRESH_DAYS``（30 天）的不进「待入库」也不再刮削——原先早就下完、
        一直没入库成功的老记录（做种中任务永远在，对账不清）不反复冒出来烦人；
        还在下的（stage=downloading）不受影响，始终显示。
        """
        out: list[dict] = []
        watch = self._watch_downloaders()
        if not watch:
            return out      # v1.10.153：没勾「关注下载器」= 不关注任何下载器，不显示
        subs_idx: Optional[dict] = None
        origins: Optional[dict] = None
        for hit in hits or []:
            if not isinstance(hit, dict):
                continue
            if str(hit.get("status") or "submitted") != "submitted":
                continue
            if self._hit_is_landed(hit):
                continue
            # v1.10.151：下载中 / 待入库只关注勾选的下载器（固定设置·关注下载器）
            # v1.10.153：没勾任何下载器 → 上面已返回空；这里按勾选严格过滤
            dn = str(hit.get("downloader") or "").strip()
            if not dn:
                if subs_idx is None:
                    try:
                        subs_idx = {str(s.get("id") or ""): s for s in self.store.subs()
                                    if isinstance(s, dict)}
                    except Exception:  # noqa: BLE001 - 拿不到订阅就当没记下载器
                        subs_idx = {}
                dn = str((subs_idx.get(str(hit.get("sub_id") or "")) or {})
                         .get("downloader_id") or "").strip()
            if dn not in watch:
                continue
            live = self._hit_live_state(hit, states or {})
            if live["state"] == "gone":
                continue
            stage = "downloading" if live["state"] == "downloading" else "ingest"
            # 待入库（已下完 / 状态未知）但早于「本版部署日」：不再刮削，也不显示。
            # 下载器真实完成时间优先（completed_at），拿不到退用提交时间 at。
            if stage == "ingest":
                done_dt = self._ts_to_dt(live.get("completed_at"))
                if not self._ingest_fresh(hit, done_at=done_dt):
                    continue
            if origins is None:
                try:
                    self._ensure_origin_backfill()
                except Exception:  # noqa: BLE001 - 回填失败不影响显示
                    pass
                try:
                    origins = self._origin_state()
                except Exception:  # noqa: BLE001 - 账本读不到退回 sub_id 判断
                    origins = {}
            row = dict(hit)
            row["live_state"] = live["state"]
            row["live_progress"] = live["progress"]
            row["live_seeders"] = live.get("seeders")
            row["live_leechers"] = live.get("leechers")
            row["stage"] = stage
            # v1.10.153：来源以模块提交账本兜底（订阅 / 收资源），不靠下载器标签
            row["source"] = self._origin_source_of(hit, origins)
            out.append(row)
        return out

    def _selfadd_download_rows(self, states: Optional[dict] = None,
                               full: Optional[dict] = None) -> list[dict]:
        """「下载中」栏补充：下载器里不属于当前台账的任务（v1.10.153 重写）。

        从下载器读**关注下载器**的任务：
        - 任务 hash 在插件台账 hits 里 → 跳过（走 ``_downloading_rows``）；
        - 在模块来源账本 origin_state 里（订阅 / 收资源提交过，但台账被清了）→
          按账本来源标「订阅 / 收资源」显示，**不贴自添标签**；
        - 其余才是自添：**只有经过插件记录过的**（见过它在下载中 ``selfadd_seen`` /
          在追踪 / 已确认）才显示；首次扫描就已下完、没记录过的老种子直接跳过，
          并清掉残留的 pending（v1.10.153 诉求：清除没经过插件记录的种子）。
        没勾「关注下载器」（空集）→ 不读取、返回空。
        ``full`` 由调用方传入（``api_logs`` 只查一次下载器的全量详情），
        传 ``None`` 时兜底自己查一遍。
        """
        watch_dls = self._watch_downloaders()
        if not watch_dls:
            return []
        try:
            hits = self.store.hits()
        except Exception:  # noqa: BLE001 - 台账读不到就当没有台账
            hits = []
        known: set[str] = set()
        for hit in hits or []:
            if not isinstance(hit, dict):
                continue
            hh = self._down_hash(hit)
            if hh:
                known.add(hh)
        try:
            self._ensure_origin_backfill()
        except Exception:  # noqa: BLE001 - 回填失败不影响显示
            pass
        try:
            origins = self._origin_state()
        except Exception:  # noqa: BLE001 - 账本读不到按空
            origins = {}
        try:
            seen = self._selfadd_seen()
        except Exception:  # noqa: BLE001 - 已见台账读不到按空
            seen = {}
        if full is None:
            full = self._task_full_map()
        if not full:
            return []
        now_dt = None
        try:
            now_dt = self._now_dt().replace(tzinfo=None)
        except Exception:  # noqa: BLE001 - 时间算不出不拦（保守全显示）
            now_dt = None
        out: list[dict] = []
        for dn, tasks in full.items():
            if not isinstance(tasks, dict):
                continue
            # v1.10.153：没勾选「关注下载器」的下载器种子一律不显示（空集上面已返回）
            if dn not in watch_dls:
                continue
            for h, row in tasks.items():
                hh = str(h or "").strip().lower()
                if not hh or hh in known:
                    continue
                done = row.get("done")
                rec = self._selfadd_state().get(hh) or {}
                origin = origins.get(hh)
                is_origin = isinstance(origin, dict) and bool(origin)
                if is_origin and str(origin.get("ingest_state") or "") == "done":
                    continue        # v1.10.156：MP 已整理入库（含离线补同步）→ 移出待入库
                st = {} if is_origin else (self._selfadd_pending.get(hh) or {})
                if not is_origin:
                    # v1.10.153：自添必须是插件记录过的（见过下载中 / 在追踪 / 有状态）
                    recorded = bool(seen.get(hh) is not None or st or rec)
                    if not recorded:
                        # 清除没经过插件记录过的残留追踪
                        self._selfadd_pending.pop(hh, None)
                        continue
                    if str(rec.get("state") or "") == "done":
                        continue        # 已入库完毕 → 不再出现在下载中 / 待入库
                live_state = "ready" if done is True else "downloading"
                # 老数据过滤：下完的按下载器真实完成时间 / 部署日截止点筛。
                if live_state == "ready":
                    ready_at = self._ts_to_dt(row.get("completed_at"))
                    if ready_at is None:
                        ready_at = self._hit_time_dt(st.get("ready_at"))
                    if ready_at is None and isinstance(origin, dict):
                        ready_at = self._hit_time_dt(origin.get("at"))
                    cutoff = self._ingest_cutoff_dt()
                    if cutoff is not None and ready_at is not None and ready_at < cutoff:
                        continue
                    # 读不到部署日：退回 30 天窗口兜底（不误伤新种子）
                    if cutoff is None and ready_at is not None and now_dt is not None and (
                            now_dt - ready_at).total_seconds() > self.INGEST_FRESH_DAYS * 86400:
                        continue
                if is_origin:
                    name = str(origin.get("name") or row.get("name") or "").strip()
                    src = str(origin.get("source") or "").strip()
                    if src not in ("订阅", "收资源"):
                        src = "订阅" if str(origin.get("sub_id") or "").strip() else "收资源"
                    out.append({
                        "dedup_key": hh, "hash": hh, "source": src,
                        "sub_id": str(origin.get("sub_id") or ""),
                        "sub": str(origin.get("sub") or name),
                        "show": name, "name": name, "title": name,
                        "path": str(row.get("save_path") or "").strip(),
                        "downloader": dn,
                        "tmdb_id": self._selfadd_int(origin.get("tmdb_id")),
                        "kind": str(origin.get("kind") or "series"),
                        "season": origin.get("season"),
                        "live_state": live_state,
                        "stage": "downloading" if live_state == "downloading" else "ingest",
                        "live_progress": row.get("progress"),
                        "live_seeders": row.get("seeders"),
                        "live_leechers": row.get("leechers"),
                        "ingest_state": "",
                    })
                    continue
                out.append({
                    "dedup_key": hh, "hash": hh, "source": "自添",
                    "name": str(row.get("name") or "").strip(),
                    "title": str(row.get("name") or "").strip(),
                    "sub": str(row.get("name") or "").strip(),
                    "path": str(row.get("save_path") or "").strip(),
                    "downloader": dn,
                    "live_state": live_state,
                    "stage": "downloading" if live_state == "downloading" else "ingest",
                    "live_progress": row.get("progress"),
                    "live_seeders": row.get("seeders"),
                    "live_leechers": row.get("leechers"),
                    "ingest_state": ("confirmed"
                                     if (st.get("confirmed")
                                         or str(rec.get("state") or "") == "confirmed")
                                     else ""),
                })
        return out

    def _inflight_eps(self, sub: dict) -> set[int]:
        """已提交还没入库、且下载器里任务还在的集（「在途集」）。

        没入库不算已下（``delivered_eps`` 不认），但同一集已经在下载器里下着，
        补搜别再把它当缺集、挑另一条种重复提交。返回本订阅（以及同 TMDB 身份
        的直下记录）在途的集号；下载器查不了 / 没记 hash → 不当成在途。
        """
        if (sub.get("kind") or "series") == "movie":
            return set()
        sid = str(sub.get("id") or "")
        try:
            tid = int(sub.get("tmdb_id") or 0)
        except (TypeError, ValueError):
            tid = 0
        season = sub.get("season")
        try:
            hits = self.store.hits()
        except Exception:  # noqa: BLE001 - 台账读不到就当没有在途
            return set()
        cand: list[tuple[dict, list[int]]] = []
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            if str(hit.get("status") or "submitted") != "submitted":
                continue
            if hit.get("landed") is True and not _ep_numbers(hit.get("landed_eps") or []):
                continue   # 电影 / 无集号已确认入库 = 已下，不算在途
            same = str(hit.get("sub_id") or "") == sid
            if not same and tid:
                try:
                    same = (int(hit.get("tmdb_id") or 0) == tid
                            and str(hit.get("kind") or "series") != "movie"
                            and (hit.get("season") in (None, "")
                                 or season in (None, "")
                                 or str(hit.get("season")) == str(season)))
                except (TypeError, ValueError):
                    same = False
            if not same:
                continue
            # 已确认入库的集（landed_eps）不算；同一条记录里还没入库的集（如整包只入库了一部分）
            # 仍在下载器任务里的话照样算在途，别把它当缺集重复下。
            landed = set(_ep_numbers(hit.get("landed_eps") or []))
            eps = _ep_numbers(hit.get("all_eps") or []) or self._hit_eps(hit)
            eps = [e for e in eps if e not in landed]
            if eps:
                cand.append((hit, eps))
        if not cand:
            return set()
        sets = self._task_hash_sets()
        if not sets:
            return set()
        out: set[int] = set()
        for hit, eps in cand:
            if self._hit_task_state(hit, sets) is True:
                out.update(eps)
        return out

    def _reconcile_hits(self, *, force: bool = False,
                        states: Optional[dict] = None) -> int:
        """自动核对「已下载资源」台账：入库过的永久记住，下载器里删了没下完的立刻清掉。

        判定规则只有一条 —— **下载完成并入库过才算已下载**：
        - 集在媒体库里 / 转移历史成功过 → 记进 ``landed_eps``（此后这条记录永久保留：
          用户看完删了也还算已下载，订阅去重继续拦着，不会重复下载）；
        - 已确认入库过（``landed_eps`` / 电影 ``landed``）的记录一律原样保留，不看下载器；
        - 还没入库的提交去问下载器任务状态（按台账里记的种子 hash 查）：
          · 任务**已经不在下载器里**（下载中删了 / 清理了）→ 立刻清掉，不等宽限期，
            清掉后不算已下、去重不再拦、下次补搜能重新下；
          · 任务**还在下载器里**（大包下了很久也正常）→ 留着，不按 24 小时宽限误杀；
          · **查不了**（没记 hash / 下载器连不上 / 超时）→ 照旧按 24 小时宽限期兜底：
            宽限期内先留，过宽限期且没入库才清；
        - 媒体库查不了（数据库不可用）、认不出是哪部片、整理自检重试中的记录保持原样，宁可不删。
        返回本次清理 / 确认入库（写入 landed 标记）的条数。
        """
        now_ts = time.time()
        last = float(getattr(self, "_hits_reconciled_at", 0.0) or 0.0)
        if not force and now_ts - last < 300:
            return 0
        self._hits_reconciled_at = now_ts
        now_text = self._now_text()
        try:
            hits = self.store.hits()
        except Exception:  # noqa: BLE001 - 台账读不到下轮再来
            return 0
        if not hits:
            return 0
        try:
            subs = {str(s.get("id") or ""): s for s in self.store.subs()}
        except Exception:  # noqa: BLE001
            subs = {}
        try:
            now_dt = self._now_dt().replace(tzinfo=None)
        except Exception:  # noqa: BLE001
            now_dt = None
        tid_cache: dict[tuple[str, str], int] = {}
        lib_cache: dict[tuple[int, int], Optional[set[int]]] = {}
        hist_cache: dict[tuple[int, int], set[int]] = {}
        # 老记录没存 tmdb_id 才要现查 TMDB：每次最多认 12 部，别让打开「已下载资源」
        # 等 TMDB 等到转圈；剩下的等下轮（5 分钟巡检 / 下次打开）接着认。
        ident_left = [12]

        def _tid_of(hit: dict, sub: dict) -> int:
            try:
                tid = int(hit.get("tmdb_id") or (sub or {}).get("tmdb_id") or 0)
            except (TypeError, ValueError):
                tid = 0
            if tid:
                return tid
            kind = str(hit.get("kind") or (sub or {}).get("kind") or "series")
            # 老记录（尤其「找资源」手动下载）没存 tmdb_id / show：依次拿
            # 台账片名 → 订阅名 → 来源片名（hit.sub，跳过「手动下载」这类通用名）
            # → 种子标题，逐个去 TMDB 认一次；认出了一次就记公用缓存。
            names: list[str] = []
            for raw in (hit.get("show"), (sub or {}).get("name"),
                        hit.get("sub"), hit.get("title")):
                s = str(raw or "").strip()
                if not s or s in ("手动下载", "远程直下", "订阅先手"):
                    continue
                if s not in names:
                    names.append(s)
            for show in names:
                ck = (_norm_name(show), kind)
                if ck in tid_cache:
                    tid = tid_cache[ck]
                else:
                    tid = 0
                    if ident_left[0] > 0:
                        ident_left[0] -= 1
                        try:
                            info = meta_identify(show, kind) or {}
                            tid = int(info.get("tmdb_id") or 0)
                        except Exception:  # noqa: BLE001 - 认不出是哪部就不动这条记录
                            tid = 0
                    tid_cache[ck] = tid
                if tid:
                    return tid
            return 0

        def _age_hours(hit: dict) -> float:
            raw = str(hit.get("at") or "")[:19]
            if not raw or now_dt is None:
                return 1e9
            try:
                from datetime import datetime

                at = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
                return max(0.0, (now_dt - at).total_seconds() / 3600.0)
            except (TypeError, ValueError):
                return 1e9

        def _mark_landed(hit: dict, eps: list[int], all_eps: list[int]) -> dict:
            """把「已入库的集」写进台账。

            ``landed_eps`` 只增不减（入库确认过的集）；``all_eps`` 留一份这条记录
            原本覆盖的全部集号，入库还在陆续完成时可以继续往 landed_eps 里补；
            ``episode`` / ``episodes`` 与 landed_eps 保持一致，界面只显示真入库的集。
            """
            new_hit = dict(hit)
            new_hit["landed_eps"] = eps
            new_hit["all_eps"] = all_eps
            if len(eps) == 1:
                new_hit["episode"] = eps[0]
                new_hit["episodes"] = []
            else:
                new_hit["episode"] = None
                new_hit["episodes"] = eps
            new_hit["pack"] = len(eps) > 1
            return new_hit

        # v1.10.156：插件没启动时 MP 已整理入库 → 实时 TransferComplete 事件收不到，
        # 台账里的 TMDB 身份/类型还有可能缺或写错（收资源把电影默认记成剧集等），
        # 光查媒体库/转移历史按 TMDB+集号对不上。直接回读 MP 整理记录（hash/path）
        # 兜底：MP 真的整理成功过（succeeded=True / state=ok）就算已入库。
        insp_left = [30]

        def _mp_ingested(hit: dict, kind: str) -> bool:
            h = str(hit.get("hash") or "").strip().lower()
            p = str(hit.get("path") or hit.get("save_path") or "").strip()
            names = [str(hit.get(f) or "").strip() for f in
                     ("original_title", "torrent_name", "title", "name", "show")]
            names = [n for n in names if n]
            if not h and not p:
                return False
            if insp_left[0] <= 0:
                return False
            insp_left[0] -= 1
            try:
                info = transferfix.inspect(
                    download_hash=h, path=p, tmdb_id=0, kind=kind,
                    since=self._fix_since(hit), hint=self._hit_episode_hint(hit),
                    names=names)
            except Exception:  # noqa: BLE001 - 读不到整理记录按没入库处理
                return False
            info = info if isinstance(info, dict) else {}
            if not (info.get("succeeded") is True
                    or str(info.get("state") or "") == "ok"):
                return False
            # 整理记录里的真实类型比台账猜的准（收资源把电影默认记成 series）
            if info.get("kind") in ("movie", "series") and hit.get("kind") != info["kind"]:
                hit["kind"] = info["kind"]
                kind = info["kind"]
            return True

        def _clear_pending_marks(hit: dict) -> None:
            for raw in (hit.get("dedup_key"), hit.get("hash"), hit.get("path")):
                k = str(raw or "").strip()
                if k:
                    self._ingest_ask_notified.pop(k, None)
                    self._pending_ingest.pop(k, None)

        def _sync_sub_landed(hit: dict, kind: str, eps: Optional[list] = None) -> None:
            """对账确认已入库后，把订阅的入库状态也补上（不等 5 分钟巡检）。"""
            sid = str(hit.get("sub_id") or "").strip()
            if not sid:
                return
            try:
                cur = self.store.get_sub(sid)
            except Exception:  # noqa: BLE001 - 订阅读不到不影响台账
                return
            if not isinstance(cur, dict) or not cur:
                return
            now_text = self._now_text()
            try:
                if kind == "movie" or str(cur.get("kind") or "series") == "movie":
                    if (not cur.get("lib_in") or not cur.get("lib_synced")
                            or not cur.get("lib_notified") or cur.get("lib_at") != now_text):
                        self.store.set_sub_fields(sid, lib_in=True, lib_synced=True,
                                                  lib_notified=True, lib_at=now_text)
                    return
                ep_set = sorted({int(x) for x in (eps or []) if int(x) > 0})
                cur_lib = sorted({int(x) for x in (cur.get("library_eps") or [])})
                merged = sorted(set(cur_lib) | set(ep_set))
                fields: dict = {}
                if merged != cur_lib:
                    fields["library_eps"] = merged
                if (fields or not cur.get("lib_synced")
                        or cur.get("lib_at") != now_text):
                    fields.update({"lib_synced": True, "lib_at": now_text})
                    self.store.set_sub_fields(sid, **fields)
                if ep_set:
                    self.store.mark_delivered(sid, ep_set)
            except Exception:  # noqa: BLE001 - 单条订阅同步失败不影响对账
                pass

        # 下载器任务状态探测：没入库的提交去问下载器「这条种子还在不在」。
        # 全流程只查一次（全部已配置下载器一次拿回），按需触发：没有待核对的记录就不连下载器。
        probe: dict[str, Any] = {"done": False, "sets": {}}

        def _probe_all() -> None:
            if probe["done"]:
                return
            probe["done"] = True
            # 调用方（打开已下载资源）已经拿过实时任务状态就复用，别再问一次下载器
            probe["sets"] = (self._hash_sets_of(states) if states is not None
                             else self._task_hash_sets())

        def _task_present(hit: dict) -> Optional[bool]:
            """提交的种子还在下载器里吗？True=在 / False=已被删 / None=查不了。"""
            h = str(hit.get("hash") or "").strip().lower()
            if not h:
                return None
            _probe_all()
            return self._hit_task_state(hit, probe["sets"] or {})

        grace = float(getattr(self, "HIT_LAND_GRACE_HOURS", 24) or 24)
        kept: list[dict] = []
        changed = 0
        gone_pruned = 0
        old_pruned = 0
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            if str(hit.get("status") or "submitted") != "submitted":
                kept.append(hit)
                continue
            # 整理自检还在重试的提交（认错片等待重整）先不动，交给自检收敛
            if str(hit.get("fix_state") or "") in ("failed", "wrong", "retrying"):
                kept.append(hit)
                continue
            sub = subs.get(str(hit.get("sub_id") or "")) or {}
            tid = _tid_of(hit, sub)
            kind = str(hit.get("kind") or sub.get("kind") or "series")
            if not tid:
                # 认不出 TMDB 身份（收资源把电影记成剧集 / 没解析出 ID）：
                # 以前直接放过 → 永远留在待入库；现在按 MP 整理记录兜底。
                if _mp_ingested(hit, "movie" if kind == "movie" else "series"):
                    new_hit = dict(hit)
                    new_hit["landed"] = True
                    new_hit["landed_at"] = now_text
                    if kind != "movie":
                        new_hit["landed_eps"] = _ep_numbers(
                            hit.get("landed_eps") or hit.get("all_eps") or []) or self._hit_eps(hit)
                    kept.append(new_hit)
                    changed += 1
                    _clear_pending_marks(hit)
                    _sync_sub_landed(new_hit, kind, new_hit.get("landed_eps") or [])
                    continue
                kept.append(hit)
                continue
            settled = _age_hours(hit) >= grace
            if kind == "movie":
                # 已确认入库过的电影：永久保留（删了也不重下）
                if hit.get("landed"):
                    kept.append(hit)
                    continue
                title = str(hit.get("show") or sub.get("meta_title") or sub.get("name") or "")
                try:
                    in_lib = meta_library_movie(tid, title, "")
                except Exception:  # noqa: BLE001
                    in_lib = None
                if not in_lib:
                    # 媒体库同步有延迟 / 看完删了：转移历史里有过也算入库过
                    try:
                        in_lib = True if (meta_movie_transfer(tid) or {}) else in_lib
                    except Exception:  # noqa: BLE001
                        pass
                if in_lib is True:
                    new_hit = dict(hit)
                    new_hit["landed"] = True
                    new_hit["landed_at"] = now_text
                    kept.append(new_hit)
                    changed += 1
                    _clear_pending_marks(hit)
                    _sync_sub_landed(new_hit, "movie")
                    continue
                # 插件离线错过事件 / 台账 TMDB 身份缺失或写错：直接看 MP 整理记录
                if _mp_ingested(hit, "movie"):
                    new_hit = dict(hit)
                    new_hit["landed"] = True
                    new_hit["landed_at"] = now_text
                    kept.append(new_hit)
                    changed += 1
                    _clear_pending_marks(hit)
                    _sync_sub_landed(new_hit, "movie")
                    continue
                if in_lib is False:
                    # 已归档完结 / 订阅记录过「曾在库里」：看完删了也永久保留，记成入库过
                    if sub.get("archived") or sub.get("lib_in") is True:
                        new_hit = dict(hit)
                        new_hit["landed"] = True
                        new_hit["landed_at"] = now_text
                        kept.append(new_hit)
                        changed += 1
                        _clear_pending_marks(hit)
                        _sync_sub_landed(new_hit, "movie")
                        continue
                    # 库里没有、转移历史也没有 → 问下载器：任务已删就立刻清，不占宽限期
                    present = _task_present(hit)
                    if present is False:
                        changed += 1
                        gone_pruned += 1
                        continue
                    if present is not True and settled:
                        changed += 1
                        old_pruned += 1
                        continue
                kept.append(hit)
                continue
            stayed = _ep_numbers(hit.get("landed_eps") or [])
            season_raw = hit.get("season")
            if season_raw in (None, ""):
                season_raw = sub.get("season")
            try:
                season = int(season_raw) if season_raw not in (None, "") else None
            except (TypeError, ValueError):
                season = None
            ck = (tid, int(season or 0))
            if ck not in lib_cache:
                try:
                    lib = meta_library_eps_checked(tid, season)
                except Exception:  # noqa: BLE001
                    lib = None
                lib_cache[ck] = None if lib is None else {int(x) for x in lib if int(x) > 0}
            lib = lib_cache[ck]
            if lib is None:
                # 媒体库读不到：仍按 MP 整理记录兜底（离线期间入库的不能一直挂着）
                if _mp_ingested(hit, "series"):
                    eps_all0 = _ep_numbers(hit.get("all_eps") or []) or self._hit_eps(hit)
                    if eps_all0:
                        marked = _mark_landed(hit, sorted(set(stayed) | set(eps_all0)), eps_all0)
                        marked["landed_at"] = now_text
                        kept.append(marked)
                        _clear_pending_marks(hit)
                        _sync_sub_landed(marked, "series", marked.get("landed_eps") or [])
                    else:
                        marked = dict(hit)
                        marked["landed"] = True
                        marked["landed_at"] = now_text
                        kept.append(marked)
                        _clear_pending_marks(hit)
                        _sync_sub_landed(marked, "series", stayed)
                    changed += 1
                    continue
                kept.append(hit)
                continue
            if ck not in hist_cache:
                try:
                    hist_cache[ck] = {int(x) for x in (meta_transferred_eps(tid, season) or [])
                                      if int(x) > 0}
                except Exception:  # noqa: BLE001 - 读不到转移历史就只认媒体库
                    hist_cache[ck] = set()
            # 入库证据 = 媒体库现存集 ∪ 转移历史（转移成功就进过库，看完删了历史仍在）
            seen = lib | hist_cache[ck]
            # 这条记录原本覆盖的全部集号（已缩过的记录从 all_eps 拿原范围）
            eps_all = _ep_numbers(hit.get("all_eps") or []) or self._hit_eps(hit)
            if eps_all:
                in_lib = sorted(set(eps_all) & seen)
                if in_lib:
                    landed = sorted(set(stayed) | set(in_lib))
                    if not stayed or landed != stayed:
                        # 有新的集确认入库 → 记进 landed_eps（只增不减），记录永久保留
                        marked = _mark_landed(hit, landed, eps_all)
                        marked["landed_at"] = now_text
                        kept.append(marked)
                        changed += 1
                        _clear_pending_marks(hit)
                        _sync_sub_landed(marked, "series", landed)
                    else:
                        kept.append(hit)
                    continue
                if stayed:
                    # 之前入库过、现在库里没有了（看完删了）：照样算已下载，永久保留
                    kept.append(hit)
                    continue
                # 插件离线错过事件 / 身份对不上：MP 整理记录成功过就算入库
                if _mp_ingested(hit, "series"):
                    landed = sorted(set(stayed) | set(eps_all))
                    marked = _mark_landed(hit, landed, eps_all)
                    marked["landed_at"] = now_text
                    kept.append(marked)
                    changed += 1
                    _clear_pending_marks(hit)
                    _sync_sub_landed(marked, "series", landed)
                    continue
                if sub.get("archived"):
                    # 已完结订阅：区间里下到过的集都在 delivered_eps（只增不减）。
                    # 看完删了、转移历史也没了也不清记录；对得上的集记成已入库，永久显示。
                    delivered = {int(x) for x in (sub.get("delivered_eps") or [])}
                    done_eps = sorted(set(stayed) | (set(eps_all) & delivered))
                    if done_eps and done_eps != stayed:
                        kept.append(_mark_landed(hit, done_eps, eps_all))
                        changed += 1
                    else:
                        kept.append(hit)
                    continue
                # 从没确认入库 → 问下载器任务还在不在：
                # 删了立即清、还在就留着（大包可能下很久）、查不了才按宽限期兜底
                present = _task_present(hit)
                if present is False:
                    changed += 1
                    gone_pruned += 1
                    continue
                if present is not True and settled:
                    changed += 1
                    old_pruned += 1
                    continue
                kept.append(hit)
                continue
            # 老台账没记集号：认不出覆盖哪几集就没法证明它没入库，
            # 宁可不删（以前过 24 小时宽限期就清，已完结的老记录会整批消失）；
            # 但 MP 整理记录明确成功过的，说明已经入库，直接标 landed 移出待入库。
            if _mp_ingested(hit, "series"):
                marked = dict(hit)
                marked["landed"] = True
                marked["landed_at"] = now_text
                kept.append(marked)
                changed += 1
                _clear_pending_marks(hit)
                _sync_sub_landed(marked, "series", stayed)
                continue
            kept.append(hit)
        if changed:
            try:
                self.store.save_hits(kept)
            except Exception as exc:  # noqa: BLE001 - 写不回就下轮再清
                logger.info(f"[{self.plugin_name}] 已下载记录清理写回失败：{type(exc).__name__}: {exc}")
                return 0
            logger.info(f"[{self.plugin_name}] 已下载记录核对 {changed} 条"
                        f"（入库确认 / 下载器已删任务 {gone_pruned} 条 / 过宽限未入库 {old_pruned} 条）")
        return changed

    def _sync_origin_ingests(self, full: Optional[dict] = None,
                             force: bool = False) -> int:
        """来源账本里的「模块提交」行与 MP 整理记录对齐（v1.10.156）。

        收资源 / 订阅提交时记了 ``origin_state``；这类行的 hits 可能已被清掉，
        之前不管 MP 是否已整理入库都一直留在待入库。这里按 hash / 路径回读 MP
        整理记录：整理成功过（含插件离线期间完成的）→ 账本记 ``ingest_state=done``，
        待入库立刻移除；若 hits 里也没有对应记录，顺手补一条已入库台账，
        让它出现在「已下载资源」里。
        """
        now_ts = time.time()
        last = float(getattr(self, "_origin_sync_at", 0.0) or 0.0)
        if not force and now_ts - last < 15:
            return 0
        self._origin_sync_at = now_ts
        try:
            self._ensure_origin_backfill()
            origins = self._origin_state()
        except Exception:  # noqa: BLE001 - 账本读不到不影响页面
            return 0
        if not origins:
            return 0
        live_hashes: set[str] = set()
        ready_hashes: set[str] = set()
        task_names: dict[str, str] = {}
        if isinstance(full, dict):
            for tasks in full.values():
                if not isinstance(tasks, dict):
                    continue
                for h, row in tasks.items():
                    hh = str(h or "").strip().lower()
                    if not hh:
                        continue
                    live_hashes.add(hh)
                    if isinstance(row, dict):
                        if row.get("done") is True:
                            ready_hashes.add(hh)
                        if row.get("name"):
                            task_names[hh] = str(row.get("name") or "")
        try:
            hits = self.store.hits()
        except Exception:  # noqa: BLE001
            hits = []
        hit_map: dict[str, dict] = {}
        for h in hits:
            if isinstance(h, dict):
                hh0 = self._down_hash(h)
                if hh0:
                    hit_map[hh0] = h
        hit_hashes = set(hit_map)
        now_text = self._now_text()
        changed = 0
        checked = 0
        dirty = False
        hits_dirty = False
        for hh, rec in list(origins.items()):
            if not isinstance(rec, dict):
                continue
            if str(rec.get("ingest_state") or "") == "done":
                continue
            if checked >= 30:
                break
            # 还在下的先不查；已下完 / 已不在下载器的都查（离线期间入库的正是后者）
            if full is not None and hh in live_hashes and hh not in ready_hashes:
                continue
            checked += 1
            kind = "movie" if str(rec.get("kind") or "") == "movie" else "series"
            hit0 = hit_map.get(hh) or {}
            # v1.10.157：MP 整理记录 download_hash 为空、台账又没路径时，只能按
            # 种子名 / 片名去匹配（下载器任务名最准，其次是台账里的原始种子标题）
            names: list[str] = []
            for raw in (task_names.get(hh), rec.get("torrent"),
                        rec.get("title"), rec.get("name"),
                        hit0.get("original_title"), hit0.get("title"),
                        hit0.get("name"), hit0.get("show")):
                s = str(raw or "").strip()
                if s and s not in names and s not in ("手动下载", "远程直下", "订阅先手"):
                    names.append(s)
            try:
                info = transferfix.inspect(
                    download_hash=hh,
                    path=str(rec.get("path") or rec.get("save_path")
                             or hit0.get("path") or hit0.get("save_path") or ""),
                    tmdb_id=0, kind=kind, since=str(rec.get("at") or "")[:19],
                    names=names)
            except Exception:  # noqa: BLE001
                continue
            info = info if isinstance(info, dict) else {}
            if not (info.get("succeeded") is True
                    or str(info.get("state") or "") == "ok"):
                continue
            rec["ingest_state"] = "done"
            rec["ingest_at"] = now_text
            if info.get("title"):
                rec["ingest_title"] = str(info.get("title") or "")
            info_kind = str(info.get("kind") or "")
            if info_kind in ("movie", "series") and kind != info_kind:
                rec["kind"] = info_kind
            dirty = True
            changed += 1
            if hh in hit_hashes:
                # 台账里已有这条登记：直接标已入库（不依赖下一轮对账），订阅同步补上
                hit1 = hit0
                if info_kind in ("movie", "series") and hit1.get("kind") != info_kind:
                    hit1["kind"] = info_kind
                    hits_dirty = True
                if not self._hit_is_landed(hit1):
                    hit1["landed"] = True
                    hit1["landed_at"] = now_text
                    if hit1.get("kind") != "movie" and not _ep_numbers(hit1.get("landed_eps") or []):
                        eps0 = _ep_numbers(hit1.get("all_eps") or []) or self._hit_eps(hit1)
                        if eps0:
                            hit1["landed_eps"] = eps0
                    hits_dirty = True
                continue
            # 台账没有这条（之前被清掉了）：补一条已入库记录，进「已下载资源」
            sub_id = str(rec.get("sub_id") or "").strip()
            name = str(rec.get("name") or info.get("title") or hh)
            season = rec.get("season")
            hit_row = {
                "sub_id": sub_id,
                "sub": str(rec.get("sub") or ("订阅先手" if sub_id else "远程直下")),
                "source": str(rec.get("source") or ("订阅" if sub_id else "收资源")),
                "show": name, "title": name, "name": name,
                "dedup_key": hh, "hash": hh,
                "path": str(rec.get("path") or ""),
                "downloader": str(rec.get("downloader") or ""),
                "tmdb_id": self._selfadd_int(rec.get("tmdb_id") or info.get("tmdb_id")),
                "kind": kind, "season": season,
                "status": "submitted", "landed": True,
                "landed_at": now_text, "landed_eps": [], "all_eps": [],
            }
            try:
                self.store.add_hit(hit_row)
                hit_hashes.add(hh)
            except Exception:  # noqa: BLE001 - 补台账失败只影响展示，不影响移除
                pass
        if dirty:
            try:
                self._origin_state_save()
            except Exception:  # noqa: BLE001
                pass
        if hits_dirty:
            try:
                self.store.save_hits(hits)
            except Exception:  # noqa: BLE001 - 写不回下轮对账再补
                pass
        return changed

    def _sweep_selfadd_done(self, full: Optional[dict] = None) -> int:
        """离线期间已入库的自添种子：按持久化账本补记「入库完毕」（v1.10.156）。

        - ``selfadd_state`` 里已确认（confirmed）未 done 的：按 hash/path 回读整理记录；
        - 只记过「见过下载中」（selfadd_seen）、任务已从下载器消失的：按 hash 回读，
          MP 整理成功过就补记 done（不要求还能在下载器看到任务）。
        """
        now_ts = time.time()
        last = float(getattr(self, "_selfadd_sweep_at", 0.0) or 0.0)
        if now_ts - last < 20:
            return 0
        self._selfadd_sweep_at = now_ts
        done = 0
        checked = 0
        try:
            state = self._selfadd_state()
        except Exception:  # noqa: BLE001
            state = {}
        for hh, rec in list(state.items()):
            if not isinstance(rec, dict) or str(rec.get("state") or "") == "done":
                continue
            if checked >= 30:
                break
            checked += 1
            st = dict(rec)
            st.setdefault("save_path", rec.get("path") or "")
            if self._selfadd_check_done(hh, st, name=str(rec.get("name") or "")):
                done += 1
        try:
            seen = self._selfadd_seen()
        except Exception:  # noqa: BLE001
            seen = {}
        live_hashes: set[str] = set()
        ready_hashes: set[str] = set()
        if isinstance(full, dict):
            for tasks in full.values():
                if not isinstance(tasks, dict):
                    continue
                for h, row in tasks.items():
                    hh = str(h or "").strip().lower()
                    if not hh:
                        continue
                    live_hashes.add(hh)
                    if isinstance(row, dict) and row.get("done") is True:
                        ready_hashes.add(hh)
        for hh in sorted(seen, key=lambda k: float(seen.get(k) or 0), reverse=True):
            if checked >= 60:
                break
            if hh in state:
                continue
            if full is not None and hh in live_hashes and hh not in ready_hashes:
                continue        # 还在下，别急着查
            checked += 1
            try:
                info = transferfix.inspect(download_hash=hh, path="", tmdb_id=0,
                                           kind="series")
            except Exception:  # noqa: BLE001
                continue
            info = info if isinstance(info, dict) else {}
            if not (info.get("succeeded") is True
                    or str(info.get("state") or "") == "ok"):
                continue
            name = str(info.get("title") or hh)
            self._mark_selfadd_done(
                hh, {"name": name, "save_path": "",
                     "kind": str(info.get("kind") or "series"),
                     "tmdb_id": self._selfadd_int(info.get("tmdb_id"))},
                name=name)
            done += 1
        return done

    def _periodic_ingest_sync(self, *, force: bool = False,
                              note: str = "入库自动同步") -> int:
        """MP 新入库自动补同步（v1.10.158）：常驻每 30 秒一轮，不用打开页面 / 手动点。

        以前来源账本（订阅 / 收资源）与自添「见过下载中」的补同步只在开机 25 秒
        和打开插件页（live=1）时跑：MP 入库没走实时事件、事件收不到、或事件之后
        才写库，就得手动刷新页面才更新。这里并进 30 秒巡检：

        1. 台账对账 ``_reconcile_hits``（内部 5 分钟节流）：新入库标已入库、同步订阅；
        2. 自添追踪 ``_scan_selfadd_tasks``（和原 selfadd:watch 一样每 30 秒，复用
           同一次下载器全量任务查询，不额外多查下载器）；
        3. 来源账本 ``_sync_origin_ingests``（15 秒节流）与自添补记
           ``_sweep_selfadd_done``（20 秒节流）：MP 整理成功过就移出待入库。
        单步失败不影响其它步骤。返回本轮确认已入库的条数。
        """
        changed = 0
        try:
            changed += self._reconcile_hits(force=force)
        except Exception as exc:  # noqa: BLE001 - 补同步失败不影响其它巡检
            logger.debug(f"[{self.plugin_name}] 台账自动同步跳过：{type(exc).__name__}: {exc}")
        full = None
        try:
            full = self._task_full_map()
        except Exception as exc:  # noqa: BLE001 - 下载器查不了按未知，下面仍查本地整理记录
            logger.debug(f"[{self.plugin_name}] 自动同步查询下载器任务跳过：{type(exc).__name__}: {exc}")
            full = None
        if full:
            try:
                self._scan_selfadd_tasks(full=full)
            except Exception as exc:  # noqa: BLE001
                logger.debug(f"[{self.plugin_name}] 自添追踪跳过：{type(exc).__name__}: {exc}")
        try:
            changed += self._sync_origin_ingests(full=full, force=force)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[{self.plugin_name}] 来源账本自动同步跳过：{type(exc).__name__}: {exc}")
        try:
            self._sweep_selfadd_done(full=full)
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[{self.plugin_name}] 自添自动补记跳过：{type(exc).__name__}: {exc}")
        if changed:
            logger.info(f"[{self.plugin_name}] {note}：{changed} 条已入库记录已更新")
        return changed

    def _post_offline_ingest_sync(self) -> int:
        """插件启动后补同步：离线期间 MP 已完成的入库（实时事件收不到）（v1.10.156）。"""
        return self._periodic_ingest_sync(force=True, note="启动补同步")

    def _lane_rows(self, name: str, rows: list) -> list:
        """把榜单按规格分栏重排（只归类，不改 ``_rank_rows`` 的排序逻辑）。

        本片与「标题对不上片名的同名其他作品」分开归栏：分隔线两边各自成栏，
        免得异名作品混进本片栏里。栏的先后按各栏第一条在榜单里的位置。
        """
        cut = self._other_from(name, rows)
        if not cut:
            return remote_ui.lane_order(rows)
        return (remote_ui.lane_order(rows[:cut - 1])
                + remote_ui.lane_order(rows[cut - 1:]))

    @staticmethod
    def _rank_rows(name: str, rows: list, prefs: dict | None = None) -> list:
        """名称精准命中优先，组内按「免费」→「站点上次用的规则」→ 做种从多到少。

        PT 站关键词搜索会给一堆同名前缀/同名作品（搜「天下第一」会混进
        《天下第一剑》《天下第一楼》）。这里按「标题剥掉集数/年份/季之后和
        片名完全一致」→「标题带片名」→「片名带标题」→「勉强沾边」分层；
        每层内部先推免费/促销，再按同站历史偏好（编码/分辨率/字幕），
        最后做种从多到少。免费排前面是为了省魔力、避免下完才发现要保种。
        """
        core = _norm_name(name)
        prefs = prefs or {}

        def _is_free(r: dict) -> int:
            if r.get("free"):
                return 1
            badges = [str(b).upper() for b in (r.get("badges") or [])]
            return 1 if any(("FREE" in b) or ("免费" in b) for b in badges) else 0

        def _key(r: dict):
            title = str(r.get("display_title") or r.get("title") or "")
            pref = prefs.get(str(r.get("domain") or "").strip().lower()) or {}
            return (_name_tier(core, title),
                    -_is_free(r),
                    -pref_score(r, pref),
                    -(r.get("seeders") or 0),
                    r.get("size_gb") or 0)

        return sorted(rows, key=_key)

    @staticmethod
    def _fill_cast(rows: List[Dict[str, Any]], name: str) -> None:
        """给这一页资源补主演（QQ 标题行用）。

        整页通常只有两三个年份（天下第一 2005 / 2021），所以按年份查、
        不按条查；TMDB 查不到就是空，标题退化成纯片名，绝不影响列表。
        """
        if not rows:
            return
        years = []
        for r in rows:
            y = remote_ui.row_year(r)
            if y and y not in years:
                years.append(y)
        if not years:
            return
        try:
            from . import meta as _meta

            mapping = _meta.cast_map(name, years)
        except Exception as exc:  # noqa: BLE001 - 演员只是加分项
            logger.info(f"[{PtSubscriber.plugin_name}] 主演查询跳过：{type(exc).__name__}: {exc}")
            return
        for r in rows:
            r["cast"] = mapping.get(remote_ui.row_year(r) or "", [])

    def _dl_rows(self, pending: Dict[str, Any]) -> list:
        """待选资源的完整清单（分页只是显示层，序号始终对应这份全表）。"""
        return list(pending.get("all_rows") or pending.get("rows") or [])

    def _dl_lane_text(self, pending: Dict[str, Any], key: str = "") -> str:
        """QQ「收 片名」分栏页：栏菜单（选栏 / 整栏下）与单栏种子列表两态。

        第一屏只列栏：``1｜1080p·H.265｜22-1集｜缺第3集``；回栏号打开这一栏，
        按集数从新到旧逐条列种子（序号栏内连续），回序号下单条、回「全」整栏下、
        回「返回」换栏。菜单上回「下载1」直接整栏全部提交。
        """
        lanes = list(pending.get("lanes") or [])
        if not lanes:
            return "这次没搜到可分栏的资源。发「收 片名」重新搜一次。"
        name = str(pending.get("name") or "")
        chosen = pending.get("chosen") or {}
        try:
            chosen_tid = int(chosen.get("tmdb_id") or 0)
        except (TypeError, ValueError):
            chosen_tid = 0
        self._mark_lane_done(
            name, lanes, tmdb_id=chosen_tid,
            kind=str(pending.get("kind") or chosen.get("kind") or "series"),
            season=pending.get("season"))
        plugin_id = self.__class__.__name__
        qq = remote_ui.is_qq()
        lane_idx = pending.get("lane")
        try:
            lane_idx = None if lane_idx is None else int(lane_idx)
        except (TypeError, ValueError):
            lane_idx = None
        if lane_idx is None or not (0 <= lane_idx < len(lanes)):
            pending["lane"] = None
            pending["lane_offset"] = 0
            text = remote_ui.render_lane_menu(
                name, lanes, note=str(pending.get("note") or ""))
            if qq:
                text += ("\n回栏号看种子（如「1」）\n"
                         "整栏全下回「下载1」\n"
                         "想改成追更回「订阅」")
            else:
                text += ("\n回栏号看这一栏种子；整栏下回「下载1」；"
                         "回「订阅」改成追更。")
            buttons = remote_ui.buttons_for_candidates(len(lanes), plugin_id)
            buttons.append([remote_ui.push_button(plugin_id, "改成订阅追更", "订阅"),
                            remote_ui.push_button(plugin_id, "取消", "取消")])
            remote_ui.set_buttons(buttons[:8])
            if pending.get("errors"):
                text += f"\n（{pending['errors']} 个站点报错，已跳过）"
            return text
        pending["lane"] = lane_idx
        lane = lanes[lane_idx] or {}
        rows = list(lane.get("rows") or [])
        pending["lane_offset"] = 0
        if qq and rows:
            # 一栏一次列全（不再分页）：主演整栏一次补齐，同栏只查一次 TMDB
            done = pending.setdefault("cast_pages", [])
            tag = [lane_idx, "all", len(rows)]
            if tag not in done:
                self._fill_cast(rows, name)
                done.append(tag)
        # 栏内只列这一栏的种子，不再挂「其他栏 ××条」：回「返回」换栏就行，
        # 栏头越干净越好看
        text = remote_ui.render_lane_view(
            name, lane, offset=0, page_size=max(1, len(rows)),
            hint=pending.get("hint") or {})
        if qq:
            text += ("\n回序号下这一条；多条回「1-3」\n"
                     "回「全」整栏全部下\n"
                     "回「返回」换一栏")
        else:
            text += ("\n回序号下这一条（多条回「1-3」）；"
                     "回「全」整栏下；回「返回」换栏。")
        buttons = remote_ui.buttons_for_resources(
            1, len(rows), len(rows), page_size=max(1, len(rows)),
            plugin_id=plugin_id)
        buttons = buttons[:6] + [[
            remote_ui.push_button(plugin_id, "整栏全下", "全"),
            remote_ui.push_button(plugin_id, "返回换栏", "返回")]]
        remote_ui.set_buttons(buttons[:8])
        if pending.get("errors"):
            text += f"\n（{pending['errors']} 个站点报错，已跳过）"
        return text

    def _dl_text(self, pending: Dict[str, Any], key: str = "") -> str:
        """按当前页渲染资源清单，并接上这个场景该给的下一步指令。"""
        if pending.get("lanes") is not None and pending.get("mode") != "preview":
            return self._dl_lane_text(pending, key)
        rows = self._dl_rows(pending)
        offset = int(pending.get("offset") or 0)
        name = str(pending.get("name") or "")
        size = max(1, int(remote_ui.page_limit()))
        first, last = offset + 1, min(len(rows), offset + size)
        # QQ 档标题行带主演：只补这一页的（整表几十条全查会把回复拖很久），
        # 同一页只补一次；cast_map 自己还有缓存，翻页碰到同一年份不再请求。
        if remote_ui.is_qq():
            done = pending.setdefault("cast_pages", [])
            if [offset, size] not in done:
                self._fill_cast(rows[offset:offset + size], name)
                done.append([offset, size])
        remote_ui.set_buttons(remote_ui.buttons_for_resources(
            first, last, len(rows), page_size=size, plugin_id=self.__class__.__name__))
        text = remote_ui.render_resources(
            name, rows, offset=offset, page_size=size, total=len(rows),
            note=str(pending.get("note") or ""),
            other_from=self._other_from(name, rows),
            hint=pending.get("hint") or {})
        # QQ 正文一行只有 38 个半角，长提示会被手机折在「或」和「1,3」之间；
        # 这里直接按句子断开，两行都短，看着是「两条提示」而不是「折坏了的一行」。
        qq = remote_ui.is_qq()
        if pending.get("mode") == "preview":
            text += ("\n回数字就下这一条。\n回「不用」只挂着订阅，按计划自动搜。" if qq else
                     "\n回序号就下这条（可回 1-3 多条）；回「不用」就只挂着订阅，"
                     "等计划时间自动搜。")
            extra = [[remote_ui.push_button(self.__class__.__name__, "只订阅不下", "不用")]]
        else:
            text += ("\n回数字直接下这一条；多条回「1-3」。\n"
                     "换站/清晰度就带上：1 观众 / 1 1080P\n想改成定时追更，回「订阅」。"
                     if qq else
                     "\n回「1」直接下第 1 条；多条回「1-3」或「1,3」；想换站或清晰度"
                     "回「1 观众」「1 1080P」；想改成定时追更回「订阅」。")
            extra = [[remote_ui.push_button(self.__class__.__name__, "改成订阅追更", "订阅"),
                      remote_ui.push_button(self.__class__.__name__, "取消", "取消")]]
        rows_now = remote_ui.take_buttons() or []
        remote_ui.set_buttons((rows_now + extra)[:8])
        if pending.get("errors"):
            text += f"\n（{pending['errors']} 个站点报错，已跳过）"
        return text

    @staticmethod
    def _other_from(name: str, rows: list) -> Optional[int]:
        """从第几条开始是「标题对不上片名」的其他作品（用于插一条分隔线）。"""
        core = _norm_name(name)
        if not core:
            return None
        same = 0
        for i, r in enumerate(rows, 1):
            title = str(r.get("display_title") or r.get("title") or "")
            t = _norm_name(title)
            if not t:
                continue
            if t == core:
                same += 1
                continue
            rest: Optional[str] = None
            if t.startswith(core):
                rest = t[len(core):]
            elif t.endswith(core):
                rest = t[: len(t) - len(core)]
            elif core in t:
                # 片名夹在标题中间（「[某某组] 天下第一 全35集」）：算本片
                same += 1
                continue
            if rest is not None and _rest_is_same(rest):
                same += 1
                continue
            if same:
                return i
        return None

    def remote_dl_page(self, key: str = "", delta: int = 1,
                       page: Optional[int] = None) -> str:
        """翻页看后面的资源；序号保持全表连续，翻到哪页都能直接回数字。"""
        self._pending_prune()
        pending = self._pending_dl.get(key)
        if not pending:
            return ("没有待选资源了。先发「收 片名」重新搜一次。")
        if pending.get("stage") == "tmdb":
            return "还没定是哪一部呢——先回序号（1 ~ %d）。" % len(
                pending.get("candidates") or [])
        if pending.get("lanes") is not None and pending.get("mode") != "preview":
            return self._dl_lane_page(pending, key, delta=delta, page=page)
        rows = self._dl_rows(pending)
        total = len(rows)
        size = max(1, int(remote_ui.page_limit()))
        if total <= size:
            return self._dl_text(pending, key) + "\n（就这些了，没有下一页）"
        offset = int(pending.get("offset") or 0)
        if page is not None:
            new_off = max(0, (int(page) - 1) * size)
        else:
            new_off = offset + int(delta) * size
        if new_off < 0:
            return "已经在第一页了。"
        if new_off >= total:
            return (f"没有更多了，一共 {total} 条，已经在最后一页。\n"
                    "回「上一页」往回翻，或直接回序号下。")
        pending["offset"] = new_off
        return self._dl_text(pending, key)

    def _dl_lane_page(self, pending: Dict[str, Any], key: str = "", *,
                      delta: int = 1, page: Optional[int] = None) -> str:
        """分栏页翻页兜底：栏内已一次列全，不再分页；菜单态仍提示先回栏号。"""
        lanes = list(pending.get("lanes") or [])
        lane_idx = pending.get("lane")
        try:
            lane_idx = None if lane_idx is None else int(lane_idx)
        except (TypeError, ValueError):
            lane_idx = None
        if lane_idx is None or not (0 <= lane_idx < len(lanes)):
            return "先回栏号开一栏（如「1」）。"
        lane_rows = list((lanes[lane_idx] or {}).get("rows") or [])
        if not lane_rows:
            return "这一栏没有种子。回「返回」换一栏。"
        return (f"这一栏 {len(lane_rows)} 条已经全部列出来了，不用翻页；"
                "直接回序号下，或回「返回」换栏。")

    def remote_dl_pick(self, addr: str, key: str = "") -> str:
        """用户回了序号：把对应资源提交到 MP 默认下载器。"""
        self._pending_prune()
        pending = self._pending_dl.get(key)
        if not pending:
            return "没有待选资源。先发「收 片名」搜一下。"
        if pending.get("stage") == "tmdb":
            return self._dl_pick_chosen(addr, key)
        if pending.get("lanes") is not None and pending.get("mode") != "preview":
            return self._dl_lane_pick(addr, key, pending)
        rows = self._dl_rows(pending)
        picks, extra = remote_ui.parse_dl_reply(
            addr, len(rows), multi=True, site_names=self._site_labels())
        if not picks:
            return f"序号无效（1 ~ {len(rows)}）。可以回「1」或「1-3」。"
        # 回复里带了站点 / 清晰度 / 年份（如「1 观众」）：不是挑这一条，而是拿这个
        # 条件把这部作品重搜一轮（写了站点就优先用这个站，没写用固定设置默认站点）
        if pending.get("mode") != "preview" and (
                extra.get("sites") or extra.get("resolution") or extra.get("year")):
            return self._dl_research(pending, extra, key)
        return self._dl_submit(pending, key, [rows[i - 1] for i in picks])

    def _dl_research(self, pending: Dict[str, Any], extra: Dict[str, Any],
                     key: str) -> str:
        """回复带了站点 / 清晰度 / 年份：拿这个条件把这部作品重搜一轮。"""
        intent: Dict[str, Any] = {"kind": pending.get("kind") or "series",
                                  "ep_start": pending.get("ep_start")}
        if extra.get("sites"):
            intent["sites"] = list(extra["sites"])
        if extra.get("resolution"):
            intent["resolution"] = extra["resolution"]
        if extra.get("year"):
            intent["year"] = extra["year"]
        if pending.get("chosen"):
            intent["chosen"] = dict(pending["chosen"])
        return self._dl_search(
            str(pending.get("name") or ""), intent, key,
            year_hint=str(extra.get("year") or pending.get("year") or ""),
            tag_hint=pending.get("hint") or None)

    def _dl_lane_pick(self, addr: str, key: str, pending: Dict[str, Any]) -> str:
        """QQ 分栏页回执：菜单上回栏号开栏 / 「下载1」整栏下；栏内回序号下单条。

        栏内序号从 1 起连续（翻页只改显示层），所以翻到哪页都能直接回数字。
        """
        lanes = list(pending.get("lanes") or [])
        if not lanes:
            return "这次没有可分栏的资源。发「收 片名」重新搜一次。"
        text = str(addr or "").strip()
        bare = text.strip("。.!！ ")
        lane_idx = pending.get("lane")
        if lane_idx is None:
            cmd = remote_ui.parse_lane_cmd(text, len(lanes))
            if cmd:
                _op, idx = cmd
                return self._dl_submit(
                    pending, key, list(lanes[idx - 1].get("rows") or []))
            picks, extra = remote_ui.parse_dl_reply(
                text, len(lanes), multi=False, site_names=self._site_labels())
            if picks and (extra.get("sites") or extra.get("resolution")
                          or extra.get("year")):
                # 菜单上回「1 4K」「1 观众」：按附加条件重搜这一部，不打开栏
                return self._dl_research(pending, extra, key)
            m = re.fullmatch(r"(?:打开|看)?\s*第?\s*(\d{1,2})\s*栏?", bare)
            if m:
                idx = int(m.group(1))
                if 1 <= idx <= len(lanes):
                    pending["lane"] = idx - 1
                    pending["lane_offset"] = 0
                    return self._dl_lane_text(pending, key)
                return (f"只有 {len(lanes)} 栏，回 1~{len(lanes)} 选一栏；"
                        "整栏下回「下载1」。")
            if remote_ui.is_lane_all(text):
                return "要整栏下就带上栏号：回「下载1」（1 是栏号）；只看一栏回「1」。"
            return f"回栏号选一栏（1 ~ {len(lanes)}）；整栏下回「下载1」。"
        try:
            lane_idx = int(lane_idx)
        except (TypeError, ValueError):
            lane_idx = 0
        if lane_idx < 0 or lane_idx >= len(lanes):
            pending["lane"] = None
            return self._dl_lane_text(pending, key)
        lane_rows = list((lanes[lane_idx] or {}).get("rows") or [])
        if remote_ui.is_lane_back(text):
            pending["lane"] = None
            pending["lane_offset"] = 0
            return self._dl_lane_text(pending, key)
        if remote_ui.is_lane_all(text):
            return self._dl_submit(pending, key, lane_rows)
        cmd = remote_ui.parse_lane_cmd(text, len(lanes))
        if cmd:
            _op, idx = cmd
            return self._dl_submit(
                pending, key, list(lanes[idx - 1].get("rows") or []))
        picks, extra = remote_ui.parse_dl_reply(
            text, len(lane_rows), multi=True, site_names=self._site_labels())
        if not picks:
            return (f"序号无效（1 ~ {len(lane_rows)}）。可以回「1」或「1-3」；"
                    "回「全」整栏下，回「返回」换栏。")
        if extra.get("sites") or extra.get("resolution") or extra.get("year"):
            return self._dl_research(pending, extra, key)
        return self._dl_submit(pending, key, [lane_rows[i - 1] for i in picks])

    def _dl_submit(self, pending: Dict[str, Any], key: str,
                   chosen: list) -> str:
        """把挑中的种子提交到 MP 默认下载器，记运行记录 / 偏好并回执。"""
        if not chosen:
            return "没有可提交的种子。发「收 片名」重新搜一次。"
        try:
            result = self.bridge.submit(
                pending.get("token") or "", [c.get("key") or "" for c in chosen],
                "", "", "",
            )
        except Exception as exc:  # noqa: BLE001
            return f"提交下载器失败：{type(exc).__name__}: {str(exc)[:140]}"
        rows_by_key = {str(r.get("key")): r for r in (result.get("results") or [])}
        ok_keys = {k for k, r in rows_by_key.items() if r.get("ok")}
        done = [c for c in chosen if (c.get("key") or "") in ok_keys]
        sub_id = str(pending.get("sub_id") or "")
        for c in done:
            got = rows_by_key.get(str(c.get("key"))) or {}
            title = c.get("display_title") or c.get("title") or ""
            chosen = pending.get("chosen") or {}
            try:
                tmdb_id = int(chosen.get("tmdb_id") or 0)
            except (TypeError, ValueError):
                tmdb_id = 0
            hit_row = {
                "sub_id": sub_id, "sub": "远程直下" if not sub_id else "订阅先手",
                "show": str(pending.get("name") or ""),
                "dedup_key": c.get("key") or "",
                "title": title,
                "downloader": result.get("downloader"), "status": "submitted",
                "hash": got.get("hash") or "", "path": got.get("path") or "",
                # 身份随台账走：「已下载资源」对账（只认入库）和已下提示都要用
                "tmdb_id": tmdb_id,
                "kind": str(pending.get("kind") or "series"),
                "season": pending.get("season"),
                **_hit_extra({**c, "title": title}),
            }
            self.store.add_hit(hit_row)
            try:
                # v1.10.153：QQ 远程直下（收资源；订阅先手有 sub_id → 订阅）记来源账本
                if sub_id:
                    self._record_origin(hit_row, "订阅")
                else:
                    self._record_origin(hit_row, "收资源")
            except Exception as exc:  # noqa: BLE001 - 记账失败不影响提交
                logger.debug(f"[{self.plugin_name}] 来源账本记录失败："
                             f"{type(exc).__name__}: {exc}")
            # 远程直下也记偏好：QQ/微信里挑过 H.265，网页订阅下一轮就跟着用 H.265
            self.store.remember_pref(c.get("domain") or c.get("site"),
                                     c.get("attrs"),
                                     c.get("display_title") or c.get("title") or "")
        if not done:
            msg = (result.get("results") or [{}])[0].get("message") or "下载器未接受"
            return f"没下成：{msg}"
        self._pending_dl.pop(key, None)
        lines = [f"已提交 {len(done)} 条到「{result.get('downloader') or '默认下载器'}」："]
        for c in done:
            # 每条都要能看出下的是哪一集 / 什么规格 / 多大，不能只重复同一个片名
            lines.append(remote_ui.receipt_line(c))
        if len(chosen) > len(done):
            lines.append(f"（{len(chosen) - len(done)} 条被下载器拒绝）")
        if sub_id:
            lines.append("订阅照旧挂着，按计划自动追更。")
        else:
            lines.append("进度在 MP 的下载页看；想改成追更就发「订阅 %s」。"
                         % (pending.get("name") or ""))
        return "\n".join(lines)

    def remote_dl_subscribe(self, key: str = "") -> str:
        """把刚才搜到的作品直接改成订阅（用户从「只下这次」转成「追更」）。"""
        self._pending_prune()
        pending = self._pending_dl.get(key)
        if not pending:
            return "还没有搜过资源。先发「收 片名」，再回「订阅」。"
        if pending.get("stage") == "tmdb":
            return "先回序号定下是哪一部，再回「订阅」我挂追更。"
        name = pending.get("name") or ""
        kind = "movie" if str(pending.get("kind") or "") == "movie" else "series"
        self._pending_dl.pop(key, None)
        opts = {"ep_start": pending.get("ep_start")}
        sub = self._remote_create(name, kind, None, opts)
        return self._remote_confirmed(sub, opts)

    # ------------------------------------------------------------------ /ptlist
    def _remote_list(self, key: str = "") -> str:
        """订阅列表：一张表 + 每条能做什么。

        列表会把「候选 / 资源」的待选状态清掉——用户既然要看订阅了，刚才那屏的
        「回 1」就不该再被解释成挑资源，避免两个「1」打架。
        """
        try:
            subs = self.store.public_subs()
        except Exception as exc:  # noqa: BLE001
            return f"读取订阅失败：{type(exc).__name__}: {str(exc)[:120]}"
        self._pending.pop(key, None)
        self._pending_dl.pop(key, None)
        self._pending_del.pop(key, None)
        if not subs:
            self._pending_subs.pop(key, None)
            return remote_ui.render_sub_list([])
        shown = subs[:10]
        self._pending_subs[key] = {"ids": [str(s.get("id") or "") for s in shown],
                                   "at": self._now_ts()}
        remote_ui.set_buttons(remote_ui.buttons_for_subs(len(shown), self.__class__.__name__))
        return remote_ui.render_sub_list(subs)

    # ------------------------------------------------------------------ 公共零件
    def _remote_create(self, name: str, kind: str, tmdb_id: Optional[int],
                       opts: Optional[Dict[str, Any]] = None) -> dict:
        """落库一条订阅（带远程参数）并补 TMDB 元数据，重建调度计划。"""
        opts = dict(opts or {})
        payload: Dict[str, Any] = {
            "name": name,
            "kind": "movie" if str(kind) == "movie" else "series",
            "site_ids": opts.get("site_ids") or self._default_sites(),
            "enabled": True,
        }
        for field in ("ep_start", "ep_end", "season", "schedule_interval"):
            value = opts.get(field)
            if value:
                payload[field] = int(value)
        for field in ("schedule_mode", "schedule_time", "schedule_weekday"):
            value = opts.get(field)
            if value:
                payload[field] = value
        # 远程带的分辨率写进订阅规则，补搜时按规则过滤（只挑这个清晰度）；
        # 没带就套用固定设置里的默认规则，和网页新建订阅的口径一致
        if opts.get("resolution"):
            payload["rules"] = {"resolutions": [str(opts["resolution"])]}
        else:
            try:
                default_rules = (self.store.defaults() or {}).get("rules") or {}
            except Exception:  # noqa: BLE001
                default_rules = {}
            if default_rules:
                payload["rules"] = dict(default_rules)
        sub = self.store.upsert_sub(payload)
        if tmdb_id:
            sub = self._fill_meta(sub, int(tmdb_id)) or sub
        else:
            sub = self._fill_meta(sub) or sub
        self._rebuild_jobs()
        return sub

    def _remote_confirmed(self, sub: dict,
                          opts: Optional[Dict[str, Any]] = None) -> str:
        """把一条订阅翻译成回执（作品 / 站点 / 计划 / 是否立即跑）。"""
        opts = dict(opts or {})
        try:
            plan = schedule_label(sub)
        except Exception:
            plan = "按计划到勾选站点搜资源"
        text = remote_ui.render_sub_created(
            sub, site_names=self._site_names(sub.get("site_ids") or []), plan=plan)
        unknown = opts.get("unknown_sites") or []
        if unknown:
            text += f"\n（没认出的站点：{'、'.join(unknown[:3])}，已按其余站点建）"
        if opts.get("run_now"):
            text += "\n" + self._run_sub_bg(str(sub.get("id") or ""))
        return text

    def _create_with_preview(self, name: str, kind: str, tmdb_id: Optional[int],
                             opts: Optional[Dict[str, Any]] = None,
                             key: str = "", miss_hint: str = "") -> str:
        """建订阅 + 顺手先搜一轮，把能下的资源摆出来给用户挑（回序号才下）。

        用户的原话是「提前把需要的查找完给我资源选择，我再告诉它要哪个」，
        所以这里不等计划到点：订阅先落库（不丢），紧接着同步搜一轮，
        把结果按做种数排好列出来；回序号就下那条，回「不用」就只挂着订阅。

        ``miss_hint``：一条都没搜到时追加的补救提示（TMDB 没收录、名字可能打错时用）。
        """
        opts = dict(opts or {})
        run_now = bool(opts.pop("run_now", False))
        sub = self._remote_create(name, kind, tmdb_id, opts)
        text = self._remote_confirmed(sub, opts)
        preview, found = self._preview_resources(sub, opts, key)
        if found:
            # 已经把资源摆出来了：别再让后台重复搜一轮
            return text + "\n\n" + preview
        if run_now:
            text += "\n" + self._run_sub_bg(str(sub.get("id") or ""))
        text += "\n\n" + preview if preview else ""
        if miss_hint:
            text += "\n" + miss_hint
        return text

    def _preview_resources(self, sub: dict, opts: Optional[Dict[str, Any]] = None,
                           key: str = "") -> Tuple[str, bool]:
        """建完订阅先搜一轮；返回 (文案, 是否搜到资源)。搜到则把待选资源挂到 key 上。"""
        opts = dict(opts or {})
        if not key:
            return "", False
        domains = list(opts.get("site_ids") or sub.get("site_ids")
                       or self._default_sites() or [])
        name = str(sub.get("name") or "")
        if not domains or not name:
            return "", False
        try:
            result = self.bridge.search(domains, search_keyword(sub), self._max_results)
        except Exception as exc:  # noqa: BLE001 - 搜不到不影响订阅本身
            return (f"顺手先搜一轮没成：{type(exc).__name__}: {str(exc)[:80]}（不影响订阅）",
                    False)
        pseudo = {
            "include_words": "", "exclude_words": "",
            "ep_start": sub.get("ep_start"), "ep_end": sub.get("ep_end"),
            "season": sub.get("season"),
            "kind": "movie" if str(sub.get("kind")) == "movie" else "series",
        }
        rules = sub.get("rules") or {}
        rules_override = dict(rules) if rules else {}
        passed, _ = filter_candidates(pseudo, result.get("items") or [], set(),
                                      rules_override=rules_override)
        passed = self._lane_rows(name, self._rank_rows(name, passed, self.store.prefs()))
        if not passed:
            tail = self._search_fail_reason(result)
            return ("顺手先搜了一轮：现在还没搜到能下的资源，到计划时间会自动再搜。" + tail,
                    False)
        rows = passed
        self._pending_dl[key] = {
            "name": name, "token": result.get("token") or "", "rows": rows,
            "all_rows": rows, "offset": 0,
            "sub_id": str(sub.get("id") or ""), "ep_start": sub.get("ep_start"),
            "mode": "preview", "at": self._now_ts(),
        }
        return self._dl_text(self._pending_dl[key], key), True

    def _start_sub_bg(self, sid: str) -> bool:
        """启动后台补搜线程；同一订阅已在跑时返回 False（防重复点击）。

        立即执行必须放后台：同步跑一轮含网络搜索（站点多时可能几十秒），
        浏览器或网关等不到响应就断开，页面会误报「执行失败」，但服务端
        实际跑完并提交成功（用户反馈：点立即执行提示失败，实际却下下去了）。
        """
        if not sid:
            return False
        name = f"ptsub-now-{sid}"
        try:
            for t in threading.enumerate():
                if t.name == name and t.is_alive():
                    return False

            def worker() -> None:
                try:
                    self._run_sub(sid, force=True)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"[{self.plugin_name}] 立即执行失败：{type(exc).__name__}: {exc}")

            th = threading.Thread(target=worker, name=name, daemon=True)
            th.start()
            self._watch_sub_bg(sid, th)
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[{self.plugin_name}] 立即执行启动失败：{type(exc).__name__}: {exc}")
            return False

    def _watch_sub_bg(self, sid: str, th: threading.Thread) -> None:
        """「立即执行」卡死兜底：超时仍没结束时补一条通知，别让用户干等没结果。

        正常路径由 _run_sub 的 _finish 写运行记录 + 推通知；只有线程被某个
        网络调用挂住、连 _finish 都走不到时，这里才出声。
        """
        def watch() -> None:
            th.join(timeout=self.SUB_BG_WATCH_SECONDS)
            if not th.is_alive():
                return
            sub = self.store.get_sub(sid) or {}
            name = str(sub.get("name") or sid)
            logger.error(f"[{self.plugin_name}] 「{name}」立即执行超过 "
                         f"{self.SUB_BG_WATCH_SECONDS}s 仍未结束，判定为卡住")
            try:
                self._notify(
                    f"⚠️ 立即执行卡住｜{name}",
                    "\n".join([
                        f"订阅：{name}",
                        f"后台搜索超过 {self.SUB_BG_WATCH_SECONDS} 秒没有返回结果："
                        "多半是某个站点连接挂起或 MP 搜索链卡住，不是站点没有资源。",
                        "本轮既没有运行记录也没有下载，检查站点认证/索引器后重新点「立即执行」。",
                    ]))
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[{self.plugin_name}] 卡住通知发送失败：{type(exc).__name__}: {exc}")

        threading.Thread(target=watch, name=f"ptsub-watch-{sid}", daemon=True).start()

    def _run_sub_bg(self, sid: str) -> str:
        """立即执行放后台，先回执再搜，QQ 里不用干等一两分钟。"""
        if not self._start_sub_bg(sid):
            return "该订阅已在执行中，稍等一下再看结果。"
        return "已在后台立即搜一轮，结果会按订阅通知再发你。"

    def _resolve_sites(self, words: List[str]) -> Tuple[List[str], List[str], List[str]]:
        """站点口语名 → MP 站点域名。返回 (命中的域名, 没认出来的词, 存在但被停用的站名)。

        用户只会说「馒头」「岛」，不会记域名，所以按 名字包含 / 域名包含 双向模糊匹配。
        能不能搜完全交给 MP（搜索时按官方链执行，内部再换成站点 id），这里只把
        「被手动停用」当不可用——绝不用索引器清单做否定判断，否则 MP 的系统级用户认证
        临时掉线时会把所有站点误判成「认证没做好」，而用户侧的站点认证一直是好的。
        """
        words = [str(w).strip() for w in (words or []) if str(w).strip()]
        if not words:
            return [], [], []
        try:
            sites = self.bridge.list_sites()
        except Exception:
            sites = []
        picked: List[str] = []
        unknown: List[str] = []
        blocked: List[str] = []
        for word in words:
            low = word.lower()
            hit = None
            for site in sites:
                domain = str(site.get("domain") or "")
                name = str(site.get("name") or "")
                if low in (domain.lower(), name.lower()):
                    hit = site
                    break
                if low and (low in name.lower() or low in domain.lower()):
                    hit = site
                    break
            if not hit:
                unknown.append(word)
                continue
            domain = str(hit.get("domain") or "")
            if not domain:
                unknown.append(word)
                continue
            if not hit.get("is_active", True):
                # 站点在 MP 里被手动停用了，这才是真的搜不了
                blocked.append(f"{hit.get('name') or domain}（站点已停用）")
                continue
            if domain not in picked:
                picked.append(domain)
        return picked, unknown, blocked

    def _resolve_sites_or_msg(self, words: List[str]) -> Tuple[Dict[str, Any], str]:
        """把站点词解析成 opts，认不出来就返回提示文案（调用方直接回给用户）。"""
        picked, unknown, blocked = self._resolve_sites(words)
        if unknown and not picked:
            return {}, (f"没认出这些站点：{'、'.join(unknown[:4])}\n"
                        f"{self._remote_sites_text(limit=8)}")
        if blocked and not picked:
            return {}, (f"站点「{'、'.join(blocked[:4])}」现在搜不了："
                        f"{self._remote_sites_text(limit=8)}")
        return {"site_ids": picked, "unknown_sites": unknown + blocked}, ""

    def _remote_sites_text(self, limit: int = 9) -> str:
        """能用的站点清单 + 用法；用户发「站点」或站点打错时给提示。"""
        try:
            sites = self.bridge.list_sites()
        except Exception as exc:  # noqa: BLE001
            return f"读取站点失败：{type(exc).__name__}: {str(exc)[:100]}"
        # 只把「停用」当不可用；索引器清单读不到时不再据此判定（会大面积误伤）
        active = [s for s in sites if s.get("is_active", True)]
        if not active:
            return "MP 里还没有启用任何站点：去 MoviePilot 站点页添加并启用站点。"
        names = [str(s.get("name") or s.get("domain")) for s in active[:limit]]
        more = f" 等 {len(active)} 个" if len(active) > limit else ""
        return f"可用站点 {len(active)} 个：{'、'.join(names)}{more}。\n用法：站点 馒头"

    def _default_sites(self) -> List[str]:
        """远程建订阅 / 找资源的默认站点：先取固定设置里勾的「默认自带」站点，
        没设（或勾的那些现在都不可用）才退回全部已启用站点。

        以前一律返回全部启用站点：用户明明在固定设置里只选了「观众」「馒头」，
        聊天里发「收 片名」还是把几十个站全搜一遍，慢且混进一堆别的站的版本。
        """
        try:
            sites = self.bridge.list_sites()
        except Exception:
            sites = []
        active = [s for s in sites if s.get("is_active", True)]
        try:
            defaults = self.store.defaults() or {}
        except Exception:  # noqa: BLE001 - 读不到默认设置就退回全部站点
            defaults = {}
        chosen = [str(x).strip() for x in (defaults.get("site_ids") or [])
                  if str(x or "").strip()]
        if chosen:
            by_domain = {str(s.get("domain") or ""): s for s in sites}
            kept: List[str] = []
            for domain in chosen:
                site = by_domain.get(domain)
                # 站点清单读不到时保留原样（交给搜索去报错），读得到就只留启用中的
                if site is None and not sites:
                    kept.append(domain)
                elif site is not None and site.get("is_active", True):
                    kept.append(domain)
            if kept:
                return kept
        return [str(s["domain"]) for s in active]

    def _site_labels(self) -> List[str]:
        """站点口语名 + 域名清单，供 parse_intent 识别「观众」「馒头」这类裸站名。"""
        try:
            sites = self.bridge.list_sites()
        except Exception:
            return []
        labels: List[str] = []
        for s in sites:
            for k in ("name", "domain"):
                v = str(s.get(k) or "").strip()
                if v:
                    labels.append(v)
        return labels

    def _search_fail_reason(self, result: Optional[Dict[str, Any]] = None) -> str:
        """搜不到时给出准确原因（追加到提示末尾）。

        优先识别 MP 的系统级「用户认证」门槛：认证不过时所有站点都被禁用、索引器为空，
        但用户侧的站点认证可能是好的——这正是「认证好了却搜不了」的错位来源。
        返回空串表示没有额外原因可提示。
        """
        level = self.bridge.auth_level()
        if 0 <= level < 2:
            return ("\n\nMP 的「用户认证」没过（这是 MP 自己每约 10 分钟跑一次的账号自检，"
                    "不是你的站点登录失效，cookie/密钥不用重填）。\n"
                    "自检失败期间 MP 会关掉「搜索链」，所以聊天里怎么搜都是 0 条，"
                    "而站点页面直接浏览还能用。等下次自检通过（10 分钟内）自动恢复。")
        errors = (result or {}).get("errors") or []
        if errors:
            sample = errors[0].get("message") or ""
            return f"\n\n搜索时部分站点报错：{sample[:120]}"
        return ""

    @staticmethod
    def _kind_label(kind: str) -> str:
        return "剧集" if str(kind) == "series" else "电影"

    def _pending_prune(self) -> None:
        """清理超过 30 分钟没确认的候选 / 资源 / 订阅列表 / 刮削确认状态。"""
        now = self._now_ts()
        for store in (self._pending, self._pending_dl, self._pending_subs,
                      self._pending_ingest):
            for k in [k for k, v in store.items() if now - (v.get("at") or 0) > 1800]:
                store.pop(k, None)
        # 已发过确认的标记不随 30 分钟清（否则又会自动重复提醒，违背「只发一次」）；
        # 但超过老数据窗口（30 天）的可以清，避免无限增长。
        fresh = self.INGEST_FRESH_DAYS * 86400
        for k in [k for k, t in self._ingest_ask_notified.items() if now - t > fresh]:
            self._ingest_ask_notified.pop(k, None)

    @staticmethod
    def _now_ts() -> float:
        import time as _time

        return _time.time()
