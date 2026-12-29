"""整理结果自检与自动重整理。

用户实测两件事：
1. 《空枪》下载完，MP 拿种子名 ``[空枪].V.2026...`` 去重认，把「V」当成美剧
   《V星入侵》，整理记录标失败——只能自己去「整理记录」里点「重新生成计划」；
2. 更隐蔽的一种：直接硬链成另一部片，整理记录是「成功」的，卡片却永远停在
   「下载中」，MP 自己的失败重试也不会碰它。

MP 的自动重试只认「失败」，认错片的记录它当成功。这里补上：用**订阅自己的
TMDB 身份**重新整理一次，不再让 MP 按文件名猜。次数和间隔由插件控制，
避免认错一次就无限重试。
"""

from __future__ import annotations

import logging

logger = logging.getLogger("PtSubscriber")

# 同一条下载最多自动重整几次：第一次多半就能成（身份是我们给的），
# 留 3 次是给「文件还在拷」「下载器刚删种」这类瞬时问题。
MAX_FIX_TRIES = 3


def _norm(value) -> str:
    return str(value or "").strip()


# 从路径/种子名里提取 MP 硬链刮削内嵌的 TMDB 编号，如：
#   .../哆啦A梦：新·大雄的海底鬼岩城 (2026) [tmdbid=1542261]/xxx.mkv
#   .../xxx [tmdb_id=1542261]/xxx.mkv
_TMDBID_PATH_RE = __import__("re").compile(
    r"\[\s*tmdb_?id\s*[=:]\s*(\d+)\s*\]", __import__("re").IGNORECASE)


def _tmdbid_from_path(path: str) -> int:
    """从路径字符串提取内嵌的 ``[tmdbid=NNN]`` / ``[tmdb_id: NNN]``，取不到返回 0。

    MP 硬链刮削识别成功后会把这些信息写进下载目录名（实机：
    ``哆啦A梦：新·大雄的海底鬼岩城 (2026) [tmdbid=1542261]``）。用户手动入库时
    台账 tmdb_id 可能还是 0（自动识别没刮出）、下载历史 media_id 也未必回写，
    这时用路径里已经内嵌的编号兜底补上，就能按正确身份整理。
    """
    p = _norm(path)
    if not p:
        return 0
    m = _TMDBID_PATH_RE.search(p)
    if not m:
        return 0
    try:
        return int(m.group(1))
    except (TypeError, ValueError):
        return 0


def _db():
    """借 MP 的会话（复用 meta 的连接管理，避免巡检把连接池吃干）。"""
    from .meta import _db as ctx

    return ctx()


def _json_config_value(value, default=None):
    """把 ``SystemConfig.value`` 安全解析成 Python 对象。

    MP 的 ``SystemConfig.value`` 是 **JSONB 列**，SQLAlchemy 取出时已是解析好的
    ``list`` / ``dict``，此时 ``json.loads()`` 会抛 ``TypeError``。这里兼容两种：
    - 已是 ``list`` / ``dict`` → 直接用；
    - 是 ``str``（旧库 / 直连 SQLite 场景）→ ``json.loads``；
    - 其余 → 返回 ``default``。
    """
    import json

    if isinstance(value, (list, dict)):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, TypeError):
            return default
    return default


# 递归找真实路径时的目录深度上限：下载目录一般就 2~3 层（complete/种子名/文件），
# 太深要么不是我们要的、要么是媒体库，别把整理链拖进媒体库死循环。
_MAX_SRC_DEPTH = 4


def _monitor_roots() -> list[str]:
    """MP 目录监控配置里登记的下载根目录（容器内绝对路径）。

    读 ``SystemConfig`` 的 ``Directories``（MP 设置→目录同步里的条目），
    取 ``download_path`` 且 ``monitor_type=monitor`` 的那些，按前缀长度降序，
    长路径优先（``/downloads/complete`` 要在 ``/downloads`` 之前匹配）。
    """
    try:
        import json

        from app.db import models as M

        with _db() as db:
            row = (db.query(M.SystemConfig)
                   .filter(M.SystemConfig.key == "Directories").first())
            dirs = _json_config_value(row.value, []) if row and row.value else []
    except Exception as exc:  # noqa: BLE001 - 取不到就返回空，调用方照常走原路径
        logger.debug(f"[PtSubscriber] 读取监控目录失败：{type(exc).__name__}: {exc}")
        return []
    if not isinstance(dirs, list):
        return []
    roots: list[str] = []
    for d in dirs:
        if not isinstance(d, dict):
            continue
        path = str(d.get("download_path") or "").strip().rstrip("/")
        if not path.startswith("/") or not path:
            continue
        if str(d.get("monitor_type") or "") == "monitor" and path not in roots:
            roots.append(path)
    roots.sort(key=len, reverse=True)
    return roots


