"""影巢签到（RE0） - MoviePilot V3 原生插件

参考 MoviePilot-Plugins/plugins.v3/dian115sign（癫影签到·焕新版 V3）的架构：
  - _PluginBase + config_form.py + pyproject.toml
  - get_form / get_state / get_service(CronTrigger) / get_page / get_api
  - 失败按间隔重试 + 通知 + 本地签到记录

针对 re0.me（影巢 / HDHive）当前站点的实际链路：
  - 登录：Next.js Server Action（POST /login, next-action=<login action>），
    密码以 base64 传输并带 password_transport=base64
  - 签到：Next.js Server Action（POST /, next-action=<checkIn action>），
    body 为 [false]（每日签到）或 [true]（赌狗签到）
  - 说明：站点已对 /api/customer/user/checkin 等接口强制请求签名（X-HDH-Enc），
    纯 API 方式会返回 401 missing_signature，故采用网页同款 Server Action 链路
  - 站点常态化屏蔽中国大陆 IP，必须配置可用的海外代理
"""

import base64
import json
import re
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from apscheduler.triggers.cron import CronTrigger
from app.sdk.config import settings
from app.sdk.logging import logger
from app.schemas.types import EventType, MessageType as NotificationType
from app.sdk.plugin import _PluginBase

try:
    from curl_cffi import requests as curl_requests
    HAS_CURL_CFFI = True
except Exception:  # pragma: no cover
    curl_requests = None  # type: ignore
    HAS_CURL_CFFI = False

import requests

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass


class Re0Sign(_PluginBase):
    """影巢签到（RE0）自动签到插件"""

    plugin_name = "影巢签到（RE0）"
    plugin_desc = "影巢 re0.me 每日自动签到：账号密码自动登录、普通/赌狗签到、失败重试、代理支持、结果通知与签到记录"
    plugin_icon = "https://raw.githubusercontent.com/Fangzuzuzu/MoviePilot-Plugins/main/icons/hdhive.png"
    plugin_version = "1.0.0"
    plugin_author = "WorkBuddy"
    author_url = ""
    plugin_config_prefix = "re0sign_"
    plugin_order = 0
    auth_level = 2

    DEFAULT_BASE_URL = "https://re0.me"
    DEFAULT_CRON = "30 8 * * *"

    # 从 re0.me 前端 chunk 中解析出的 Server Action ID；运行时会优先动态解析
    DEFAULT_LOGIN_ACTION = "6085ed05de05b0e7642ffa8a208c27307d4dae3601"
    DEFAULT_CHECKIN_ACTION = "4035ea1f3d636dc87ddf10196c2103e4c8b9d442c2"

    IMPERSONATE_CHAIN = ["chrome124", "chrome131", "chrome120", "edge101", "safari17_0"]

    COOKIE_DATA_KEY = "re0sign_cookie"
    ACTIONS_DATA_KEY = "re0sign_actions"
    RECORDS_DATA_KEY = "re0sign_records"
    ATTEMPTS_DATA_KEY = "re0sign_attempts"

    RETRY_MAX = 5
    RETRY_INTERVAL_MIN = 1
    RETRY_INTERVAL_MAX = 240

    ALREADY_KEYWORDS = (
        "已经签到", "签到过", "已签到", "明天再来", "重复签到", "今日已", "already",
    )
    AUTH_ERROR_KEYWORDS = (
        "未登录", "登录已过期", "登录失效", "未授权", "unauthorized",
        "token", "csrf", "401", "403", "expired",
    )

    def __init__(self):
        super().__init__()
        self._enabled = False
        self._notify = True
        self._username = ""
        self._password = ""
        self._cookie = ""
        self._base_url = self.DEFAULT_BASE_URL
        self._sign_mode = "daily"
        self._cron = self.DEFAULT_CRON
        self._retry = 2
        self._retry_interval = 10
        self._proxy = ""
        self._use_system_proxy = False
        self._login_action = ""
        self._checkin_action = ""
        self._onlyonce = False

        self._sign_lock = threading.Lock()
        self._stopped = False
        self._retry_timer: Optional[threading.Timer] = None
        self._retry_generation = 0
        self._retry_next_at = 0.0
        self._attempts_today: Optional[dict] = None
        self._actions_cache: Optional[dict] = None
        self._action_discovery_done = False

    # ------------------------------------------------------------------
    # MoviePilot V3 生命周期与元数据
    # ------------------------------------------------------------------
    def init_plugin(self, config: dict = None):
        resume_at = self._cancel_retry()
        self._stopped = False
        self._actions_cache = None
        self._action_discovery_done = False
        if config:
            self._enabled = bool(config.get("enabled"))
            self._notify = config.get("notify")
            self._notify = True if self._notify is None else bool(self._notify)
            self._username = (config.get("username") or "").strip()
            self._password = config.get("password") or ""
            self._cookie = (config.get("cookie") or "").strip()
            self._base_url = (config.get("base_url") or self.DEFAULT_BASE_URL).strip().rstrip("/") or self.DEFAULT_BASE_URL
            self._sign_mode = "gamble" if config.get("sign_mode") == "gamble" else "daily"
            self._cron = (config.get("cron") or self.DEFAULT_CRON).strip() or self.DEFAULT_CRON
            self._retry = self._clamp_int(config.get("retry"), 2, 0, self.RETRY_MAX)
            self._retry_interval = self._clamp_int(config.get("retry_interval"), 10, 1, self.RETRY_INTERVAL_MAX)
            self._proxy = (config.get("proxy") or "").strip()
            self._use_system_proxy = bool(config.get("use_system_proxy", False))
            self._login_action = (config.get("login_action") or "").strip()
            self._checkin_action = (config.get("checkin_action") or "").strip()
            self._onlyonce = bool(config.get("onlyonce"))

        if resume_at and self._enabled and self._retry > 0:
            self._arm_retry(max(5.0, resume_at - time.time()), "影巢配置已更新，恢复待执行的重试")

        if self._onlyonce:
            self._onlyonce = False
            self.__update_config()
            try:
                self._sign_job(manual=True)
            except Exception as e:
                logger.error(f"影巢手动签到失败：{e}")

    def __update_config(self):
        self.update_config({
            "enabled": self._enabled,
            "notify": self._notify,
            "username": self._username,
            "password": self._password,
            "cookie": self._cookie,
            "base_url": self._base_url,
            "sign_mode": self._sign_mode,
            "cron": self._cron,
            "retry": self._retry,
            "retry_interval": self._retry_interval,
            "proxy": self._proxy,
            "use_system_proxy": self._use_system_proxy,
            "login_action": self._login_action,
            "checkin_action": self._checkin_action,
            "onlyonce": self._onlyonce,
        })

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        from .config_form import build_form
        return build_form()

    def get_state(self) -> bool:
        return bool(self._enabled and self._has_credential())

    def _has_credential(self) -> bool:
        return bool(self._cookie or (self._username and self._password))

    def stop_service(self):
        """停用或重载插件时取消待执行的延迟重试"""
        self._stopped = True
        self._cancel_retry()

    def get_service(self) -> List[Dict[str, Any]]:
        if not self.get_state():
            return []
        return [
            {
                "id": "Re0Sign",
                "name": "影巢自动签到",
                "trigger": CronTrigger.from_crontab(self._cron),
                "func": self._sign_job,
                "kwargs": {},
            }
        ]

    def get_command(self) -> List[Dict[str, Any]]:
        return [
            {
                "cmd": "/re0_sign",
                "event": EventType.PluginAction,
                "desc": "影巢立即签到",
                "category": "",
                "data": {"action": "re0_sign"},
            }
        ]

    def get_api(self) -> List[Dict[str, Any]]:
        return [
            {"path": "/signin", "endpoint": self._api_signin, "methods": ["POST"], "auth": "bear"},
            {"path": "/account", "endpoint": self._api_account, "methods": ["GET"], "auth": "bear"},
            {"path": "/workbench", "endpoint": self._api_workbench, "methods": ["GET"], "auth": "bear"},
        ]

    # ------------------------------------------------------------------
    # 页面 / API
    # ------------------------------------------------------------------
    def get_page(self) -> List[dict]:
        records = self._load_records()
        account = self._load_account()
        today = datetime.now().strftime("%Y-%m-%d")
        today_records = [r for r in records if r.get("date") == today]
        success_days = len({r.get("date") for r in records if r.get("ok")})
        total_award = sum(int(r.get("award") or 0) for r in records if r.get("ok") and not r.get("already"))

        def kpi(title: str, value: Any, icon: str, color: str) -> dict:
            return {
                "component": "VCard",
                "props": {"class": "pa-3"},
                "content": [
                    {"component": "VCardTitle", "props": {"class": "d-flex align-center text-subtitle-2"},
                     "content": [
                         {"component": "VIcon", "props": {"color": color, "class": "mr-2", "size": "18"}, "text": icon},
                         {"component": "span", "text": title},
                     ]},
                    {"component": "VCardText", "props": {"class": "text-h5 font-weight-bold"},
                     "text": str(value if value not in (None, "") else "—")},
                ],
            }

        headers = [
            {"title": "日期", "key": "date"},
            {"title": "时间", "key": "time"},
            {"title": "模式", "key": "mode"},
            {"title": "结果", "key": "result"},
            {"title": "积分", "key": "award"},
            {"title": "说明", "key": "message"},
        ]
        items = []
        for r in records[:60]:
            items.append({
                "date": r.get("date", ""),
                "time": r.get("time", ""),
                "mode": "赌狗签" if r.get("mode") == "gamble" else "每日签",
                "result": "已签到" if r.get("already") else ("成功" if r.get("ok") else "失败"),
                "award": r.get("award") if r.get("award") is not None else "—",
                "message": r.get("message", ""),
            })

        return [
            {"component": "VRow", "content": [
                {"component": "VCol", "props": {"cols": 12, "md": 3}, "content": [
                    kpi("账号", account.get("username") or (self._username or "未登录"), "mdi-account", "primary")]},
                {"component": "VCol", "props": {"cols": 12, "md": 3}, "content": [
                    kpi("当前积分", account.get("points", "—"), "mdi-coin", "warning")]},
                {"component": "VCol", "props": {"cols": 12, "md": 3}, "content": [
                    kpi("累计签到天数", account.get("signin_days_total", "—"), "mdi-calendar-check", "success")]},
                {"component": "VCol", "props": {"cols": 12, "md": 3}, "content": [
                    kpi("本地成功天数", success_days, "mdi-chart-line", "info")]},
            ]},
            {"component": "VCard", "props": {"class": "mt-3"}, "content": [
                {"component": "VCardTitle", "props": {"class": "d-flex align-center"},
                 "content": [
                     {"component": "VIcon", "props": {"color": "success", "class": "mr-2"}, "text": "mdi-history"},
                     {"component": "span", "text": "签到记录"},
                 ]},
                {"component": "VCardText", "content": [
                    {"component": "VAlert", "props": {
                        "type": "info", "variant": "tonal", "class": "mb-3",
                        "text": f"今日已尝试 {len(today_records)} 次 · 累计获得 {total_award:+d} 积分 · 站点 {self._base_url}",
                    }},
                    {"component": "VDataTable", "props": {
                        "headers": headers, "items": items, "density": "compact",
                        "items-per-page": 15, "hide-default-footer": False,
                    }},
                ]},
            ]},
        ]

    def _api_signin(self) -> Dict[str, Any]:
        if not self._has_credential():
            return {"ok": False, "msg": "未配置用户名/密码或 Cookie"}
        if not self._sign_lock.acquire(blocking=False):
            return {"ok": False, "msg": "已有签到任务在执行"}
        try:
            return self._sign_attempt(manual=True)
        finally:
            self._sign_lock.release()

    def _api_account(self) -> Dict[str, Any]:
        try:
            session = self._ensure_session()
            return {"ok": True, "account": self._fetch_account(session) or {}}
        except Exception as e:
            return {"ok": False, "msg": str(e)}

    def _api_workbench(self) -> Dict[str, Any]:
        return {
            "records": self._load_records(),
            "account": self._load_account(),
            "enabled": bool(self._enabled),
            "configured": self._has_credential(),
            "sign_mode": self._sign_mode,
            "cron": self._cron,
            "base_url": self._base_url,
            "today": datetime.now().strftime("%Y-%m-%d"),
            "running": self._sign_lock.locked(),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    # ------------------------------------------------------------------
    # 定时 / 手动签到主流程
    # ------------------------------------------------------------------
    def _sign_job(self, manual: bool = False, retrying: bool = False):
        if self._stopped:
            logger.info("影巢签到：插件已停止，取消本次签到")
            return None
        if not self._has_credential():
            logger.warning("影巢签到：未配置账号密码或 Cookie")
            return None
        if not manual and not self._enabled:
            return None
        if not self._sign_lock.acquire(blocking=False):
            logger.info("影巢签到：已有签到任务在执行，跳过本次触发")
            return None
        try:
            return self._sign_attempt(manual=manual, retrying=retrying)
        finally:
            self._sign_lock.release()

    def _sign_attempt(self, manual: bool = False, retrying: bool = False) -> Dict[str, Any]:
        self._increment_attempts()
        attempt = self._attempts()
        logger.info(f"影巢签到：开始第 {attempt} 次尝试（模式={self._sign_mode}，手动={manual}）")
        result: Dict[str, Any] = {
            "ok": False, "already": False, "award": None, "message": "",
            "mode": self._sign_mode, "attempts": attempt,
            "date": datetime.now().strftime("%Y-%m-%d"),
            "time": datetime.now().strftime("%H:%M:%S"),
        }

        auth_invalidated = False
        try:
            session = self._ensure_session()
            checkin_action = self._get_action("checkin")
            response = self._post_action(session, checkin_action, [self._sign_mode == "gamble"])
            result = self._parse_action_response(response, result)

            # 若是鉴权失效，且配置了账号密码，则重新登录后再试一次
            if not result["ok"] and not result["already"] and self._is_auth_error(result["message"]):
                if self._cookie:
                    result["message"] = f"{result['message']}（手动 Cookie 可能已过期，请重新复制）"
                elif self._username and self._password:
                    logger.info("影巢签到：检测到登录态失效，重新登录后再试一次")
                    self._clear_cached_cookie()
                    auth_invalidated = True
                    session = self._login()
                    action = self._get_action("checkin", force_discover=True)
                    response = self._post_action(session, action, [self._sign_mode == "gamble"])
                    result = self._parse_action_response(response, result)
                    result["attempts"] = attempt

            # 成功后尝试拉取账号信息（只读，失败不影响签到结论）
            if result["ok"]:
                try:
                    account = self._fetch_account(session)
                    if account:
                        self._save_account(account)
                        result["points"] = account.get("points")
                        result["username"] = account.get("username")
                except Exception as e:
                    logger.debug(f"影巢读取账号信息失败（不影响签到）：{e}")
                self._reset_attempts()

            self._save_record(result)
        except Exception as e:
            result["ok"] = False
            result["message"] = f"签到异常：{type(e).__name__}: {e}"
            logger.error(f"影巢签到异常：{e}")

        if result["ok"]:
            status = "今日已签到" if result["already"] else f"签到成功，获得 {result.get('award', '—')} 积分"
            logger.info(f"影巢签到：{status}")
        else:
            logger.warning(f"影巢签到失败：{result['message']}")
            stop_reason = ""
            if self._failure_is_final(result["message"], auth_invalidated=auth_invalidated):
                stop_reason = "凭据或权限错误"
            elif self._schedule_retry(attempt, result["message"]):
                stop_reason = f"{self._retry_interval} 分钟后自动重试"
            else:
                stop_reason = "今日重试次数已用尽"
            result["stop_reason"] = stop_reason

        if self._notify:
            try:
                self._send_notify(result)
            except Exception as e:
                logger.error(f"影巢通知发送失败：{e}")
        return result

    def _parse_action_response(self, resp: Any, result: dict) -> dict:
        status_code = getattr(resp, "status_code", 0)
        text = getattr(resp, "text", "") or ""
        if status_code == 403:
            result["message"] = "HTTP 403（Cloudflare 拦截），请检查代理出口是否为非大陆 IP"
            return result
        if status_code >= 400 and not text:
            result["message"] = f"HTTP {status_code}，响应为空"
            return result

        payload = self._extract_rsc_action_payload(text)
        if payload is None:
            result["message"] = f"无法解析签到响应（HTTP {status_code}）：{text[:180]}"
            return result

        error = payload.get("error")
        response = payload.get("response")
        if isinstance(error, dict):
            msg = error.get("description") or error.get("message") or "签到失败"
            result["message"] = msg
            if any(k in msg for k in self.ALREADY_KEYWORDS):
                result["ok"] = True
                result["already"] = True
                result["award"] = 0
            elif "积分不足" in msg or "黑名单" in msg or "封禁" in msg:
                result["ok"] = False
            return result

        if isinstance(response, dict):
            msg = response.get("message") or response.get("description") or "签到成功"
            result["message"] = msg
            checked_in = response.get("checked_in")
            if checked_in is False:
                result["ok"] = True
                result["already"] = True
                result["award"] = 0
            elif any(k in msg for k in self.ALREADY_KEYWORDS):
                result["ok"] = True
                result["already"] = True
                result["award"] = 0
            else:
                award = response.get("points")
                if award is None:
                    m = re.search(r"(-?\d+)\s*积分", msg)
                    award = int(m.group(1)) if m else None
                result["ok"] = True
                result["already"] = False
                result["award"] = award
            return result

        # 兼容直接返回 success/message 的 JSON 结构
        if payload.get("success") is True:
            msg = payload.get("message") or "签到成功"
            result["ok"] = True
            result["message"] = msg
            result["award"] = payload.get("points")
            if any(k in msg for k in self.ALREADY_KEYWORDS):
                result["already"] = True
                result["award"] = 0
            return result

        result["message"] = f"签到未返回成功结果：{json.dumps(payload, ensure_ascii=False)[:200]}"
        return result

    @staticmethod
    def _extract_rsc_action_payload(text: str) -> Optional[dict]:
        """Next.js Server Action 响应首行形如 1:{"error":...} 或 1:{"response":...}"""
        for line in text.splitlines():
            m = re.match(r"^[0-9a-fA-F]{1,3}:(\{.*\})\s*$", line)
            if not m:
                continue
            try:
                obj = json.loads(m.group(1))
            except Exception:
                continue
            if isinstance(obj, dict) and any(k in obj for k in ("error", "response", "success")):
                return obj
        # 兜底：整段 JSON
        stripped = text.strip()
        if stripped.startswith("{"):
            try:
                obj = json.loads(stripped)
                if isinstance(obj, dict):
                    return obj
            except Exception:
                pass
        return None

    # ------------------------------------------------------------------
    # HTTP / 登录 / Action 发现
    # ------------------------------------------------------------------
    def _proxies(self) -> dict:
        """返回 curl_cffi 使用的代理字典；空字典表示显式禁用环境代理。"""
        if self._use_system_proxy:
            raw = getattr(settings, "PROXY", None)
            parsed = self._normalize_proxy(raw)
            if parsed:
                return parsed
            # 系统代理开启但未配置时，显式禁用环境代理，避免误走屏蔽 IP
            return {}
        if self._proxy:
            return {"http": self._proxy, "https": self._proxy}
        return {}

    @staticmethod
    def _normalize_proxy(raw: Any) -> dict:
        if not raw:
            return {}
        if isinstance(raw, str):
            return {"http": raw.strip(), "https": raw.strip()}
        if isinstance(raw, dict):
            url = raw.get("https") or raw.get("http")
            if url:
                return {"http": raw.get("http") or url, "https": url}
            return {}
        http = getattr(raw, "http", None)
        https = getattr(raw, "https", None)
        url = https or http
        if url:
            return {"http": http or url, "https": url}
        return {}

    def _new_session(self, impersonate: str) -> Any:
        proxies = self._proxies()
        if HAS_CURL_CFFI:
            return curl_requests.Session(impersonate=impersonate, proxies=proxies)
        return requests.Session()

    def _request(self, session: Any, method: str, url: str, **kwargs) -> Any:
        kwargs.setdefault("timeout", 30)
        if HAS_CURL_CFFI:
            kwargs.setdefault("proxies", self._proxies())
            kwargs.setdefault("verify", False)
            return session.request(method, url, **kwargs)
        kwargs.setdefault("proxies", self._proxies())
        kwargs.setdefault("verify", False)
        return session.request(method, url, **kwargs)

    def _request_with_fallback(self, method: str, url: str, session: Any = None, **kwargs) -> Tuple[Any, Any]:
        """按浏览器指纹链重试，规避 Cloudflare TLS 指纹拦截。"""
        last_err: Optional[Exception] = None
        for idx, impersonate in enumerate(self.IMPERSONATE_CHAIN):
            try:
                sess = session if (session is not None and idx == 0) else self._new_session(impersonate)
                resp = self._request(sess, method, url, **kwargs)
                if getattr(resp, "status_code", 0) == 403 and idx + 1 < len(self.IMPERSONATE_CHAIN):
                    logger.debug(f"影巢 {method} {url} 遇到 403，切换指纹 {self.IMPERSONATE_CHAIN[idx + 1]}")
                    continue
                return sess, resp
            except Exception as e:
                last_err = e
                logger.debug(f"影巢 {method} {url} 指纹 {impersonate} 失败：{e}")
        if last_err:
            raise last_err
        return None, None

    def _cookie_dict(self, session: Any, resp: Any = None) -> Dict[str, str]:
        cookies: Dict[str, str] = {}
        try:
            cookies.update(session.cookies.get_dict() or {})
        except Exception:
            pass
        if resp is not None:
            try:
                cookies.update(resp.cookies.get_dict() or {})
            except Exception:
                pass
            try:
                headers = resp.headers
                get_list = getattr(headers, "get_list", None)
                raw_list = get_list("set-cookie") if callable(get_list) else [headers.get("set-cookie", "")]
                for raw in raw_list:
                    if not raw:
                        continue
                    part = raw.split(";", 1)[0]
                    if "=" in part:
                        k, v = part.split("=", 1)
                        cookies[k.strip()] = v.strip()
            except Exception:
                pass
        return cookies

    @staticmethod
    def _cookie_to_string(cookies: Dict[str, str]) -> str:
        keys = ["token", "refresh_token", "csrf_access_token", "hdh_uid", "hdh_sa_token", "hdh_locale"]
        ordered = [(k, cookies[k]) for k in keys if cookies.get(k)]
        ordered += [(k, v) for k, v in cookies.items() if k not in keys and v]
        return "; ".join(f"{k}={v}" for k, v in ordered)

    @staticmethod
    def _string_to_cookie(cookie_str: str) -> Dict[str, str]:
        result: Dict[str, str] = {}
        for item in (cookie_str or "").split(";"):
            if "=" in item:
                k, v = item.strip().split("=", 1)
                if k.strip():
                    result[k.strip()] = v.strip()
        return result

    @staticmethod
    def _jwt_exp(token: str) -> Optional[float]:
        try:
            parts = token.split(".")
            if len(parts) < 2:
                return None
            seg = parts[1]
            seg += "=" * (-len(seg) % 4)
            payload = json.loads(base64.urlsafe_b64decode(seg).decode("utf-8"))
            exp = payload.get("exp")
            return float(exp) if exp else None
        except Exception:
            return None

    def _load_cached_cookie(self) -> Dict[str, str]:
        try:
            data = self.get_data(self.COOKIE_DATA_KEY)
            if isinstance(data, dict):
                return {str(k): str(v) for k, v in data.items() if v}
            if isinstance(data, str):
                return self._string_to_cookie(data)
        except Exception as e:
            logger.debug(f"影巢读取缓存 Cookie 失败：{e}")
        return {}

    def _save_cached_cookie(self, cookies: Dict[str, str]):
        try:
            self.save_data(self.COOKIE_DATA_KEY, cookies)
        except Exception as e:
            logger.warning(f"影巢保存 Cookie 失败：{e}")

    def _clear_cached_cookie(self):
        try:
            self.save_data(self.COOKIE_DATA_KEY, {})
        except Exception:
            pass

    def _ensure_session(self) -> Any:
        """准备已登录会话：手动 Cookie → 缓存 Cookie → 账号密码自动登录。"""
        if self._cookie:
            cookies = self._string_to_cookie(self._cookie)
            if not cookies.get("token"):
                raise ValueError("手动 Cookie 缺少 token 字段，请重新复制完整 Cookie")
            session = self._new_session(self.IMPERSONATE_CHAIN[0])
            for k, v in cookies.items():
                self._set_cookie(session, k, v)
            return session

        cached = self._load_cached_cookie()
        exp = self._jwt_exp(cached.get("token", ""))
        if cached.get("token") and cached.get("hdh_uid") and (exp is None or exp > time.time() + 120):
            session = self._new_session(self.IMPERSONATE_CHAIN[0])
            for k, v in cached.items():
                self._set_cookie(session, k, v)
            return session

        if self._username and self._password:
            return self._login()

        raise ValueError("未配置有效 Cookie，也未配置用户名/密码")

    @staticmethod
    def _set_cookie(session: Any, name: str, value: str):
        try:
            sess_cookies = getattr(session, "cookies", None)
            if sess_cookies is not None and hasattr(sess_cookies, "set"):
                try:
                    sess_cookies.set(name, value, domain=".re0.me", path="/")
                    return
                except Exception:
                    pass
                sess_cookies.set(name, value)
                return
            session.cookies[name] = value
        except Exception:
            pass

    def _login(self) -> Any:
        """模拟 re0.me 登录页 Next.js Server Action 登录。"""
        if not (self._username and self._password):
            raise ValueError("未配置用户名/密码，无法自动登录")
        login_url = f"{self._base_url}/login"
        session, warm = self._request_with_fallback("GET", login_url)
        if warm is None or getattr(warm, "status_code", 0) >= 400:
            raise ValueError(f"无法打开登录页（HTTP {getattr(warm, 'status_code', '?')}），请检查海外代理")

        actions = self._get_actions(force_discover=True, warm_html=getattr(warm, "text", "") or "")
        login_action = self._login_action or actions.get("login") or self.DEFAULT_LOGIN_ACTION
        encoded_password = base64.b64encode(self._password.encode("utf-8")).decode("ascii")
        payload = [
            {
                "username": self._username,
                "password": encoded_password,
                "password_transport": "base64",
            },
            "/",
        ]
        headers = {
            "Accept": "text/x-component",
            "Origin": self._base_url,
            "Referer": login_url,
            "Content-Type": "text/plain;charset=UTF-8",
            "next-action": login_action,
        }
        resp = self._request(session, "POST", login_url, headers=headers, data=json.dumps(payload))
        cookies = self._cookie_dict(session, resp)
        if getattr(resp, "status_code", 0) >= 400 or not (cookies.get("token") and cookies.get("hdh_uid")):
            body = getattr(resp, "text", "") or ""
            msg = self._extract_rsc_error(body) or f"HTTP {resp.status_code}"
            raise ValueError(f"自动登录失败：{msg}")

        self._save_cached_cookie(cookies)
        logger.info("影巢自动登录成功，已缓存会话 Cookie")
        return session

    @staticmethod
    def _extract_rsc_error(text: str) -> Optional[str]:
        m = re.search(r'"message"\s*:\s*"([^"]+)"', text or "")
        if m:
            return m.group(1)
        m = re.search(r'"description"\s*:\s*"([^"]+)"', text or "")
        return m.group(1) if m else None

    def _get_action(self, name: str, force_discover: bool = False) -> str:
        override = self._login_action if name == "login" else self._checkin_action
        if override:
            return override
        actions = self._get_actions(force_discover=force_discover)
        return actions.get(name) or (self.DEFAULT_LOGIN_ACTION if name == "login" else self.DEFAULT_CHECKIN_ACTION)

    def _get_actions(self, force_discover: bool = False, warm_html: str = "") -> Dict[str, str]:
        """动态解析登录/签到 Server Action ID，解析不到则使用已验证的默认值。"""
        cached = self._actions_cache
        if not cached:
            try:
                stored = self.get_data(self.ACTIONS_DATA_KEY)
                if isinstance(stored, dict) and stored.get("base_url") == self._base_url:
                    cached = stored
            except Exception:
                cached = None

        if cached and not force_discover:
            return cached

        discovered: Dict[str, str] = {}
        html = warm_html
        if not html:
            try:
                session, resp = self._request_with_fallback("GET", f"{self._base_url}/login")
                if resp is not None and getattr(resp, "status_code", 0) == 200:
                    html = getattr(resp, "text", "") or ""
            except Exception as e:
                logger.debug(f"影巢获取 Action 页面失败：{e}")

        if html:
            discovered.update(self._scan_actions(html, "login"))
            discovered.update(self._scan_actions(html, "checkIn"))

        if len(discovered) < 2:
            chunk_urls = sorted(set(re.findall(r'src="(/_next/static/chunks/[^"]+\.js)"', html)))
            # 优先扫描登录页与全局布局 chunk
            chunk_urls.sort(key=lambda u: (0 if "auth)/login" in u else (1 if "app)/(app)/layout" in u else 2), u))
            for chunk_url in chunk_urls[:45]:
                try:
                    _, js_resp = self._request_with_fallback("GET", f"{self._base_url}{chunk_url}")
                    if js_resp is None or getattr(js_resp, "status_code", 0) != 200:
                        continue
                    js_text = getattr(js_resp, "text", "") or ""
                    if "createServerReference" not in js_text:
                        continue
                    found = self._scan_actions(js_text, "login")
                    found.update(self._scan_actions(js_text, "checkIn"))
                    for k, v in found.items():
                        discovered.setdefault(k, v)
                    if len(discovered) >= 2:
                        break
                except Exception:
                    continue

        result = {
            "base_url": self._base_url,
            "login": discovered.get("login") or self.DEFAULT_LOGIN_ACTION,
            "checkin": discovered.get("checkIn") or discovered.get("checkin") or self.DEFAULT_CHECKIN_ACTION,
        }
        self._actions_cache = result
        try:
            self.save_data(self.ACTIONS_DATA_KEY, result)
        except Exception:
            pass
        self._action_discovery_done = True
        logger.info(f"影巢 Server Action：login={result['login'][:10]}..., checkin={result['checkin'][:10]}...")
        return result

    @staticmethod
    def _scan_actions(text: str, action_name: str) -> Dict[str, str]:
        pattern = (
            r'createServerReference\)\("([a-fA-F0-9]{30,80})"'
            r'[^)]*?,\s*"' + re.escape(action_name) + r'"\)'
        )
        m = re.search(pattern, text or "")
        if not m:
            return {}
        key = "login" if action_name == "login" else "checkin"
        return {key: m.group(1)}

    def _post_action(self, session: Any, action_id: str, args: List[Any]) -> Any:
        referer = f"{self._base_url}/"
        headers = {
            "Accept": "text/x-component",
            "Origin": self._base_url,
            "Referer": referer,
            "Content-Type": "text/plain;charset=UTF-8",
            "next-action": action_id,
        }
        return self._request(session, "POST", referer, headers=headers, data=json.dumps(args))

    def _fetch_account(self, session: Any) -> Optional[dict]:
        """只读获取账号摘要（个人中心 RSC 页面）。"""
        headers = {
            "Accept": "text/x-component",
            "rsc": "1",
            "Origin": self._base_url,
            "Referer": f"{self._base_url}/manager/account",
        }
        resp = self._request(session, "GET", f"{self._base_url}/manager/account", headers=headers)
        if getattr(resp, "status_code", 0) != 200:
            return None
        text = getattr(resp, "text", "") or ""
        info: Dict[str, Any] = {}
        # 个人中心 RSC 中的真实用户字段在 user_meta 对象内；避免误命中接口文档示例里的 points
        meta = re.search(r'"user_meta"\s*:\s*\{([^{}]*)\}', text)
        meta_text = meta.group(1) if meta else text
        m = re.search(r'"points"\s*:\s*(\d+)', meta_text)
        if m:
            info["points"] = int(m.group(1))
        m = re.search(r'"signin_days_total"\s*:\s*(\d+)', meta_text)
        if m:
            info["signin_days_total"] = int(m.group(1))
        m = re.search(r'"username"\s*:\s*"([^"]+)"', text)
        if m:
            info["username"] = m.group(1)
        return info or None

    # ------------------------------------------------------------------
    # 本地数据、重试、通知
    # ------------------------------------------------------------------
    def _load_records(self) -> List[dict]:
        try:
            data = self.get_data(self.RECORDS_DATA_KEY)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save_record(self, record: dict):
        records = self._load_records()
        records.insert(0, record)
        self.save_data(self.RECORDS_DATA_KEY, records[:200])

    def _load_account(self) -> dict:
        try:
            data = self.get_data("re0sign_account")
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_account(self, account: dict):
        try:
            self.save_data("re0sign_account", account)
        except Exception:
            pass

    @staticmethod
    def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
        try:
            return max(low, min(high, int(value)))
        except Exception:
            return default

    def _attempts(self) -> int:
        today = datetime.now().strftime("%Y-%m-%d")
        state = self._attempts_today
        if not isinstance(state, dict) or state.get("date") != today:
            stored = None
            try:
                stored = self.get_data(self.ATTEMPTS_DATA_KEY)
            except Exception:
                stored = None
            count = 0
            if isinstance(stored, dict) and stored.get("date") == today:
                count = self._clamp_int(stored.get("count"), 0, 0, 99)
            state = {"date": today, "count": count}
            self._attempts_today = state
        return int(state["count"])

    def _increment_attempts(self):
        state = {"date": datetime.now().strftime("%Y-%m-%d"), "count": self._attempts() + 1}
        self._attempts_today = state
        try:
            self.save_data(self.ATTEMPTS_DATA_KEY, state)
        except Exception:
            pass

    def _reset_attempts(self):
        state = {"date": datetime.now().strftime("%Y-%m-%d"), "count": 0}
        self._attempts_today = state
        try:
            self.save_data(self.ATTEMPTS_DATA_KEY, state)
        except Exception:
            pass

    def _cancel_retry(self) -> float:
        self._retry_generation += 1
        pending_at, self._retry_next_at = self._retry_next_at, 0.0
        timer, self._retry_timer = self._retry_timer, None
        if timer is not None:
            timer.cancel()
        return pending_at

    def _arm_retry(self, delay_seconds: float, log: str):
        generation = self._retry_generation
        self._retry_next_at = time.time() + delay_seconds

        def _fire():
            if generation != self._retry_generation or self._stopped:
                return
            self._retry_next_at = 0.0
            self._retry_timer = None
            self._sign_job(retrying=True)

        timer = threading.Timer(delay_seconds, _fire)
        timer.daemon = True
        self._retry_timer = timer
        timer.start()
        logger.info(log)

    def _schedule_retry(self, attempt: int, msg: str) -> bool:
        budget = self._retry + 1
        if self._stopped or self._retry <= 0 or attempt >= budget:
            return False
        delay_seconds = max(60, self._retry_interval * 60)
        self._cancel_retry()
        self._arm_retry(
            delay_seconds,
            f"影巢第 {attempt} 次签到失败：{msg}，{delay_seconds // 60} 分钟后重试（当日 {attempt}/{budget}）",
        )
        return True

    def _failure_is_final(self, msg: str, auth_invalidated: bool = False) -> bool:
        if auth_invalidated:
            return False
        if any(k in msg for k in ("403", "Cloudflare", "代理")):
            return False
        if any(k in msg for k in ("用户名或密码错误", "密码错误", "登录失败", "封禁", "黑名单", "积分不足")):
            return True
        if any(k in msg for k in self.AUTH_ERROR_KEYWORDS) and not self._username:
            return True
        return False

    @staticmethod
    def _is_auth_error(msg: str) -> bool:
        return any(k in (msg or "").lower() for k in (
            "登录", "未授权", "unauthorized", "token", "csrf", "401", "403", "expired",
        ))

    def _send_notify(self, result: dict):
        today = result.get("date") or datetime.now().strftime("%Y-%m-%d")
        now = result.get("time") or datetime.now().strftime("%H:%M:%S")
        mode_label = "赌狗签到" if result.get("mode") == "gamble" else "每日签到"
        if result.get("ok") and not result.get("already"):
            title = f"影巢签到成功（{today}）"
            text = "\n".join([
                "📅 影巢签到成功",
                "",
                f"✅ 签到模式：{mode_label}",
                f"🧧 签到结果：{result.get('message') or '成功'}",
                f"🎁 本次积分：{result.get('award') if result.get('award') is not None else '—'}",
                f"💰 当前积分：{result.get('points', '—')}",
                "",
                f"🕒 {now}",
            ])
        elif result.get("ok") and result.get("already"):
            title = f"影巢已签到（{today}）"
            text = "\n".join([
                "📅 今日已完成签到，无需重复操作",
                "",
                f"💬 {result.get('message') or '今天已经签到过了'}",
                f"💰 当前积分：{result.get('points', '—')}",
                "",
                f"🕒 {now}",
            ])
        else:
            title = f"影巢签到失败（{today}）"
            text = "\n".join([
                f"❌ 失败原因：{result.get('message') or '未知'}",
                f"🔁 {result.get('stop_reason') or '未安排重试'}",
                "",
                "⚠️ 请检查账号密码、Cookie 或海外代理配置",
                "",
                f"🕒 {now}",
            ])
        self.post_message(mtype=NotificationType.Plugin, title=title, text=text)
