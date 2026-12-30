"""栖影签到（HDHaven） - MoviePilot V3 原生插件

参照 MoviePilot-Plugins/plugins.v3/dian115sign 与 re0sign 的 V3 架构：
  - _PluginBase + config_form.py + pyproject.toml
  - get_form / get_state / get_service(CronTrigger) / get_page / get_api / get_command
  - 失败按间隔重试 + 通知 + 本地签到记录

针对 hdhaven.com（栖影 HDHaven）官方 OPENAPI v2.5.0 实现：
  - 鉴权：Authorization: Bearer hdt_... + X-HDHaven-App-Key: hda_...
  - 账户：GET /api/openapi/v1/me
  - 签到：POST /api/openapi/v1/checkin 或 /api/openapi/v1/checkin/gamble
  - 签到与 GET /me 不计入账号/应用日额度；按北京时间签到

站点网页登录已启用 Cloudflare Turnstile 人机验证 + ECDSA P-256 设备证明，
无法仅凭账号密码无人值守登录；官方 OPENAPI 授权为稳定、合规的接入方式。
"""

import json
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


class WzyHdHavenSign(_PluginBase):
    """栖影签到（HDHaven）自动签到插件"""

    plugin_name = "栖影签到（HDHaven）"
    plugin_desc = "栖影 hdhaven.com 官方 OPENAPI 每日自动签到：普通/赌狗签到、定时、失败重试、代理支持、通知与签到记录"
    plugin_icon = ""
    plugin_version = "1.0.1"
    plugin_author = "wzy"
    author_url = ""
    plugin_config_prefix = "hdhavensign_"
    plugin_order = 0
    auth_level = 2

    DEFAULT_BASE_URL = "https://hdhaven.com"
    API_PREFIX = "/api/openapi/v1"
    DEFAULT_CRON = "30 8 * * *"
    IMPERSONATE_CHAIN = ["chrome124", "chrome131", "chrome120", "edge101"]

    RECORDS_DATA_KEY = "hdhavensign_records"
    ACCOUNT_DATA_KEY = "hdhavensign_account"
    ATTEMPTS_DATA_KEY = "hdhavensign_attempts"

    RETRY_MAX = 5
    RETRY_INTERVAL_MIN = 1
    RETRY_INTERVAL_MAX = 240

    # 官方 OpenAPI 稳定错误码：这些属于配置/授权/权限问题，重试无意义
    FINAL_ERROR_CODES = {
        "APP_REQUIRED", "INVALID_APP_CREDENTIAL", "INVALID_ACCESS_TOKEN",
        "APP_UNAVAILABLE", "ACCOUNT_UNAVAILABLE", "TOKEN_APPLICATION_MISMATCH",
        "APP_USER_DENIED", "APP_IP_DENIED", "INSUFFICIENT_SCOPE",
        "INVALID_PARAMETER", "INVALID_GRANT", "INVALID_REDIRECT_URI",
    }

    def __init__(self):
        super().__init__()
        self._enabled = False
        self._notify = True
        self._app_key = ""
        self._access_token = ""
        self._base_url = self.DEFAULT_BASE_URL
        self._sign_mode = "daily"
        self._cron = self.DEFAULT_CRON
        self._retry = 2
        self._retry_interval = 10
        self._proxy = ""
        self._use_system_proxy = False
        self._onlyonce = False

        self._sign_lock = threading.Lock()
        self._stopped = False
        self._retry_timer: Optional[threading.Timer] = None
        self._retry_generation = 0
        self._retry_next_at = 0.0
        self._attempts_today: Optional[dict] = None

    # ------------------------------------------------------------------
    # MoviePilot V3 生命周期与元数据
    # ------------------------------------------------------------------
    def init_plugin(self, config: dict = None):
        resume_at = self._cancel_retry()
        self._stopped = False
        if config:
            self._enabled = bool(config.get("enabled"))
            self._notify = config.get("notify")
            self._notify = True if self._notify is None else bool(self._notify)
            self._app_key = (config.get("app_key") or "").strip()
            self._access_token = (config.get("access_token") or "").strip()
            self._base_url = (config.get("base_url") or self.DEFAULT_BASE_URL).strip().rstrip("/") or self.DEFAULT_BASE_URL
            self._sign_mode = "gamble" if config.get("sign_mode") == "gamble" else "daily"
            self._cron = (config.get("cron") or self.DEFAULT_CRON).strip() or self.DEFAULT_CRON
            self._retry = self._clamp_int(config.get("retry"), 2, 0, self.RETRY_MAX)
            self._retry_interval = self._clamp_int(config.get("retry_interval"), 10, 1, self.RETRY_INTERVAL_MAX)
            self._proxy = (config.get("proxy") or "").strip()
            self._use_system_proxy = bool(config.get("use_system_proxy", False))
            self._onlyonce = bool(config.get("onlyonce"))

        if resume_at and self._enabled and self._retry > 0:
            self._arm_retry(max(5.0, resume_at - time.time()), "栖影配置已更新，恢复待执行的重试")

        if self._onlyonce:
            self._onlyonce = False
            self.__update_config()
            try:
                self._sign_job(manual=True)
            except Exception as e:
                logger.error(f"栖影手动签到失败：{e}")

    def __update_config(self):
        self.update_config({
            "enabled": self._enabled,
            "notify": self._notify,
            "app_key": self._app_key,
            "access_token": self._access_token,
            "base_url": self._base_url,
            "sign_mode": self._sign_mode,
            "cron": self._cron,
            "retry": self._retry,
            "retry_interval": self._retry_interval,
            "proxy": self._proxy,
            "use_system_proxy": self._use_system_proxy,
            "onlyonce": self._onlyonce,
        })

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        from .config_form import build_form
        return build_form()

    def get_state(self) -> bool:
        return bool(self._enabled and self._has_credential())

    def _has_credential(self) -> bool:
        return bool(self._app_key and self._access_token)

    def stop_service(self):
        """停用或重载插件时取消待执行的延迟重试"""
        self._stopped = True
        self._cancel_retry()

    def get_service(self) -> List[Dict[str, Any]]:
        if not self.get_state():
            return []
        return [
            {
                "id": "WzyHdHavenSign",
                "name": "栖影自动签到",
                "trigger": CronTrigger.from_crontab(self._cron),
                "func": self._sign_job,
                "kwargs": {},
            }
        ]

    def get_command(self) -> List[Dict[str, Any]]:
        return [
            {
                "cmd": "/hdh_sign",
                "event": EventType.PluginAction,
                "desc": "栖影立即签到",
                "category": "",
                "data": {"action": "hdh_sign"},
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
                    kpi("账号", account.get("nickname") or (f"No.{account.get('user_number')}" if account.get("user_number") else "未获取"), "mdi-account", "primary")]},
                {"component": "VCol", "props": {"cols": 12, "md": 3}, "content": [
                    kpi("当前积分", account.get("points", "—"), "mdi-coin", "warning")]},
                {"component": "VCol", "props": {"cols": 12, "md": 3}, "content": [
                    kpi("等级", account.get("level") or "—", "mdi-medal", "success")]},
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
            return {"ok": False, "msg": "未配置 hda_ 应用凭证或 hdt_ 授权 Token"}
        if not self._sign_lock.acquire(blocking=False):
            return {"ok": False, "msg": "已有签到任务在执行"}
        try:
            return self._sign_attempt(manual=True)
        finally:
            self._sign_lock.release()

    def _api_account(self) -> Dict[str, Any]:
        try:
            return {"ok": True, "account": self._fetch_account() or {}}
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
            logger.info("栖影签到：插件已停止，取消本次签到")
            return None
        if not self._has_credential():
            logger.warning("栖影签到：未配置 OPENAPI 应用凭证或授权 Token")
            return None
        if not manual and not self._enabled:
            return None
        if not self._sign_lock.acquire(blocking=False):
            logger.info("栖影签到：已有签到任务在执行，跳过本次触发")
            return None
        try:
            return self._sign_attempt(manual=manual, retrying=retrying)
        finally:
            self._sign_lock.release()

    def _sign_attempt(self, manual: bool = False, retrying: bool = False) -> Dict[str, Any]:
        self._increment_attempts()
        attempt = self._attempts()
        logger.info(f"栖影签到：开始第 {attempt} 次尝试（模式={self._sign_mode}，手动={manual}）")
        result: Dict[str, Any] = {
            "ok": False, "already": False, "award": None, "message": "",
            "mode": self._sign_mode, "attempts": attempt,
            "date": datetime.now().strftime("%Y-%m-%d"),
            "time": datetime.now().strftime("%H:%M:%S"),
        }

        final_reason = ""
        try:
            # 先查 /me：既刷新积分展示，也避免当日已签到时重复调用签到接口
            try:
                account = self._fetch_account()
                if account:
                    self._save_account(account)
                    result["points"] = account.get("points")
                    if account.get("checkin_today"):
                        result["ok"] = True
                        result["already"] = True
                        result["message"] = f"今日已签到（上次签到 {account.get('last_checkin') or '今天'}）"
                        logger.info(f"栖影签到：{result['message']}")
                        self._finish(result)
                        return result
            except Exception as e:
                logger.warning(f"栖影签到：账户查询失败，继续尝试签到：{e}")

            path = "/checkin/gamble" if self._sign_mode == "gamble" else "/checkin"
            status, payload, err = self._request("POST", path)
            if err:
                result["message"] = err
                final_reason = self._final_reason(status, payload, err)
            else:
                result = self._parse_checkin(payload, result)
                try:
                    account = self._fetch_account()
                    if account:
                        self._save_account(account)
                        if result.get("points") is None:
                            result["points"] = account.get("points")
                except Exception:
                    pass
        except Exception as e:
            result["message"] = f"请求异常：{e}"

        if not result["ok"]:
            if not final_reason:
                final_reason = self._final_reason(None, None, result["message"])
            if final_reason:
                result["stop_reason"] = final_reason
            elif self._schedule_retry(attempt, result["message"]):
                result["stop_reason"] = "已安排延迟重试"
            else:
                result["stop_reason"] = "未安排重试"
            logger.warning(f"栖影签到失败：{result['message']}（{result['stop_reason']}）")
        self._finish(result)
        return result

    def _finish(self, result: dict):
        self._save_record(result)
        if result.get("ok"):
            self._reset_attempts()
        if self._notify:
            try:
                self._send_notify(result)
            except Exception as e:
                logger.warning(f"栖影签到通知失败：{e}")

    # ------------------------------------------------------------------
    # 官方 OPENAPI 请求与响应解析
    # ------------------------------------------------------------------
    def _proxies(self) -> dict:
        if self._proxy:
            return self._normalize_proxy(self._proxy)
        if self._use_system_proxy:
            try:
                proxy = getattr(settings, "PROXY", None)
                if isinstance(proxy, dict) and any(proxy.values()):
                    return {k: v for k, v in proxy.items() if v}
                if isinstance(proxy, str) and proxy.strip():
                    return {"http": proxy.strip(), "https": proxy.strip()}
            except Exception:
                pass
        return {}

    @staticmethod
    def _normalize_proxy(raw: Any) -> dict:
        if isinstance(raw, dict):
            return {k: v for k, v in raw.items() if v}
        text = str(raw or "").strip()
        if not text:
            return {}
        if "://" not in text:
            text = "http://" + text
        return {"http": text, "https": text}

    def _request(self, method: str, path: str, **kwargs) -> Tuple[Optional[int], Optional[dict], str]:
        """返回 (status_code, json_data, error_message)"""
        url = f"{self._base_url}{self.API_PREFIX}{path}"
        headers = {
            "Authorization": f"Bearer {self._access_token}",
            "X-HDHaven-App-Key": self._app_key,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Origin": self._base_url,
            "Referer": self._base_url + "/",
        }
        proxies = self._proxies()
        if HAS_CURL_CFFI:
            for imp in self.IMPERSONATE_CHAIN:
                try:
                    resp = curl_requests.request(
                        method, url, headers=headers, proxies=proxies,
                        impersonate=imp, timeout=25, verify=False, **kwargs,
                    )
                    return self._parse_response(resp)
                except Exception as e:
                    last_err = f"请求异常（{imp}）：{e}"
                    continue
            return None, None, last_err
        try:
            resp = requests.request(method, url, headers=headers, proxies=proxies, timeout=25, verify=False, **kwargs)
            return self._parse_response(resp)
        except Exception as e:
            return None, None, f"请求异常：{e}"

    @staticmethod
    def _parse_response(resp: Any) -> Tuple[int, Optional[dict], str]:
        status = getattr(resp, "status_code", 0)
        text = getattr(resp, "text", "") or ""
        try:
            data = json.loads(text) if text else None
        except Exception:
            data = None
        if not isinstance(data, dict):
            if status == 403:
                return status, None, "403 Cloudflare / IP 限制：请检查海外代理配置"
            return status, None, f"HTTP {status}：响应不是有效 JSON（{text[:120]}）"
        if status == 200 and data.get("success") is True:
            return status, data, ""
        code = data.get("code") or ""
        msg = data.get("message") or f"HTTP {status}"
        if code:
            msg = f"[{code}] {msg}"
        return status, data, msg

    def _fetch_account(self) -> Optional[dict]:
        status, data, err = self._request("GET", "/me")
        if err or not data:
            raise RuntimeError(err or f"账户查询失败（HTTP {status}）")
        info = data.get("data") or {}
        account = {
            "user_number": info.get("user_number"),
            "nickname": info.get("nickname"),
            "points": info.get("points"),
            "level": (info.get("level") or {}).get("name") if isinstance(info.get("level"), dict) else None,
            "is_member": info.get("is_member"),
            "membership_type": info.get("membership_type"),
            "checkin_today": bool(info.get("checkin_today")),
            "last_checkin": info.get("last_checkin"),
            "api_daily_limit": info.get("api_daily_limit"),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        return account

    @staticmethod
    def _parse_checkin(payload: Optional[dict], result: dict) -> dict:
        data = (payload or {}).get("data") or {}
        already = bool(data.get("already_checked_in"))
        award = data.get("earned")
        points = data.get("points")
        streak = data.get("checkin_streak")
        outcome = data.get("outcome") or ""
        multiplier = data.get("multiplier")
        mode_label = "赌狗签到" if result.get("mode") == "gamble" else "每日签到"
        if already:
            result["ok"] = True
            result["already"] = True
            result["award"] = 0
            result["points"] = points
            result["message"] = "今日已签到（接口返回 already_checked_in）"
        else:
            result["ok"] = True
            result["award"] = award
            result["points"] = points
            parts = [f"{mode_label}完成"]
            if award is not None:
                parts.append(f"获得 {award:+d} 积分")
            if outcome:
                parts.append(f"档位：{outcome}")
            if multiplier is not None and result.get("mode") == "gamble":
                parts.append(f"倍数：{multiplier}")
            if streak is not None:
                parts.append(f"连续签到 {streak} 天")
            result["message"] = "，".join(parts)
        return result

    @staticmethod
    def _final_reason(status: Optional[int], payload: Optional[dict], msg: str) -> str:
        code = (payload or {}).get("code") or ""
        if code in WzyHdHavenSign.FINAL_ERROR_CODES:
            return f"授权/配置错误（{code}），不重试，请检查 App Key 与授权 Token"
        if status == 403 and "Cloudflare" not in (msg or ""):
            return "站点拒绝访问（403），请检查应用授权与出口 IP 白名单"
        if status == 400:
            return "请求参数被拒绝（400），不重试"
        low = (msg or "").lower()
        if any(k in low for k in ("invalid_app_credential", "invalid_access_token", "app_required", "insufficient_scope")):
            return "授权凭证无效或权限不足，不重试"
        return ""

    # ------------------------------------------------------------------
    # 本地记录 / 重试 / 通知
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
            data = self.get_data(self.ACCOUNT_DATA_KEY)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_account(self, account: dict):
        try:
            self.save_data(self.ACCOUNT_DATA_KEY, account)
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
            f"栖影第 {attempt} 次签到失败：{msg}，{delay_seconds // 60} 分钟后重试（当日 {attempt}/{budget}）",
        )
        return True

    def _send_notify(self, result: dict):
        today = result.get("date") or datetime.now().strftime("%Y-%m-%d")
        now = result.get("time") or datetime.now().strftime("%H:%M:%S")
        mode_label = "赌狗签到" if result.get("mode") == "gamble" else "每日签到"
        if result.get("ok") and not result.get("already"):
            title = f"栖影签到成功（{today}）"
            text = "\n".join([
                "📅 栖影签到成功",
                "",
                f"✅ 签到模式：{mode_label}",
                f"🧧 签到结果：{result.get('message') or '成功'}",
                f"🎁 本次积分：{result.get('award') if result.get('award') is not None else '—'}",
                f"💰 当前积分：{result.get('points', '—')}",
                "",
                f"🕒 {now}",
            ])
        elif result.get("ok") and result.get("already"):
            title = f"栖影已签到（{today}）"
            text = "\n".join([
                "📅 今日已完成签到，无需重复操作",
                "",
                f"💬 {result.get('message') or '今天已经签到过了'}",
                f"💰 当前积分：{result.get('points', '—')}",
                "",
                f"🕒 {now}",
            ])
        else:
            title = f"栖影签到失败（{today}）"
            text = "\n".join([
                f"❌ 失败原因：{result.get('message') or '未知'}",
                f"🔁 {result.get('stop_reason') or '未安排重试'}",
                "",
                "⚠️ 请检查 OPENAPI 应用凭证、授权 Token 或海外代理配置",
                "",
                f"🕒 {now}",
            ])
        self.post_message(mtype=NotificationType.Plugin, title=title, text=text)