def _downloader_mappings() -> dict:
    """读下载器配置的 ``path_mapping``，返回 ``{下载器名: [(mp_path, dl_path), ...]}``。

    MP 的下载器配置（``SystemConfig`` 的 ``Downloaders``）每台可配 ``path_mapping``：
    ``[[storage_path, download_path], ...]``，``storage_path`` 是 MP 容器内可访问的
    路径，``download_path`` 是下载器侧的路径。插件从下载器读到任务的 ``save_path``
    是**下载器侧**视角（如 ``/vol6/1000/6p4T/media/downloads/观影`` 或远程
    ``/volume1/qb-gy/...``），MP 容器未必有对应挂载；用 ``path_mapping`` 把下载器
    侧路径反向映射成 MP 侧路径（``download_path`` → ``storage_path`` 前缀替换），
    才能拿到 MP 进程真正能 ``exists()`` 的路径。
    """
    try:
        import json

        from app.db import models as M

        with _db() as db:
            row = (db.query(M.SystemConfig)
                   .filter(M.SystemConfig.key == "Downloaders").first())
            confs = _json_config_value(row.value, []) if row and row.value else []
    except Exception as exc:  # noqa: BLE001 - 取不到就不做映射
        logger.debug(f"[PtSubscriber] 读取下载器配置失败：{type(exc).__name__}: {exc}")
        return {}
    if not isinstance(confs, list):
        return {}
    out: dict = {}
    for c in confs:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        if not name:
            continue
        mapping = c.get("path_mapping") or []
        pairs: list[tuple[str, str]] = []
        if isinstance(mapping, list):
            for item in mapping:
                if not isinstance(item, (list, tuple)) or len(item) < 2:
                    continue
                mp = str(item[0] or "").strip()
                dl = str(item[1] or "").strip()
                if mp and dl:
                    pairs.append((mp, dl))
        if pairs:
            out[name] = pairs
    return out


def _replace_path_prefix(path: str, source: str, target: str) -> str:
    """按**完整路径段**替换前缀，避免 ``/media`` 误匹配 ``/media2`` 这类相邻目录。

    复刻 MP 宿主 ``_DownloaderBase.__replace_path_prefix``（app/modules/__init__.py）：
    路径等于 source 直接返回 target；以 ``source/`` 开头则替换前缀、拼接剩余段。
    返回空串表示不匹配。
    """
    from pathlib import Path

    if not source or not source.strip() or not target or not target.strip():
        return ""
    path_text = Path(path).as_posix()
    source_path = Path(source.strip()).as_posix()
    target_path = Path(target.strip()).as_posix()
    if path_text == source_path:
        return target_path
    source_prefix = f"{source_path.rstrip('/')}/"
    if path_text.startswith(source_prefix):
        suffix = path_text[len(source_prefix):]
        return (Path(target_path) / suffix).as_posix()
    return ""


def _map_downloader_path(src: str, downloader: str) -> str:
    """把下载器侧 ``save_path`` 用 ``path_mapping`` 映射成 MP 侧可访问路径。

    与 MP 宿主 ``normalize_return_path`` 同一套语义：``path_mapping`` 每项
    ``(storage_path, download_path)``，把 ``src`` 的 ``download_path`` 前缀替换成
    ``storage_path``。下载器侧路径是**绝对路径**（``/`` 开头）才映射；相对路径
    （如 ``观影/xxx``）MP 的下载历史本来就存这种，交给调用方目录名匹配兜底。
    映射不到返回原值（调用方继续走监控根目录名匹配兜底）。
    """
    src = str(src or "").strip()
    if not src or not src.startswith("/") or not downloader:
        return src
    mappings = _downloader_mappings()
    pairs = mappings.get(str(downloader).strip()) or []
    # 最长 download_path 优先：/downloads/complete 要在 /downloads 之前匹配
    pairs = sorted(pairs, key=lambda p: len(str(p[1])), reverse=True)
    for mp_path, dl_path in pairs:
        mapped = _replace_path_prefix(src, dl_path, mp_path)
        if mapped:
            return mapped
    return src


