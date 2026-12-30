"""影巢签到（RE0） - 配置页 Vuetify JSON 拼装"""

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
                # ── 基础设置 ──
                card("mdi-cog", "primary", "基础设置", [
                    row([
                        col(4, switch("enabled", "⚙️ 启用插件", "primary",
                                      hint="总开关，打开后才按定时计划自动签到", persistent_hint=True)),
                        col(8, switch("notify", "📬 签到结果通知", "success",
                                      hint="签到成功 / 今日已签到 / 失败时发送插件消息通知", persistent_hint=True)),
                    ]),
                    row([
                        col(6, textfield("username", "👤 用户名或邮箱",
                                         placeholder="用户名或邮箱",
                                         hint="填账号+密码后自动登录获取 Cookie，Token 过期自动续期",
                                         persistent_hint=True, clearable=True)),
                        col(6, textfield("password", "🔒 登录密码",
                                         placeholder="登录密码",
                                         hint="仅保存在 MoviePilot 插件配置中，用于自动登录续期",
                                         persistent_hint=True, clearable=True, type="password")),
                    ]),
                    row([
                        col(12, textfield("cookie", "🍪 手动 Cookie（可选）",
                                          placeholder="token=...; csrf_access_token=...; hdh_uid=...; hdh_sa_token=...",
                                          hint="不想填密码时可从浏览器 F12 复制；需包含 token、hdh_uid、hdh_sa_token；填写后优先于账号密码",
                                          persistent_hint=True, clearable=True)),
                    ]),
                    row([
                        col(12, textfield("base_url", "🌐 站点地址",
                                          placeholder="https://re0.me",
                                          hint="默认 https://re0.me；站点换域名时在此修改",
                                          persistent_hint=True)),
                    ]),
                ]),
                # ── 签到设置 ──
                card("mdi-calendar-check", "success", "签到设置", [
                    row([
                        col(4, select("sign_mode", "🎲 签到模式", items=[
                            {"title": "每日签到（普通，稳赚 4~10 积分）", "value": "daily"},
                            {"title": "赌狗签到（高波动，可能扣分）", "value": "gamble"},
                        ], hint="对应网站用户菜单里的「每日签到 / 赌狗签到」", persistent_hint=True)),
                        col(4, textfield("cron", "⏰ 定时表达式",
                                         placeholder="30 8 * * *",
                                         hint="5 段 Cron，默认每天 08:30", persistent_hint=True)),
                        col(4, select("retry", "🔁 失败重试次数", items=[
                            {"title": "不重试", "value": 0},
                            {"title": "重试 1 次", "value": 1},
                            {"title": "重试 2 次（默认）", "value": 2},
                            {"title": "重试 3 次", "value": 3},
                            {"title": "重试 5 次", "value": 5},
                        ], hint="失败后按间隔自动重试，当日次数用尽即停", persistent_hint=True)),
                    ]),
                    row([
                        col(4, textfield("retry_interval", "⏱️ 失败重试间隔（分钟）",
                                         type="number", min=1, max=240,
                                         hint="默认 10 分钟", persistent_hint=True)),
                        col(8, textfield("proxy", "🛰️ 自定义代理（强烈建议）",
                                         placeholder="http://10.0.0.2:7897",
                                         hint="影巢常态化屏蔽大陆 IP，直连可能 403；请填海外代理出口",
                                         persistent_hint=True, clearable=True)),
                    ]),
                    row([
                        col(12, switch("use_system_proxy", "🖥️ 使用系统代理",
                                       "info", hint="使用 MoviePilot 设置 → 系统 → 代理服务器；开启后忽略自定义代理",
                                       persistent_hint=True)),
                    ]),
                ]),
                # ── 高级 ──
                card("mdi-tune", "warning", "高级（一般无需填写）", [
                    row([
                        col(6, textfield("login_action", "🔑 登录 Action ID",
                                         placeholder="留空自动解析",
                                         hint="站点更新后如自动解析失败，可从浏览器请求头 next-action 复制",
                                         persistent_hint=True, clearable=True)),
                        col(6, textfield("checkin_action", "✅ 签到 Action ID",
                                         placeholder="留空自动解析",
                                         hint="站点更新后如自动解析失败，可从浏览器请求头 next-action 复制",
                                         persistent_hint=True, clearable=True)),
                    ]),
                ]),
                # ── 调试 ──
                card("mdi-bug", "info", "调试", [
                    row([
                        col(12, switch("onlyonce", "🚀 立即运行一次", "info",
                                       hint="保存后立即执行一次签到（不影响定时计划），用于测试账号、代理和签到链路",
                                       persistent_hint=True)),
                    ]),
                ]),
                alert("warning", "影巢常态化屏蔽中国大陆 IP，插件必须配置可用的海外代理（自定义代理或 MoviePilot 系统代理），否则可能出现 Cloudflare 403。"),
                alert("info", "推荐填写「用户名/邮箱 + 密码」：插件会模拟网页登录并缓存 Cookie，过期自动重新登录。也可手动粘贴浏览器 Cookie。签到使用网页同款 Server Action，已绕开站点新增的 /api 请求签名限制。"),
            ],
        }
    ]

    default_config = {
        "enabled": False,
        "notify": True,
        "username": "",
        "password": "",
        "cookie": "",
        "base_url": "https://re0.me",
        "sign_mode": "daily",
        "cron": "30 8 * * *",
        "retry": 2,
        "retry_interval": 10,
        "proxy": "",
        "use_system_proxy": False,
        "login_action": "",
        "checkin_action": "",
        "onlyonce": False,
    }
    return form, default_config
