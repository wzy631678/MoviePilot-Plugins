"""Depth Studio 魔力转盘每日一抽 MoviePilot V3 插件。

遵循站点前端 js/magic-wheel.js 的提交协议：先 GET 页面获取当次抽奖票据
（表单字段），按 FormData 原样 POST，并校验 JSON 结果；每日最多执行一次。
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import requests
from apscheduler.triggers.cron import CronTrigger

from app.db.oper.site import SiteOper
from app.plugins import _PluginBase
from app.sdk.config import settings
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.schemas.types import EventType, MessageType

DEFAULT_BASE = "https://dstudio.me"
WHEEL_PATH = "/magic-wheel.php"
ATTENDANCE_PATH = "/attendance.php"
LOGIN_MARKERS = ("login.php", "该页面必须在登录后才能访问", "未登录!")
SIGNED_MARKERS = ("签到成功", "今日已完成", "已签到")
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36"
)

DEFAULTS: Dict[str, Any] = {
    "enabled": False,
    "cron": "10 0 * * *",
    "site_domain": "dstudio.me",
    "account": "",
    "auto_signin": True,
    "notify": True,
    "onlyonce": False,
    "use_proxy": False,
    "proxy_url": "",
    "cookie": "",
    "ua": "",
}

_ATTR_RE = re.compile(r"([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:\"([^\"]*)\"|'([^']*)')")
_INPUT_RE = re.compile(r"<input\b[^>]*>", re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_USER_LINK_RE = re.compile(r"<a\b[^>]*href=[\"'][^\"']*userdetails\.php\?id=\d+[^\"']*[\"'][^>]*>(.*?)</a>", re.I | re.S)

HISTORY_DAYS = 7


def _attrs(tag: str) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for match in _ATTR_RE.finditer(tag):
        result[match.group(1).lower()] = match.group(2) if match.group(2) is not None else match.group(3)
    return result


def _form_fields(form_html: str) -> Dict[str, str]:
    """按浏览器 FormData 语义提取表单字段（含 hidden 与已选中的 radio/checkbox）。"""
    fields: Dict[str, str] = {}
    for tag in _INPUT_RE.findall(form_html):
        attrs = _attrs(tag)
        name = attrs.get("name")
        if not name:
            continue
        kind = (attrs.get("type") or "text").lower()
        if kind in ("submit", "button", "reset", "image", "file"):
            continue
        if kind in ("radio", "checkbox") and "checked" not in attrs:
            continue
        fields[name] = attrs.get("value", "")
    return fields


def _find_form(html: str, action_hint: str, class_hint: str = "") -> Optional[Tuple[str, str]]:
    """返回 (action, form_inner_html)。"""
    pattern = r"(?is)<form\b([^>]*)>(.*?)</form>"
    for match in re.finditer(pattern, html):
        form_attrs = _attrs(match.group(1))
        action = form_attrs.get("action", "")
        classes = form_attrs.get("class", "")
        if class_hint and class_hint not in classes.split():
            continue
        if action_hint and action_hint not in action:
            continue
        return action, match.group(2)
    return None


class DStudioWheel(_PluginBase):
    plugin_name = "Depth Studio 魔力转盘每日一抽"
    plugin_desc = "每日签到后自动抽取 Depth Studio 魔力转盘一次，按站点票据提交，支持定时、命令与通知。"
    plugin_icon = "https://raw.githubusercontent.com/wzy631678/DStudioWheel/main/icons/dstudio.png"
    plugin_version = "1.0.4"
    plugin_author = "wzy"
    author_url = "https://github.com/wzy631678"
    plugin_config_prefix = "dstudiowheel_"
    plugin_order = 50
    auth_level = 1

    HISTORY_DATA_KEY = "dstudiowheel_history"
    ACCOUNT_DATA_KEY = "dstudiowheel_account"

    _enabled = False
    _config: Dict[str, Any] = dict(DEFAULTS)
    _lock = threading.Lock()
    _history_lock = threading.Lock()
    _sync_lock = threading.Lock()
    _last_sync = 0.0

    def init_plugin(self, config: Optional[dict] = None) -> None:
        cfg = dict(DEFAULTS)
        if config:
            cfg.update({k: v for k, v in config.items() if k in DEFAULTS})
        self._config = cfg
        self._enabled = bool(cfg.get("enabled"))

        # 校验 Cron，非法时禁用定时而不影响手动命令
        if cfg.get("cron"):
            try:
                CronTrigger.from_crontab(str(cfg["cron"]), timezone=settings.TZ)
            except Exception as err:
                logger.error(f"[DStudioWheel] Cron 表达式无效：{err}")
                self._enabled = False

        if cfg.get("onlyonce"):
            cfg["onlyonce"] = False
            self.update_config(cfg)
            threading.Thread(target=self.daily_draw, kwargs={"manual": True}, daemon=True, name="DStudioWheelOnce").start()

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> Optional[List[Dict[str, Any]]]:
        return [{
            "cmd": "/dstudiowheel",
            "event": EventType.PluginAction,
            "desc": "立即执行 Depth Studio 魔力转盘每日一抽",
            "category": "站点",
            "data": {"action": "dstudiowheel"},
        }]

    @eventmanager.register(EventType.PluginAction)
    def on_plugin_action(self, event: Event) -> None:
        if not event or not isinstance(event.event_data, dict):
            return
        if event.event_data.get("action") != "dstudiowheel":
            return
        threading.Thread(target=self.daily_draw, kwargs={"manual": True}, daemon=True, name="DStudioWheelCmd").start()

    def get_service(self) -> Optional[List[Dict[str, Any]]]:
        if not self._enabled or not self._config.get("cron"):
            return []
        try:
            trigger = CronTrigger.from_crontab(str(self._config["cron"]), timezone=settings.TZ)
        except Exception as err:
            logger.error(f"[DStudioWheel] Cron 表达式无效：{err}")
            return []
        return [{
            "id": "DStudioWheelDailyDraw",
            "name": "Depth Studio 魔力转盘每日一抽",
            "trigger": trigger,
            "func": self.daily_draw,
            "kwargs": {},
        }]

    def stop_service(self) -> None:
        """停止插件；定时服务由宿主统一注销，这里仅复位运行状态。"""
        self._enabled = False

    def get_api(self) -> List[Dict[str, Any]]:
        return [{"path": "/records", "endpoint": self._api_records, "methods": ["GET"], "auth": "bear"}]

    def _api_records(self) -> Dict[str, Any]:
        """详情页数据接口：最近 7 天滚动记录。"""
        self._sync_today()
        return {
            "account": self._account_label(),
            "today": self._today(),
            "days": HISTORY_DAYS,
            "history": self._load_history(),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    # ------------------------------------------------------------------
    # 7 天循环记录 / 详情页
    # ------------------------------------------------------------------
    @staticmethod
    def _today() -> str:
        return datetime.now().strftime("%Y-%m-%d")

    @staticmethod
    def _now_time() -> str:
        return datetime.now().strftime("%H:%M:%S")

    @staticmethod
    def _result_text(status: str) -> str:
        return {
            "drawn": "抽奖成功",
            "already": "今日已抽",
            "skipped": "未签到跳过",
            "error": "执行异常",
            "busy": "任务执行中",
            "idle": "待抽奖",
        }.get(status, status or "未知")

    def _load_history(self) -> List[Dict[str, Any]]:
        try:
            data = self.get_data(self.HISTORY_DATA_KEY)
            if isinstance(data, list):
                return [x for x in data if isinstance(x, dict) and x.get("date")]
        except Exception as err:
            logger.debug(f"[DStudioWheel] 读取记录失败：{err}")
        return []

    @staticmethod
    def _trim_history(history: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """按日期去重、降序，只保留最近 7 个日历日，实现循环覆盖。"""
        cutoff = (datetime.now() - timedelta(days=HISTORY_DAYS - 1)).strftime("%Y-%m-%d")
        unique: Dict[str, Dict[str, Any]] = {}
        for item in history:
            date = str(item.get("date") or "")
            if date >= cutoff and date not in unique:
                unique[date] = item
        return sorted(unique.values(), key=lambda x: str(x.get("date")), reverse=True)[:HISTORY_DAYS]

    def _save_history(self, history: List[Dict[str, Any]]) -> None:
        try:
            self.save_data(self.HISTORY_DATA_KEY, self._trim_history(history))
        except Exception as err:
            logger.warning(f"[DStudioWheel] 保存记录失败：{err}")

    @staticmethod
    def _split_label(value: str) -> Tuple[str, str]:
        """把「15757561678Power User」拆成 (账号, 等级)。"""
        text = re.sub(r"\s+", " ", str(value or "")).strip()
        if not text:
            return "", ""
        match = re.match(r"^(\d+)\s*(.*)$", text)
        if match:
            return match.group(1), match.group(2).strip()
        return text, ""

    def _load_site_account(self) -> Dict[str, str]:
        try:
            data = self.get_data(self.ACCOUNT_DATA_KEY)
            if isinstance(data, dict):
                name, inline_level = self._split_label(str(data.get("name") or ""))
                level = str(data.get("level") or "").strip() or inline_level
                return {"name": name, "level": level}
        except Exception:
            pass
        return {"name": "", "level": ""}

    def _save_site_account(self, name: str, level: str = "") -> None:
        if not name:
            return
        try:
            self.save_data(self.ACCOUNT_DATA_KEY, {
                "name": name,
                "level": level,
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
        except Exception as err:
            logger.debug(f"[DStudioWheel] 保存账号信息失败：{err}")

    def _account_parts(self) -> Tuple[str, str]:
        """展示用 (账号, 等级)：优先配置，其次站点解析结果。不保存任何凭据。"""
        configured = str(self._config.get("account") or "").strip()
        name, inline_level = self._split_label(configured)
        saved = self._load_site_account()
        if not name:
            name = saved["name"]
            inline_level = saved["level"]
        level = inline_level or saved["level"]
        return (name or "未获取"), level

    def _account_label(self) -> str:
        return self._account_parts()[0]

    def _ensure_today_item(self, history: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        today = self._today()
        for item in history:
            if item.get("date") == today:
                return history, item
        name, level = self._account_parts()
        item: Dict[str, Any] = {
            "date": today,
            "account": name,
            "level": level,
            "draws": 0,
            "runs": 0,
            "status": "idle",
            "message": "今日暂无抽奖记录",
            "time": "",
        }
        history.insert(0, item)
        return history, item

    def _record_event(self, outcome: Dict[str, Any], trigger: str) -> None:
        """每次任务执行后写入当天记录，并滚动保留最近 7 天。

        抽奖次数按「当天站点是否已抽」累计：
        - 站点已抽（含用户在网页/其它客户端手动抽的）至少记 1 次；
        - 插件每次成功抽奖再 +1，二者相加。
        """
        with self._history_lock:
            history = self._load_history()
            history, item = self._ensure_today_item(history)
            status = str(outcome.get("status") or "error")
            message = str(outcome.get("message") or "")
            item["runs"] = int(item.get("runs") or 0) + 1
            draws = int(item.get("draws") or 0)
            if status == "drawn":
                draws += 1
            elif status == "already":
                # 站点当日已抽过（多为非插件抽取），同样计 1 次
                draws = max(draws, 1)
            item["draws"] = draws
            item["status"] = status
            item["message"] = message
            item["time"] = self._now_time()
            name, level = self._account_parts()
            item["account"] = name
            item["level"] = level
            item.pop("events", None)
            self._save_history(history)

    @staticmethod
    def _parse_username(html: str) -> Tuple[str, str]:
        """从站点页面解析当前登录用户 (账号, 等级)（NexusPHP userdetails 链接）。"""
        for match in _USER_LINK_RE.finditer(html):
            text = re.sub(r"\s+", " ", _TAG_RE.sub("", match.group(1))).strip()
            if not text or len(text) > 40:
                continue
            if any(word in text for word in ("登录", "注册", "退出", "欢迎")):
                continue
            name, level = DStudioWheel._split_label(text)
            return name, level
        return "", ""

    @staticmethod
    def _win_label(html: str) -> str:
        win_match = re.search(r'class="mw-win"[^>]*>.*?<span>(.*?)</span>', html, re.S)
        return re.sub(r"<[^>]+>", "", win_match.group(1)).strip() if win_match else ""

    def _peek_site(self) -> Tuple[str, str, str, str]:
        """只读探测站点：返回 (账号, 等级, 当日事迹, 站点阶段)，绝不发起抽奖。"""
        session, headers, base = self._build_session()
        if not session:
            return "", "", "未找到站点 Cookie，请在站点管理中更新", "unknown"
        try:
            resp = session.get(
                urljoin(base, WHEEL_PATH), headers=headers, timeout=(4, 8), allow_redirects=True
            )
            resp.encoding = resp.apparent_encoding or "utf-8"
            html = resp.text
            if self._is_login_page(html, resp.url):
                return "", "", "站点 Cookie 已失效，请在站点管理中更新", "unknown"
            name, level = self._parse_username(html)
            phase_match = re.search(r'data-phase="([^"]+)"', html)
            phase = phase_match.group(1) if phase_match else "unknown"
            label = self._win_label(html)
            if phase == "won":
                note = f"今日奖励已到账：{label}" if label else "今日已抽奖（每日仅一抽）"
            elif phase == "ready":
                note = "今日尚未抽奖，等待定时任务执行"
            elif phase == "error":
                note = "站点转盘页面显示异常"
            else:
                note = f"站点转盘状态：{phase}"
            return name, level, note, phase
        except Exception as err:
            logger.debug(f"[DStudioWheel] 站点只读探测失败：{err}")
            return "", "", "", "unknown"
        finally:
            session.close()

    def _sync_today(self) -> None:
        """打开详情页时同步当天记录：补当天条目、滚动裁剪、必要时读一次站点状态。"""
        with self._sync_lock:
            now = time.time()
            if now - self._last_sync < 60:
                return
            self._last_sync = now
            with self._history_lock:
                history = self._load_history()
                history, item = self._ensure_today_item(history)
                name, level = self._account_parts()
                item["account"] = name
                item["level"] = level
                self._save_history(history)
                need_peek = not self._load_site_account().get("name") or not item.get("runs")
            if need_peek:
                name, level, note, phase = self._peek_site()
                if name:
                    self._save_site_account(name, level)
                if note:
                    with self._history_lock:
                        history = self._load_history()
                        history, item = self._ensure_today_item(history)
                        if phase == "won":
                            # 站点已抽（即使不是插件抽的）同样计入 1 次
                            item["draws"] = max(int(item.get("draws") or 0), 1)
                            if not item.get("runs"):
                                item["status"] = "already"
                        if not item.get("runs"):
                            item["message"] = note
                            item["time"] = self._now_time()
                        item["account"] = name or item.get("account") or self._account_label()
                        if level:
                            item["level"] = level
                        self._save_history(history)

    @staticmethod
    def _kpi(title: str, value: Any, icon: str, color: str) -> Dict[str, Any]:
        return {
            "component": "VCard",
            "props": {"class": "pa-3"},
            "content": [
                {"component": "VCardTitle", "props": {"class": "d-flex align-center text-subtitle-2"},
                 "content": [
                     {"component": "VIcon", "props": {"color": color, "class": "mr-2", "size": "18"}, "text": icon},
                     {"component": "span", "text": title},
                 ]},
                {"component": "VCardText", "props": {"class": "text-h6 font-weight-bold"},
                 "text": str(value if value not in (None, "") else "—")},
            ],
        }

    def get_page(self) -> Optional[List[Dict[str, Any]]]:
        """插件详情页：概览 KPI + 近 7 天循环抽奖记录。

        记录列表用 VCard + VRow/VCol 自绘（不依赖 VDataTable，部分 MoviePilot 前端版本不渲染该组件），
        始终铺满最近 7 个日历日：有记录的显示账号/等级/次数/事迹，无记录的置灰占位，实现可视化循环覆盖。
        """
        self._sync_today()
        history = self._load_history()
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        account, level = self._account_parts()
        by_date = {str(x.get("date")): x for x in history if x.get("date")}
        today_item = by_date.get(today, {})
        today_draws = int(today_item.get("draws") or 0)
        total_draws = sum(int(x.get("draws") or 0) for x in history)
        today_message = str(today_item.get("message") or "暂无记录")

        weekdays = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
        titles = ("日期", "账号", "等级", "抽奖次数", "当日事迹")
        col_specs = (
            {"cols": 6, "sm": 3, "md": 2},
            {"cols": 6, "sm": 3, "md": 3},
            {"cols": 6, "sm": 2, "md": 2},
            {"cols": 6, "sm": 2, "md": 2},
            {"cols": 12, "sm": 2, "md": 3},
        )

        header_row = {
            "component": "VRow",
            "props": {"class": "px-3 mb-1 d-none d-md-flex text-caption text-medium-emphasis"},
            "content": [
                {"component": "VCol", "props": dict(spec),
                 "content": [{"component": "div", "props": {"class": "py-1"}, "text": title}]}
                for spec, title in zip(col_specs, titles)
            ],
        }

        rows: List[Dict[str, Any]] = []
        for offset in range(HISTORY_DAYS):
            day = now - timedelta(days=offset)
            date_str = day.strftime("%Y-%m-%d")
            item: Optional[Dict[str, Any]] = by_date.get(date_str)
            is_today = offset == 0
            if item:
                row_account, row_level = self._split_label(str(item.get("account") or ""))
                row_level = str(item.get("level") or "").strip() or row_level or level
                row_account = row_account or account or "—"
            else:
                row_account, row_level = account or "—", level or "—"
            draws = int(item.get("draws") or 0) if item else 0
            message = (str(item.get("message") or "—") if item else "未抽奖")
            if draws > 0:
                icon, icon_color = "mdi-dice-multiple", "success"
            elif item:
                icon, icon_color = "mdi-clock-outline", "grey"
            else:
                icon, icon_color = "mdi-minus-circle-outline", "grey"
            strong = bool(item) and draws > 0
            muted = "" if strong else " text-medium-emphasis"
            date_note = "今天" if is_today else weekdays[day.weekday()]

            cells = [
                {"component": "div", "props": {"class": "d-flex align-baseline"}, "content": [
                    {"component": "span", "props": {"class": "text-subtitle-2 font-weight-bold"},
                     "text": date_str[5:]},
                    {"component": "span", "props": {
                        "class": "text-caption ml-2 " + ("text-primary font-weight-medium" if is_today else "text-medium-emphasis")},
                     "text": date_note},
                ]},
                {"component": "div", "props": {"class": "text-body-2" + muted}, "text": row_account},
                {"component": "div", "props": {"class": "text-body-2" + muted}, "text": row_level or "—"},
                {"component": "div", "props": {"class": "d-flex align-center"}, "content": [
                    {"component": "VIcon", "props": {"size": "16", "color": icon_color, "class": "mr-1"},
                     "text": icon},
                    {"component": "span", "props": {"class": "text-body-2 font-weight-medium" + muted},
                     "text": f"{draws} 次"},
                ]},
                {"component": "div", "props": {"class": "text-body-2" + muted}, "text": message},
            ]
            card_props: Dict[str, Any] = {"class": "mb-2", "rounded": "lg"}
            if is_today:
                card_props.update({"variant": "tonal", "color": "primary"})
            else:
                card_props.update({"variant": "outlined"})
            rows.append({
                "component": "VCard",
                "props": card_props,
                "content": [{
                    "component": "VCardText", "props": {"class": "py-2 px-3"},
                    "content": [{
                        "component": "VRow", "props": {"align": "center"},
                        "content": [
                            {"component": "VCol", "props": dict(spec), "content": [cell]}
                            for spec, cell in zip(col_specs, cells)
                        ],
                    }],
                }],
            })

        return [
            {"component": "VRow", "content": [
                {"component": "VCol", "props": {"cols": 12, "md": 3},
                 "content": [self._kpi("账号", account, "mdi-account", "primary")]},
                {"component": "VCol", "props": {"cols": 12, "md": 3},
                 "content": [self._kpi("等级", level or "—", "mdi-shield-star-outline", "info")]},
                {"component": "VCol", "props": {"cols": 12, "md": 3},
                 "content": [self._kpi("今日抽奖次数", today_draws, "mdi-dice-multiple", "success")]},
                {"component": "VCol", "props": {"cols": 12, "md": 3},
                 "content": [self._kpi(f"近 {HISTORY_DAYS} 天抽奖", total_draws, "mdi-chart-line", "warning")]},
            ]},
            {"component": "VCard", "props": {"class": "mt-3"}, "content": [
                {"component": "VCardTitle", "props": {"class": "d-flex align-center flex-wrap"}, "content": [
                    {"component": "VIcon", "props": {"color": "success", "class": "mr-2"}, "text": "mdi-history"},
                    {"component": "span", "text": "抽奖记录"},
                    {"component": "span", "props": {"class": "text-caption text-medium-emphasis ml-3"},
                     "text": f"近 {HISTORY_DAYS} 天 · 每天一条 · 循环覆盖"},
                ]},
                {"component": "VCardText", "content": [
                    {"component": "VAlert", "props": {
                        "type": "info", "variant": "tonal", "class": "mb-3",
                        "text": f"日期 {today}　{today_message}",
                    }},
                    header_row,
                    *rows,
                    {"component": "div", "props": {"class": "text-caption text-medium-emphasis mt-1"},
                     "text": f"仅保留最近 {HISTORY_DAYS} 个日历日，第 {HISTORY_DAYS + 1} 天自动覆盖最早一条；每天 0 点重置，每日仅一抽。"},
                ]},
            ]},
        ]

    def get_form(self) -> Tuple[Optional[List[Dict[str, Any]]], Dict[str, Any]]:
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [{"component": "VSwitch", "props": {"model": "enabled", "label": "启用插件"}}],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [{"component": "VSwitch", "props": {"model": "auto_signin", "label": "未签到时自动签到"}}],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [{"component": "VSwitch", "props": {"model": "notify", "label": "发送结果通知"}}],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [{"component": "VSwitch", "props": {"model": "onlyonce", "label": "立即运行一次"}}],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "account",
                                        "label": "账号（详情页展示用，可含等级）",
                                        "hint": "例如 15757561678 或 15757561678Power User；留空则自动读取站点登录账号，不会保存密码或 Cookie",
                                        "persistent-hint": True,
                                    },
                                }],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "cron",
                                        "label": "每日执行时间（五段 Cron）",
                                        "hint": "站点每日 0 点（北京时间）重置，默认 0 点 10 分执行",
                                        "persistent-hint": True,
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "site_domain",
                                        "label": "站点域名",
                                        "hint": "优先读取 MoviePilot 站点管理中该域名的 Cookie 与 UA",
                                        "persistent-hint": True,
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [{
                                    "component": "VTextField",
                                    "props": {
                                        "model": "ua",
                                        "label": "自定义 User-Agent（可选）",
                                        "hint": "留空则使用站点配置或默认值",
                                        "persistent-hint": True,
                                    },
                                }],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [{
                                    "component": "VTextarea",
                                    "props": {
                                        "model": "cookie",
                                        "label": "覆盖 Cookie（可选，留空自动读取站点配置）",
                                        "rows": 2,
                                        "hint": "无需填写密码；建议保持留空并在站点管理中维护 Cookie",
                                        "persistent-hint": True,
                                    },
                                }],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 6},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {"model": "use_proxy", "label": "使用网络代理"},
                                    },
                                    {
                                        "component": "VTextField",
                                        "props": {"model": "proxy_url", "label": "代理地址（可选）", "hint": "留空使用全局 PROXY_HOST"},
                                    },
                                ],
                            },
                        ],
                    },
                ],
            }
        ], dict(DEFAULTS)

    def _notify(self, title: str, text: str) -> None:
        if not self._config.get("notify"):
            return
        try:
            self.post_message(mtype=MessageType.Plugin, title=title, text=text)
        except Exception as err:
            logger.warning(f"[DStudioWheel] 通知发送失败：{err}")

    def _build_session(self) -> Tuple[Optional[requests.Session], Optional[Dict[str, str]], Optional[str]]:
        domain = str(self._config.get("site_domain") or "dstudio.me").strip()
        parsed_domain = domain.split("/")[0].lower()
        if parsed_domain != "dstudio.me":
            logger.error("[DStudioWheel] 仅支持 dstudio.me 站点")
            return None, None, "仅支持 dstudio.me 站点"

        base = "https://" + parsed_domain
        cookie = str(self._config.get("cookie") or "").replace("\r", " ").replace("\n", " ").strip()
        ua = str(self._config.get("ua") or "").strip()
        proxy = ""

        site = None
        try:
            site = SiteOper().get_by_domain(parsed_domain)
        except Exception as err:
            logger.warning(f"[DStudioWheel] 读取站点配置失败：{err}")

        if site:
            if not cookie:
                cookie = str(site.cookie or "").replace("\r", " ").replace("\n", " ").strip()
            if not ua:
                ua = str(site.ua or "").strip()
            if not self._config.get("use_proxy") and site.proxy == 1:
                proxy = str(getattr(settings, "PROXY_HOST", "") or "").strip()

        if self._config.get("use_proxy"):
            proxy = str(self._config.get("proxy_url") or "").strip() or str(getattr(settings, "PROXY_HOST", "") or "").strip()
        if not ua:
            ua = DEFAULT_UA
        if not cookie:
            logger.error("[DStudioWheel] 未找到站点 Cookie，请在 MoviePilot 站点管理中更新 Depth Studio Cookie")
            return None, None, "未找到 Depth Studio 站点 Cookie"

        session = requests.Session()
        session.trust_env = False
        if proxy:
            session.proxies = {"http": proxy, "https": proxy}
        headers = {
            "User-Agent": ua,
            "Cookie": cookie,
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        return session, headers, base

    @staticmethod
    def _is_login_page(html: str, url: str) -> bool:
        return "login.php" in url or any(marker in html for marker in LOGIN_MARKERS[:2])

    def _get_page(self, session: requests.Session, headers: Dict[str, str], base: str, path: str) -> Optional[str]:
        resp = session.get(
            urljoin(base, path),
            headers=headers,
            timeout=(8, 20),
            allow_redirects=True,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"页面 {path} 返回 HTTP {resp.status_code}")
        resp.encoding = resp.apparent_encoding or "utf-8"
        if self._is_login_page(resp.text, resp.url):
            raise RuntimeError("站点 Cookie 已失效，请更新 Depth Studio Cookie")
        return resp.text

    def _ensure_signed_in(self, session: requests.Session, headers: Dict[str, str], base: str) -> bool:
        """确保今日已签到；如未签到且允许自动签到，则提交签到表单。"""
        html = self._get_page(session, headers, base, ATTENDANCE_PATH)
        if any(marker in html for marker in SIGNED_MARKERS):
            return True
        if not self._config.get("auto_signin"):
            logger.info("[DStudioWheel] 今日尚未签到，按配置跳过抽奖")
            return False

        form = _find_form(html, "attendance.php")
        if not form:
            logger.warning("[DStudioWheel] 签到页未找到签到表单，跳过抽奖")
            return False
        action, inner = form
        fields = _form_fields(inner)
        # 泛化提取签到提交按钮，避免依赖站点固定字段名
        for tag in _INPUT_RE.findall(inner):
            attrs = _attrs(tag)
            if (attrs.get("type") or "").lower() in ("submit", "button"):
                if "签到" in attrs.get("value", ""):
                    fields[attrs.get("name") or "submit"] = attrs.get("value", "签到")
        post_headers = dict(headers)
        post_headers.update({
            "Referer": urljoin(base, ATTENDANCE_PATH),
            "Origin": base,
        })
        resp = session.post(urljoin(base, action or ATTENDANCE_PATH), data=fields, headers=post_headers, timeout=(8, 20))
        if resp.status_code != 200:
            logger.error(f"[DStudioWheel] 签到提交返回 HTTP {resp.status_code}")
            return False
        resp.encoding = resp.apparent_encoding or "utf-8"
        verify_html = self._get_page(session, headers, base, ATTENDANCE_PATH)
        if not any(marker in verify_html for marker in SIGNED_MARKERS):
            logger.warning("[DStudioWheel] 签到提交后未检测到已签到状态，跳过抽奖")
            return False
        logger.info("[DStudioWheel] 今日签到成功")
        return True

    def _draw_once(self, session: requests.Session, headers: Dict[str, str], base: str) -> Dict[str, Any]:
        html = self._get_page(session, headers, base, WHEEL_PATH)
        phase_match = re.search(r'data-phase="([^"]+)"', html)
        phase = phase_match.group(1) if phase_match else "unknown"
        reset_match = re.search(r'data-reset-in="(\d+)"', html)
        reset_in = reset_match.group(1) if reset_match else ""

        if phase == "won":
            label = self._win_label(html)
            return {
                "status": "already",
                "message": f"今日奖励已到账：{label}" if label else "今日已抽过奖，跳过（每日仅一抽）",
            }
        if phase == "error":
            err = re.search(r'class="mw-error"[^>]*>.*?<span>(.*?)</span>', html, re.S)
            return {"status": "error", "message": f"站点显示异常：{re.sub(r'<[^>]+>', '', err.group(1)).strip() if err else '请刷新页面确认结果'}"}
        if phase == "spinning":
            return {"status": "error", "message": "站点正在抽奖中，稍后重试"}
        if phase != "ready":
            return {"status": "error", "message": f"未知页面状态：{phase}（距重置 {reset_in}s）"}

        form = _find_form(html, "magic-wheel.php", "mw-ticket")
        if not form:
            return {"status": "error", "message": "未找到魔力转盘表单，站点页面可能已更新"}
        action, inner = form
        fields = _form_fields(inner)
        hidden_like = {k: v for k, v in fields.items() if k != "panel"}
        if not hidden_like or any(not v for v in hidden_like.values()):
            return {"status": "error", "message": "未获取到有效抽奖票据，已中止以避免无效提交"}

        post_headers = dict(headers)
        post_headers.update({
            "Accept": "application/json",
            "Referer": urljoin(base, WHEEL_PATH),
            "Origin": base,
        })
        resp = session.post(
            urljoin(base, action or WHEEL_PATH),
            data=fields,
            headers=post_headers,
            timeout=(8, 20),
            allow_redirects=False,
        )
        try:
            result = resp.json()
        except ValueError:
            return {"status": "error", "message": f"抽奖接口返回非 JSON（HTTP {resp.status_code}）"}
        if not resp.ok or not isinstance(result, dict):
            return {"status": "error", "message": str(result.get("error") or f"抽奖失败（HTTP {resp.status_code}）")}
        slot = result.get("slot")
        if not isinstance(slot, int) or isinstance(slot, bool) or not 0 <= slot < 8:
            return {"status": "error", "message": str(result.get("error") or "抽奖响应数据无效")}

        # 以页面最终状态复核，确保奖励确实到账
        verify_html = self._get_page(session, headers, base, WHEEL_PATH)
        win_match = re.search(r'class="mw-win"[^>]*>.*?<span>(.*?)</span>', verify_html, re.S)
        label = re.sub(r"<[^>]+>", "", win_match.group(1)).strip() if win_match else str(result.get("label") or "未知奖励")
        return {
            "status": "drawn",
            "message": f"抽中 {label}（扇区 {slot}）",
            "label": label,
            "balance": result.get("balance"),
            "cards": result.get("cards"),
            "time": result.get("time"),
        }

    def daily_draw(self, manual: bool = False) -> Dict[str, Any]:
        """每日一抽主流程：签到检查 -> 读取票据 -> 单次提交 -> 通知。"""
        if not self._lock.acquire(blocking=False):
            logger.info("[DStudioWheel] 已有抽奖任务在执行，跳过本次触发")
            return {"status": "busy", "message": "任务执行中"}
        try:
            session, headers, base = self._build_session()
            label = "手动触发" if manual else "定时任务"
            if not session:
                outcome = {"status": "error", "message": "未找到有效站点 Cookie"}
                self._notify("Depth Studio 魔力转盘", "抽奖未执行：未找到有效站点 Cookie")
                self._record_event(outcome, label)
                return outcome

            try:
                if not self._ensure_signed_in(session, headers, base):
                    outcome = {"status": "skipped", "message": "今日未签到，按配置跳过抽奖"}
                else:
                    outcome = self._draw_once(session, headers, base)
            except requests.RequestException as err:
                logger.error(f"[DStudioWheel] 网络请求失败：{err}")
                outcome = {"status": "error", "message": f"网络异常：{err}"}
            except RuntimeError as err:
                logger.error(f"[DStudioWheel] {err}")
                outcome = {"status": "error", "message": str(err)}
            except Exception as err:
                logger.exception("[DStudioWheel] 抽奖执行异常")
                outcome = {"status": "error", "message": f"执行异常：{err}"}

            logger.info(f"[DStudioWheel] {label}：{outcome['message']}")
            self._record_event(outcome, label)
            if manual or outcome.get("status") in ("drawn", "error"):
                self._notify("Depth Studio 魔力转盘", f"{label}：{outcome['message']}")
            return outcome
        finally:
            session.close() if session else None
            self._lock.release()