def _match_root_by_last_seg(src: str, roots: list[str]) -> str:
    """src 的最后一个目录名段匹配到某个监控根（或其祖先）的目录名 → 返回该祖先路径。

    下载器返回的 ``save_path`` 前缀可能和 MP 监控根前缀**不同**（qB 容器 / NAS
    宿主机视角 vs MP 容器视角），但末尾的「分类目录」段一致、且指向**同一物理
    目录**。例如 qB 返回 ``/volume1/qb-gy/media/downloads/complete/观影``，MP 监控
    根是 ``/media/complete/观影`` —— 最后一段都是「观影」，其实是同一个目录的
    两种挂载路径。这时按目录名匹配到监控根本身（或其祖先），直接返回真实存在的
    MP 路径，解决「源目录不存在」的误报。

    只处理绝对路径（``src`` 以 ``/`` 开头）；相对路径（如 ``观影/仙逆``）交给
    调用方的目录名匹配逻辑，这里不动。最长（最深）匹配优先——能定位到监控根就
    不返回它的父级。
    """
    src = str(src or "").strip()
    if not src.startswith("/"):
        return ""
    src_parts = [p for p in src.rstrip("/").split("/") if p]
    if not src_parts:
        return ""
    last = src_parts[-1]
    best_parts: list[str] = []
    for root in roots or []:
        root = str(root or "").strip().rstrip("/")
        if not root or not root.startswith("/"):
            continue
        root_parts = [p for p in root.split("/") if p]
        if not root_parts:
            continue
        # 枚举 root 及其所有祖先（从最深到最浅），目录名（最后一段）相同就候选
        for n in range(len(root_parts), 0, -1):
            anc_parts = root_parts[:n]
            if anc_parts[-1] == last and len(anc_parts) > len(best_parts):
                best_parts = anc_parts
    return "/" + "/".join(best_parts) if best_parts else ""


def _fs_find_real(src: str, roots: list[str], depth: int = 0) -> str:
    """在监控根目录下递归找真实存在的目录 / 文件。

    ``src`` 可能是：无前缀的纯目录名（下载器没给 save_path 时）、或前缀对不上的
    路径。策略：取 ``src`` 的最后一段（目录名）作为要匹配的名字，在每个监控根
    目录下找同名目录 / 同名文件；找不到再退一步用 ``src`` 的最后两段做「路径
    后缀包含」，覆盖「下载器把种子重命名了 / 目录监控挪了位置」的情况。

    v1.10.135：先在监控根本身（或其祖先）上按目录名匹配一次——覆盖「下载器
    save_path 前缀与 MP 监控根前缀不同、但末尾分类目录段一致」的常见挂载差异
    （qB ``.../complete/观影`` vs MP ``/media/complete/观影``），这类 src 在监控
    根下按子目录名找是找不到的（「观影」本身就是监控根，其下没有再套一层）。
    """
    from pathlib import Path

    src = str(src or "").strip().rstrip("/")
    if not src or depth > _MAX_SRC_DEPTH:
        return ""
    direct = Path(src)
    if direct.exists():
        return str(direct)
    name = src.rsplit("/", 1)[-1]
    if not name or name in ("/", "."):
        return ""
    # v1.10.135：下载器 save_path 最后一段 == 监控根（或其祖先）目录名 → 直接返回
    # 该 MP 路径（同一物理目录的另一种挂载视角），不必再进监控根里找子目录。
    if src.startswith("/"):
        root_match = _match_root_by_last_seg(src, roots)
        if root_match and Path(root_match).exists():
            return root_match
    for root in roots or []:
        base = Path(root)
        if not base.is_dir():
            continue
        # 精确同名（目录 / 文件都算）：complete/种子名 这种最常见
        try:
            for child in base.iterdir():
                if child.name == name and child.exists():
                    return str(child)
        except OSError:
            continue
        # 同名没命中：往下探一层（种子目录下可能还套了一层文件夹）
        try:
            for child in base.iterdir():
                if not child.is_dir():
                    continue
                try:
                    for sub in child.iterdir():
                        if sub.name == name and sub.exists():
                            return str(sub)
                except OSError:
                    continue
        except OSError:
            continue
        # 路径后缀包含（完整 src 作为后缀）：覆盖被挪走 / 前缀不同的情况
        try:
            for child in base.rglob(name):
                if child.exists():
                    return str(child)
        except OSError:
            continue
    # 监控根目录都没命中：用 src 的完整路径做「后缀包含」全局兜底已试过，放弃
    return ""


