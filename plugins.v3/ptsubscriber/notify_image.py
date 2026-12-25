"""让 QQ 通知里的图片真的能显示：改用 QQ 官方素材库引用。

背景（实测三次换域名都没解决）：
MP 的入库通知图片是 ``https://image.tmdb.org/t/p/w500/...``，QQ 官方机器人
的 Markdown 规范是「开放平台会下载转存公网图片资源」——图不是手机直接拉的，
而是 QQ 服务端去拉。TMDB 的 CDN 在 QQ 平台那侧下载不稳定，于是消息里只剩
一个破图方块。换 ``wsrv.nl`` 代理、换 ``media.themoviedb.org`` 都一样：
只要还是公网 URL，就还是走这套下载转存，破图照旧（本机 curl 两个域名都
206 可达，问题不在 NAS 网络）。

正解是 QQ 官方文档的「素材管理」：把图片上传到平台，拿 ``qqbot-media://``
引用直接写进 Markdown，发送时由平台转存，不依赖任何外部网络资源。
流程：下载原图 → /v2/media-images/prepare → PUT 预签名 URL →
/v2/media-images/complete → 得到引用。引用按原图 URL 缓存复用（单机器人上限
100 张，这里留 80，超出按最近使用时间删最旧的）。

实现仍是 monkeypatch ``QQBot._format_message_markdown``：
- 先按老逻辑把 image 换成可达域名（上传失败时的兜底）；
- 再对原方法产出的 Markdown 正文做图片 URL 替换；
- 开关状态挂在 QQBot 类上，插件模块重载不会套两层；
- 任何一步失败都保留原样，绝不影响 QQ 通知本身。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from typing import Any, Callable

try:  # 宿主日志；单测环境没有 app 包时降级
    from app.runtime.log import logger
except Exception:  # pragma: no cover - 取决于运行环境
    import logging

    logger = logging.getLogger("PtSubscriber")

DEFAULT_IMAGE_BASE = "https://media.themoviedb.org"
# 兼容旧名字：以前配置里叫 DEFAULT_PROXY，含义是图片域名前缀
DEFAULT_PROXY = DEFAULT_IMAGE_BASE

_ORIG_ATTR = "_ptsub_orig_format_md"
_HANDLER_ATTR = "_ptsub_image_proxy"

# 缓存落在 MP 的 /config 下（容器可写、重启不丢）；QQ 素材滑动 90 天过期，
# 每次被消息引用会自动顺延，缓存里的引用长期有效。
_CACHE_FILE = "/config/plugins/ptsubscriber_qq_media.json"
_CACHE_LIMIT = 80
_MARKDOWN_IMAGE_RE = re.compile(r"!\[[^\]]*\]\((https?://[^)\s]+)\)")
_lock = threading.Lock()
# 最近一次上传失败，供 api_probe 自检展示：破图时能一眼看出是补丁没装还是上传失败。
# 以前只放内存，进程一重启就丢，破图后再看永远空着；现在跟缓存放一起落盘，重启也能查。
_ERR_FILE = "/config/plugins/ptsubscriber_qq_media_err.json"
_last_error: dict[str, Any] = {}


def _load_error() -> dict:
    """读持久化的最近失败记录（文件不存在/损坏就当没有）。"""
    try:
        from pathlib import Path

        path = Path(_ERR_FILE)
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[PtSubscriber] QQ 素材失败记录读取失败：{type(exc).__name__}: {exc}")
        return {}


def _save_error(err: dict) -> None:
    """持久化最近失败记录；写失败不影响主流程。"""
    try:
        from pathlib import Path

        path = Path(_ERR_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(err, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[PtSubscriber] QQ 素材失败记录写入失败：{type(exc).__name__}: {exc}")


def _note_error(url: str, message: str) -> None:
    """记录一次上传失败：更新内存 + 落盘（带时间戳，破图后也能定位）。"""
    err = {"at": time.time(), "url": str(url or ""), "message": str(message or "")}
    _last_error.update(err)
    _save_error(err)


def last_error() -> str:
    msg = str(_last_error.get("message") or "")
    return f"{msg}（{str(_last_error.get('url') or '')[:70]}）" if msg else ""


def status() -> dict:
    """QQ 图片链路自检：补丁是否装上、缓存多少、最近失败原因。"""
    try:
        from app.modules.qqbot.qqbot import QQBot

        has_method = callable(getattr(QQBot, "_format_message_markdown", None))
        patched = getattr(QQBot, _ORIG_ATTR, None) is not None
    except Exception as exc:  # noqa: BLE001
        has_method, patched = False, False
        _last_error.setdefault("message", f"QQBot 模块不可用：{type(exc).__name__}")
        _save_error(_last_error)
    if not _last_error:
        _last_error.update(_load_error())
    return {"patched": patched, "has_method": has_method,
            "cache": len(_load_cache()), "last_error": last_error()}


def proxy_tmdb_image(url: str, image_base: str = DEFAULT_IMAGE_BASE) -> str:
    """把 TMDB 图床地址换成另一个可达域名；非 TMDB 图原样返回。

    ``image_base`` 既可以是干净域名（``https://media.themoviedb.org``），
    也可以是旧式代理前缀（``https://wsrv.nl/?url=image.tmdb.org``）。
    """
    text = str(url or "").strip()
    low = text.lower()
    marker = "image.tmdb.org/t/p/"
    pos = low.find(marker)
    if pos < 0:
        return text
    base = str(image_base or DEFAULT_IMAGE_BASE).rstrip("/")
    if low.startswith(base.lower()):
        return text
    tail = text[pos + len("image.tmdb.org"):]
    return f"{base}{tail}"


# ------------------------------------------------------------------ 引用缓存
def _load_cache() -> dict:
    try:
        from pathlib import Path

        path = Path(_CACHE_FILE)
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[PtSubscriber] QQ 素材缓存读取失败：{type(exc).__name__}: {exc}")
        return {}


def _save_cache(cache: dict) -> None:
    try:
        from pathlib import Path

        path = Path(_CACHE_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[PtSubscriber] QQ 素材缓存写入失败：{type(exc).__name__}: {exc}")


# ------------------------------------------------------------------ QQ API 小工具
def _qq_credentials() -> tuple[str, str]:
    """从 MP 的通知配置里取机器人 AppID / Secret（不写死在代码里）。"""
    try:
        import sqlite3

        db = sqlite3.connect("/config/user.db")
        try:
            row = db.execute(
                "select value from systemconfig where key='Notifications'"
            ).fetchone()
        finally:
            db.close()
        for item in json.loads(row[0] if row and row[0] else "[]"):
            if not isinstance(item, dict):
                continue
            if str(item.get("type") or "").lower() != "qqbot":
                continue
            cfg = item.get("config") or {}
            return str(cfg.get("QQ_APP_ID") or ""), str(cfg.get("QQ_APP_SECRET") or "")
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[PtSubscriber] 读取 QQ 机器人凭据失败：{type(exc).__name__}: {exc}")
    return "", ""


def _token() -> str:
    from app.modules.qqbot.api import get_access_token

    app_id, secret = _qq_credentials()
    if not app_id or not secret:
        return ""
    return get_access_token(app_id, secret)


def _api_post(path: str, body: dict, token: str) -> dict:
    from app.adapters.network.http import RequestUtils
    from app.modules.qqbot.api import API_BASE

    resp = RequestUtils(timeout=20).post_res(
        f"{API_BASE}{path}", json=body,
        headers={"Authorization": f"QQBot {token}", "Content-Type": "application/json"},
    )
    if resp is None:
        raise RuntimeError(f"{path} 无响应")
    data = resp.json() if callable(getattr(resp, "json", None)) else {}
    if getattr(resp, "status_code", 0) >= 400:
        raise RuntimeError(f"{path} HTTP {resp.status_code}: {str(data)[:160]}")
    if not isinstance(data, dict):
        raise RuntimeError(f"{path} 返回格式异常")
    return data


def _api_delete(image_id: str, token: str) -> None:
    from app.adapters.network.http import RequestUtils
    from app.modules.qqbot.api import API_BASE

    RequestUtils(timeout=10).delete_res(
        f"{API_BASE}/v2/media-images/{image_id}/delete",
        headers={"Authorization": f"QQBot {token}", "Content-Type": "application/json"},
    )


def _upload_media(url: str, token: str) -> dict:
    """下载原图并上传到 QQ 素材库，返回 {ref, image_id, used}。

    图床域名互为备选：补丁把 image 换成 media.themoviedb.org 后再传进来，
    个别海报在换过的域名上拉不动，就回原域名 / wsrv.nl 代理再试，别让通知变破图。
    失败信息按阶段标注（下载 / prepare / 预签名上传 / complete），定位是哪一步断的。
    """
    from app.adapters.network.http import RequestUtils

    req = RequestUtils(timeout=20)
    cands = [url, _cache_key(url)]
    if url.startswith("https://image.tmdb.org"):
        cands.append(proxy_tmdb_image(url))
    # v1.10.90：media.themoviedb.org 也拉不动时，再加 wsrv.nl 反代兜底
    # （QQ 平台拉公网 TMDB 不稳定，多一个可下载的源多一分成功率）
    for base in ("https://media.themoviedb.org", "https://image.tmdb.org"):
        if url.startswith(base):
            tail = url[len(base):]
            cands.append("https://wsrv.nl/?url=image.tmdb.org" + tail)
            break
    data = b""
    err = ""
    tried: list[str] = []
    for cand in dict.fromkeys(c for c in cands if str(c or "").startswith("http")):
        tried.append(str(cand)[:80])
        try:
            resp = req.get_res(cand, headers={"User-Agent": "PtSubscriber/1.0"})
        except Exception as exc:  # noqa: BLE001
            err = f"下载阶段 {type(exc).__name__}: {exc}"
            continue
        if resp is not None and getattr(resp, "content", None):
            data = resp.content
            break
        err = "下载阶段 无响应或空内容"
    if not data:
        raise RuntimeError(f"原图下载失败（{err}；试过：{'、'.join(tried) or '无'}）")
    if len(data) > 10 * 1024 * 1024:
        raise RuntimeError("原图超过 10MB 上限")
    md5 = hashlib.md5(data).hexdigest()
    sha1 = hashlib.sha1(data).hexdigest()
    suffix = ("." + url.split("?")[0].rsplit(".", 1)[-1].lower()) if "." in url else ".jpg"
    types = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
             ".gif": "image/gif", ".webp": "image/webp"}
    if suffix not in types:
        suffix, ctype = ".jpg", "image/jpeg"
    else:
        ctype = types[suffix]
    file_name = f"ptsub_{md5[:12]}{suffix}"

    try:
        prep = _api_post("/v2/media-images/prepare", {
            "file_name": file_name, "file_size": len(data),
            "content_type": ctype, "md5": md5, "sha1": sha1,
        }, token)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"prepare 阶段失败：{type(exc).__name__}: {exc}") from exc
    upload_id, presigned = prep.get("upload_id"), prep.get("presigned_url")
    if not upload_id or not presigned:
        raise RuntimeError(f"prepare 阶段返回不完整：{str(prep)[:160]}")
    try:
        put = req.put_res(presigned, data=data, headers={"Content-Type": ctype})
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"预签名上传阶段失败：{type(exc).__name__}: {exc}") from exc
    if put is None or getattr(put, "status_code", 0) >= 400:
        raise RuntimeError(f"预签名上传阶段失败：{getattr(put, 'status_code', '无响应')}")
    etag = str((getattr(put, "headers", None) or {}).get("ETag") or md5).strip('"')
    try:
        done = _api_post("/v2/media-images/complete",
                         {"upload_id": upload_id, "md5": etag}, token)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"complete 阶段失败：{type(exc).__name__}: {exc}") from exc
    ref = str(done.get("url") or "")
    if not ref.startswith("qqbot-media://"):
        raise RuntimeError(f"complete 阶段未返回素材引用：{str(done)[:160]}")
    return {"ref": ref, "image_id": str(done.get("image_id") or ""), "used": time.time()}


def _cache_key(url: str) -> str:
    """缓存键归一到原始 TMDB 图床域名。

    补丁会先把 image 换成 ``media.themoviedb.org`` 兜底，再对 Markdown 正文做
    替换。如果直接用换过的 URL 当缓存键，同一张海报会存两份、往素材库传两次
    （实测同一张图产生了两个 image_id）。这里把可达域名还原成 ``image.tmdb.org``
    做键；下载原图仍用传进来的 URL（新域名更稳），只是不再重复占素材配额。
    """
    text = str(url or "").strip()
    low = text.lower()
    for base in ("https://media.themoviedb.org", "http://media.themoviedb.org"):
        if low.startswith(base):
            return "https://image.tmdb.org" + text[len(base):]
    return text


def qq_media_ref(url: str) -> str:
    """把一个公网图片 URL 变成 QQ 官方素材引用；失败返回空串（调用方保留原 URL）。"""
    text = str(url or "").strip()
    if not text.startswith("http"):
        return ""
    key = _cache_key(text)
    with _lock:
        cache = _load_cache()
        item = cache.get(key)
        if isinstance(item, dict) and item.get("ref"):
            item["used"] = time.time()
            _save_cache(cache)
            # 同一张图这次能直接命中缓存引用 → 说明它现在是好的，清掉它的旧失败记录
            if _cache_key(str(_last_error.get("url") or "")) == key:
                _last_error.clear()
                _save_error({})
            return str(item["ref"])
        try:
            token = _token()
            if not token:
                _note_error(text, "拿不到 QQ 机器人 token（检查通知配置里的 AppID/Secret）")
                return ""
        except Exception as exc:  # noqa: BLE001
            _note_error(text, f"取 token 失败：{type(exc).__name__}: {exc}")
            return ""
        entry = None
        err = ""
        # v1.10.90：重试 3 次；v1.10.106：提到 4 次、末次强制换 token，
        # 扛住 QQ 素材库偶发抖动（token 也会在长队列里过期）。
        for attempt in range(4):
            try:
                entry = _upload_media(text, token)
                break
            except Exception as exc:  # noqa: BLE001 - 上传失败不能影响通知
                err = f"{type(exc).__name__}: {exc}"
                if attempt == 2:
                    # 前 3 次都失败：可能是 token 过期，换一个再试最后一次
                    try:
                        token = _token()
                    except Exception:  # noqa: BLE001
                        pass
                time.sleep(0.5 + 0.7 * attempt)
        if not entry:
            _note_error(text, err)
            logger.warning(f"[PtSubscriber] QQ 素材上传失败，本次沿用原图 URL：{err}")
            return ""
        _last_error.clear()
        _save_error({})
        cache[key] = entry
        if len(cache) > _CACHE_LIMIT:
            oldest = sorted(cache.items(), key=lambda kv: float(kv[1].get("used") or 0))
            for old_key, old in oldest[:len(cache) - _CACHE_LIMIT]:
                try:
                    if old.get("image_id"):
                        _api_delete(str(old["image_id"]), token)
                except Exception:  # noqa: BLE001
                    pass
                cache.pop(old_key, None)
        _save_cache(cache)
        logger.info(f"[PtSubscriber] QQ 通知图片已上传素材库：{text[:70]} -> {entry['ref'][:50]}")
        return str(entry["ref"])


def replace_markdown_images(content: str) -> str:
    """把 Markdown 正文里的公网图片换成素材库引用，保留 ![image #wpx #hpx] 尺寸语法。"""
    if not content or "](" not in content:
        return content

    def _sub(match: re.Match) -> str:
        url = match.group(1)
        ref = qq_media_ref(url)
        return match.group(0).replace(url, ref) if ref else match.group(0)

    return _MARKDOWN_IMAGE_RE.sub(_sub, content)


_FAILURE_HINTS = ("入库失败", "整理失败", "转移失败", "识别失败", "刮削失败")


def is_failure_notice(title: Any = None, text: Any = None) -> bool:
    """这条通知是不是「失败」类（入库/整理失败等）：失败通知只发纯文字，不带图。

    用户 12-25 反馈：入库失败的 QQ 通知还附了一张图，图又显示不出来（破图方块），
    失败原因全是文字，配图纯属添乱——失败通知一律去掉图片，纯文本更清爽。
    """
    head = str(title or "")
    if "失败" in head:
        return True
    for part in (head, str(text or "")):
        if any(k in part for k in _FAILURE_HINTS):
            return True
    return False


def _make_patched(original: Callable[..., Any]) -> Callable[..., Any]:
    """包装 QQBot._format_message_markdown 的输出，保持原签名与返回值。"""
    def patched(*args, **kwargs):
        image = kwargs.get("image")
        if image is None and len(args) >= 3:
            image = args[2]
        title = args[0] if len(args) >= 1 else kwargs.get("title")
        text = args[1] if len(args) >= 2 else kwargs.get("text")
        failure = is_failure_notice(title, text)
        if failure and image:
            # 失败通知不出图：把 image 置空，正文里残留的图片语法也一并去掉
            if "image" in kwargs:
                kwargs["image"] = None
            elif len(args) >= 3:
                args = list(args)
                args[2] = None
                args = tuple(args)
            image = None
        if image:
            try:
                from app.modules.qqbot.qqbot import QQBot

                base = getattr(QQBot, _HANDLER_ATTR, DEFAULT_IMAGE_BASE)
            except Exception:
                base = DEFAULT_IMAGE_BASE
            new = proxy_tmdb_image(str(image), base)
            if new != image:
                if "image" in kwargs:
                    kwargs["image"] = new
                elif len(args) >= 3:
                    args = list(args)
                    args[2] = new
                    args = tuple(args)
        result = original(*args, **kwargs)
        try:
            if isinstance(result, tuple) and result and isinstance(result[0], str):
                body = (_MARKDOWN_IMAGE_RE.sub("", result[0]).rstrip()
                        if failure else replace_markdown_images(result[0]))
                if body != result[0]:
                    return (body, *result[1:])
        except Exception as exc:  # noqa: BLE001
            logger.debug(f"[PtSubscriber] QQ Markdown 图片替换跳过：{type(exc).__name__}: {exc}")
        return result

    patched.__name__ = "_format_message_markdown"
    patched.__doc__ = "PtSubscriber: QQ 通知图片改用官方素材库引用"
    return patched


def install(image_base: str = DEFAULT_IMAGE_BASE) -> bool:
    """给 QQBot._format_message_markdown 打补丁；返回是否真的装上了。"""
    try:
        from app.modules.qqbot.qqbot import QQBot
    except Exception as exc:  # QQ 模块没启用 / 老版本没这个模块
        # 用 warning 而不是 debug：破图时第一件事就是确认补丁有没有装上
        logger.warning(f"[PtSubscriber] QQ 图片补丁未安装：找不到 QQBot（{type(exc).__name__}: {exc}）")
        return False
    try:
        original = getattr(QQBot, "_format_message_markdown", None)
        if not callable(original):
            logger.warning("[PtSubscriber] QQ 图片补丁未安装：当前 MP 的 QQBot 没有 _format_message_markdown")
            return False
        if getattr(QQBot, _ORIG_ATTR, None) is not None:
            setattr(QQBot, _HANDLER_ATTR, image_base)
            return True
        patched = _make_patched(original)
        setattr(QQBot, _ORIG_ATTR, original)
        setattr(QQBot, _HANDLER_ATTR, image_base)
        QQBot._format_message_markdown = staticmethod(patched)
        logger.info(f"[PtSubscriber] QQ 通知图片已启用官方素材库（换域名兜底：{image_base}）")
        return True
    except Exception as exc:  # noqa: BLE001 - hook 失败不影响插件主功能
        logger.warning(f"[PtSubscriber] QQ 图片补丁安装失败：{type(exc).__name__}: {exc}")
        return False


def uninstall() -> None:
    """还原 QQBot 原方法。"""
    try:
        from app.modules.qqbot.qqbot import QQBot
    except Exception:
        return
    try:
        original = getattr(QQBot, _ORIG_ATTR, None)
        if original is not None:
            QQBot._format_message_markdown = staticmethod(original)
            delattr(QQBot, _ORIG_ATTR)
            delattr(QQBot, _HANDLER_ATTR)
            logger.info("[PtSubscriber] QQ 通知图片补丁已关闭")
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[PtSubscriber] QQ 图片补丁还原失败：{type(exc).__name__}: {exc}")
