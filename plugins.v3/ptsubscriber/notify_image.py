"""给 QQ 渠道的通知图片换一个可达的域名（可选）。

背景：MP 的入库通知里图片地址是 ``https://image.tmdb.org/t/p/w500/...``，
QQ 客户端在自己手机上直接拉这个域名。国内移动网络经常解析污染/限速这张图，
结果消息里只剩一个破图方块（不是没图，是拉不到）。NAS 在内网时，MP 自带的
``/api/v1/img`` 代理也没法用——QQ 在外网访问不到 NAS。

先试过把图片交给 wsrv.nl 这类公共图床代理（``?url=`` 形式）。实机日志确认
hook 生效、确实发出了 ``https://wsrv.nl/?url=image.tmdb.org/...``，但 QQ
仍然显示破图——QQ 的图片抓取端对「代理型 URL」本身就不信任/拉不动。

现在改成**换 TMDB 自己的另一个图片域名** ``media.themoviedb.org``：路径
``/t/p/w500/...`` 完全一样、图片字节完全一样，但 URL 干净、没有 query 参数，
也不经过第三方代理。这个域名是 TMDB 官网当前实际在用的图片 CDN，国内可达性
通常比老的 image.tmdb.org 好。若你的机器两边都通，可以关掉这个开关。

实现是 monkeypatch ``QQBot._format_message_markdown``（静态方法）：
- 开关状态挂在 QQBot 类上，插件模块被重载后仍然认得「已打过补丁」，不会套两层；
- ``uninstall`` 还原原方法；插件停用 / 卸载时会调用；
- 任何一步失败都静默跳过，绝不影响 QQ 通知本身。
"""
from __future__ import annotations

from typing import Any, Callable

try:  # 宿主日志；单测环境没有 app 包时降级
    from app.runtime.log import logger
except Exception:  # pragma: no cover - 取决于运行环境
    import logging

    logger = logging.getLogger("PtSubscriber")

# 默认图片域名：TMDB 官网当前使用的图片 CDN，路径与 image.tmdb.org 完全一致。
# 也可以用第三方代理（例如 https://wsrv.nl/?url=image.tmdb.org），
# 函数会把 /t/p/... 直接拼到这个前缀后面。
DEFAULT_IMAGE_BASE = "https://media.themoviedb.org"

# 兼容旧名字：以前配置里叫 DEFAULT_PROXY，含义是图片域名前缀
DEFAULT_PROXY = DEFAULT_IMAGE_BASE

# 标志挂在 QQBot 类上（宿主类不在插件模块里，重载不丢）
_ORIG_ATTR = "_ptsub_orig_format_md"
_HANDLER_ATTR = "_ptsub_image_proxy"


def proxy_tmdb_image(url: str, image_base: str = DEFAULT_IMAGE_BASE) -> str:
    """把 TMDB 图床地址换成另一个可达域名；非 TMDB 图原样返回。

    支持 ``https://image.tmdb.org/t/p/w500/xxx.jpg`` 与 ``http://`` 两种，
    大小写不敏感。已经换过的新地址不重复套。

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
    # 已经换过：保留原样，避免层层代理
    if low.startswith(base.lower()):
        return text
    # 从域名之后截，保留 /t/p/... 路径
    tail = text[pos + len("image.tmdb.org"):]
    return f"{base}{tail}"


def _make_patched(original: Callable[..., Any]) -> Callable[..., Any]:
    """生成的补丁函数每次从 QQBot 类上读当前前缀，重载后改配置也即时生效。"""
    def patched(*args, **kwargs):
        image = kwargs.get("image")
        if image is None and len(args) >= 3:
            # 原方法签名 (title, text, image, link)，位置参数第 3 个是 image
            image = args[2]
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
        return original(*args, **kwargs)

    patched.__name__ = "_format_message_markdown"
    patched.__doc__ = "PtSubscriber: QQ 通知图片换可达 TMDB 域名（绕开图床阻断）"
    return patched


def install(image_base: str = DEFAULT_IMAGE_BASE) -> bool:
    """给 QQBot._format_message_markdown 打补丁；返回是否真的装上了。"""
    try:
        from app.modules.qqbot.qqbot import QQBot
    except Exception as exc:  # QQ 模块没启用 / 老版本没这个模块
        logger.debug(f"[PtSubscriber] QQ 通知图片代理跳过：找不到 QQBot（{type(exc).__name__}）")
        return False
    try:
        original = getattr(QQBot, "_format_message_markdown", None)
        if not callable(original):
            return False
        # 已经打过：只更新域名前缀，重载配置不用重装补丁
        if getattr(QQBot, _ORIG_ATTR, None) is not None:
            setattr(QQBot, _HANDLER_ATTR, image_base)
            return True
        patched = _make_patched(original)
        setattr(QQBot, _ORIG_ATTR, original)
        setattr(QQBot, _HANDLER_ATTR, image_base)
        QQBot._format_message_markdown = staticmethod(patched)
        logger.info(f"[PtSubscriber] QQ 通知图片域名已替换：{image_base}")
        return True
    except Exception as exc:  # noqa: BLE001 - hook 失败不影响插件主功能
        logger.warning(f"[PtSubscriber] QQ 通知图片代理安装失败：{type(exc).__name__}: {exc}")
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
            logger.info("[PtSubscriber] QQ 通知图片代理已关闭")
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[PtSubscriber] QQ 通知图片代理还原失败：{type(exc).__name__}: {exc}")