def resolve_real_src(src: str, downloader: str = "") -> str:
    """把可能「不存在」的源路径解析成真实存在的路径；解析不到返回原值。

    用户实测：下载完 2 分钟自动触发报「源目录不存在」。根因是台账 / 下载历史里
    存的 ``path`` 有时是没有前缀的相对目录名（下载器没配 save_path 时
    ``_bind_download_history`` 写出 ``Path("")/种子名`` 这种纯目录名），在 MP
    容器里 ``Path(纯目录名).exists()`` 永远为 False。这里兜底：按目录名去 MP 的
    监控根目录下真实找一遍，找到就返回绝对路径。

    v1.10.144：先按下载器 ``path_mapping`` 把**下载器侧** ``save_path``（如
    ``/vol6/1000/6p4T/media/downloads/观影/种子名`` 或远程 ``/volume1/qb-gy/...``）
    反向映射成 MP 容器内可访问路径（``/media6p4tT/downloads/观影/种子名``），
    再走监控根目录名兜底。覆盖「下载器返回宿主视角路径、MP 是另一套挂载」的
    常见情况；映射不到（远程无 path_mapping，如 ``gs`` 的 ``/volume1/qb-gy``）
    返回原值，由调用方给出明确提示。
    """
    from pathlib import Path

    src = str(src or "").strip()
    if not src:
        return ""
    if Path(src).exists():
        return src
    # v1.10.144：先做下载器 path_mapping 反向映射（下载器侧 → MP 侧）
    mapped = _map_downloader_path(src, downloader)
    if mapped and mapped != src and Path(mapped).exists():
        logger.info(f"[PtSubscriber] 源目录按下载器路径映射：{src!r} → {mapped!r}")
        return mapped
    found = _fs_find_real(mapped or src, _monitor_roots())
    if found:
        logger.info(f"[PtSubscriber] 源目录解析兜底：{src!r} → {found}")
    return found or src


def _pick_rows(db, model, *, download_hash: str, src: str, hint: str = "") -> list:
    """按 hash 优先、路径兜底，取最近的若干条整理记录。

    这台 MP 走「目录监控」整理，TransferHistory 里 download_hash 一律是 None，
    而 DownloadHistory.path 以前写的是下载器侧相对路径（「观影/Gift...」）。
    整理记录里的 src 却是 MP 容器里的绝对文件路径，所以：
    1) hash 查不到时必须按路径找；2) 路径要用「后缀包含」而不是相等；
    3) 同一个种子目录下有 E03/E04 多条记录，用 hit 的集数提示挑对应那条。
    """
    from sqlalchemy import or_

    rows: list = []
    if download_hash:
        rows = (db.query(model)
                .filter(model.download_hash == download_hash)
                .order_by(model.id.desc()).limit(20).all())
    if not rows and src:
        s = src.rstrip("/")
        rows = (db.query(model)
                .filter(or_(model.src == s,
                            model.src.like(f"%{s}/%"),
                            model.src.like(f"%{s}")))
                .order_by(model.id.desc()).limit(20).all())
    if hint and rows:
        key = hint.lower()
        matched = [r for r in rows
                   if key in str(getattr(r, "src", "") or "").lower()
                   or key in str(getattr(r, "title", "") or "").lower()]
        if matched:
            rows = matched
    return rows


def _norm_name_key(text) -> str:
    """目录 / 种子名归一化：只留字母数字与汉字（忽略大小写、空格、标点）。"""
    import re as _re

    return _re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(text or "").lower())


