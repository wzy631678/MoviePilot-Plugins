"""给 QQ 渠道的通知图片换一个可达的域名（可选）。

背景：MP 的入库通知里图片地址是 ``https://image.tmdb.org/t/p/w500/...``，
QQ 客户端在自己手机上直接拉这个域名。国内移动网络经常解析污染/限速这张图，
结果消息里只剩一个破图方块（不是没图，是拉不到）。NAS 在内网时，MP 自带的
``/api/v1/img`` 代理也没法用——QQ 在外网访问不到 NAS。

所以这里把图片域名换成一个公共图片代理（默认 wsrv.nl），让 QQ 去拉另一个域名，
绕开运营商对 TMDB 图床的阻断。只动 QQ 渠道的 Markdown 图片语法，不动正文、
不动其它通知渠道、不动 MP 自身存储的图片地址。

实现是 monkeypatch ``QQBot._format_message_markdown``（静态方法）：
- 开关状态挂在 QQBot 类上，插件模块被重载后仍然认得「已打过补丁」，不会套两层；
- ``uninstall`` 还原原方法；插件停用 / 卸载时会调用；
- 任何一步失败都静默跳过，绝不影响 QQ 通知本身。
"""
from __future__ import annotations

from typing import Any, Callable, Optional

try:  # 宿主日志；单测环境没有 app 包时降级
    from app.runtime.log import logger
except Exception:  # pragma: no cover - 取决于运行环境
    import logging

    logger = logging.getLogger("PtSubscriber")

# 默认图片代理：把 image.tmdb.org 的完整 URL 交给 wsrv.nl 去拉
# wsrv.nl 是公共图片 CDN，国内可解析，支持 ?url=<裸域名>/<路径>
DEFAULT_PROXY = "https://wsrv.nl/?url="

# 标志挂在 QQBot 类上（宿主类不在插件模块里，重载不丢）
_ORIG_ATTR = "_ptsub_orig_format_md"
_HANDLER_ATTR = "_ptsub_image_proxy"


def proxy_tmdb_image(url: str, proxy_prefix: str = DEFAULT_PROXY) -> str:
    """把 TMDB 图床地址换成代理地址；非 TMDB 图原样返回。

    支持 ``https://image.tmdb.org/t/p/w500/xxx.jpg`` 与 ``http://`` 两种，
    大小写不敏感。已经套过代理的地址不重复套。
    """
    text = str(url or "").strip()
    low = text.lower()
    marker = "image.tmdb.org/t/p/"
    pos = low.find(marker)
    if pos < 0:
        return text
    # 已经换过：保留原样，避免层层代理
    if low.startswith(proxy_prefix.lower()):
        return text
    # 从协议头之后开始截，保留 /t/p/... 路径
    tail = text[pos + len("image.tmdb.org"):]
    return f"{proxy_prefix}image.tmdb.org{tail}"


def _make_patched(original: Callable[..., Any]) -> Callable[..., Any]:
    """生成的补丁函数每次从 QQBot 类上读当前前缀，重载后改配置也即时生效。"""
    def patched(*args, **kwargs):
        image = kwargs.get("image")
        if image is None and len(args) >= 3:
            # 原方法签名 (title, text, image, link)，位置参数第 3 个是 image
            image = args[2]
        if image:
            # 实时读配置：prefix 变化时不用重装补丁
            try:
                from app.modules.qqbot.qqbot import QQBot
                prefix = getattr(QQBot, _HANDLER_ATTR, DEFAULT_PROXY)
            except Exception:
                prefix = DEFAULT_PROXY
            new = proxy_tmdb_image(str(image), prefix)
            if new != image:
                if "image" in kwargs:
                    kwargs["image"] = new
                elif len(args) >= 3:
                    args = list(args)
                    args[2] = new
                    args = tuple(args)
        return original(*args, **kwargs)

    patched.__name__ = "_format_message_markdown"
    patched.__doc__ = "PtSubscriber: QQ 通知图片走公共代理（绕过 TMDB 图床阻断）"
    return patched


def install(proxy_prefix: str = DEFAULT_PROXY) -> bool:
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
        # 已经打过：只更新代理前缀对应的 handler 配置（换前缀要重装）
        if getattr(QQBot, _ORIG_ATTR, None) is not None:
            setattr(QQBot, _HANDLER_ATTR, proxy_prefix)
            return True
        patched = _make_patched(original)
        setattr(QQBot, _ORIG_ATTR, original)
        setattr(QQBot, _HANDLER_ATTR, proxy_prefix)
        QQBot._format_message_markdown = staticmethod(patched)
        logger.info(f"[PtSubscriber] QQ 通知图片代理已启用：{proxy_prefix}")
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
