"""订阅核心：存储、校验、过滤、计划。与 MoviePilot 解耦，便于本机单测。"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from pydantic import ValidationError

from .meta import META_KEYS, poster_url
from .models import (
    SubscriptionIn,
    episode_coverage,
    episode_progress,
    episode_scope,
    looks_like_movie,
    match_title,
    next_episode,
    schedule_label,
    search_keyword,
)
from .rules import GROUP_RE, RuleSet, extract_attributes, match_rules, parse_rules

# 下载到点自动删除：默认 48 小时，可自填（1 小时 ~ 一年）
AUTO_DELETE_DEFAULT_HOURS = 48
AUTO_DELETE_MAX_HOURS = 8760


def normalize_auto_delete_hours(value: Any, default: int = AUTO_DELETE_DEFAULT_HOURS) -> int:
    """把「自动删除小时数」规范成 1 ~ 8760 的整数；空值 / 非法值给默认 48。"""
    if value in (None, ""):
        return int(default)
    try:
        hours = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return int(default)
    return max(1, min(AUTO_DELETE_MAX_HOURS, hours))


class MemoryBackend:
    """单测用存储；MP 运行时由插件注入 save_data/get_data 后端。"""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def load(self, key: str, default: Any = None) -> Any:
        value = self.data.get(key)
        return json.loads(json.dumps(value)) if value is not None else default

    def save(self, key: str, value: Any) -> None:
        self.data[key] = json.loads(json.dumps(value))


class Store:
    """订阅 / 命中 / 日志的薄封装。"""

    def __init__(self, backend: Any, log_limit: int = 200, hit_limit: int = 500,
                 log_days: int = 3) -> None:
        self.backend = backend
        self.log_limit = log_limit
        self.hit_limit = hit_limit
        # 执行记录只留最近 3 天，超时自动清掉，免得越堆越多；
        # 「已下载资源」（hits）是独立台账，不跟着清。
        self.log_days = log_days

    def subs(self) -> list[dict]:
        return list(self.backend.load("subs", []) or [])

    def get_sub(self, sid: str) -> dict | None:
        return next((s for s in self.subs() if s.get("id") == sid), None)

    def save_subs(self, items: list[dict]) -> None:
        self.backend.save("subs", items)

    def upsert_sub(self, payload: dict) -> dict:
        """新建或更新一条订阅，返回落库后的字典。"""
        items = self.subs()
        sid = str(payload.get("id") or "").strip()
        old = next((s for s in items if s.get("id") == sid), None) if sid else None
        body = dict(payload or {})
        # 前端不传台账时沿用旧记录，避免编辑一次订阅就把「已下过的集」清空重下
        if old and "delivered_eps" not in payload:
            body["delivered_eps"] = old.get("delivered_eps") or []
        if old and "library_eps" not in payload:
            body["library_eps"] = old.get("library_eps") or []
        if old and "lib_in" not in payload:
            body["lib_in"] = bool(old.get("lib_in"))
        if old and "recommend_date" not in payload:
            body["recommend_date"] = old.get("recommend_date") or ""
        if old and "air_state" not in payload:
            body["air_state"] = old.get("air_state") or ""
        # 前端没传这个开关时沿用旧值，别把用户关掉的「优先整季包」又打开
        if old and "pack_first" not in payload:
            body["pack_first"] = old.get("pack_first", True)
        # 同理，「完结规格变通」关掉后不能被一次编辑悄悄打开；
        # 老订阅只有 auto_fill 时沿用它的值，平滑升级。
        if old and "season_switch" not in payload:
            body["season_switch"] = old.get("season_switch",
                                            old.get("auto_fill", True))
        if old and "auto_fill" not in payload:
            body["auto_fill"] = old.get("auto_fill", True)
        # 单条订阅的「到点自动删除」开关：前端没传时沿用旧值，别一编辑就被关掉
        if old and "auto_delete" not in payload:
            body["auto_delete"] = bool(old.get("auto_delete"))
        # 旧前端 / 老数据仍提交 auto_fill：写库时同步到新字段，语义平滑升级
        if "season_switch" not in payload and "auto_fill" in payload:
            body["season_switch"] = bool(payload.get("auto_fill"))
            body["auto_fill"] = bool(payload.get("auto_fill"))
        # 已完结归档标记不由表单提交，编辑订阅时原样沿用，避免一保存就掉回订阅中
        if old and "archived" not in payload:
            body["archived"] = bool(old.get("archived"))
        if old and "archived_at" not in payload:
            body["archived_at"] = old.get("archived_at") or ""
        try:
            model = SubscriptionIn(**body)
        except ValidationError as exc:
            first = exc.errors()[0]
            raise ValueError(f"{first.get('loc', [''])[-1]}: {first.get('msg')}") from exc
        data = model.model_dump(mode="json")
        data["rules"] = model.rules.model_dump(mode="json")
        now = _now()
        if old is not None:
            data["id"] = sid
            data["created_at"] = old.get("created_at") or now
            data["updated_at"] = now
            data["next_run_at"] = old.get("next_run_at") or ""
            # 海报/总集数这些是 TMDB 查回来的，编辑表单里没有，编辑时原样沿用
            for key in META_KEYS:
                if key in old:
                    data[key] = old[key]
            # 入库同步的运行时标记也不在表单里：丢了 lib_synced 会让下一轮当成
            # 首次对齐（不推新入库），丢了 lib_notified 可能把电影入库再推一遍。
            for key in ("lib_synced", "lib_at", "lib_notified"):
                if key in old and key not in payload:
                    data[key] = old[key]
            items[items.index(old)] = data
            self.save_subs(items)
            return data
        data["id"] = uuid.uuid4().hex[:12]
        data["created_at"] = now
        data["updated_at"] = now
        data["next_run_at"] = ""
        items.append(data)
        self.save_subs(items)
        return data

    def set_meta(self, sid: str, meta: dict) -> dict | None:
        """把 TMDB 查到的海报/年份/总集数写进订阅；查不到就不写。"""
        if not meta:
            return self.get_sub(sid)
        items = self.subs()
        for item in items:
            if item.get("id") != sid:
                continue
            for key in META_KEYS:
                if key in meta:
                    item[key] = meta[key]
            item["meta_at"] = _now()
            self.save_subs(items)
            return item
        return None

    def mark_delivered(self, sid: str, episodes: list[int]) -> dict | None:
        """把成功提交的集数记进台账，下次补搜自动跳到下一集。"""
        items = self.subs()
        for item in items:
            if item.get("id") != sid:
                continue
            done = {int(x) for x in (item.get("delivered_eps") or [])}
            done.update(int(ep) for ep in episodes if ep)
            item["delivered_eps"] = sorted(done)
            item["updated_at"] = _now()
            self.save_subs(items)
            return item
        return None

    def reset_delivered(self, sid: str) -> dict | None:
        """清空台账，从头补（换剧源/想重下时用）。

        v1.10.93：清空进度 = 真正从起始集重新补。除了清空 delivered_eps，
        还置 delivered_reset=True + reset_until=旧最高集号，让 _sync_library
        在「新下的集越过旧水位」之前，不要拿媒体库/转移/下载历史把旧集并回
        台账——否则刚清空，下一轮 _sync_library 又把 280-288 并回来，
        目标又跳回 289，清空形同虚设（用户 12-21 反馈）。
        """
        items = self.subs()
        for item in items:
            if item.get("id") != sid:
                continue
            old = {int(x) for x in (item.get("delivered_eps") or []) if x}
            item["delivered_eps"] = []
            item["library_eps"] = []
            item["delivered_reset"] = True
            item["reset_until"] = max(old) if old else 0
            item["updated_at"] = _now()
            self.save_subs(items)
            return item
        return None

    def delete_sub(self, sid: str) -> bool:
        items = self.subs()
        remain = [s for s in items if s.get("id") != sid]
        if len(remain) == len(items):
            return False
        self.save_subs(remain)
        return True

    def set_enabled(self, sid: str, enabled: bool) -> dict | None:
        items = self.subs()
        for item in items:
            if item.get("id") == sid:
                item["enabled"] = bool(enabled)
                item["updated_at"] = _now()
                self.save_subs(items)
                return item
        return None

    def set_archived(self, sid: str, archived: bool) -> dict | None:
        """把一条订阅挪进「已完结」（True）或放回「订阅中」（False）。"""
        items = self.subs()
        for item in items:
            if item.get("id") == sid:
                if bool(item.get("archived")) == bool(archived):
                    return item
                item["archived"] = bool(archived)
                item["archived_at"] = _now() if archived else ""
                item["updated_at"] = _now()
                self.save_subs(items)
                return item
        return None

    def set_next_run(self, sid: str, when: str) -> None:
        items = self.subs()
        for item in items:
            if item.get("id") == sid:
                item["next_run_at"] = when
                self.save_subs(items)
                return

    def migrate_evening_default(self) -> int:
        """把插件老默认的执行时间统一搬到 19:00。

        TMDB 只给「哪天」播出，真正出种基本在当晚 19 点前后：03:00 是插件最早的默认值，
        20:00 是上一版的默认值，两个都留着会比首播出种晚、错过免费种子的窗口。
        只改「等于某个老默认值」的记录（说明用户没自己调过），自己定过时间点的一律不动。
        """
        old_defaults = {"03:00", "20:00"}
        items = self.subs()
        changed = 0
        for sub in items:
            if str(sub.get("schedule_time") or "").strip() not in old_defaults:
                continue
            sub["schedule_time"] = "19:00"
            changed += 1
        if changed:
            self.save_subs(items)
        return changed

    def migrate_daily_to_recommend(self) -> int:
        """把早期默认的「每天」执行模式换成「按 TMDB 推荐时间」。

        v1.10.4 起表单里已经没有「每天」这个选项，「按 TMDB 推荐时间」才是默认：
        那集哪天播，就从那天起每天到点去站点找。老订阅留着 daily，打开表单会落到
        「自定义」页签，用户看不到 TMDB 推荐时间，所以这里统一搬过去。
        只改 daily / 空值；weekly、interval 是用户自己挑的，一律不动。
        """
        items = self.subs()
        changed = 0
        for sub in items:
            mode = str(sub.get("schedule_mode") or "").strip()
            if mode in ("", "daily"):
                sub["schedule_mode"] = "recommend"
                sub["updated_at"] = _now()
                changed += 1
        if changed:
            self.save_subs(items)
        return changed

    def set_sub_fields(self, sid: str, **fields) -> dict | None:
        """给一条订阅就地补几个字段（媒体库缓存 / 推荐更新日等）。"""
        items = self.subs()
        for item in items:
            if item.get("id") == sid:
                for key, value in fields.items():
                    if value is not None:
                        item[key] = value
                item["updated_at"] = _now()
                self.save_subs(items)
                return item
        return None

    def hits(self) -> list[dict]:
        return list(self.backend.load("hits", []) or [])

    def hit_keys(self) -> set[str]:
        return {h.get("dedup_key") for h in self.hits()
                if h.get("status") == "submitted" and h.get("dedup_key")}

    def add_hit(self, hit: dict) -> None:
        items = self.hits()
        items.insert(0, {**hit, "at": _now()})
        self.backend.save("hits", items[: self.hit_limit])

    def save_hits(self, items: list[dict]) -> None:
        """整体写回「已下载资源」台账（自动清理 / 对账收缩时用）。"""
        clean = [x for x in (items or []) if isinstance(x, dict)]
        self.backend.save("hits", clean[: self.hit_limit])

    def update_hit(self, key: str, **fields) -> bool:
        """按去重键（或 hash / 下载目录）更新一条提交台账。

        整理自检要记住「这条已经自动重整过几次、什么时候试的」，
        写在 hits 里而不是另开一张表：清运行记录时一起清，不会留下对不上的孤儿状态。
        """
        key = str(key or "")
        if not key or not fields:
            return False
        items = self.hits()
        for item in items:
            # path 也要认：老台账（v1.10.51 之前）没 dedup_key / hash，
            # 只有下载目录，不认它的话「重整次数」写不回去——那条就会被
            # 每 5 分钟重整一次，永远到不了上限。
            if key not in (str(item.get("dedup_key") or ""),
                           str(item.get("hash") or ""),
                           str(item.get("path") or "")):
                continue
            item.update(fields)
            self.backend.save("hits", items)
            return True
        return False

    def clear_hits_for_sub(self, sid: str) -> int:
        """删掉这条订阅的「已下载资源」记录（清空进度时用）。

        已下载资源（hits）以前是独立台账、清空进度不碰，导致界面仍显示旧的
        「280~338 已下 59 集」等残留（用户 12-21 反馈「点清空没有清空已下载的资源」）。
        """
        sid = str(sid or "")
        if not sid:
            return 0
        items = self.hits()
        kept = [h for h in items if str(h.get("sub_id") or "") != sid]
        removed = len(items) - len(kept)
        if removed:
            self.backend.save("hits", kept)
        return removed

    def clear_logs_for_sub(self, sid: str) -> int:
        """删掉这条订阅的运行记录（清空进度时用，界面「运行记录」不留残留）。"""
        sid = str(sid or "")
        if not sid:
            return 0
        raw = list(self.backend.load("logs", []) or [])
        kept = [x for x in raw if str(x.get("sub_id") or "") != sid]
        removed = len(raw) - len(kept)
        if removed:
            self.backend.save("logs", kept)
        return removed

    # ---------------------------------------------- 站点资源偏好（上次用的编码/分辨率等）
    def prefs(self) -> dict:
        raw = self.backend.load("prefs", {}) or {}
        return raw if isinstance(raw, dict) else {}

    def remember_pref(self, domain: str, attrs: Any, title: str = "") -> None:
        """记住「这个站点上次下的那种资源」，下次同站排序优先。

        存的是插件数据里的一个独立键，不写日志：运行记录清空了偏好还在，
        用户担心的「日志清理掉就忘了」不会发生。
        """
        domain = str(domain or "").strip().lower()
        if not domain:
            return
        pref = pref_from_attrs(attrs)
        if not (any(pref.get(k) for k in PREF_FIELDS)
                or pref.get("cnsub") or pref.get("specsub")):
            return
        data = self.prefs()
        old = data.get(domain) or {}
        # 同一站点：用户刚下的这条就是最新规则；某项这次没识别出来就沿用上次的
        merged = {k: (pref.get(k) or old.get(k) or []) for k in PREF_FIELDS}
        merged["cnsub"] = bool(pref.get("cnsub") or old.get("cnsub"))
        merged["specsub"] = bool(pref.get("specsub") or old.get("specsub"))
        data[domain] = {**merged, "at": _now(), "sample": str(title or "")[:120]}
        if len(data) > 40:
            kept = sorted(data.items(), key=lambda kv: str((kv[1] or {}).get("at") or ""),
                          reverse=True)[:40]
            data = dict(kept)
        self.backend.save("prefs", data)

    def clear_prefs(self) -> None:
        self.backend.save("prefs", {})

    # ---------------------------------------------- 固定设置（新建订阅默认站点/规则）
    def defaults(self) -> dict:
        """「运行记录 → 固定设置」里存的默认站点与默认规则。

        只影响新建订阅 / 找资源的初始值，已有订阅不受影响，随时可在单个订阅里改。

        两个站点概念（v1.10.87 起区分）：
          - fav_site_ids  常用站点：订阅编辑 / 找资源里默认展开、排在前面；
          - site_ids      默认自带：新建订阅 / 找资源时自动勾选上。
        老数据只有 site_ids 时，fav_site_ids 回退成 site_ids（常用=默认自带），不破坏旧配置。
        """
        raw = self.backend.load("defaults", {}) or {}
        if not isinstance(raw, dict) or not raw:
            return {}
        data = dict(raw)
        if not data.get("fav_site_ids"):
            data["fav_site_ids"] = list(data.get("site_ids") or [])
        # v1.10.122：下载满 N 小时自动删除种子和视频文件（默认关 / 48 小时）
        data["auto_delete"] = bool(data.get("auto_delete"))
        data["auto_delete_hours"] = normalize_auto_delete_hours(data.get("auto_delete_hours"))
        # v1.10.151：关注下载器（下载中 / 待入库 只看这些；自动刮削入库也只针对这些）
        raw_w = data.get("watch_downloaders") or []
        if isinstance(raw_w, str):
            raw_w = [raw_w]
        data["watch_downloaders"] = [str(x).strip() for x in raw_w if str(x or "").strip()]
        return data

    def save_defaults(self, payload: dict) -> dict:
        payload = payload or {}
        site_ids = [str(x).strip() for x in (payload.get("site_ids") or [])
                    if str(x or "").strip()]
        fav_site_ids = [str(x).strip() for x in (payload.get("fav_site_ids") or [])
                        if str(x or "").strip()]
        # 常用站点没传时回退成默认自带（兼容旧前端只传 site_ids 的场景）
        if not fav_site_ids:
            fav_site_ids = list(site_ids)
        # 用 parse_rules 规范化：非法字段/值直接丢掉，前端拿到的永远是一份干净规则
        rules = parse_rules(payload.get("rules") or {}).model_dump(mode="json")
        # 自动删除开关 / 小时数：旧前端不传就沿用已存的，别一次保存把用户开好的开关冲掉
        old_raw = self.backend.load("defaults", {}) or {}
        old = old_raw if isinstance(old_raw, dict) else {}
        if "auto_delete" in payload:
            auto_delete = bool(payload.get("auto_delete"))
        else:
            auto_delete = bool(old.get("auto_delete"))
        if "auto_delete_hours" in payload and payload.get("auto_delete_hours") not in (None, ""):
            raw_hours = payload.get("auto_delete_hours")
            try:
                if isinstance(raw_hours, bool):
                    raise ValueError("bool")
                hours = int(float(str(raw_hours).strip()))
            except (TypeError, ValueError) as exc:
                raise ValueError("自动删除小时数需为 1 ~ 8760 的整数") from exc
        else:
            hours = normalize_auto_delete_hours(old.get("auto_delete_hours"))
        hours = max(1, min(AUTO_DELETE_MAX_HOURS, hours))
        # v1.10.151：关注下载器。旧前端不传就沿用已存的（别把用户选的冲掉）
        if "watch_downloaders" in payload:
            raw_w = payload.get("watch_downloaders") or []
            if isinstance(raw_w, str):
                raw_w = [raw_w]
            watch = [str(x).strip() for x in raw_w if str(x or "").strip()]
        else:
            raw_w = old.get("watch_downloaders") or []
            if isinstance(raw_w, str):
                raw_w = [raw_w]
            watch = [str(x).strip() for x in raw_w if str(x or "").strip()]
        data = {"site_ids": list(dict.fromkeys(site_ids)),
                "fav_site_ids": list(dict.fromkeys(fav_site_ids)),
                "rules": rules,
                "auto_delete": auto_delete,
                "auto_delete_hours": hours,
                "watch_downloaders": list(dict.fromkeys(watch)),
                "updated_at": _now()}
        self.backend.save("defaults", data)
        return data

    # ---------------------------------------------- 保存目录历史（输入过就记住）
    def save_paths(self) -> list[str]:
        raw = self.backend.load("save_paths", []) or []
        return [str(x) for x in raw if str(x).strip()] if isinstance(raw, list) else []

    def remember_save_path(self, path: str) -> None:
        path = str(path or "").strip()
        if not path:
            return
        items = [x for x in self.save_paths() if x != path]
        items.insert(0, path)
        self.backend.save("save_paths", items[:12])

    def _recent_logs(self, items: list[dict]) -> list[dict]:
        """只留最近 log_days 天（按记录时间 at，东八区）；认不出时间的保留。"""
        days = int(getattr(self, "log_days", 3) or 0)
        if days <= 0:
            return [x for x in (items or []) if isinstance(x, dict)]
        cutoff = datetime.now(timezone(timedelta(hours=8))).timestamp() - days * 86400
        kept: list[dict] = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            ts = _at_ts(item.get("at"))
            if ts is None or ts >= cutoff:
                kept.append(item)
        return kept

    def logs(self) -> list[dict]:
        raw = list(self.backend.load("logs", []) or [])
        return self._recent_logs(raw)

    def add_log(self, entry: dict) -> None:
        raw = list(self.backend.load("logs", []) or [])
        items = self._recent_logs(raw)
        fresh = {**entry, "at": entry.get("at") or _now()}
        items.insert(0, fresh)
        items = items[: self.log_limit]
        self.backend.save("logs", items)
        self._remember_last_run(fresh)

    def _remember_last_run(self, entry: dict) -> None:
        """执行记录只留 3 天，但卡片上的「上次运行」还得在：单独存一份最近一次。"""
        try:
            runs = self.backend.load("last_runs", {}) or {}
        except Exception:
            return
        if not isinstance(runs, dict):
            runs = {}
        keys: list[str] = []
        sid = str(entry.get("sub_id") or "").strip()
        if sid:
            keys.append(sid)
        name = str(entry.get("sub") or "").strip()
        if name:
            keys.append("name:" + name)
        if not keys:
            return
        for key in keys:
            runs[key] = dict(entry)
        self.backend.save("last_runs", runs)

    def last_runs(self) -> dict[str, dict]:
        """每条订阅最近一次运行记录（日志本身已按时间倒序）。

        老版本写的日志只有订阅名、没有 sub_id，这里按名字也留一份索引，
        免得卡片明明跑过却一直显示「未执行」。日志只展示/保留 3 天，但
        last_runs 单独记了一份，清掉旧日志后卡片仍认得上次运行。
        """
        out: dict[str, dict] = {}
        for entry in self.backend.load("logs", []) or []:
            if not isinstance(entry, dict):
                continue
            sid = entry.get("sub_id")
            if sid and str(sid) not in out:
                out[str(sid)] = entry
            name = str(entry.get("sub") or "").strip()
            if name and f"name:{name}" not in out:
                out[f"name:{name}"] = entry
        try:
            stored = self.backend.load("last_runs", {}) or {}
        except Exception:
            stored = {}
        if isinstance(stored, dict):
            for key, entry in stored.items():
                if key not in out and isinstance(entry, dict):
                    out[str(key)] = entry
        return out

    def public_subs(self) -> list[dict]:
        out: list[dict] = []
        runs = self.last_runs()
        for sub in self.subs():
            sub = dict(sub)
            sub["schedule_label"] = schedule_label(sub)
            sub["rules_summary"] = parse_rules(sub.get("rules")).summary()
            sub["ep_progress"] = episode_progress(sub)
            sub["next_episode"] = next_episode(sub)
            sub["search_keyword"] = search_keyword(sub)
            # 卡片上的「166/200」：已提交集数 / TMDB 总集数（查不到就退回订阅里填的结束集）
            done = sorted({int(x) for x in (sub.get("delivered_eps") or [])})
            sub["done_eps"] = len(done)
            # 高位水印：已下到第几集。删掉前面看过的集也不会回头重下——只往下补。
            sub["high_ep"] = done[-1] if done else 0
            # 媒体库当前实际有几集入库（TMDB 元数据刷新时缓存，删了就变少，仅作显示）
            lib = sorted({int(x) for x in (sub.get("library_eps") or [])})
            if not lib and not sub.get("lib_synced"):
                # 老订阅还没跟媒体库对齐过：先按「下到过」的集数显示，
                # 等下一轮补搜/保存后写入真实存量再收缩，避免卡片突然变 0/52
                lib = done
            sub["library_eps"] = lib
            sub["lib_count"] = len(lib)
            sub["lib_synced"] = bool(sub.get("lib_synced"))
            # 电影没有集数：lib_in = 媒体库里有没有这部（前端据此显示「已入库」）
            sub["lib_in"] = bool(sub.get("lib_in"))
            sub["total_eps"] = int(sub.get("total_eps") or 0) or int(sub.get("ep_end") or 0)
            # 任务墙上的「3/36」：区间内已下 / 区间总集数（不是整季 200 集）。
            # 用户订阅 165-200，分母就该是 36，这样卡片和表单里的数字才对得上。
            sc = episode_scope(sub)
            sub["scope_start"] = sc["start"]
            sub["scope_end"] = sc["end"]
            sub["scope_total"] = sc["total"]
            sub["scope_done"] = sc["done"]
            # 区间内已下的最高集号：卡片上写「下到第 21 集」，
            # 从中间订阅（10-30）也能一眼看出进度在哪
            sub["scope_high"] = sc["high"]
            sub["scope_left"] = sc["left"]
            sub["poster_url"] = poster_url(sub.get("poster_path"))
            # 已完结归档：老数据没这个字段，统一补成布尔，前端按「已完结」分区用
            sub["archived"] = bool(sub.get("archived"))
            last = runs.get(str(sub.get("id") or "")) or {}
            if not last:
                last = runs.get("name:" + str(sub.get("name") or "").strip()) or {}
            sub["last_run_at"] = last.get("at") or ""
            sub["last_status"] = last.get("status") or ""
            out.append(sub)
        return out


def _now() -> str:
    return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S")


def _at_ts(value: Any) -> float | None:
    """记录里的 at（YYYY-MM-DD HH:MM:SS / ISO）转东八区时间戳；认不出返回 None。"""
    text = str(value or "").strip().replace("T", " ")[:19]
    if not text:
        return None
    for fmt, text_cut in (("%Y-%m-%d %H:%M:%S", text), ("%Y-%m-%d", text[:10])):
        try:
            dt = datetime.strptime(text_cut, fmt).replace(
                tzinfo=timezone(timedelta(hours=8)))
            return dt.timestamp()
        except ValueError:
            continue
    return None


def make_key(domain: str, page_url: str, title: str) -> str:
    """服务端稳定 key；不把带 passkey 的链接交给前端。"""
    raw = f"{domain}|{page_url or ''}|{title or ''}"
    return hashlib.sha1(raw.encode("utf-8", "ignore")).hexdigest()[:16]


def enrich_item(domain: str, site_name: str, raw: dict) -> dict:
    """把 MP 的 TorrentInfo 转成前端可展示的富信息卡片。
    raw 由 mp_adapter 提供，只含非敏感字段。
    """
    title = str(raw.get("title") or "")
    description = str(raw.get("description") or "")
    labels = [str(x) for x in (raw.get("labels") or [])]
    volume = str(raw.get("volume_factor") or "")
    attrs = extract_attributes(title, description, " ".join(labels), volume)

    # MP 的结构化促销字段优先于文本猜测
    factor = raw.get("downloadvolumefactor")
    if factor is not None:
        try:
            # 注意：0 是合法值且代表免费，不能用 `or 1` 兜底
            attrs.free = float(factor) < 1
        except (TypeError, ValueError):
            pass
    if raw.get("hit_and_run"):
        attrs.hr = True
    if attrs.free and "FREE" not in attrs.badges:
        attrs.badges.insert(0, "FREE")
    if attrs.hr and "H&R" not in attrs.badges:
        attrs.badges.append("H&R")

    display_title, display_sub, original = _display_names(title, description)
    size_gb = raw.get("size_gb")
    seeders = raw.get("seeders")
    clean_labels = _clean_labels(labels + attrs.badges)

    return {
        "key": make_key(domain, str(raw.get("page_url") or ""), title),
        "domain": domain,
        "site": site_name or domain,
        "title": title,
        "description": description,
        "display_title": display_title,
        "display_subtitle": display_sub,
        "original_title": original,
        "page_url": _safe_page_url(raw.get("page_url")),
        "size_gb": size_gb,
        "seeders": seeders,
        "peers": raw.get("peers"),
        "grabs": raw.get("grabs"),
        "pubdate": raw.get("pubdate") or "",
        "category": raw.get("category") or "",
        "volume_factor": volume,
        "badges": clean_labels,
        "attrs": attrs.public(),
    }


_PUBDATE_HHMM = re.compile(r"(?<![0-9:])([01]\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?(?!\d)")


def pubdate_hhmm(value: Any) -> str:
    """从种子发布时间里取出 HH:MM，取不到返回空串。

    MP 站点返回的 ``pubdate`` 是字符串（多数 ``YYYY-MM-DD HH:MM:SS``，也见于
    ``YYYY-MM-DD`` 只有日期、或 ``HH:MM`` 只有时分）；个别适配器直接给 datetime。
    只有日期（没有时分）时返回空——这种没法校准下载时间，调用方会跳过。
    """
    if value is None:
        return ""
    # datetime / date：直接取时分（date 没有 hour，会因为 AttributeError 落到下面）
    try:
        hour, minute = value.hour, value.minute
        return f"{int(hour):02d}:{int(minute):02d}"
    except (AttributeError, TypeError, ValueError):
        pass
    text = str(value).strip()
    # 纯日期 YYYY-MM-DD 没有时分，别把 "2026-11-10" 误读成 11:10
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return ""
    m = _PUBDATE_HHMM.search(text)
    if not m:
        return ""
    return f"{m.group(1)}:{m.group(2)}"


_PUBDATE_FULL = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})[ T](\d{1,2}):(\d{2})")


def pubdate_dt(value: Any):
    """把种子发布时间解析成 datetime（无时区）；只有日期/相对时间/解析不了返回 None。"""
    if value is None:
        return None
    from datetime import datetime
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    m = _PUBDATE_FULL.search(str(value).strip())
    if not m:
        return None
    try:
        return datetime(*(int(x) for x in m.groups()))
    except ValueError:
        return None


_CJK = __import__("re").compile(r"[\u4e00-\u9fff]")


def _display_names(title: str, subtitle: str) -> tuple[str, str, str]:
    """中文名作主标题，中文说明作副标题，英文原名单独一行（MP 风格）。"""
    if not subtitle or len(_CJK.findall(title or "")) >= 2:
        return title, subtitle, ""
    if len(_CJK.findall(subtitle)) < 2:
        return title, subtitle, ""
    parts = __import__("re").split(r"[|｜]", subtitle, maxsplit=1)
    chinese = (parts[0] or "").strip()[:70]
    rest = (parts[1] or "").strip()[:160] if len(parts) > 1 else ""
    if not chinese:
        return title, subtitle, ""
    return chinese, rest, title


_LABEL_NOISE = {"sticky", "imdb", "douban", "download", "unbookmarked", "bookmark", "edit", "nfo"}


def _clean_labels(values: list[str]) -> list[str]:
    out: list[str] = []
    for raw in values:
        text = str(raw or "").strip()
        low = text.lower()
        if not text or low in _LABEL_NOISE or len(text) > 24:
            continue
        if low in ("free", "freeleech", "2x free", "免费"):
            text = "FREE"
        elif low in ("h&r", "hr"):
            text = "H&R"
        if text not in out:
            out.append(text)
    return out[:14]


def _safe_page_url(url: Any) -> str:
    """去掉 URL 上的 passkey / token 等查询凭据。"""
    text = str(url or "")
    if not text.startswith(("http://", "https://")):
        return ""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    parts = urlsplit(text)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k.lower() not in ("passkey", "token", "authkey", "secret_key", "uid", "rsstoken")]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


# 整季包至少要能补这么多集才值得下。只差一两集时下单集更划算：
# 不重下已入库的集，也不会和单集刮削成两个条目。
# 但「1-50 / 51-100 / 101-200 分季打包」这种正经打包必须放行——否则库里有
# 一集单集就再也下不了打包季，站点有资源却 0 命中死等。
PACK_GAP_MIN = 3

# 整季包每集体积下限（GB）：1080p / 4K 一整集不可能低于这个数。
# 用户实测：2 GB 的「完美世界 280-338 集（59 集）整季包」其实是一部电影
# （34 MB/集），标题带剧场版时已被 looks_like_movie 挡掉，这里按体积再兜一道，
# 防片名没写剧场版/ Movie 却把电影或单集挂上「全集 / 第二部」混进来。
PACK_MIN_GB_PER_EP_HD = 0.15
PACK_MIN_GB_PER_EP_SD = 0.05


def _pack_size_too_small(item: dict, covered: list[int]) -> bool:
    """整季包体积 / 覆盖集数明显低于一集正常大小：不是真打包（像电影/单集）。"""
    count = len(covered)
    if count < 8:
        return False
    try:
        size = float(item.get("size_gb") or 0)
    except (TypeError, ValueError):
        return False
    if size <= 0:
        return False
    res = {str(x).lower() for x in ((item.get("attrs") or {}).get("resolutions") or [])}
    floor = PACK_MIN_GB_PER_EP_HD if res & {"1080p", "4k"} else PACK_MIN_GB_PER_EP_SD
    return size / count < floor


def filter_candidates(
    sub: dict,
    items: list[dict],
    known: set[str],
    *,
    rules_override: RuleSet | dict | None = None,
    target_ep: int | Iterable[int] | None = None,
    allow_pack: bool = True,
) -> tuple[list[dict], list[dict]]:
    """关键词/季/集数 → 规则 → 去重。返回 (通过, 淘汰含原因)。

    整季包（含分季打包，如 1-50 / 51-100 / 101-200）单独走一套集数识别：它不对应
    某一集，而是覆盖一段集数，所以不能被 ``target_ep`` 的「只认这几集」挡掉；
    覆盖集数写在 ``episodes`` 里交给选种器。

    ``allow_pack`` 是用户的「优先整季包」总开关。打开时，整季包只要**能补到缺口**
    就放行——哪怕库里已经有几集单集（以前这里一刀切拒绝，导致「1-200 有分季打包、
    201 之后才是分集」的剧下过一集就再也下不了打包季，0 命中死等）。一个包能补
    几集由 ``PACK_GAP_MIN`` 判断：补得多就下包，只补一两集就留给单集更划算。
    """
    passed: list[dict] = []
    rejected: list[dict] = []
    rules = parse_rules(rules_override if rules_override is not None else sub.get("rules"))
    seen: set[str] = set()
    if isinstance(target_ep, int):
        wants = {int(target_ep)}
    elif target_ep:
        try:
            wants = {int(x) for x in target_ep}
        except (TypeError, ValueError):
            wants = set()
    else:
        wants = set()
    # 缺口集：订阅区间内既没入库也没下过的集。整季包值不值得下按「能补几集」算。
    try:
        have = {int(x) for x in (sub.get("library_eps") or [])}
        have |= {int(x) for x in (sub.get("delivered_eps") or [])}
    except (TypeError, ValueError):
        have = set()
    gaps = (wants - have) if wants else set()
    kind = sub.get("kind", "series")
    for item in items:
        key = item.get("key") or ""
        if key in seen:
            continue
        seen.add(key)
        text = f"{item.get('title') or ''} {item.get('description') or ''}"
        duplicate = key in known
        if kind != "movie" and looks_like_movie(text):
            # 剧集订阅不认电影 / 剧场版：标题带「剧场版 / Movie / 大电影」的种子是电影，
            # 永远不会含剧集集数（实测 2 GB 的《完美世界剧场版 九劫焚天》被当成
            # 280-338 集整季包提交，9 集台账直接记成已下）。
            rejected.append({**item, "reason": "电影/剧场版资源，不是剧集",
                             "duplicate": duplicate, "episode": None,
                             "episodes": [], "pack": False})
            continue

        pack, covered = (episode_coverage(text, sub.get("ep_start"), sub.get("ep_end"),
                                          sub.get("total_eps"))
                         if kind != "movie" else (False, []))
        if pack:
            # 关键词/季照常校验，集数交给 episode_coverage
            reason = ""
            if not covered:
                # 标题写明的集数范围与订阅区间无交集（订阅 280-338、资源是 第001-118集）：
                # 这是别的集数段，直接淘汰，不能落到单集判定里碰运气。
                ok, reason = False, "整季包不含待补集"
            else:
                ok, _ = match_title(
                    text, sub.get("include_words", ""), sub.get("exclude_words", ""),
                    None, None, kind, sub.get("season"), None,
                )
                if not ok:
                    reason = "关键词/集数不符"
                elif wants and not (set(covered) & wants):
                    ok, reason = False, "整季包不含待补集"
                elif _pack_size_too_small(item, covered):
                    ok, reason = False, "整季包体积和集数对不上（像电影/单集）"
                elif not allow_pack:
                    ok, reason = False, "已关闭优先整季包"
                else:
                    # 这个包能补多少「还没入库 / 还没下过」的集？
                    # 库里一集都没有时整季包是最自然的选择，一律放行。
                    # 库里有集了才比较：补得多（>PACK_GAP_MIN）说明是正经的分季打包，
                    # 值得下；只补一两集就交给单集更划算，不重下已入库的集、
                    # 也不会和单集刮削成两个条目。
                    fill = set(covered) & (gaps or set(covered))
                    if wants and have and len(fill) <= PACK_GAP_MIN:
                        ok, reason = False, f"整季包只能补 {PACK_GAP_MIN} 集以内，交给单集"
                    else:
                        ok, reason = match_rules(
                            item.get("attrs") or {}, rules,
                            size_gb=item.get("size_gb"), seeders=item.get("seeders"),
                            grabs=item.get("grabs"),
                        )
            row = {**item, "reason": reason or ("已下载过" if (ok and duplicate) else ""),
                   "duplicate": duplicate, "episode": None,
                   "episodes": covered, "pack": True}
            (passed if ok else rejected).append(row)
            continue

        ok, episode = match_title(
            text, sub.get("include_words", ""), sub.get("exclude_words", ""),
            sub.get("ep_start"), sub.get("ep_end"), kind,
            sub.get("season"), target_ep,
        )
        reason = ""
        if not ok:
            reason = "关键词/集数不符"
        else:
            ok, reason = match_rules(
                item.get("attrs") or {}, rules,
                size_gb=item.get("size_gb"), seeders=item.get("seeders"),
                grabs=item.get("grabs"),
            )
        row = {**item, "reason": reason, "duplicate": duplicate,
               "episode": episode}
        (passed if ok else rejected).append(row)
        if ok and duplicate:
            row["reason"] = "已下载过"
    return passed, rejected


# ---------------------------------------------------------------- 站点资源偏好

PREF_FIELDS = ("resolutions", "codecs", "sources")

_PREF_LABEL = {
    "4k": "4K", "1080p": "1080p", "720p": "720p", "480p": "480p/SD",
    "h264": "H.264", "h265": "H.265", "av1": "AV1", "vc1": "VC-1", "xvid": "XviD",
    "webdl": "WEB-DL", "bluray": "BluRay", "remux": "REMUX", "hdtv": "HDTV",
    "dvd": "DVD", "tc": "枪版",
}


def pref_from_attrs(attrs: Any) -> dict:
    """把一条资源的属性压成可复用的偏好：只留分辨率 / 编码 / 来源 / 字幕。"""
    data = attrs if isinstance(attrs, dict) else {}
    out: dict[str, Any] = {}
    for key in PREF_FIELDS:
        values = [str(v) for v in (data.get(key) or []) if str(v or "").strip()]
        if values:
            out[key] = sorted(set(values))
    out["cnsub"] = bool(data.get("cnsub"))
    out["specsub"] = bool(data.get("specsub"))
    return out


def pref_text(pref: dict) -> str:
    """「H.265 · 1080p · 中文字幕」这种人能读的摘要。"""
    if not pref:
        return ""
    bits: list[str] = []
    for key in PREF_FIELDS:
        bits += [_PREF_LABEL.get(v, v.upper()) for v in (pref.get(key) or [])]
    if pref.get("specsub"):
        bits.append("特效字幕")
    elif pref.get("cnsub"):
        bits.append("中文字幕")
    return " · ".join(dict.fromkeys(bits))


def pref_score(item: dict, pref: dict) -> int:
    """0 = 不相关；正数 = 和上次用的规则同款；负数 = 明显不同（往后排）。"""
    if not pref:
        return 0
    attrs = item.get("attrs") or {}
    score = 0
    for key in PREF_FIELDS:
        want = set(pref.get(key) or [])
        got = set(attrs.get(key) or [])
        if not want:
            continue
        if got & want:
            score += 2
        elif got:
            score -= 1
    if pref.get("specsub") or pref.get("cnsub"):
        if attrs.get("specsub") or attrs.get("cnsub"):
            score += 2
        elif attrs.get("nosub"):
            score -= 2
    return score


def sort_candidates(rows: list[dict], prefs: dict | None = None) -> list[dict]:
    """同一集有多个版本时的排序：先按「这个站上次用的规则」，再看做种数。

    只排不筛：偏好那种恰好这集没有时，其它版本照样能下，不会把结果筛没。
    """
    prefs = prefs or {}

    def _key(row: dict) -> tuple:
        domain = str(row.get("domain") or "").strip().lower()
        pref = prefs.get(domain) or {}
        return (-pref_score(row, pref), -(row.get("seeders") or 0), row.get("size_gb") or 0)

    rows.sort(key=_key)
    return rows


# ------------------------------------------------------- 多站点选种：免费/官种 → 单站点 → 同发布组
# 用户实测：多站点一起订阅时，各站各下几条，标题格式/发布组不统一，MP 刮削把
# 同一部剧认成好几个条目（媒体库里「此刻的生活」出现两次、「古乐风华录」两次）。
_FREE_BADGES = {"FREE", "2XFREE", "FREELEECH", "免费"}
_GROUP_TAIL_RE = re.compile(r"[-@]([A-Za-z][A-Za-z0-9@._]{1,13})$")
_GROUP_NOISE = {
    "1080p", "720p", "2160p", "480p", "4k", "uhd", "web", "webdl", "webrip", "dl",
    "hdtv", "bluray", "bdrip", "remux", "x264", "x265", "h264", "h265", "hevc",
    "avc", "aac", "ddp", "dts", "hdr", "dv", "chs", "cht", "gb", "big", "mkv", "mp4",
}


def candidate_site(row: dict) -> str:
    """站点标识：优先 domain（MP 站点域名），退回站点名。"""
    return str(row.get("domain") or row.get("site") or "").strip().lower()


def candidate_free(row: dict) -> bool:
    attrs = row.get("attrs") or {}
    if attrs.get("free"):
        return True
    badges = [str(b) for b in (row.get("badges") or [])]
    badges += [str(b) for b in (attrs.get("badges") or [])]
    return any(b.upper() in _FREE_BADGES or "免费" in b for b in badges)


def candidate_official(row: dict) -> bool:
    """官种：badges 带「官组」，或标题/简介里带官方发布词。"""
    attrs = row.get("attrs") or {}
    badges = [str(b) for b in (row.get("badges") or [])]
    badges += [str(b) for b in (attrs.get("badges") or [])]
    if "官组" in badges:
        return True
    return bool(GROUP_RE.search(f"{row.get('title') or ''} {row.get('description') or ''}"))


def candidate_group(row: dict) -> str:
    """标题末尾的 -FRDS / -CHD 这类发布组；认不出来的返回空串。"""
    m = _GROUP_TAIL_RE.search(str(row.get("title") or "").strip())
    if not m:
        return ""
    name = m.group(1).strip("@._").lower()
    if not name or name in _GROUP_NOISE or len(name) < 2:
        return ""
    return name


_SPEC_ORDER = ("4k", "1080p", "720p", "480p")
_SPEC_LABEL = {"4k": "4K", "1080p": "1080p", "720p": "720p", "480p": "480p/SD"}
_SPEC_TEXT = {
    "4k": re.compile(r"2160\s*[pi]|\b4\s*k\b|\buhd\b", re.I),
    "1080p": re.compile(r"1080\s*[pi]|\bfhd\b|全高清", re.I),
    "720p": re.compile(r"720\s*[pi]", re.I),
    "480p": re.compile(r"480\s*[pi]|\bsd\b|\bdvd\b", re.I),
}


def candidate_spec(row: dict) -> str:
    """一条资源的分辨率规格：4k / 1080p / 720p / 480p，认不出返回空串。

    先看 attrs.resolutions（MP 结构化字段），没有时从标题补猜——站点偶尔不给
    结构化标签，只有标题里写了 1080p，规格齐全度照样要算得出来。
    """
    attrs = row.get("attrs") or {}
    got = {str(x).lower() for x in (attrs.get("resolutions") or [])}
    if not got:
        text = f"{row.get('title') or ''} {row.get('description') or ''}"
        got = {k for k, pattern in _SPEC_TEXT.items() if pattern.search(text)}
    for key in _SPEC_ORDER:
        if key in got:
            return key
    return ""


def row_episodes(row: dict) -> set[int]:
    """一条候选覆盖的集数：整季包用 episodes，单集用 episode。"""
    raw = row.get("episodes")
    if raw:
        try:
            return {int(x) for x in raw}
        except (TypeError, ValueError):
            pass
    try:
        ep = row.get("episode")
        return {int(ep)} if ep is not None else set()
    except (TypeError, ValueError):
        return set()


def spec_readiness(rows: list[dict], targets: Iterable[int] = ()) -> list[dict]:
    """先过滤一遍：1080p 齐不齐、4K 齐不齐，各规格能盖住多少待补集。

    返回按覆盖率倒序的列表，供运行记录/通知展示，也是选主规格的依据。
    """
    try:
        wanted = {int(e) for e in (targets or [])}
    except (TypeError, ValueError):
        wanted = set()
    groups: dict[str, set[int]] = {}
    for row in rows or []:
        groups.setdefault(candidate_spec(row), set()).update(row_episodes(row))
    out: list[dict] = []
    for spec, eps in groups.items():
        covered = len(eps & wanted) if wanted else len(eps)
        out.append({"spec": spec, "label": _SPEC_LABEL.get(spec, "未标注"),
                    "covered": covered, "total": len(wanted),
                    "full": bool(wanted) and wanted <= eps})
    out.sort(key=lambda x: (-x["covered"], -int(x["full"]), x["spec"]))
    return out


def spec_readiness_text(rows: list[dict], targets: Iterable[int] = ()) -> str:
    """「规格齐全度：4K 12/12 齐全、1080p 10/12；优先 4K」这种人能读的一行。"""
    data = spec_readiness(rows, targets)
    if not data:
        return ""
    bits = [f"{d['label']} {d['covered']}/{d['total']}" + (" 齐全" if d["full"] else "")
            for d in data[:3] if d["total"]]
    if not bits:
        return ""
    top = data[0]
    return "规格齐全度：" + "、".join(bits) + (f"；本轮优先 {top['label']}" if top["spec"] else "")


def pick_for_episodes(passed: list[dict], targets: Iterable[int] = (), *,
                      prefs: dict | None = None, prefer_site: str = "",
                      prefer_group: str = "", prefer_spec: str = "",
                      prefer_pack: bool = True, limit: int = 0) -> list[dict]:
    """一轮要提交的候选：免费/官种 → 单站点 → 同发布组 → 整季包 → 同一种规格。

    只排序不筛——主站/主组/主规格恰好这集没有时，其它版本照样能下，不会把结果筛没。
    集数按「集合覆盖」挑：整季包一次盖住多个缺口就先拿它，剩下 1、2 集用同组单集补，
    这样同部剧的种子格式一致，MP 刮削不容易认成好几个条目。

    ``prefer_site`` / ``prefer_group`` / ``prefer_spec`` 传上一条订阅实际下到的
    站点、发布组和分辨率，让跨轮次的格式也保持一致。
    """
    rows = list(passed or [])
    if not rows:
        return []
    prefs = prefs or {}
    try:
        eps = [int(e) for e in (targets or []) if str(e).strip()]
    except (TypeError, ValueError):
        eps = []
    wanted = set(eps)
    prefer_site = str(prefer_site or "").strip().lower()
    prefer_group = str(prefer_group or "").strip().lower()
    prefer_spec = str(prefer_spec or "").strip().lower()

    # 优质池：免费或官种。主站只从这个池里选，保证「先免费官种」这一层
    quality = [r for r in rows if candidate_free(r) or candidate_official(r)]
    pool = quality or rows

    def _cover(rs: list[dict]) -> int:
        covered: set[int] = set()
        for r in rs:
            covered |= row_episodes(r)
        return len(covered & wanted) if wanted else len(covered)

    # 规格齐全度预检：先按分辨率分组，挑能盖住最多待补集的那一组当主规格。
    # 多种规格并存时只在主规格池里继续挑主站/主组，避免 1080p 与 4K 混着下。
    by_spec: dict[str, list[dict]] = {}
    for r in pool:
        by_spec.setdefault(candidate_spec(r), []).append(r)
    main_spec = ""
    if by_spec:
        main_spec = sorted(
            by_spec.items(),
            key=lambda kv: (0 if kv[0] and kv[0] == prefer_spec else 1,
                            -_cover(kv[1]), -len(kv[1]), kv[0]),
        )[0][0]
    mixed_spec = len(by_spec) > 1 and bool(main_spec)
    spec_pool = by_spec.get(main_spec, pool) if mixed_spec else pool

    by_site: dict[str, list[dict]] = {}
    for r in spec_pool:
        by_site.setdefault(candidate_site(r), []).append(r)
    main_site = ""
    if by_site:
        main_site = sorted(
            by_site.items(),
            key=lambda kv: (0 if kv[0] == prefer_site else 1, -_cover(kv[1]), -len(kv[1]), kv[0]),
        )[0][0]

    by_group: dict[str, list[dict]] = {}
    for r in by_site.get(main_site, []):
        by_group.setdefault(candidate_group(r), []).append(r)
    main_group = ""
    if by_group:
        main_group = sorted(
            by_group.items(),
            key=lambda kv: (0 if kv[0] and kv[0] == prefer_group else 1,
                            -_cover(kv[1]), -len(kv[1]), kv[0]),
        )[0][0]

    def _rank(row: dict) -> tuple:
        free, official = candidate_free(row), candidate_official(row)
        good = 0 if (free and official) else (1 if (free or official) else 2)
        pack_win = (prefer_pack and bool(row.get("pack"))
                    and len(row_episodes(row) & wanted) > 1)
        return (good,
                0 if candidate_site(row) == main_site else 1,
                0 if (main_group and candidate_group(row) == main_group) else 1,
                0 if pack_win else 1,
                0 if (mixed_spec and candidate_spec(row) == main_spec) else 1,
                1 if row.get("duplicate") else 0,
                -pref_score(row, prefs.get(candidate_site(row)) or {}),
                -(row.get("seeders") or 0),
                row.get("size_gb") or 0)

    ordered = sorted(rows, key=_rank)
    out: list[dict] = []
    seen: set[str] = set()
    covered: set[int] = set()
    for row in ordered:
        # 媒体库已有单集 / 用户关掉开关时，选种器也不再挑整季包（单集照常能下，不会筛空）
        if not prefer_pack and row.get("pack"):
            continue
        key = str(row.get("key") or "")
        if key and key in seen:
            continue
        eps_row = row_episodes(row)
        if wanted:
            new = eps_row & (wanted - covered)
            if not new:
                continue
            covered |= new
        else:
            # 电影 / 补老剧：没有明确目标集，同集只留一个版本
            if eps_row and eps_row & covered:
                continue
            covered |= eps_row
        if key:
            seen.add(key)
        out.append(row)
        if limit and len(out) >= limit:
            break
        if wanted and wanted <= covered:
            break
    return out


# ---------------------------------------------------------------- 缺 1、2 集同组补齐

GAP_FILL_MAX = 3

# 只拿这两种规格补零头；720p / SD / 枪版之类不自动混进来
_FILL_SPECS = frozenset(("1080p", "4k"))


def pick_gap_fill(main_rows: list[dict], targets: Iterable[int] = (), *,
                  fill_rows: list[dict] | None = None,
                  prefer_site: str = "", prefer_group: str = "",
                  gap_limit: int = GAP_FILL_MAX) -> list[dict]:
    """主批次下完只剩 ≤3 集时，自动用「同一发布组、1080p 或 4K」补齐。

    不用人再填替代规则：站点数据本身就有 1080p / 4K 哪些集齐全的信息，
    这里直接按同一发布组挑另一规格的零头，一次下完最省力。
    追更时当场更新的种子本来就是完整的，主批次一轮盖满、missing 为空，
    这条逻辑自然不会介入，主规则下载完全不受影响。

    三道硬前提：缺口 <= 3 集、发布组一致且认得出来、规格只是 1080p / 4K。
    差一大半集数时不能整季混规格下，那会把 MP 刮削拆成好几条。
    """
    try:
        wanted = {int(e) for e in (targets or []) if str(e).strip()}
    except (TypeError, ValueError):
        wanted = set()
    if not wanted or not fill_rows:
        return []
    prefer_group = str(prefer_group or "").strip().lower()
    # 主批次认不出发布组，就没法保证「同一个发布组」，宁可不自动补
    if not prefer_group:
        return []
    prefer_site = str(prefer_site or "").strip().lower()
    covered: set[int] = set()
    used_keys: set[str] = set()
    for r in main_rows or []:
        covered |= row_episodes(r) & wanted
        k = str(r.get("key") or "")
        if k:
            used_keys.add(k)
    missing = wanted - covered
    if not missing or len(missing) > max(1, int(gap_limit or GAP_FILL_MAX)):
        return []

    def _rank(row: dict) -> tuple:
        free, official = candidate_free(row), candidate_official(row)
        good = 0 if (free and official) else (1 if (free or official) else 2)
        return (0 if (prefer_site and candidate_site(row) == prefer_site) else 1,
                good,
                -len(row_episodes(row) & missing),
                -(row.get("seeders") or 0),
                row.get("size_gb") or 0)

    out: list[dict] = []
    for row in sorted(fill_rows, key=_rank):
        key = str(row.get("key") or "")
        if key and key in used_keys:
            continue
        # 认不出组 / 别组 / 整季包 / 已下载过 / 低规格，一律不拿来补零头
        if candidate_group(row) != prefer_group or row.get("pack") or row.get("duplicate"):
            continue
        if candidate_spec(row) not in _FILL_SPECS:
            continue
        srcs = {str(x).lower() for x in ((row.get("attrs") or {}).get("sources") or [])}
        if "tc" in srcs:
            continue
        new = row_episodes(row) & missing
        if not new:
            continue
        missing -= new
        if key:
            used_keys.add(key)
        out.append(row)
        if not missing:
            break
    return out


def gap_fill_text(rows: list[dict], targets: Iterable[int] = ()) -> str:
    """「同组补齐（替代规则）：第 11、12 集用 4K（-CHD）」这种一行说明。"""
    try:
        wanted = {int(e) for e in (targets or []) if str(e).strip()}
    except (TypeError, ValueError):
        wanted = set()
    bits: list[str] = []
    for row in rows or []:
        eps = sorted(row_episodes(row) & wanted) if wanted else sorted(row_episodes(row))
        head = (f"第 {'、'.join(str(e) for e in eps)} 集" if eps else "缺集")
        spec = _SPEC_LABEL.get(candidate_spec(row), "")
        grp = candidate_group(row)
        tail = " · ".join(x for x in (spec, f"-{grp}" if grp else "") if x)
        bits.append(head + (f" 用 {tail}" if tail else ""))
        if len(bits) >= 3:
            break
    return "同组补齐（自动）：" + "；".join(bits) if bits else ""


# ------------------------------------------------- 全季完结：规格自动切换（变通）
# 只在这两种规格之间切；720p / SD / 枪版之类的低规格不拿来凑整季。
SEASON_SWITCH_SPECS = frozenset(("1080p", "4k"))


def spec_switch_plan(all_rows: list[dict], main_rows: list[dict],
                     targets: Iterable[int] = (), *, main_spec: str = "",
                     gap_limit: int = GAP_FILL_MAX) -> dict | None:
    """全季完结、站点里「主规则规格」的种子不全时，找集数更全的另一规格。

    这是用户说的「完结变通」：订阅写 1080p，整季完结后先读站点数据，看
    1080p 齐不齐、4K 齐不齐，自动切到集数更全的那个规格下整季；切过去后仍
    缺 ≤3 集，再交给 :func:`pick_gap_fill` 按同一发布组补零头。
    主规格几乎没种（0 命中 / 远低于一半）而另一规格明显更多时，即使还缺很
    多集也先切过去把站点现有的集数下了，剩下的继续等——否则一刀切的
    「缺集 >3 就不切」会把站点几十集资源也挡掉，变成完结了却一集不下。
    只适用于全季完结（由调用方判定），新剧追更不进这里。

    - ``all_rows``：不限规格、但关键词/季/集数都合规的站点候选（含整季包）
    - ``main_rows``：主规则命中的候选
    - ``main_spec``：主规则写死的规格（4k / 1080p）；不限规格时从 main_rows 推断

    返回带 ``rows``（切换后该用的主批次）和 ``text``（给用户的原因说明）的字典，
    不该切就返回 None。纯函数，便于单测。
    """
    try:
        wanted = {int(e) for e in (targets or []) if str(e).strip()}
    except (TypeError, ValueError):
        wanted = set()
    if not wanted or not all_rows:
        return None

    def _cover(rows: list[dict], spec: str) -> set[int]:
        eps: set[int] = set()
        for r in rows or []:
            if candidate_spec(r) == spec:
                eps |= row_episodes(r)
        return eps & wanted

    main_spec = str(main_spec or "").strip().lower()
    if main_spec not in SEASON_SWITCH_SPECS:
        # 主规则不限规格 / 允许多规格：按主批次实际覆盖最多的那个规格当基准
        counts = {s: len(_cover(main_rows or [], s)) for s in SEASON_SWITCH_SPECS}
        main_spec = max(counts, key=lambda s: (counts[s], s == "1080p")) if counts else ""
    main_cov = _cover(main_rows or [], main_spec) if main_spec else set()
    if main_cov >= wanted:
        return None  # 主规则规格本来就齐，没必要变规则

    limit = max(1, int(gap_limit or GAP_FILL_MAX))
    # 主规格在站点几乎没种时，「缺集 > limit 就不切」会把另一规格明明有的
    # 几十集也一起挡掉，完结了却一集不下。放宽条件：主规格覆盖远低于一半
    # （0 命中也算）且另一规格覆盖明显更多，就先切过去下能下的，缺口只在
    # 通知里说明，不再拦着不下。主规格还有相当覆盖（如 7/12）时维持原样，
    # 避免为了多几集把整季混成好几种规格。
    # 主规格一条都没种（main_cov 为空）时，用户明确要求「有资源就先下、不要苦等」：
    # 另一规格哪怕只有几集也先切过去下，缺集是站点本身没有，继续在通知里说明。
    # 主规格还有相当覆盖时仍守着它，避免为多几集把整季混成两种规格。
    main_empty = not main_cov
    main_thin = len(main_cov) * 2 < len(wanted)
    plans: list[dict] = []
    for spec in SEASON_SWITCH_SPECS:
        if spec == main_spec:
            continue
        cov = _cover(all_rows, spec)
        if len(cov) <= len(main_cov):
            continue
        missing = wanted - cov
        if len(missing) > limit:
            # 放宽条件：主规格完全没种，或主规格薄且另一规格明显更多（含原来的一半门槛）。
            # 两种都属「主规则其实下不到东西」，不该让另一规格的现有资源陪着一起等。
            if not (main_empty or (main_thin and len(cov) >= max(2, len(wanted) // 2))):
                continue
        plans.append({"spec": spec, "covered": cov, "missing": missing,
                      "rows": [r for r in all_rows if candidate_spec(r) == spec]})
    if not plans:
        return None
    # 优先齐全的，其次覆盖集数多的；同分时偏 4K（站点上 4K 整季包更常见）
    plans.sort(key=lambda p: (-len(p["covered"]), 0 if p["spec"] == "4k" else 1))
    best = plans[0]
    label_best = _SPEC_LABEL.get(best["spec"], best["spec"])
    label_main = _SPEC_LABEL.get(main_spec, "主规则规格")
    main_n, all_n = len(main_cov), len(wanted)
    got_n, miss_n = len(best["covered"]), len(best["missing"])
    if not miss_n:
        text = (f"完结变通：{label_main} 只有 {main_n}/{all_n} 集，"
                f"改用 {label_best}（{got_n}/{all_n} 集）下载整季")
    else:
        text = (f"完结变通：{label_main} 只有 {main_n}/{all_n} 集，"
                f"改用 {label_best}（{got_n}/{all_n} 集），剩 {miss_n} 集站点暂无")
    best["main_spec"] = main_spec
    best["main_covered"] = main_cov
    best["text"] = text
    return best


# ------------------------------ 完结：主站点没种时跨站点按已下规格补齐


def downloaded_spec(rows: list[dict]) -> str:
    """从本轮主批次推断「已经下载好的规格」，跨站点补集时照着它来。

    只认 1080p / 4K，多条时取占多数的；同数时偏 4K（和选种器一致）。
    """
    counts: dict[str, int] = {}
    for row in rows or []:
        spec = candidate_spec(row)
        if spec in SEASON_SWITCH_SPECS:
            counts[spec] = counts.get(spec, 0) + 1
    if not counts:
        return ""
    return max(counts, key=lambda s: (counts[s], s == "4k"))


def pick_cross_site_fill(main_rows: list[dict], targets: Iterable[int] = (), *,
                         fill_rows: list[dict] | None = None,
                         prefer_site: str = "", fill_spec: str = "") -> tuple[list[dict], str]:
    """全季完结、主站点确实没种时，跨站点按「已下载规格」补齐剩余集。

    和 :func:`pick_gap_fill` 的区别：
    - 不要求同一发布组（不同站点发布组通常不同），但**规格必须和已下载的相同**
      （4K→4K、1080p→1080p），免得同一季混出两套刮削；
    - 不受 ≤3 集限制：主站点真没种时，别的站点有多少补多少，不用苦苦等；
    - 优先把缺口集中在一个站点补齐（默认「全在一个站点」），不够再看下一个站；
    - 整季包 / 已下载 / 枪版 / 低规格一律不拿来补。

    返回 ``(补齐行, 给人看的说明)``；不该补就返回 ``([], "")``。
    """
    try:
        wanted = {int(e) for e in (targets or []) if str(e).strip()}
    except (TypeError, ValueError):
        wanted = set()
    fill_spec = str(fill_spec or "").strip().lower()
    if not wanted or not fill_rows or fill_spec not in SEASON_SWITCH_SPECS:
        return [], ""
    prefer_site = str(prefer_site or "").strip().lower()
    used_keys = {str(r.get("key") or "") for r in main_rows or [] if r.get("key")}
    covered: set[int] = set()
    for row in main_rows or []:
        covered |= row_episodes(row) & wanted
    missing = wanted - covered
    if not missing:
        return [], ""

    by_site: dict[str, list[dict]] = {}
    for row in fill_rows:
        key = str(row.get("key") or "")
        if key and key in used_keys:
            continue
        if candidate_spec(row) != fill_spec or row.get("pack") or row.get("duplicate"):
            continue
        srcs = {str(x).lower() for x in ((row.get("attrs") or {}).get("sources") or [])}
        if "tc" in srcs:  # 枪版不补
            continue
        if row_episodes(row) & missing:
            by_site.setdefault(candidate_site(row), []).append(row)
    if not by_site:
        return [], ""

    def _cover(rows: list[dict]) -> set[int]:
        eps: set[int] = set()
        for row in rows:
            eps |= row_episodes(row) & missing
        return eps

    def _rank(row: dict) -> tuple:
        free, official = candidate_free(row), candidate_official(row)
        good = 0 if (free and official) else (1 if (free or official) else 2)
        return (good,
                0 if (prefer_site and candidate_site(row) == prefer_site) else 1,
                0 if candidate_group(row) else 1,
                -len(row_episodes(row) & missing),
                -(row.get("seeders") or 0),
                row.get("size_gb") or 0)

    # 先看哪个站点补得最全，尽量一轮只用一个站；不够再顺延到下一个站。
    sites = sorted(by_site, key=lambda s: (-len(_cover(by_site[s])),
                                           0 if s == prefer_site else 1, s))
    out: list[dict] = []
    remaining = set(missing)
    for site in sites:
        for row in sorted(by_site[site], key=_rank):
            key = str(row.get("key") or "")
            if key and key in used_keys:
                continue
            new = row_episodes(row) & remaining
            if not new:
                continue
            remaining -= new
            if key:
                used_keys.add(key)
            out.append(row)
            if not remaining:
                break
        if not remaining:
            break
    if not out:
        return [], ""
    label = _SPEC_LABEL.get(fill_spec, fill_spec)
    eps = sorted(missing - remaining)
    eps_text = "、".join(str(e) for e in eps[:12]) + ("…" if len(eps) > 12 else "")
    sites_text = "、".join(dict.fromkeys(
        str(r.get("site") or candidate_site(r)) for r in out))[:60]
    text = (f"跨站点补齐（完结·同规格）：主站点缺第 {eps_text} 集，"
            f"已从 {sites_text} 按已下载的 {label} 补齐 {len(out)} 条"
            "（不同站点发布组可能不同，规格保持一致，不用苦苦等待）")
    return out, text


def cross_site_rescue(all_rows: list[dict], targets: Iterable[int] = (), *,
                      specs: Iterable[str] = ()) -> tuple[list[dict], str]:
    """主规则连同规格变通都 0 命中时的跨站点「救助」。

    这是补在「0 命中直接 return」之前的一段：主站点确实没符合订阅规则的种，
    但别的订阅站点可能有同一部剧的 1080p / 4K。此时本轮一条都没下，没法用
    :func:`downloaded_spec` 从 picks 推断规格，所以由调用方按「历史已下规格 →
    订阅规则规格」的顺序把候选规格传进来，逐个到全站点候选里找能覆盖缺口集的
    资源，找到就用它，不让订阅苦苦等待。

    - ``all_rows``：不限规格、但关键词/季/集数都合规的全站点候选
    - ``specs``：按优先级排列的候选规格（4k / 1080p）

    返回 ``(救助行, 给人看的说明)``；找不到返回 ``([], "")``。
    """
    spec_list = [s for s in dict.fromkeys(
        str(x).strip().lower() for x in (specs or ())) if s in SEASON_SWITCH_SPECS]
    for spec in spec_list:
        rows, text = pick_cross_site_fill([], targets, fill_rows=all_rows, fill_spec=spec)
        if rows:
            return rows, text
    return [], ""


def pref_summary(prefs: dict | None, domains: list[str] | None = None) -> str:
    """给界面提示用：搜的这些站里，上次各用了什么规则（去重后合并成一行）。"""
    prefs = prefs or {}
    keys = [str(d or "").strip().lower() for d in (domains or [])] or list(prefs)
    texts: list[str] = []
    for key in keys:
        text = pref_text(prefs.get(key) or {})
        if text and text not in texts:
            texts.append(text)
    return "｜".join(texts[:3])