def _pick_rows_by_name(db, model, *, names: list, since: str = "",
                       hint: str = "") -> list:
    """hash / 路径都对不上时按种子名匹配整理记录（v1.10.157）。

    实机：记录里 ``download_hash`` 为 NULL、``DownloadHistory`` 里也没有这条
    （插件提交时 MP 没绑上 TMDB 身份），台账又没记路径——只剩种子名能对上整理
    记录 src/dest 的目录名。只查 ``since`` 之后的记录；候选至少 10 个字符才
    允许「包含」命中，避免「火影忍者」这类短名认错片。
    """
    cands: list[str] = []
    for raw in names or []:
        c = _norm_name_key(raw)
        if len(c) >= 6 and c not in cands:
            cands.append(c)
    if not cands:
        return []
    q = db.query(model)
    if since:
        try:
            q = q.filter(model.date >= since)
        except Exception:  # noqa: BLE001 - 时间列类型不一，过滤失败就不限时间
            pass
    rows = q.order_by(model.id.desc()).limit(400).all()
    out: list = []
    for r in rows:
        keys: list[str] = []
        for p in (_norm(getattr(r, "src", "")), _norm(getattr(r, "dest", ""))):
            if not p:
                continue
            parent = p.rsplit("/", 1)[0] if "/" in p else p
            folder = parent.rsplit("/", 1)[-1]
            k = _norm_name_key(folder)
            if k and k not in keys:
                keys.append(k)
        matched = False
        for c in cands:
            for k in keys:
                if (c == k or (len(c) >= 10 and c in k)
                        or (len(k) >= 10 and k in c)):
                    matched = True
                    break
            if matched:
                break
        if matched:
            out.append(r)
    if hint and out:
        key = hint.lower()
        matched_rows = [r for r in out
                        if key in str(getattr(r, "src", "") or "").lower()
                        or key in str(getattr(r, "title", "") or "").lower()]
        if matched_rows:
            out = matched_rows
    return out[:20]


def _judge(row, *, tmdb_id: int, kind: str, out: dict) -> str:
    """判断一条整理记录到底对不对，顺手把关键字段填进 ``out``。

    单独拆出来是为了能直接单测：真正的坑都在这里（认错片 / 类型不对），
    而不是在 SQL 上。
    """
    out.update(
        # 整理记录存在且不是失败 = MP 确实把这次下载整理进库了（身份对不对另说）。
        # 对账时用它判断「MP 已入库」，不依赖插件台账里可能缺失/写错的 TMDB 身份。
        succeeded=(getattr(row, "status", True) is not False),
        history_id=getattr(row, "id", None),
        # 调用方给的是下载目录（DownloadHistory.path），比记录里的单文件路径更适合
        # 重整剧集整包；记录里的只在调用方没给时兜底
        src=out.get("src") or _norm(getattr(row, "src", "")),
        dest=_norm(getattr(row, "dest", "")),
        media_id=_norm(getattr(row, "media_id", "")),
        media_source=_norm(getattr(row, "media_source", "")).lower(),
        type=_norm(getattr(row, "type", "")),
        title=_norm(getattr(row, "title", "")),
        errmsg=_norm(getattr(row, "errmsg", ""))[:160],
        has_fileitem=bool(getattr(row, "src_fileitem", None)),
        retry_count=int(getattr(row, "retry_count", 0) or 0),
    )
    if getattr(row, "status", True) is False:
        return "failed"
    # 类型都对不上（订阅电影、整理成电视剧）一定认错了
    got_movie = out["type"] == "电影"
    if out["type"] == "电影":
        out["kind"] = "movie"
    elif out["type"] in ("电视剧", "剧集", "TV", "tv", "series"):
        out["kind"] = "series"
    if out["type"] and got_movie != (kind == "movie"):
        return "wrong"
    # TMDB 编号不一致：MP 按文件名认成了别的片（《空枪》→《V星入侵》就是这种）。
    # 只比它们都记了 themoviedb 编号的情况，老记录没写 ID 的不硬判。
    if (tmdb_id and out["media_id"]
            and out["media_id"] != str(int(tmdb_id))
            and out["media_source"] in ("themoviedb", "tmdb")):
        return "wrong"
    return "ok"


