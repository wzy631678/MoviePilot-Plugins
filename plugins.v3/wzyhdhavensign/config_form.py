"""栖影签到（HDHaven） - 配置页 Vuetify JSON 拼装"""

from typing import Any, Dict, List, Tuple


def build_form() -> Tuple[List[dict], Dict[str, Any]]:
    """返回插件配置表单"""

    def card(title_icon: str, title_color: str, title_text: str, rows: List[dict]) -> dict:
        return {
            "component": "VCard",
            "props": {"class": "mt-3"},
            "content": [
                {
                    "component": "VCardTitle",
                    "props": {"class": "d-flex align-center"},
                    "content": [
                        {"component": "VIcon", "props": {"color": title_color, "class": "mr-2"}, "text": title_icon},
                        {"component": "span", "text": title_text},
                    ],
                },
                {"component": "VDivider"},
                {"component": "VCardText", "content": rows},
            ],
        }

    def col(md: int, component: dict) -> dict:
        return {"component": "VCol", "props": {"cols": 12, "md": md}, "content": [component]}

    def _props(model: str, label: str, kwargs: dict) -> dict:
        props = {"model": model, "label": label}
        for k, v in kwargs.items():
            props[k.replace("_", "-")] = v
        return props

    def textfield(model: str, label: str, **kwargs) -> dict:
        return {"component": "VTextField", "props": _props(model, label, kwargs)}

    def textarea(model: str, label: str, **kwargs) -> dict:
        return {"component": "VTextarea", "props": _props(model, label, kwargs)}

    def switch(model: str, label: str, color: str = "primary", **kwargs) -> dict:
        props = _props(model, label, kwargs)
        props["color"] = color
        return {"component": "VSwitch", "props": props}

    def select(model: str, label: str, items: List[dict], **kwargs) -> dict:
        props = _props(model, label, kwargs)
        props["items"] = items
        return {"component": "VSelect", "props": props}

    def alert(atype: str, text: str, **kwargs) -> dict:
        props = {"type": atype, "variant": "tonal", "text": text}
        props.update(kwargs)
        return {"component": "VAlert", "props": props}

    def row(items: List[dict]) -> dict:
        return {"component": "VRow", "content": items}

    form = [
        {
            "component": "VForm",
            "content": [
                # ── 授权说明 ──
                alert(
                    "info",
                    "支持两种签到通道（二选一）：① OPENAPI 授权：填 hda_ 应用凭证 + hdt_ 授权 Token"
                    "（需站点 OPENAPI 应用审核通过，个人申请需永久会员）；② Telegram 命令：用你自己的 Telegram 账号"
                    "向 @HDHavenBot 发送 /checkin，需站点已绑定 Telegram，并填 api_id / api_hash / StringSession。"
                    "签到与 GET /me 不计入每日调用额度。",
                    class_="mb-3",
                ),
                # ── 基础设置 ──
                card("mdi-cog", "primary", "基础与授权", [
                    row([
                        col(12, select("channel", "🧭 签到通道", items=[
                            {"title": "OPENAPI 授权（默认，需 hda_ + hdt_ 凭证）", "value": "openapi"},
                            {"title": "Telegram 命令（@HDHavenBot /checkin，需 StringSession）", "value": "telegram"},
                        ], hint="选择本次实际使用的签到通道；切换后只需填写对应通道的凭证", persistent_hint=True)),
                    ]),
                    row([
                        col(4, switch("enabled", "⚙️ 启用插件", "primary",
                                      hint="总开关，打开后才按定时计划自动签到", persistent_hint=True)),
                        col(8, switch("notify", "📬 签到结果通知", "success",
                                      hint="签到成功 / 今日已签到 / 失败时发送插件消息通知", persistent_hint=True)),
                    ]),
                    row([
                        col(6, textfield("app_key", "🔑 应用凭证（hda_...）",
                                         placeholder="hda_...",
                                         hint="站点 OPENAPI 页面签发，作为 X-HDHaven-App-Key 请求头",
                                         persistent_hint=True, clearable=True)),
                        col(6, textfield("access_token", "🎫 用户授权 Token（hdt_...）",
                                         placeholder="hdt_...",
                                         hint="OAuth 授权后换取，作为 Authorization: Bearer 发送",
                                         persistent_hint=True, clearable=True, type="password")),
                    ]),
                    row([
                        col(12, textfield("base_url", "🌐 站点地址",
                                          placeholder="https://hdhaven.com",
                                          hint="默认 https://hdhaven.com；站点换域名时在此修改",
                                          persistent_hint=True)),
                    ]),
                ]),
                # ── Telegram 命令通道 ──
                card("mdi-send", "info", "Telegram 命令签到（备选通道，channel=telegram 时生效）", [
                    alert(
                        "info",
                        "原理：站点个人设置绑定 Telegram 后，@HDHavenBot 会用该绑定账号执行 /checkin。"
                        "插件以你的 Telegram 用户身份（MTProto，非 Bot）发送命令并解析回复。"
                        "准备步骤：① 在 my.telegram.org 申请 api_id / api_hash；② 运行 hdhaven_tg_login.py 登录并复制 StringSession；"
                        "③ 把 api_id、api_hash、StringSession 填到下面并把签到通道选为 Telegram。",
                        class_="mb-2",
                    ),
                    row([
                        col(2, textfield("tg_api_id", "API ID", type="number", placeholder="12345678",
                                         hint="my.telegram.org → API development tools", persistent_hint=True)),
                        col(5, textfield("tg_api_hash", "API Hash", placeholder="32 位十六进制",
                                         hint="与 API ID 配套，勿泄露", persistent_hint=True, clearable=True)),
                        col(5, textfield("tg_bot", "Bot 用户名", placeholder="HDHavenBot",
                                         hint="默认 HDHavenBot，不带 @", persistent_hint=True)),
                    ]),
                    row([
                        col(12, textarea("tg_session", "StringSession", rows=2,
                                         placeholder="1BVtsOK...（由 hdhaven_tg_login.py 生成，等同于 Telegram 登录态，勿泄露）",
                                         hint="Telethon StringSession；会话失效时重新运行 hdhaven_tg_login.py 生成",
                                         persistent_hint=True, clearable=True)),
                    ]),
                    row([
                        col(4, textfield("tg_command", "签到命令", placeholder="/checkin",
                                         hint="发送给 Bot 的命令文本，默认 /checkin", persistent_hint=True)),
                        col(4, textfield("tg_timeout", "等待回复秒数", type="number", min=10, max=180,
                                         hint="发送后等待 Bot 回复的最长时间，默认 45 秒", persistent_hint=True)),
                        col(4, textfield("tg_proxy", "Telegram 代理（可选）",
                                         placeholder="socks5://127.0.0.1:7890 或 http://127.0.0.1:7890",
                                         hint="留空则复用上面 OPENAPI 自定义代理 / 系统代理；容器直连不了 Telegram 时填写",
                                         persistent_hint=True, clearable=True)),
                    ]),
                ]),
                # ── 签到设置 ──
                card("mdi-calendar-check", "success", "签到设置", [
                    row([
                        col(4, select("sign_mode", "🎲 签到模式", items=[
                            {"title": "每日签到（普通，稳定积分）", "value": "daily"},
                            {"title": "赌狗签到（随机倍数，可能扣分）", "value": "gamble"},
                        ], hint="对应 OPENAPI /checkin 与 /checkin/gamble", persistent_hint=True)),
                        col(4, textfield("cron", "⏰ 定时表达式",
                                         placeholder="30 8 * * *",
                                         hint="5 段 Cron，默认每天 08:30（北京时间签到）", persistent_hint=True)),
                        col(4, select("retry", "🔁 失败重试次数", items=[
                            {"title": "不重试", "value": 0},
                            {"title": "重试 1 次", "value": 1},
                            {"title": "重试 2 次（默认）", "value": 2},
                            {"title": "重试 3 次", "value": 3},
                            {"title": "重试 5 次", "value": 5},
                        ], hint="授权/配置错误不重试，网络或限流按间隔重试", persistent_hint=True)),
                    ]),
                    row([
                        col(4, textfield("retry_interval", "⏱️ 失败重试间隔（分钟）",
                                         type="number", min=1, max=240,
                                         hint="默认 10 分钟", persistent_hint=True)),
                        col(8, textfield("proxy", "🛰️ 自定义代理（如需要）",
                                         placeholder="http://10.0.0.2:7897",
                                         hint="若部署环境访问 hdhaven.com 受限，请填可用的代理出口",
                                         persistent_hint=True, clearable=True)),
                    ]),
                    row([
                        col(12, switch("use_system_proxy", "🖥️ 使用 MoviePilot 系统代理",
                                       hint="与自定义代理二选一；优先读取 MoviePilot 设置里的 PROXY", persistent_hint=True)),
                    ]),
                ]),
                # ── 调试 ──
                card("mdi-flash", "warning", "调试", [
                    row([
                        col(12, switch("onlyonce", "🚀 保存后立即运行一次",
                                       "warning",
                                       hint="保存配置后马上执行一次签到，便于验证授权与代理", persistent_hint=True)),
                    ]),
                ]),
                {"component": "VDivider", "props": {"class": "mt-4"}},
                {"component": "div", "props": {"class": "text-caption text-disabled mt-2"},
                 "text": "栖影签到（HDHaven）v1.1.0 · OPENAPI v1 + Telegram 命令通道 · 凭证仅保存在 MoviePilot 插件配置中"},
            ],
        }
    ]

    defaults = {
        "enabled": False,
        "notify": True,
        "channel": "openapi",
        "app_key": "",
        "access_token": "",
        "base_url": "https://hdhaven.com",
        "sign_mode": "daily",
        "cron": "30 8 * * *",
        "retry": 2,
        "retry_interval": 10,
        "proxy": "",
        "use_system_proxy": False,
        "onlyonce": False,
        "tg_api_id": "",
        "tg_api_hash": "",
        "tg_session": "",
        "tg_bot": "HDHavenBot",
        "tg_command": "/checkin",
        "tg_proxy": "",
        "tg_timeout": 45,
    }
    return form, defaults
