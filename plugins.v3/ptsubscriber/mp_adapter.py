"""MoviePilot 宿主适配层：站点、搜索、下载器、种子提交。

只在 MP 运行时导入宿主模块；本机单测不加载本文件。
所有站点凭据由 MP 管理，插件不读取、不保存、不回传 Cookie / Passkey。
"""
from __future__ import annotations

import threading
import time
from typing import Any

try:  # 宿主日志；单测环境没有 app 包时降级
    from app.runtime.log import logger
except Exception:  # pragma: no cover
    import logging

    logger = logging.getLogger("PtSubscriber")

from .core import enrich_item


def _config_value(value, default=None):
    """把 ``SystemConfig.value`` 安全解析成 Python 对象（JSONB 已解析 / 字符串双兼容）。"""
    import json

    if isinstance(value, (list, dict)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return default
    return default


class SearchCache:
    """服务端保存原始 TorrentInfo；前端只拿 key。"""

    def __init__(self, ttl: int = 900) -> None:
        self.ttl = ttl
        self._data: dict[str, dict[str, Any]] = {}
        self._ts: dict[str, float] = {}
        self._lock = threading.RLock()
        self._seq = 0

    def put(self, items: dict[str, Any]) -> str:
        with self._lock:
            self._purge()
            self._seq += 1
            token = f"s{int(time.time())}{self._seq}"
            self._data[token] = items
            self._ts[token] = time.time()
            return token

    def get(self, token: str, key: str) -> Any | None:
        with self._lock:
            self._purge()
            return self._data.get(token, {}).get(key)

    def extend(self, token: str, items: dict[str, Any]) -> None:
        """把后补的原始 TorrentInfo 并进已有 token，下载时仍走同一个缓存。"""
        with self._lock:
            self._purge()
            if token in self._data and items:
                self._data[token].update(items)

    def _purge(self) -> None:
        now = time.time()
        for token in [t for t, ts in self._ts.items() if now - ts > self.ttl]:
            self._data.pop(token, None)
            self._ts.pop(token, None)


class MPBridge:
    def __init__(self, logger: Any = None) -> None:
        self.logger = logger
        self.cache = SearchCache()
        self._search_timeout = 120.0

    def _log(self, level: str, text: str) -> None:
        log = self.logger
        if log and hasattr(log, level):
            try:
                getattr(log, level)(text)
            except Exception:
                pass

    # ---------------------------------------------------------------- 站点
    def list_sites(self) -> list[dict]:
        """站点清单直接来自 MP 的 site 表，无需再手动添加/同步。"""
        from app.db.oper.site import SiteOper

        rows = SiteOper().list_order_by_pri()
        out: list[dict] = []
        for site in rows or []:
            domain = str(getattr(site, "domain", "") or "").strip()
            if not domain:
                continue
            # 只暴露「有没有配凭据」，绝不回传 cookie / apikey / token 内容
            has_auth = bool(
                str(getattr(site, "cookie", "") or "").strip()
                or str(getattr(site, "apikey", "") or "").strip()
                or str(getattr(site, "token", "") or "").strip()
            )
            out.append({
                # 兼容旧约定：id 沿用域名；MP 真实站点 id 放在 sid，供官方搜索链使用
                "id": domain,
                "sid": int(getattr(site, "id", 0) or 0),
                "domain": domain,
                "name": str(getattr(site, "name", "") or domain),
                "pri": int(getattr(site, "pri", 0) or 0),
                "is_active": bool(getattr(site, "is_active", True)),
                "has_auth": has_auth,
                "has_rss": bool(getattr(site, "rss", "")),
                "downloader": str(getattr(site, "downloader", "") or ""),
            })
        return out

    @staticmethod
    def _normalize_domain(value: object) -> str:
        """把索引器里的 domain 字段归一化为纯域名。

        这版 MP 的索引器字典里 `domain` 可能为空、只剩整数 `id`；直接
        `str(id)` 会得到 "12" 这类值，混进域名集合后会让所有站点都匹配不上，
        于是误报「认证没做好」。这里只保留看起来像域名的值。
        """
        text = str(value or "").strip().lower()
        if not text:
            return ""
        if "://" in text:
            text = text.split("://", 1)[1]
        text = text.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        text = text.split(":", 1)[0].lstrip(".")
        # 纯数字（索引器 id）不是域名，直接丢弃
        if "." not in text:
            return ""
        return text

    @staticmethod
    def _domain_variants(value: object) -> set[str]:
        """域名的等价写法：原样、去掉 www.、补上 www.（覆盖 kp./www. 这类前缀差）。"""
        base = MPBridge._normalize_domain(value)
        if not base:
            return set()
        out = {base}
        if base.startswith("www."):
            out.add(base[4:])
        else:
            out.add("www." + base)
        return out

    def _indexers(self) -> list[dict]:
        """读 MP 的索引器清单；同步接口读不到时用异步接口补一次。"""
        try:
            from app.sdk.network import SitesHelper

            helper = SitesHelper()
            items = [i for i in (helper.get_indexers() or []) if isinstance(i, dict)]
            if items:
                return items
            # 这版 MP 的索引资源是异步懒加载的，插件在同步上下文里常常读到空
            try:
                import asyncio

                async def _load() -> list:
                    return [i for i in (await helper.async_get_indexers() or []) if isinstance(i, dict)]

                def _run() -> list:
                    return asyncio.run(_load())

                result: list = []
                thread = threading.Thread(target=lambda: result.extend(_run()), daemon=True)
                thread.start()
                thread.join(timeout=8)
                return result
            except Exception:
                return []
        except Exception as exc:  # noqa: BLE001
            self._log("debug", f"读取站点索引配置失败（忽略）：{type(exc).__name__}")
            return []

    def searchable_domains(self) -> set[str]:
        """MP 索引器认识的站点域名（含 www. 等价写法）。

        返回空集合表示「读不到 / 无法判定」，调用方应当放过而不是拦住。
        """
        domains: set[str] = set()
        for item in self._indexers():
            domains |= self._domain_variants(item.get("domain"))
        return domains

    def resolve_domain(self, domain: str) -> str:
        """返回 MP 真正认得的站点域名，用于 browse。

        站点表里的 domain 与索引器里的 domain 可能差一个前缀（www. / kp.），
        直接拿站点表的写法去 browse 会被 MP 判成「站点不存在」。
        """
        target = self._normalize_domain(domain)
        if not target:
            return str(domain or "")
        try:
            from app.sdk.network import SitesHelper

            helper = SitesHelper()
            for cand in (target, "www." + target):
                try:
                    if helper.get_indexer(cand):
                        return cand
                except Exception:
                    pass
        except Exception:
            pass
        variants = self._domain_variants(target)
        for item in self._indexers():
            candidate = self._normalize_domain(item.get("domain"))
            if not candidate:
                continue
            if candidate in variants or candidate.endswith("." + target) or target.endswith("." + candidate):
                return candidate
        return target

    def has_indexer(self, domain: str) -> bool:
        """MP 是否认识这个站（用于「搜不到」时给出准确原因）。"""
        target = self.resolve_domain(domain)
        try:
            from app.sdk.network import SitesHelper

            if SitesHelper().get_indexer(target):
                return True
        except Exception:
            pass
        if not self._indexers():
            # 清单读不到 -> 无法判定，按「认」处理
            return True
        return target in self.searchable_domains()

    def can_search(self, domain: str) -> bool:
        """能否搜索。只做宽松判断：读不到索引器清单、或站点有等价域名时都放行。

        经验：把「索引器清单里没有」当成「搜不了」会大面积误伤（站点表与索引器的
        域名写法经常差一个 www./kp. 前缀），真正的失败原因交给真实搜索去暴露。
        """
        if not self._normalize_domain(domain):
            return False
        return True

    # ---------------------------------------------------------------- 下载器
    def list_downloaders(self) -> list[dict]:
        from app.sdk.services import DownloaderHelper

        out: list[dict] = []
        for name, conf in (DownloaderHelper().get_configs() or {}).items():
            try:
                cfg = conf.config if hasattr(conf, "config") else (conf.get("config") or {})
                out.append({
                    "id": name,
                    "name": name,
                    "type": str(getattr(conf, "type", "") or ""),
                    "default": bool(getattr(conf, "default", False)),
                    "save_path": str((cfg or {}).get("save_path") or ""),
                    "category": str((cfg or {}).get("category") or ""),
                })
            except Exception:
                continue
        return out

    def test_downloader(self, name: str) -> dict:
        from app.sdk.services import DownloaderHelper

        service = DownloaderHelper().get_service(name=name)
        if not service or not getattr(service, "instance", None):
            return {"ok": False, "message": "下载器实例不存在或未启用"}
        inst = service.instance
        try:
            inactive = inst.is_inactive() if hasattr(inst, "is_inactive") else False
        except Exception:
            inactive = False
        version = ""
        if hasattr(inst, "get_version"):
            try:
                version = str(inst.get_version() or "")
            except Exception:
                pass
        return {"ok": not inactive, "message": "连接正常" if not inactive else "下载器未连接",
                "version": version}

    def task_hashes(self, names=None) -> dict[str, set[str] | None]:
        """查各下载器当前任务里的种子 hash（小写），供台账判断提交的种子还在不在。

        返回 ``{下载器名: {hash, ...} | None}``；``None`` 表示这个下载器查不了
        （没配置 / 连不上 / 接口报错 / 超时）——调用方不能把「查不到」当成「任务被删了」。
        不传 ``names`` 就查全部已配置下载器。
        """
        return self._each_downloader(names, self._task_hashes_of)

    def task_states(self, names=None) -> dict[str, dict[str, dict] | None]:
        """查各下载器当前任务：在不在下 / 下完没有。

        返回 ``{下载器名: {hash: {"done": bool | None, "progress": int | None}} | None}``。
        ``None`` 同 :meth:`task_hashes`（这个下载器查不了）；``done`` True = 下载器里
        种子已下完（做种 / 等待整理入库），False = 还在下载，None = 没读到进度；
        ``progress`` 是 0~100 的整数百分比（读不出 None）。
        """
        return self._each_downloader(names, self._task_states_of)

    def task_full_rows(self, names=None) -> dict[str, dict[str, dict] | None]:
        """查各下载器当前任务（带种子名 / 保存路径 / 分类）。

        返回 ``{下载器名: {hash: {"done", "progress", "name", "save_path", "category"}} | None}``。
        用于「自添」识别：任务 hash 不在插件台账里的种子，用 ``name`` 解析片名身份。
        读不到的下载器为 ``None``（≠ 空列表，连上了但一个任务都没有）。
        """
        return self._each_downloader(names, self._task_full_rows_of)

    def _each_downloader(self, names, fn):
        """按下载器名取实例后调 ``fn(inst)``；没配置 / 取不到实例 → None（查不了）。"""
        from app.sdk.services import DownloaderHelper

        helper = DownloaderHelper()
        configs = helper.get_configs() or {}
        wanted = [str(n) for n in (names or []) if str(n)]
        if not wanted:
            wanted = list(configs.keys())
        out: dict = {}
        insts: dict = {}
        for name in wanted:
            if name not in configs:
                out[name] = None
                continue
            inst = None
            try:
                service = helper.get_service(name=name)
                inst = getattr(service, "instance", None) if service else None
            except Exception as exc:  # noqa: BLE001 - 实例取不到按查不了算
                self._log("debug", f"读取下载器「{name}」失败：{type(exc).__name__}: {exc}")
            if inst is None:
                out[name] = None
            else:
                insts[name] = inst
        if not insts:
            return out
        # v1.10.150：各下载器并行查询。以前串行查：一个下载器连不上就要等到 8 秒超时，
        # 3 个下载器里坏 2 个就把打开插件页拖到 16~24 秒（用户反馈 20 秒才出水）。
        # 并行后总耗时只取决于最慢的那一个（上限仍是单次 8 秒超时），互不叠加。
        results: dict = {}

        def _query(_name: str, _inst) -> None:
            try:
                results[_name] = fn(_inst)
            except Exception:  # noqa: BLE001 - 单个下载器查询失败不能影响其它
                results[_name] = None

        threads: list[threading.Thread] = []
        for name, inst in insts.items():
            t = threading.Thread(target=_query, args=(name, inst), daemon=True,
                                 name=f"dl-query-{name}")
            t.start()
            threads.append(t)
        # fn 内部已有 8 秒兜底超时；这里再多等一点防止极端卡死
        for t in threads:
            t.join(timeout=12.0)
        for name in insts:
            out[name] = results.get(name)
        return out

    @staticmethod
    def _task_row_hash(row) -> str:
        """从一条下载器任务里取种子 hash（qB: hash / Transmission: hashString）。"""
        h = ""
        if isinstance(row, dict):
            for field in ("hash", "hashString", "info_hash", "infohash"):
                val = row.get(field)
                if isinstance(val, str) and val.strip():
                    h = val
                    break
        else:
            for field in ("hash", "hashString", "info_hash", "infohash"):
                try:
                    val = getattr(row, field, "")
                except Exception:  # noqa: BLE001 - Transmission 对象缺字段抛 KeyError
                    val = ""
                if isinstance(val, str) and val.strip():
                    h = val
                    break
        return str(h).strip().lower()

    @staticmethod
    def _task_row_value(row, fields):
        """兼容 dict / 对象两种任务记录，按序取第一个非空字段。"""
        for field in fields:
            if isinstance(row, dict):
                val = row.get(field)
            else:
                try:
                    val = getattr(row, field, None)
                except Exception:  # noqa: BLE001 - Transmission 对象缺字段抛 KeyError
                    val = None
            if val is not None and val != "":
                return val
        return None

    @classmethod
    def _task_peer_count(cls, row, swarm_fields, conn_fields):
        """取种子「做种 / 下载人数」，优先群内总数，读不到再退回连接数。

        qBittorrent 的 ``num_complete`` / ``num_incomplete`` 是**群内**做种 / 下载
        总数（来自 tracker），``num_seeds`` / ``num_leechs`` 只是本机**已连接**的
        对等数——做种时连接数常为 0（自己是唯一做种 / 没连到别人），用户要看的
        「当前做种人数」应是群内总数。Transmission 的 ``seeders`` / ``leechers``
        本身就是群内数。所以先试群内字段（返回正数就用），没有 / 为 0 再退连接数，
        都读不到返回 None（界面显示为空，不显示 0 误导）。
        """
        for field in (*swarm_fields, *conn_fields):
            val = cls._task_row_value(row, (field,))
            try:
                n = int(float(val))
            except (TypeError, ValueError):
                continue
            if n > 0:
                return n
        # 全 0 / 读不到：退回「第一个能读出的非负值」——群内或连接哪个字段存在
        # 都接受，只有真的读不到才 None。避免群内为 0 但连接有值时误显示 0。
        for field in (*swarm_fields, *conn_fields):
            val = cls._task_row_value(row, (field,))
            try:
                n = int(float(val))
            except (TypeError, ValueError):
                continue
            if n >= 0:
                return n
        return None

    @classmethod
    def _task_row_state(cls, row) -> dict[str, object]:
        """一条下载器任务的进度：``done``（下完没有）/ ``progress``（0~100 百分比）。"""
        raw_prog = cls._task_row_value(
            row, ("progress", "percentDone", "percent_done", "completion", "percent"))
        done: bool | None = None
        progress: int | None = None
        if isinstance(raw_prog, (int, float)) and not isinstance(raw_prog, bool):
            p = float(raw_prog)
            if p > 1.5:   # 有的下载器直接给 0~100
                p /= 100.0
            p = max(0.0, min(1.0, p))
            progress = int(p * 100)
            done = p >= 0.999
        comp = cls._task_row_value(row, ("completed",))
        if done is None and isinstance(comp, bool):
            done = comp
        if done is None:
            state = cls._task_row_value(row, ("state", "status", "status_text"))
            if state is not None:
                s = str(state).strip().lower()
                if s in ("6", "seeding", "seed", "seeded", "complete", "completed", "done"):
                    done = True
                elif s in ("uploading", "stalledup", "pausedup", "stoppedup", "forcedup",
                           "queuedup", "checkingup", "做种", "做种中", "上传中"):
                    done = True
                elif s in ("downloading", "download", "stalleddl", "pauseddl", "stoppeddl",
                           "forceddl", "queueddl", "checkingdl", "metadl", "allocating",
                           "moving", "checkingresumedata", "downloadingmetadata",
                           "下载中", "等待下载", "校验中"):
                    done = False
                elif s.isdigit():
                    done = False
        return {"done": done, "progress": progress}

    @staticmethod
    def _ts_to_epoch(val) -> float | None:
        """把下载器字段值转成 Unix 秒；支持数字时间戳 / datetime 对象 / 字符串。

        Transmission 的 ``done_date`` / ``added_date`` 返回的是 **datetime 对象**
        （不是 Unix 数字），qBittorrent 返回数字时间戳；统一转成 float 秒。
        读不到 / 转不了返回 None。
        """
        if val is None:
            return None
        # datetime 对象（含 date）→ Unix 秒
        dt_type = type(val)
        if dt_type.__name__ in ("datetime", "date"):
            try:
                import calendar, datetime as _dt

                if isinstance(val, _dt.datetime):
                    return calendar.timegm(val.timetuple())
                # date 对象 → 当天 00:00 UTC
                return calendar.timegm(val.timetuple())
            except Exception:  # noqa: BLE001
                return None
        # 数字（int/float/bool）→ 直接转
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            try:
                n = float(val)
                return n if n > 0 else None
            except (TypeError, ValueError):
                return None
        # 字符串：可能是数字时间戳，也可能是 ISO 字符串
        if isinstance(val, str):
            s = val.strip()
            if not s:
                return None
            try:
                n = float(s)
                return n if n > 0 else None
            except (TypeError, ValueError):
                pass
            try:
                from datetime import datetime as _dt

                # 兼容 "2026-06-23 16:30:01" / "2026-06-23T16:30:01"
                norm = s.replace("T", " ").strip()
                if len(norm) >= 19:
                    norm = norm[:19]
                dt = _dt.strptime(norm, "%Y-%m-%d %H:%M:%S")
                import calendar
                return float(calendar.timegm(dt.timetuple()))
            except Exception:  # noqa: BLE001
                return None
        return None

    @classmethod
    def _task_row_completed_at(cls, row) -> float | None:
        """一条下载器任务的「完成时间」（Unix 秒，浮点）；读不到返回 None。

        qBittorrent 的 ``completed_on`` / ``completion_time``、Transmission 的
        ``done_date`` / ``doneDate`` 是种子下完的时间；下完做种中的任务靠
        它判断「老数据」（早已下完的种子不再反复进待入库）。读不到时退回
        ``added_on`` / ``added_date``（添加时间，至少知道这任务有多老）。都读不到返回 None。
        注意 Transmission 对象字段是**下划线**命名（``done_date`` / ``added_date``），
        不是驼峰（``doneDate``），且值是 **datetime 对象**（非 Unix 数字），两者都兼容。
        """
        for field in ("completed_on", "completion_time", "completedDate",
                      "completed_date", "doneDate", "done_date", "finished_time"):
            n = cls._ts_to_epoch(cls._task_row_value(row, (field,)))
            if n is not None:
                return n
        for field in ("added_on", "added_date", "addedDate", "added_at",
                      "create_time", "created_at"):
            n = cls._ts_to_epoch(cls._task_row_value(row, (field,)))
            if n is not None:
                return n
        return None

    def _task_rows_of(self, inst):
        """一个下载器实例当前全部任务行；读不到返回 None（≠ 空列表）。"""
        if inst is None or not hasattr(inst, "get_torrents"):
            return None
        try:
            raw = self._run_with_timeout(inst.get_torrents, 8.0, "查询下载器任务")
        except Exception:  # noqa: BLE001 - 网络失败 / 超时都按查不了算
            return None
        error = None
        if isinstance(raw, tuple) and len(raw) == 2:
            raw, error = raw
        if error or raw is None:
            return None
        try:
            return list(raw)
        except TypeError:
            return None

    def _task_hashes_of(self, inst) -> set[str] | None:
        """一个下载器实例当前全部任务（下载中 / 做种 / 等待整理）的种子 hash 集合。

        读不到返回 ``None``（≠ 空集合：空集合是连上了但一个任务都没有，说明任务确实被删了）。
        兼容 v3 返回 ``(torrents, error)`` 的形态与直接返回列表的老接口；qB 任务字段叫
        ``hash``，Transmission 是 ``hashString``。
        """
        rows = self._task_rows_of(inst)
        if rows is None:
            return None
        out: set[str] = set()
        for row in rows:
            h = self._task_row_hash(row)
            if h:
                out.add(h)
        return out

    def _task_states_of(self, inst) -> dict[str, dict] | None:
        """一个下载器实例当前任务 → ``{hash: {"done", "progress", "seeders", "leechers"}}``。"""
        rows = self._task_rows_of(inst)
        if rows is None:
            return None
        out: dict[str, dict] = {}
        for row in rows:
            h = self._task_row_hash(row)
            if h and h not in out:
                st = self._task_row_state(row)
                out[h] = {
                    "done": st.get("done"), "progress": st.get("progress"),
                    # 做种 / 下载人数：优先群内总数（qB num_complete / num_incomplete，
                    # TR seeders / leechers），读不到退连接数（num_seeds / num_leechs）
                    "seeders": self._task_peer_count(
                        row, ("num_complete", "seeders", "seed_count"),
                        ("num_seeds",)),
                    "leechers": self._task_peer_count(
                        row, ("num_incomplete", "leechers", "leech_count"),
                        ("num_leechs", "peers")),
                    "completed_at": self._task_row_completed_at(row),
                }
        return out

    def _task_full_rows_of(self, inst) -> dict[str, dict] | None:
        """一个下载器实例当前任务 → ``{hash: {"done", "progress", "name", "save_path",
        "category", "seeders", "leechers"}}``.

        比 :meth:`_task_states_of` 多带种子名 / 保存路径 / 分类 / 做种与下载人数，
        供「自添」识别（任务 hash 不在插件台账里、自己往下载器加的种子，用名字解析身份）
        与「下载中」实时展示做种 / 下载人数。读不到返回 ``None``（≠ 空列表）。

        ``save_path`` 优先取 ``content_path``（qB 给的是种子**内容**路径，如
        ``save_root/种子名/xxx.mkv``；``save_path`` 只是保存根目录）。用内容路径才能
        让「自添刮削入库」定位到具体种子，而不是把整个保存根目录丢给整理链。
        """
        rows = self._task_rows_of(inst)
        if rows is None:
            return None
        out: dict[str, dict] = {}
        for row in rows:
            h = self._task_row_hash(row)
            if not h or h in out:
                continue
            st = self._task_row_state(row)
            name = self._task_row_value(
                row, ("name", "title", "torrent_name", "name_string", "display_name"))
            save_path = self._task_row_value(
                row, ("content_path", "save_path", "download_path", "path",
                      "download_dir", "directory", "dir"))
            category = self._task_row_value(row, ("category", "labels", "tags"))
            # 做种 / 下载人数：优先群内总数（qB num_complete / num_incomplete，
            # TR seeders / leechers），读不到退连接数（num_seeds / num_leechs）。
            # peers 只归下载人数（leechers），不能同时当做种。
            seeders = self._task_peer_count(
                row, ("num_complete", "seeders", "seed_count"), ("num_seeds",))
            leechers = self._task_peer_count(
                row, ("num_incomplete", "leechers", "leech_count"), ("num_leechs", "peers"))
            out[h] = {
                "done": st.get("done"), "progress": st.get("progress"),
                "name": str(name or "").strip() if name is not None else "",
                "save_path": str(save_path or "").strip() if save_path is not None else "",
                "category": str(category or "").strip() if category is not None else "",
                "seeders": seeders, "leechers": leechers,
                "completed_at": self._task_row_completed_at(row),
            }
        return out

    # ---------------------------------------------------------------- 删除任务（自动清理用）
    def delete_torrents(self, ids, downloader: str = "",
                        delete_files: bool = True) -> dict:
        """删除下载器里的种子任务；``delete_files=True`` 时连同已下载的视频文件一起删。

        返回 ``{"ok": bool, "deleted": [hash], "absent": [hash], "errors": [...], "message": str}``。
        ``absent`` 表示下载器里本来就没有这个任务（用户手动删过 / 之前已删），
        对调用方来说同样算「已清理干净」，不该无限重试。``deleted`` 只代表
        「删除请求已被下载器接受」——qB / TR 的删除接口都是异步 RPC，返回 True
        不代表磁盘文件已即刻消失，下一轮巡检看不到了才算真正没了。
        不传 ``downloader`` 时只删「任务确实在」的那个下载器，不会误删别的下载器。
        """
        raw = ids if isinstance(ids, (list, tuple, set)) else [ids]
        hashes: list[str] = []
        for x in raw:
            h = str(x or "").strip().lower()
            if h and h not in hashes:
                hashes.append(h)
        out: dict[str, Any] = {"ok": False, "deleted": [], "absent": [],
                               "errors": [], "downloader": str(downloader or ""),
                               "message": ""}
        if not hashes:
            out["message"] = "没有种子 hash，无法删除"
            return out
        try:
            from app.sdk.services import DownloaderHelper
        except Exception as exc:  # pragma: no cover - 非 MP 环境
            out["errors"].append(f"宿主 API 不可用：{type(exc).__name__}: {exc}")
            out["message"] = out["errors"][0]
            return out
        try:
            helper = DownloaderHelper()
            configs = helper.get_configs() or {}
        except Exception as exc:  # noqa: BLE001
            out["errors"].append(f"读取下载器配置失败：{type(exc).__name__}: {exc}")
            out["message"] = out["errors"][0]
            return out
        name = str(downloader or "").strip()
        names = [name] if name else [str(k) for k in configs.keys()]
        if name and name not in [str(k) for k in configs.keys()]:
            out["errors"].append(f"下载器「{name}」不存在或未启用")
            out["message"] = out["errors"][0]
            return out
        for n in names:
            inst = None
            try:
                service = helper.get_service(name=n)
                inst = getattr(service, "instance", None) if service else None
            except Exception as exc:  # noqa: BLE001 - 实例取不到按失败记
                out["errors"].append(f"下载器「{n}」连接失败：{type(exc).__name__}: {exc}")
                continue
            if inst is None:
                out["errors"].append(f"下载器「{n}」未启用或无法连接")
                continue
            target = list(hashes)
            # 先看任务还在不在：已经不在的都是「已清理」，不在的不要硬删
            rows = self._task_rows_of(inst)
            if rows is not None:
                present = {self._task_row_hash(r) for r in rows}
                target = [h for h in hashes if h in present]
                for h in hashes:
                    if h not in present and h not in out["absent"]:
                        out["absent"].append(h)
                if not target:
                    continue
            ok, msg = self._delete_in(inst, target, bool(delete_files))
            if ok:
                out["deleted"].extend(target)
                out["ok"] = True
            elif msg:
                out["errors"].append(f"下载器「{n}」：{msg}")
        out["deleted"] = list(dict.fromkeys(out["deleted"]))
        if out["deleted"] or out["absent"]:
            out["ok"] = True
        if out["ok"]:
            n_del = len(out["deleted"])
            n_gone = len(out["absent"])
            bits = []
            if n_del:
                bits.append(f"已删除 {n_del} 个任务" + ("（含视频文件）" if delete_files else ""))
            if n_gone:
                bits.append(f"{n_gone} 个任务已不在下载器")
            out["message"] = " · ".join(bits)
        else:
            out["message"] = "；".join(out["errors"])[:300] or "删除失败"
        return out

    def _delete_in(self, inst, ids: list[str], delete_files: bool) -> tuple[bool, str]:
        """在单个下载器实例里调 ``delete_torrents``（qB / TR 均支持）。

        v3 的签名是 ``delete_torrents(delete_file=..., ids=...)``，个别老客户端
        只认位置参数，这里两种都试；返回值可能是 bool，也可能是 (bool, msg)。
        """
        fn = getattr(inst, "delete_torrents", None)
        if not callable(fn):
            return False, "下载器不支持删除种子"
        arg = ids[0] if len(ids) == 1 else list(ids)
        calls = (
            lambda: fn(delete_file=delete_files, ids=arg),
            lambda: fn(delete_files, arg),
        )
        last = ""
        for call in calls:
            try:
                ret = self._run_with_timeout(call, 12.0, "删除下载器任务")
            except TypeError as exc:
                last = f"传参不兼容：{type(exc).__name__}: {exc}"
                continue
            except Exception as exc:  # noqa: BLE001 - 网络/接口失败交给下轮重试
                return False, f"{type(exc).__name__}: {exc}"
            err = ""
            if isinstance(ret, tuple) and len(ret) == 2:
                ret, err = ret
            if err:
                return False, str(err)
            if ret is False:
                return False, "下载器返回删除失败"
            return True, ""
        return False, last or "删除调用失败"

    # ---------------------------------------------------------------- 异步桥
    def _run_with_timeout(self, func, timeout: float, label: str):
        """跑一个可能永不返回的同步调用，超时抛 TimeoutError。

        MP 的 SearchChain.search_by_title 内部没有硬超时：某个站点连接挂起、
        索引器认证卡住时，它会一直占着「立即执行」的后台线程，既不写运行
        记录也不发通知，用户只看到「已在后台执行一轮」然后永远没结果。
        这里用线程 + join 兜一层，卡住就抛错交给调用方的降级分支。
        """
        import threading

        box: list = []

        def _run() -> None:
            try:
                box.append(func())
            except Exception as exc:  # noqa: BLE001
                box.append(exc)

        t = threading.Thread(target=_run, daemon=True, name="mpbridge-call")
        t.start()
        t.join(timeout=timeout)
        if not box:
            raise TimeoutError(f"{label}超时（>{timeout}s）")
        value = box[0]
        if isinstance(value, Exception):
            raise value
        return value

    def _run_async(self, coro_factory, timeout: float = 60.0):
        """同步上下文里跑 MP 的 async 链。coro_factory 返回协程。"""
        import asyncio

        result: list = []

        def _run() -> None:
            try:
                result.append(asyncio.run(coro_factory()))
            except Exception as exc:  # noqa: BLE001
                result.append(exc)

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        thread.join(timeout=timeout)
        if not result:
            raise TimeoutError(f"MP 搜索超时（>{timeout}s）")
        value = result[0]
        if isinstance(value, Exception):
            raise value
        return value

    def auth_level(self) -> int:
        """MP 系统级用户认证级别；<2 表示未通过（站点功能被整体禁用）。

        这是 MP V3.14 的隐藏门槛：认证不过时索引器清单为空、所有站点都搜不到，
        但用户侧的站点认证（cookie/apikey）可能是好的——这正是「认证好了却搜不了」的根源。
        读取失败返回 -1（调用方按「无法判定」处理，不要据此拦截）。
        """
        try:
            from app.sdk.network import SitesHelper

            return int(SitesHelper().auth_level or 0)
        except Exception:
            return -1

    def resolve_site_ids(self, sites) -> list[int]:
        """把「站点域名 或 站点id」统一解析成 MP 真实站点 id（整数）。

        域名与 MP 站点地址的主机名可能差前缀（m-team.cc vs kp.m-team.cc），
        但站点 id 是权威的，官方搜索链按 id 走，能彻底避开前缀匹配问题。
        """
        result: list[int] = []
        seen: set[int] = set()
        by_domain = {str(s.get("domain") or "").lower(): s.get("sid")
                     for s in self.list_sites()}
        for item in sites or []:
            sid = None
            if isinstance(item, int):
                sid = item
            elif isinstance(item, str) and item.strip():
                key = item.strip().lower()
                if key.isdigit():
                    # 纯数字就是 MP 站点 id（MP 订阅里 sites 存的就是 id）
                    sid = int(key)
                else:
                    sid = by_domain.get(key)
                if not sid:
                    # 站名也可能被直接传进来
                    for s in self.list_sites():
                        if str(s.get("name") or "").strip().lower() == key:
                            sid = s.get("sid")
                            break
            if sid and int(sid) > 0 and int(sid) not in seen:
                seen.add(int(sid))
                result.append(int(sid))
        return result

    # ---------------------------------------------------------------- 搜索
    def search(self, sites, keyword: str, limit: int = 50) -> dict:
        """按 MP 官方搜索链执行，返回富信息卡片 + 服务端 token。

        `sites` 可以是站点 id（int）或域名（str）的混合；插件只做交互层，
        真正的搜索与站点有效性判断全部交给 MP（SearchChain.search_by_title）。
        这样插件不会再出现「自己判成搜不了、MP 实际能搜」的错位。
        """
        from app.chain.search.facade import SearchChain

        site_ids = self.resolve_site_ids(sites)
        items: list[dict] = []
        raw_by_key: dict[str, Any] = {}
        errors: list[dict] = []
        if not site_ids:
            errors.append({"domain": ",".join(str(s) for s in (sites or [])),
                           "message": "没有匹配到 MP 站点"})
            return {"token": self.cache.put(raw_by_key), "items": items, "errors": errors}

        chain = SearchChain()
        contexts: list = []
        try:
            # 同步门面：与 MP 自己搜索页走同一套逻辑（按站点 id，最权威）。
            # 外面必须再包一层硬超时，否则站点连接挂起时这个后台线程会静默挂死。
            contexts = self._run_with_timeout(
                lambda: chain.search_by_title(
                    title=keyword or "", sites=site_ids, cache_local=True),
                self._search_timeout, "MP 同步搜索") or []
        except Exception as exc:  # noqa: BLE001 - 事件循环冲突时退回异步门面
            self._log("debug", f"同步搜索失败，改用异步门面：{type(exc).__name__}: {exc}")
            try:
                contexts = self._run_async(
                    lambda: chain.async_search_by_title(
                        title=keyword or "", sites=site_ids, cache_local=True),
                    timeout=self._search_timeout,
                ) or []
            except Exception as exc2:  # noqa: BLE001
                errors.append({"domain": ",".join(map(str, site_ids)),
                               "message": f"{type(exc2).__name__}: {exc2}"[:160]})
                contexts = []

        # 站点 ID → MP 站点表配置名：用户要求站点名与 MP 里添加的名字完全对齐，
        # 直接调取站点表 name（info.site_name 可能返回站点内部名或为空）。
        mp_site_names: dict[int, str] = {}
        try:
            mp_site_names = {
                int(s.get("sid")): str(s.get("name") or "")
                for s in self.list_sites() if s.get("sid")
            }
        except Exception as exc:  # noqa: BLE001 - 站点表不可用时回退站点结果自带名
            self._log("debug", f"读取 MP 站点名失败，回退站点结果自带名：{type(exc).__name__}: {exc}")

        for ctx in contexts:
            info = getattr(ctx, "torrent_info", None)
            if info is None and isinstance(ctx, dict):
                info = ctx.get("torrent_info")
            if info is None:
                continue
            raw = _torrent_to_raw(info)
            site_name = ""
            site_id = getattr(info, "site", None)
            if site_id is not None:
                try:
                    site_name = mp_site_names.get(int(site_id), "")
                except (TypeError, ValueError):
                    site_name = ""
            if not site_name:
                site_name = str(getattr(info, "site_name", "") or "")
            # 站点名来自 MP 站点表（权威），与 MP 添加的名字对齐；domain 只用作去重 key
            card = enrich_item(site_name or "", site_name, raw)
            key = card["key"]
            if key in raw_by_key:
                continue
            raw_by_key[key] = info
            items.append(card)
            if len(items) >= limit:
                break
        token = self.cache.put(raw_by_key)
        return {"token": token, "items": items, "errors": errors}

    # ------------------------------------------------------- 站点直搜（找资源用）
    @staticmethod
    def _browse_page(chain, domain: str, keyword: str, page: int):
        """不同 MP 版本的 browse 签名略有差异，按最常见的一种先试。"""
        try:
            return chain.browse(domain=domain, keyword=keyword or None, page=page)
        except TypeError:
            return chain.browse(domain=domain, keyword=keyword or None)

    def browse(self, sites, keyword: str, limit: int = 500) -> dict:
        """按关键词直搜站点，与 MP「浏览」弹窗同一条链（TorrentsChain.browse）。

        SearchChain.search_by_title 要先认 TMDB 作品、再按作品信息与规则过滤，
        站点里明明有的资源常被识别/促销/规则层筛掉；找资源页要「条数全」，
        所以额外按关键词翻站点页面。返回的卡片与 search() 同格式，raw 由调用方
        并进同一个 token 的缓存，下载时照常走 DownloadChain.download_torrent。
        """
        items: list[dict] = []
        raw_by_key: dict[str, Any] = {}
        errors: list[dict] = []
        try:
            from app.chain.torrents import TorrentsChain
        except Exception as exc:  # noqa: BLE001 - 老版本 MP 没有这条链，如实报出来
            errors.append({"domain": ",".join(str(s) for s in (sites or [])),
                           "message": f"站点浏览链不可用：{type(exc).__name__}: {exc}"[:160]})
            return {"items": items, "raw": raw_by_key, "errors": errors}

        by_sid: dict[int, dict] = {}
        try:
            by_sid = {int(s.get("sid")): s for s in self.list_sites() if s.get("sid")}
        except Exception:
            pass
        # browse 要的是 MP 索引器认得的域名；站点 id 是权威入口，先统一成 id
        domains: list[tuple[str, str]] = []
        for sid in self.resolve_site_ids(sites):
            cfg = by_sid.get(sid) or {}
            dom = self.resolve_domain(str(cfg.get("domain") or ""))
            if dom:
                # domain 用站点表 name，与 search() 保持一致，key 才能对齐去重
                domains.append((dom, str(cfg.get("name") or dom)))
        if not domains:
            errors.append({"domain": ",".join(str(s) for s in (sites or [])),
                           "message": "没有匹配到 MP 站点"})
            return {"items": items, "raw": raw_by_key, "errors": errors}

        chain = TorrentsChain()
        # 翻页上限和总时限跟 limit 走：默认 500 条要翻二十多页。以前固定 10 页 /
        # 90 秒，多版本剧集（1080p / 4K HDR / 4K DV 各一条）几百条就把更早的集挤到
        # 上限之外——实测《古乐风华录》只翻到第 12 集以后，站内明明有第 1~11 集
        # 的 1080p 却永远进不了候选、一直「还没更新」。
        try:
            want = max(1, int(limit))
        except (TypeError, ValueError):
            want = 500
        max_pages = max(10, min(80, want // 10 + 5))
        deadline = time.monotonic() + max(90.0, min(240.0, want * 0.3))
        for dom, name in domains:
            for page in range(max_pages):
                if len(items) >= limit or time.monotonic() > deadline:
                    break
                try:
                    infos = self._run_with_timeout(
                        lambda p=page: self._browse_page(chain, dom, keyword, p),
                        25.0, "站点浏览") or []
                except Exception as exc:  # noqa: BLE001 - 单个站点挂了不影响其它站点
                    errors.append({"domain": dom, "message": f"{type(exc).__name__}: {exc}"[:160]})
                    break
                if not infos:
                    break
                fresh = 0
                for info in infos:
                    # 部分 MP 版本把种子包在 Context 里，解出 torrent_info 再转卡片
                    info = getattr(info, "torrent_info", info)
                    card = enrich_item(name, name, _torrent_to_raw(info))
                    key = card["key"]
                    if key in raw_by_key:
                        continue
                    raw_by_key[key] = info
                    items.append(card)
                    fresh += 1
                    if len(items) >= limit:
                        break
                if not fresh:
                    break  # 整页都是重复的，别一直翻
            if len(items) >= limit or time.monotonic() > deadline:
                break
        return {"items": items, "raw": raw_by_key, "errors": errors}

    # ---------------------------------------------------------------- 提交
    @staticmethod
    def _system_tag() -> str:
        """MP 的系统种子标签（默认 MOVIEPILOT）。

        MP 的「下载」页面只列出带这个标签的种子（list_torrents 的 include_all_tags
        默认 False 会按 TORRENT_TAG 过滤）。插件直连下载器时必须自己补上，
        否则 qB 里明明在下载，MP 页面却看不到。
        """
        try:
            from app.runtime.settings import get_runtime_setting

            value = get_runtime_setting("TORRENT_TAG")
            if value:
                return str(value)
        except Exception:
            pass
        try:
            from app.core.config import settings

            return str(getattr(settings, "TORRENT_TAG", "") or "")
        except Exception:
            return ""

    @staticmethod
    def _mp_download_root(download_dir: str) -> str:
        """下载器侧保存目录 → MP 目录监控使用的绝对路径。

        目录监控式整理时，MP 拿 fileitem.path（MP 容器里的绝对路径）去
        ``DownloadHistory.path`` / ``DownloadFiles.fullpath`` 做**精确相等**
        回查（见 app/chain/transfer/records.py::_resolve_download_history）。
        下载器侧给的保存目录常常只是「观影」这种相对名，直接写进下载历史
        两边对不上，整理链拿不到订阅的 TMDB 身份，只能按文件名猜——
        《天赋》的 ``Gift 2026 S01E04`` 就是这么被认成《礼物 (2026)》的。
        """
        p = str(download_dir or "").strip().rstrip("/")
        if not p:
            # 订阅没配保存目录：退回第一个「目录监控」根目录当默认下载根，
            # 否则 _bind_download_history 会写出无前缀的纯目录名，整理时
            # Path(纯目录名).exists() 永远 False，触发入库报「源目录不存在」。
            first = MPBridge._first_monitor_root()
            if first:
                logger.info(f"[PtSubscriber] 订阅未配保存目录，下载根回退到监控目录：{first}")
            return first
        tail = p.rsplit("/", 1)[-1]
        try:
            import json

            from app.db import models as M

            from .meta import _db

            with _db() as db:
                row = (db.query(M.SystemConfig)
                       .filter(M.SystemConfig.key == "Directories").first())
                dirs = _config_value(row.value, []) if row and row.value else []
        except Exception as exc:  # noqa: BLE001 - 取不到就保持原样，不影响下载
            logger.debug(f"[PtSubscriber] 读取监控目录失败：{type(exc).__name__}: {exc}")
            return ""
        if not isinstance(dirs, list):
            return ""
        for monitor_only in (True, False):
            for d in dirs:
                if not isinstance(d, dict):
                    continue
                path = str(d.get("download_path") or "").strip().rstrip("/")
                if not path.startswith("/"):
                    continue
                if monitor_only and str(d.get("monitor_type") or "") != "monitor":
                    continue
                if path.rsplit("/", 1)[-1] == tail or path.endswith("/" + p.lstrip("/")):
                    return path
        return ""

    @staticmethod
    def _first_monitor_root() -> str:
        """返回第一个「目录监控」根目录；取不到返回空。"""
        try:
            import json

            from app.db import models as M

            from .meta import _db

            with _db() as db:
                row = (db.query(M.SystemConfig)
                       .filter(M.SystemConfig.key == "Directories").first())
                dirs = _config_value(row.value, []) if row and row.value else []
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[PtSubscriber] 读取监控目录失败：{type(exc).__name__}: {exc}")
            return ""
        if not isinstance(dirs, list):
            return ""
        for d in dirs:
            if not isinstance(d, dict):
                continue
            path = str(d.get("download_path") or "").strip().rstrip("/")
            if path.startswith("/") and str(d.get("monitor_type") or "") == "monitor":
                return path
        return ""

    @staticmethod
    def _bind_download_history(*, info: Any, content: Any, download_dir: str,
                               downloader: str, download_hash: str,
                               media: dict | None,
                               episodes: list[int] | None) -> str:
        """给直连下载器提交的任务补一条 DownloadHistory。

        MP 原生订阅在 add_torrent 之前就把「哪部剧 / 哪一季哪一集 / TMDB ID」
        写进下载历史，整理链靠这条记录认媒体。插件以前直接 add_torrent，
        下载历史是空的，MP 只能拿种子文件名重新猜——《天赋》下的
        ``Gift 2026 S01E01`` 就被猜成了另一部《礼物 (2026)》，硬链进错目录。
        这里把订阅已经认准的 TMDB 身份补写回去，让整理按 ID 走。
        """
        if not media or not download_hash:
            # 没有 hash 就没法把「这次下载」和「哪部片」对上：整理阶段只能按种子名猜。
            # 用户实测猜成了《V星入侵》，所以这里必须留痕，下次看日志能直接定位。
            logger.warning(f"[PtSubscriber] 下载历史未绑定：缺少 {'TMDB 身份' if not media else '任务 hash'}"
                           f"（{getattr(info, 'title', '')[:60]}）")
            return ""
        try:
            tid = int(media.get("tmdb_id") or 0)
        except (TypeError, ValueError):
            tid = 0
        if not tid:
            return ""
        try:
            from app.application.history import DownloadFileWrite, DownloadHistoryWrite
            from app.application.torrent.download import TorrentHelper
            from app.chain.download import DownloadChain
        except Exception as exc:  # pragma: no cover - 老宿主没有这些模块
            logger.warning(f"[PtSubscriber] 下载历史绑定跳过（宿主 API 不可用）：{type(exc).__name__}: {exc}")
            return ""
        try:
            chain = DownloadChain()
            repo = getattr(chain, "download_history_repository", None)
            if repo is None:
                logger.warning("[PtSubscriber] 下载历史绑定跳过：宿主没有 download_history_repository")
                return ""
            existed = repo.get_by_hash(download_hash)
            if existed:
                # MP 自己写过就不重复补；但要把源目录交回去，整理自检要用它查整理记录
                return str(getattr(existed, "path", "") or "")
            folder_name, file_list = TorrentHelper().get_fileinfo_from_torrent_content(content)
        except Exception as exc:  # pragma: no cover - 绑定失败不能影响下载
            logger.warning(f"[PtSubscriber] 读取种子文件清单失败：{type(exc).__name__}: {exc}")
            return ""

        from pathlib import Path

        root = str(download_dir or "").strip()
        # 目录监控整理按绝对路径精确回查下载历史，这里换成 MP 侧监控根目录，
        # 否则写进去的相对路径对不上，整理时又会退回按文件名猜。
        mp_root = MPBridge._mp_download_root(root)
        if mp_root:
            root = mp_root
        base = Path(root) / folder_name if folder_name else Path(root)
        if not folder_name and file_list:
            path = Path(root) / file_list[0]
        else:
            path = base
        kind = str(media.get("kind") or "series")
        is_movie = kind == "movie"
        try:
            season = int(media.get("season") or 0)
        except (TypeError, ValueError):
            season = 0
        seasons = "" if is_movie else f"S{season or 1:02d}"
        eps = sorted({int(e) for e in (episodes or []) if str(e).strip()})
        episode_text = "" if is_movie or not eps else ",".join(f"E{e:02d}" for e in eps)
        title = str(media.get("meta_title") or media.get("name") or "").strip()
        year = str(media.get("year") or "")[:4]
        poster_path = str(media.get("poster_path") or "").strip()
        poster = f"https://image.tmdb.org/t/p/w500{poster_path}" if poster_path else ""
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        history = DownloadHistoryWrite(
            path=path.as_posix(),
            type="电影" if is_movie else "电视剧",
            title=title,
            year=year or None,
            media_source="themoviedb",
            media_id=str(tid),
            seasons=seasons or None,
            episodes=episode_text or None,
            image="",
            poster=poster or None,
            downloader=downloader or None,
            download_hash=download_hash,
            torrent_name=str(getattr(info, "title", "") or ""),
            torrent_description=str(getattr(info, "description", "") or "")[:500],
            torrent_site=str(getattr(info, "site_name", "") or ""),
            date=now,
            note={"source": "ptsubscriber"},
        )
        files = []
        for name in file_list or []:
            suffix = Path(str(name)).suffix.lower()
            if suffix not in (".mp4", ".mkv", ".avi", ".mov", ".rmvb", ".ts", ".m4v", ".flv", ".webm"):
                continue
            files.append(DownloadFileWrite(
                downloader=downloader or None,
                download_hash=download_hash,
                fullpath=(base / str(name)).as_posix(),
                savepath=base.as_posix(),
                filepath=str(name),
                torrentname=str(getattr(info, "title", "") or ""),
            ))
        try:
            repo.add(history, tuple(files))
            logger.info(f"[PtSubscriber] 下载历史已绑定 TMDB：{title or tid} / {seasons} {episode_text} / {download_hash[:12]}")
            return path.as_posix()
        except Exception as exc:  # pragma: no cover
            logger.warning(f"[PtSubscriber] 补写下载历史失败：{type(exc).__name__}: {exc}")
            return ""

    @staticmethod
    def _build_kwargs(inst: Any, *, content: Any, download_dir: str,
                      tag: str, category: str, cookie: str | None,
                      is_qb: bool) -> dict[str, Any]:
        """按下载器 add_torrent 的真实签名拼参数。

        qB=tag/category、Transmission=labels、rTorrent=tags，用签名探测避免 TypeError。
        """
        import inspect

        try:
            params = inspect.signature(inst.add_torrent).parameters
        except (TypeError, ValueError):
            params = {}
        has_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())

        kwargs: dict[str, Any] = {"content": content}
        for name in ("download_dir", "save_path", "path"):
            if name in params:
                kwargs[name] = download_dir or None
                break

        # 指定了保存目录时必须关掉 qb 的「自动分类管理」（autoTMM）。
        # 开启时 qb 会无视传入的 save_path，按分类归到默认目录 —— 用户反馈
        # 「保存目录填了却没生效」就是卡在这里：种子全落到 downloads 根目录。
        if download_dir and is_qb and has_kwargs:
            kwargs["ignore_category_check"] = False
            category = ""  # 分类同样会覆盖 save_path，明确指定目录时以目录为准

        if cookie and "cookie" in params:
            kwargs["cookie"] = cookie

        if tag:
            for name in ("tag", "tags", "labels"):
                if name in params:
                    kwargs[name] = tag if name == "tag" else [tag]
                    break
            else:
                if has_kwargs and is_qb:
                    kwargs["tag"] = tag

        if category:
            if "category" in params:
                kwargs["category"] = category
            elif "tags" in params:
                kwargs["tags"] = [category]
            elif has_kwargs and is_qb:
                kwargs["category"] = category
        return kwargs

    def _resolve_save_path(self, inst: Any, save_path: str) -> str:
        """把用户填的保存目录规范成 qb 能用的绝对路径。

        用户经常只填一个目录名（比如「观影」），期望在下载器默认目录下建这个
        子文件夹。但 qb 只认绝对路径，收到「观影」就直接忽略、退回默认目录 ——
        这正是「填了保存目录却没生效」的根源。这里把相对名拼到默认目录后面。
        """
        p = (save_path or "").strip()
        if not p:
            return ""
        if p.startswith("/"):
            return p  # 已经是绝对路径，原样用
        base = ""
        try:
            qbc = getattr(inst, "qbc", None)
            if qbc is not None:
                prefs = qbc.app.preferences() or {}
                base = str(prefs.get("save_path") or "")
        except Exception:  # noqa: BLE001 - 取不到就退回原值，不影响添加
            base = ""
        if not base:
            try:
                base = str(inst.get_default_save_path() or "")
            except Exception:  # noqa: BLE001
                base = ""
        if not base:
            return p  # 实在拿不到默认目录，原样传，交给下载器兜底
        return base.rstrip("/") + "/" + p.strip("/")

    def submit(self, token: str, keys: list[str], downloader: str,
               category: str, save_path: str,
               media: dict | None = None,
               episodes_by_key: dict[str, list[int]] | None = None) -> dict:
        from app.chain.download import DownloadChain
        from app.sdk.services import DownloaderHelper

        helper = DownloaderHelper()
        configs = helper.get_configs() or {}
        if not downloader:
            downloader = next((n for n, c in configs.items()
                               if bool(getattr(c, "default", False))), "")
        if not downloader and configs:
            downloader = next(iter(configs))
        service = helper.get_service(name=downloader)
        if not service or not getattr(service, "instance", None):
            return {"ok": False, "message": f"下载器「{downloader}」不可用，请检查 MP 下载器配置"}
        inst = service.instance
        is_qb = str(getattr(service, "type", "") or "").lower() == "qbittorrent"
        system_tag = self._system_tag()
        save_path = self._resolve_save_path(inst, save_path)

        results: list[dict] = []
        for key in keys:
            info = self.cache.get(token, key)
            if info is None:
                results.append({"key": key, "ok": False, "message": "结果已过期，请重新搜索"})
                continue
            try:
                content, _, _ = DownloadChain().download_torrent(info)
                if not content:
                    results.append({"key": key, "ok": False, "message": "种子内容下载失败"})
                    continue
                kwargs = self._build_kwargs(
                    inst, content=content, download_dir=save_path,
                    tag=system_tag, category=category,
                    cookie=getattr(info, "site_cookie", None), is_qb=is_qb,
                )
                result = inst.add_torrent(**kwargs)
                if isinstance(result, tuple):
                    ok = bool(result[0])
                    hashes = result[1] if len(result) > 1 else []
                else:
                    ok, hashes = bool(result), []
                torrent_hash = (hashes[0] if isinstance(hashes, (list, tuple)) and hashes else "")
                if ok and not torrent_hash:
                    # qB 旧版只回一句 "Ok."、部分下载器也不回任务 ID：这时以前 hash 是空的，
                    # 下载历史就写不进去，整理只能拿种子名重新猜——《空枪》的
                    # `[空枪].V.2026...` 被猜成美剧《V星入侵》又找不到集数，入库直接失败。
                    # 种子里本来就带 info hash，自己算一遍，别指望下载器的返回值。
                    try:
                        from app.application.torrent.download import TorrentHelper

                        torrent_hash = str(TorrentHelper.get_torrent_hash(content) or "")
                    except Exception as exc:  # noqa: BLE001 - 算不出来只是少了绑定
                        logger.warning(f"[PtSubscriber] 计算种子 hash 失败：{type(exc).__name__}: {exc}")
                    if not torrent_hash:
                        logger.warning("[PtSubscriber] 下载器没有返回任务 hash，种子里也没解析出来："
                                       "这条下载的整理只能按文件名猜，可能认错片")
                item_path = ""
                if ok:
                    item_path = self._bind_download_history(
                        info=info, content=content, download_dir=save_path,
                        downloader=downloader, download_hash=str(torrent_hash),
                        media=media,
                        episodes=(episodes_by_key or {}).get(key) if episodes_by_key else None,
                    ) or ""
                results.append({
                    "key": key, "ok": ok,
                    "hash": torrent_hash,
                    # 源目录带回去写进台账：整理自检靠它找整理记录（认错片时要按它重整）
                    "path": item_path,
                    "message": "已提交下载器" if ok else "下载器拒绝添加",
                })
            except Exception as exc:
                results.append({"key": key, "ok": False,
                                "message": f"{type(exc).__name__}: {str(exc)[:120]}"})
        return {"ok": any(r["ok"] for r in results), "downloader": downloader,
                "tag": system_tag, "results": results}


def _torrent_to_raw(info: Any) -> dict:
    """TorrentInfo → 非敏感字段字典。enclosure/ Cookie 永不进入前端。"""
    def attr(name: str, default: Any = None) -> Any:
        return getattr(info, name, default)

    labels = attr("labels") or []
    if isinstance(labels, str):
        labels = [labels]
    size = attr("size") or 0
    try:
        size_gb = round(float(size) / 1024 ** 3, 3)
    except (TypeError, ValueError):
        size_gb = None
    return {
        "title": attr("title") or "",
        "description": attr("description") or "",
        "page_url": attr("page_url") or "",
        "size_gb": size_gb,
        "seeders": attr("seeders"),
        "peers": attr("peers"),
        "grabs": attr("grabs"),
        "pubdate": attr("pubdate") or "",
        "category": attr("category") or "",
        "volume_factor": attr("volume_factor") or "",
        "labels": [str(x) for x in labels],
        "downloadvolumefactor": attr("downloadvolumefactor"),
        "hit_and_run": attr("hit_and_run"),
    }