def inspect(*, download_hash: str = "", path: str = "", tmdb_id: int = 0,
            kind: str = "series", since: str = "", hint: str = "",
            name: str = "", names=None) -> dict:
    """回读一条下载的整理结果。

    返回 ``state``：

    - ``none``     下载历史里查不到（不是插件写的、或还没下载完）
    - ``pending``  有下载记录但还没有整理记录（还没轮到整理）

    ``since`` 只给「老台账没有 hash / 源目录」的兜底用：按订阅的 TMDB 编号去
    DownloadHistory 找最近一条，找不到就当不知道——绝不按片名猜，猜错会把
    别的片按这部片的身份硬链进库。
    - ``ok``       整理成功且媒体身份与订阅一致
    - ``failed``   整理失败（MP 的 TransferHistory.status = False）
    - ``wrong``    整理「成功」但认成了别的片 / 别的类型（MP 不会自己回头）
    """
    out = {
        "state": "none", "history_id": None, "src": "", "dest": "",
        "media_id": "", "media_source": "", "type": "", "title": "",
        "errmsg": "", "has_fileitem": False, "retry_count": 0,
        "tmdb_id": tmdb_id, "kind": kind, "succeeded": False,
    }
    try:
        from app.db import models as M

        src = _norm(path)
        with _db() as db:
            dl = None
            if download_hash:
                dl = (db.query(M.DownloadHistory)
                      .filter(M.DownloadHistory.download_hash == download_hash)
                      .order_by(M.DownloadHistory.id.desc()).first())
            if dl is None and not src and tmdb_id:
                # 老台账（v1.10.51 之前）没有 hash：按订阅自己的 TMDB 编号反查，
                # 只认 ID 相同的那条，绝不按片名猜（猜错会把别的片按这部片的身份入库）
                q = (db.query(M.DownloadHistory)
                     .filter(M.DownloadHistory.media_id == str(int(tmdb_id)),
                             M.DownloadHistory.media_source.in_(["themoviedb", "tmdb"])))
                if since:
                    q = q.filter(M.DownloadHistory.date >= since)
                dl = q.order_by(M.DownloadHistory.id.desc()).first()
            if dl is not None:
                src = src or _norm(getattr(dl, "path", ""))
                # 订阅已被删掉时调用方给不出身份：下载历史里那条就是我们自己
                # 提交时写进去的 TMDB ID，拿它继续判「有没有认错片」
                if not tmdb_id:
                    try:
                        tmdb_id = int(_norm(getattr(dl, "media_id", "")))
                        out["tmdb_id"] = tmdb_id
                    except (TypeError, ValueError):
                        tmdb_id = 0
                dl_type = _norm(getattr(dl, "type", ""))
                if dl_type == "电影":
                    kind = out["kind"] = "movie"
                elif dl_type in ("电视剧", "剧集", "TV", "tv", "series"):
                    # 下载历史里的类型是 MP 自己认定的，比插件台账猜的 kind 准：
                    # 收资源搜电影时没认出类型会被默认记成 series，不校正就会把
                    # 「整理成功」误判成类型不一致（wrong），待入库永远不更新。
                    kind = out["kind"] = "series"
            # v1.10.140：下载历史 media_id 也没回写时，用路径里 MP 硬链刮削
            # 内嵌的 [tmdbid=NNN] 兜底补身份（实机：incomplete 目录名里已带
            # [tmdbid=1542261]，但台账/下载历史都还是 0，导致「手动入库也认不出」）
            # v1.10.141：候选路径扩大到下载历史 path——实机里带 tmdbid 的是
            # MP 刮削后的下载历史路径（英文种子名原始 save_path 里没有），
            # 只试 src/path 读不到，必须连 dl.path 一起试。
            if not tmdb_id:
                for cand in (getattr(dl, "path", "") if dl is not None else "",
                             src or path, path):
                    tid_from_path = _tmdbid_from_path(cand)
                    if tid_from_path:
                        tmdb_id = out["tmdb_id"] = tid_from_path
                        break
            rows = _pick_rows(db, M.TransferHistory,
                              download_hash=download_hash, src=src, hint=hint)
            if not rows:
                cand = list(names or [])
                if name:
                    cand.insert(0, name)
                if cand:
                    rows = _pick_rows_by_name(
                        db, M.TransferHistory, names=cand,
                        since=str(since or "")[:19], hint=hint)
            row = rows[0] if rows else None
            if row is None:
                out["state"] = "pending" if (dl is not None or src) else "none"
                out["src"] = src
                return out
            # 整理记录里的 src 是 MP 容器里的绝对文件路径；重整要用它的父目录，
            # 相对路径（下载器侧）在 MP 进程里根本不存在
            row_src = _norm(getattr(row, "src", ""))
            if row_src.startswith("/"):
                # 用字符串截父目录，不用 Path：Windows 上跑单测时 Path 会
                # 把 posix 路径改写成反斜杠，宿主里是 Linux 但校验要一致
                src = row_src.rsplit("/", 1)[0] or "/"
            out["src"] = src
            # v1.10.141：整理记录的目标路径（dest，MP 刮削后 rename 成
            # 「中文名 (年份) [tmdbid=NNN]」）才是带内嵌编号的最可靠来源，
            # src（下载器原始英文种子名路径）里没有。row 查到后再补一次。
            if not tmdb_id:
                tid_from_dest = _tmdbid_from_path(_norm(getattr(row, "dest", "")))
                if tid_from_dest:
                    tmdb_id = out["tmdb_id"] = tid_from_dest
    except Exception as exc:  # noqa: BLE001 - 读不到就当作不知道，不能影响订阅
        logger.debug(f"[PtSubscriber] 整理结果回读失败：{type(exc).__name__}: {exc}")
        return out

    out["state"] = _judge(row, tmdb_id=tmdb_id, kind=kind, out=out)
    return out


