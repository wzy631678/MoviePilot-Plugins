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


def _db():
    """借 MP 的会话（复用 meta 的连接管理，避免巡检把连接池吃干）。"""
    from .meta import _db as ctx

    return ctx()


def _pick_latest(db, model, *, download_hash: str, src: str):
    """按 hash 优先、路径兜底，取最近一条记录。"""
    from sqlalchemy import or_

    rows = []
    if download_hash:
        rows = (db.query(model)
                .filter(model.download_hash == download_hash)
                .order_by(model.id.desc()).limit(5).all())
    if not rows and src:
        rows = (db.query(model)
                .filter(or_(model.src == src, model.src.like(src.rstrip("/") + "/%")))
                .order_by(model.id.desc()).limit(5).all())
    return rows[0] if rows else None


def _judge(row, *, tmdb_id: int, kind: str, out: dict) -> str:
    """判断一条整理记录到底对不对，顺手把关键字段填进 ``out``。

    单独拆出来是为了能直接单测：真正的坑都在这里（认错片 / 类型不对），
    而不是在 SQL 上。
    """
    out.update(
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
            kind: str = "series", since: str = "") -> dict:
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
            row = _pick_latest(db, M.TransferHistory,
                               download_hash=download_hash, src=src)
            if row is None:
                out["state"] = "pending" if (dl is not None or src) else "none"
                out["src"] = src
                return out
            out["src"] = src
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


def reorganize(*, history_id: int | None, src: str = "", tmdb_id: int = 0,
               kind: str = "series", season: int = 0,
               download_hash: str = "", downloader: str = "") -> tuple[bool, str]:
    """按订阅身份重新整理一次。返回 ``(是否已发起, 说明)``。"""
    if not tmdb_id:
        return False, "订阅没有 TMDB 编号"
    src = _norm(src)
    try:
        if history_id:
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

        if not Path(src).exists():
            return False, f"源目录不存在：{src}"
        ok, msg = _redo_by_item(src, tmdb_id=tmdb_id, kind=kind, season=season,
                                download_hash=download_hash, downloader=downloader)
        return bool(ok), str(msg or "")
    except Exception as exc:  # noqa: BLE001 - 重整失败只记日志，下一轮再试
        logger.warning(f"[PtSubscriber] 自动重新整理失败：{type(exc).__name__}: {exc}")
        return False, f"{type(exc).__name__}: {str(exc)[:120]}"