def _redo_by_history(history_id: int, *, tmdb_id: int, kind: str):
    """按整理记录重新整理，显式传订阅身份（MP 不再按名字猜）。"""
    from app.chain.transfer import TransferChain
    from app.schemas.types import MediaSource, MediaType

    mtype = MediaType.MOVIE if kind == "movie" else MediaType.TV
    chain = TransferChain()
    redo = getattr(chain, "_re_transfer", None)
    if redo is None:  # pragma: no cover - 老宿主只有公开接口
        return chain.redo_transfer_history(int(history_id))
    return redo(int(history_id), mtype=mtype,
                media_source=MediaSource.TMDB, media_id=str(int(tmdb_id)))


def _redo_by_item(src: str, *, tmdb_id: int, kind: str, season: int = 0,
                  download_hash: str = "", downloader: str = ""):
    """没有整理记录的材料（手工补的历史）：走手动整理，同样带显式身份。

    ``reorganize=True`` 会先把旧的整理结果清掉再重建，正好治「认错片已经硬链
    进错误目录」——不然正确那份和错误那份会同时躺在库里。
    """
    from pathlib import Path

    from app.chain.transfer import TransferChain
    from app.schemas.file import FileItem
    from app.schemas.types import MediaSource, MediaType

    path = Path(src)
    item = FileItem(
        storage="local", path=str(path),
        type="dir" if path.is_dir() else "file",
        name=path.name, basename=path.stem if path.is_file() else path.name,
    )
    kwargs = dict(
        fileitem=item,
        media_source=MediaSource.TMDB, media_id=str(int(tmdb_id)),
        mtype=MediaType.MOVIE if kind == "movie" else MediaType.TV,
        force=True, reorganize=True, background=True,
        downloader=downloader or None, download_hash=download_hash or None,
    )
    if kind != "movie" and season:
        kwargs["season"] = int(season)
    return TransferChain().manual_transfer(**kwargs)


def _unreachable_src_msg(src: str, downloader: str) -> str:
    """生成「源目录不存在」的明确提示。

    区分两种：有下载器名且该下载器无可用 ``path_mapping``（远程 / 未映射，
    MP 容器物理上访问不到，如 ``gs`` 的 ``/volume1/qb-gy/...``）时给出
    「远程下载器未映射」说明；否则保持原提示。
    """
    src = _norm(src)
    if not src or not downloader:
        return f"源目录不存在：{src}"
    try:
        mappings = _downloader_mappings()
        pairs = mappings.get(str(downloader).strip()) or []
        mapped = _map_downloader_path(src, str(downloader))
        # 有 path_mapping 但仍解析不到 = 路径与映射都不匹配；无映射 = 远程未配置
        if not pairs:
            hint = (f"；下载器「{downloader}」未配置路径映射（path_mapping），"
                    f"且 MP 容器无法访问该路径（远程下载器需先挂载存储或配置映射）")
        else:
            hint = (f"；下载器「{downloader}」的路径映射也未匹配到 MP 可访问路径"
                    f"（尝试映射为 {mapped or '（无）'}）")
    except Exception:  # noqa: BLE001 - 提示失败就退回原样
        hint = ""
    return f"源目录不存在：{src}{hint}"


def trigger_ingest(*, src: str, tmdb_id: int, kind: str = "series",
                   season: int = 0, download_hash: str = "",
                   downloader: str = "", reorganize: bool = False) -> tuple[bool, str]:
    """下载器已下完、目录监控还没扫到时，主动按订阅身份触发一次整理 / 刮削入库。

    优先走 MP 的 ``TransferChain.manual_transfer``（跟界面「手动整理」同一条链）：
    **显式带 TMDB 身份**（不再按种子名猜）、``force=True`` 跳过历史门禁（v1.10.123
    走自动入参 do_transfer 不带 force，老记录一撞门禁就被「已整理过」拦回），
    并带上文件项元信息 + 下载器 / hash 让 MP 找得到这条下载历史；老宿主没有
    manual_transfer 时退回 ``do_transfer``（同样带 force）。``reorganize=True``
    会先清掉旧的整理记录 / 旧目标再重建，兜底「成功但认错片」的老记录。
    """
    if not tmdb_id:
        return False, "订阅没有 TMDB 编号"
    src = _norm(src)
    if not src:
        return False, "没有可整理的源目录"
    from pathlib import Path

    # 台账 / 下载历史里存的可能是无前缀的纯目录名，先按监控根目录兜底解析成真实路径
    src = resolve_real_src(src, downloader)
    path = Path(src)
    if not path.exists():
        return False, _unreachable_src_msg(src, downloader)
    try:
        from app.chain.transfer import TransferChain
        from app.schemas.file import FileItem
        from app.schemas.types import MediaSource, MediaType

        item = FileItem(
            storage="local", path=str(path),
            type="dir" if path.is_dir() else "file",
            name=path.name, basename=path.stem if path.is_file() else path.name,
        )
        kwargs = dict(
            fileitem=item,
            media_source=MediaSource.TMDB, media_id=str(int(tmdb_id)),
            mtype=MediaType.MOVIE if kind == "movie" else MediaType.TV,
            force=True, reorganize=bool(reorganize), background=True,
            downloader=downloader or None, download_hash=download_hash or None,
        )
        if kind != "movie" and season:
            kwargs["season"] = int(season)
        chain = TransferChain()
        manual = getattr(chain, "manual_transfer", None)
        res = (manual(**kwargs) if callable(manual)
               else chain.do_transfer(**kwargs))
        if isinstance(res, tuple) and res:
            return bool(res[0]), str(res[1] if len(res) > 1 else "")
        return bool(res), ""
    except Exception as exc:  # noqa: BLE001 - 触发失败只记日志，下一轮再试（有次数上限）
        logger.warning(f"[PtSubscriber] 触发整理失败：{type(exc).__name__}: {exc}")
        return False, f"{type(exc).__name__}: {str(exc)[:120]}"


def reorganize(*, history_id: int | None, src: str = "", tmdb_id: int = 0,
               kind: str = "series", season: int = 0,
               download_hash: str = "", downloader: str = "",
               state: str = "", force_reorganize: bool = False) -> tuple[bool, str]:
    """按订阅身份重新整理一次。返回 ``(是否已发起, 说明)``。

    ``force_reorganize=True`` 时不管记录状态都走清旧记录重建（手动兜底用：
    记录是「成功」但台账一直没确认入库，也强制重来一次）。
    """
    if not tmdb_id:
        return False, "订阅没有 TMDB 编号"
    src = _norm(src)
    try:
        # 「认错片」的整理记录是成功（status=1），_re_transfer 会把任务交给
        # do_transfer(manual=True)，但整理链的历史门禁只放行失败记录，成功记录
        # 直接回「已整理过，如需重新处理请删除整理记录」——旧文件删了却没重新入库。
        # 所以 wrong 必须走下面 reorganize=True 的手动整理：先清旧记录/旧目标文件，
        # 再按订阅身份重建。
        if state != "wrong" and history_id and not force_reorganize:
            ok, msg = _redo_by_history(int(history_id), tmdb_id=tmdb_id, kind=kind)
            if ok:
                return True, msg or ""
            # 记录里的文件项坏了（手工补的历史、旧版本记录）就退回手动整理
            if not src:
                return False, msg or "整理记录无法重试"
            logger.info(f"[PtSubscriber] 按记录重整失败（{msg}），改走手动整理：{src}")
        if not src:
            return False, "没有可整理的源目录"
        from pathlib import Path

        # 同 trigger_ingest：先按监控根目录兜底解析真实路径，再校验存在性
        src = resolve_real_src(src, downloader)
        if not Path(src).exists():
            return False, _unreachable_src_msg(src, downloader)
        ok, msg = _redo_by_item(src, tmdb_id=tmdb_id, kind=kind, season=season,
                                download_hash=download_hash, downloader=downloader)
        return bool(ok), str(msg or "")
    except Exception as exc:  # noqa: BLE001 - 重整失败只记日志，下一轮再试
        logger.warning(f"[PtSubscriber] 自动重新整理失败：{type(exc).__name__}: {exc}")
        return False, f"{type(exc).__name__}: {str(exc)[:120]}"
