"""远程入口（QQ / 微信 / TG / 智能助手）的纯文本交互层。

这一层只做三件事，不碰 MP、不碰数据库，方便单测：

1. `parse_intent`：把 `/ptsub 天下第一 从3集 站点馒头 立即` 拆成
   「片名 / 选第几个候选 / 从第几集 / 用哪个站点 / 什么时候执行」。
2. `render_*`：把候选、资源列表、订阅回执排版成**尽量短、手机上看得清**的文本；
   认片屏会按渠道能力挂海报（QQ 走消息图片，一条一张）。
3. `pick_rows`：把「3、1-5」这类用户输入翻成序号集合。

设计约束（都是为 QQ 交互服务）：
- 不用 Markdown 表格；QQ 只靠换行与「｜」分列，加粗只有消息标题那行。
- 一条消息只带一张图，多部作品要点名时就一条一部地发（`set_outbox`）。
- 每条消息末尾都写清楚「下一条该发什么」，用户不用记命令。
- 数量上限固定，避免一条消息刷屏被渠道截断。
"""
from __future__ import annotations

import re
import threading
from typing import Any, Iterable

# 一条消息里最多列几个候选 / 几个资源（QQ 长消息体验差，也不利于回复序号）
MAX_CANDIDATES = 5
MAX_RESOURCES = 8      # 每页 8 条：飞书那排按钮一行 3 个，8 条正好排得下
QQ_PAGE_SIZE = 10      # 三行制：10 条正好一屏，再多就得滑很久

# ---------------------------------------------------------------- 富文本上下文
# 同一个插件实例会被不同渠道共用。排版分三档，按「线程」记住本次回复用哪一档，
# 渲染函数自己判断，调用方（几十处）不用各改一遍。
#
# - ``md``   ：飞书 / Telegram / Slack / Discord —— 加粗、表格、分隔线全都能用。
# - ``qq``   ：QQ 官方机器人。传输是 Markdown，但宿主会转义正文里的 ``* _ [ ]``
#              （``**加粗**`` 会变成字面量）、也不支持表格；只有「消息标题」那一行
#              会被宿主包成粗体。所以这一档：标题当小标题，正文一行一条，列用 ``｜``。
# - ``plain``：微信 / WebPush 之类，连换行都要用「行尾两空格」硬撑，保持老样式。
#
# 按钮只有真能收回调的渠道才挂（飞书 / TG / Slack），QQ 宿主当前不转发按钮、
# 也没有 INTERACTION_CREATE 处理器，挂了也是死按钮，所以 QQ 档一律不挂。
STYLE_MD = "md"
STYLE_QQ = "qq"
STYLE_PLAIN = "plain"

_TLS = threading.local()


def _ctx() -> dict:
    ctx = getattr(_TLS, "ctx", None)
    if ctx is None:
        ctx = {"style": STYLE_PLAIN, "buttons": None, "image": "", "outbox": []}
        _TLS.ctx = ctx
    return ctx


def begin_reply(rich: bool = False, *, style: str | None = None) -> dict:
    """进入一次回复：返回旧上下文，交给 ``end_reply`` 还原。

    ``style`` 直接指定排版档位（``plain`` / ``md`` / ``qq``）；只传 ``rich`` 时
    ``True`` 等价于 ``md``，兼容旧调用。
    """
    prev = dict(_ctx())
    if style is None:
        style = STYLE_MD if rich else STYLE_PLAIN
    _ctx().update({"style": str(style), "buttons": None, "image": "", "outbox": []})
    return prev


def end_reply(prev: dict) -> None:
    _ctx().clear()
    _ctx().update(prev or {"style": STYLE_PLAIN, "buttons": None, "image": "", "outbox": []})


def reply_style() -> str:
    return str(_ctx().get("style") or STYLE_PLAIN)


def is_rich() -> bool:
    """能不能吃完整 Markdown（加粗、表格、分隔线）。QQ 不算。"""
    return reply_style() == STYLE_MD


def is_qq() -> bool:
    """QQ 官方机器人：走 Markdown 传输，但 ``* _ [ ]`` 会被宿主转义、不支持表格。

    所以它既不能用 ``**加粗**``，也不能用 ``| 表格 |``，只能靠消息标题那行加粗、
    正文一行一条、用 ``｜`` 当列分隔——单独一档，别和另外两档混。
    """
    return reply_style() == STYLE_QQ


def page_limit() -> int:
    """当前渠道一页放几条：QQ 没有按钮，一屏能多放；飞书要给按钮留地方。"""
    return QQ_PAGE_SIZE if is_qq() else MAX_RESOURCES


def set_buttons(rows: list[list[dict]] | None) -> None:
    _ctx()["buttons"] = rows or None


def take_buttons() -> list[list[dict]] | None:
    rows = _ctx().get("buttons")
    _ctx()["buttons"] = None
    return rows


def set_image(url: str) -> None:
    """给这条回复挂一张图（QQ 官方机器人走 Markdown ``![]()``，挂在正文末尾）。

    一条消息只能挂一张，所以单片卡就直接挂在这一条上；多部同名要让每部各带
    一张海报时，用 ``set_outbox`` 把后面几条排进队列，由发送层依次发出去。
    """
    _ctx()["image"] = str(url or "").strip()


def take_image() -> str:
    """取出并清空本次回复的图片地址。"""
    url = str(_ctx().get("image") or "").strip()
    _ctx()["image"] = ""
    return url


def set_outbox(items: Iterable[dict] | None) -> None:
    """把「还要接着发的几条消息」排进队列，每条自带图片。

    QQ 一条消息只能带一张图。多部同名时把五部挤在一条里，就只能挂一张海报
    （挂谁都不对）或者一张不挂——用户还是得从片名猜。改成一条一部之后，
    每部都能带自己的海报、评分、地区、集数、主演和简介，认片准确率高得多。

    每项形如 ``{"text": "首行标题\\n正文…", "image": "https://…jpg"}``；
    ``text`` 的第一行照旧会被发送层当成消息标题（QQ 上会加粗）。
    """
    rows: list[dict] = []
    for one in items or []:
        if not isinstance(one, dict):
            continue
        text = str(one.get("text") or "").strip("\n")
        if not text.strip():
            continue
        rows.append({"text": text, "image": str(one.get("image") or "").strip()})
    _ctx()["outbox"] = rows


def take_outbox() -> list[dict]:
    """取出并清空待发队列。"""
    rows = list(_ctx().get("outbox") or [])
    _ctx()["outbox"] = []
    return rows


def peek_outbox() -> list[dict]:
    """看一眼待发队列还有没有货（不清空）。"""
    return list(_ctx().get("outbox") or [])


def push_button(plugin_id: str, text: str, data: str) -> dict:
    """一个按钮：点了就等于用户回了 ``data``。

    ``[PLUGIN]插件名|内容`` 是宿主认的回调格式（``app/chain/message.py`` 会把
    内容转成一次 MessageAction 事件发回插件），所以按钮和「手打一句话」走同一条路。
    """
    return {"text": str(text)[:20],
            "callback_data": f"[PLUGIN]{plugin_id}|{str(data)}"}

_RANGE_RE = re.compile(r"^\s*(\d{1,3})\s*(?:[-~—到]\s*(\d{1,3}))?\s*$")
# 全角 → 半角；各种中文括号统一成 []，方便「[1] [从5集]」这种写法
_FW = str.maketrans({
    "：": ":", "＝": "=", "，": ",", "（": "(", "）": ")", "　": " ",
    "［": "[", "］": "]", "【": "[", "】": "]", "〔": "[", "〕": "]",
})

# 参数别名：中文口语优先，英文缩写兜底
_ALIAS = {
    "集": "ep_start", "起始集": "ep_start", "开始": "ep_start", "from": "ep_start",
    "期": "ep_end", "结束集": "ep_end", "to": "ep_end",
    "站": "sites", "站点": "sites", "site": "sites", "sites": "sites",
    "时": "schedule_time", "时间": "schedule_time", "time": "schedule_time",
    "间隔": "schedule_interval", "interval": "schedule_interval",
    "季": "season", "season": "season",
    "类": "kind", "kind": "kind",
}

_NOW_WORDS = ("立即", "马上", "现在", "立刻", "现在就", "直接下")
_YES_WORDS = ("确定", "确认", "就这个", "就这样", "默认", "都行", "可以", "ok")

# 「收 片名」「查 片名」最省事，但这两个字最容易撞日常词：
# 收到 / 收藏 / 收拾、查快递 / 查话费…
# 这些整词直接不认领，让宿主当普通聊天处理，免得把闲聊变成找资源。
_DAILY_COLLECT = {
    "收到", "收藏", "收拾", "收费", "收钱", "收货", "收件", "收工", "收尾", "收据",
    "收银", "收视", "收容", "收敛", "收入", "收益", "收养", "收买", "收成", "收取",
    "收摊", "收车", "收网", "收线", "收声", "收手", "收口", "收尸", "收留", "收编",
    "收缴", "收集", "收获", "收心", "收山", "收兵", "收场", "收账", "收款", "收寄",
}

# 「查 XXX」同理会撞日常查询：查快递 / 查话费 / 查余额…（只比对「查」后面开头两个字）
_DAILY_CHECK = {
    "快递", "话费", "余额", "流量", "账单", "物流", "航班", "车次", "违章", "医保",
    "社保", "公积金", "发票", "工资", "成绩", "分数", "天气", "气温", "限行", "油价",
    "汇率", "股价", "基金", "彩票", "字典", "单词", "地图", "路线", "监控", "日志",
    "记录", "资料", "电话", "地址", "身份", "户口", "学历", "证件", "体检", "报告",
}

# 分辨率口语 → 规则里的规范值（4k / 1080p / 720p / 480p）
_RES_MAP = {
    "4k": "4k", "2160p": "4k", "u4k": "4k", "蓝光4k": "4k", "hdr": "1080p",
    "1080p": "1080p", "1080": "1080p", "蓝光": "1080p", "bluray": "1080p",
    "remux": "1080p", "bd": "1080p", "高清": "1080p",
    "720p": "720p", "720": "720p", "标清": "480p", "480p": "480p", "sd": "480p",
}
_RES_RE = re.compile(r"^(4k|2160p|1080p?|720p?|480p?|蓝光|remux|bluray|bd|hdr|标清|高清|sd)$",
                     re.I)


def _resolution_value(token: str) -> str | None:
    """「1080P」「4K」「蓝光」→ 规范值；不是分辨率返回 None。"""
    t = str(token or "").strip().lower()
    if not t:
        return None
    if not _RES_RE.match(t):
        return None
    return _RES_MAP.get(t, t)


def _looks_like_option(token: str) -> bool:
    """判断一段文字像不像「参数」（而不是片名）。

    只给方括号解包用：`[1]`、`[从5集]`、`[站点馒头]`、`[每天3:00]` 这类才拆，
    `[简繁]`、`[1080p]` 这种片名里的方括号原样保留。
    """
    t = str(token or "").strip()
    if not t:
        return False
    if re.fullmatch(r"\d{1,3}", t):
        return True
    # 四位年份（2005 / 1983）也当参数：同名作品靠年份区分
    if re.fullmatch(r"(?:19|20)\d{2}", t):
        return True
    if re.fullmatch(r"\d{1,3}\s*[-~—到]\s*\d{1,3}\s*[集话話]?", t):
        return True
    if re.match(r"^(?:从|第)\s*第?\s*\d{1,3}", t):
        return True
    if re.match(r"^(?:站点|站|用|在)\s*[:：]?", t):
        return True
    if re.match(r"^每", t):
        return True
    if re.fullmatch(r"(?:每)?(?:周|星期)[一二三四五六日天1-7]", t):
        return True
    if re.fullmatch(r"\d{1,2}\s*:\s*\d{1,2}", t):
        return True
    if re.fullmatch(r"(?:电影|movie|影|剧集|剧|series|tv)", t, re.I):
        return True
    if re.fullmatch(r"季\s*\d{1,2}", t):
        return True
    if _resolution_value(t):
        return True
    if t in _NOW_WORDS or t.lower() in _YES_WORDS:
        return True
    if "=" in t:
        key = t.partition("=")[0].strip().lower()
        return bool(_ALIAS.get(key))
    return False


def _unwrap_brackets(s: str) -> str:
    """把 `[1] [从5集]` 拆成空格分隔；认不出的方括号保持原样（当片名一部分）。"""
    def _sub(m: "re.Match[str]") -> str:
        inner = m.group(1).strip()
        if inner and all(_looks_like_option(p) for p in inner.split()):
            return f" {inner} "
        return m.group(0)

    return re.sub(r"\[([^\[\]]*)\]", _sub, s)


def _clean(text: str) -> str:
    s = str(text or "").translate(_FW)
    s = _unwrap_brackets(s)
    return re.sub(r"\s+", " ", s).strip()


def _norm(text: str) -> str:
    """站点名比对用：去空格、去常见后缀、小写。"""
    s = re.sub(r"[\s·\-_.]+", "", str(text or "")).lower()
    for tail in ("站点", "网站", "pt站", "站"):
        if s.endswith(tail) and len(s) > len(tail):
            s = s[: -len(tail)]
    return s


def _num(text: str) -> int | None:
    try:
        return int(str(text).strip())
    except (TypeError, ValueError):
        return None


def parse_intent(text: str, site_names: Iterable[str] | None = None) -> dict[str, Any]:
    """把一条远程指令拆成结构化意图（顺序随意、中英文混写都行）。

        /ptsub 天下第一 从3集 站点馒头 立即
        /ptsub 天下第一 从5 每天3:00
        /ptsub 天下第一 每周三21:30 站点馒头,岛
        [1] [从5集] [站点馒头] [每天3:00]   ← 方括号写法，最好打
        天下第一 观众 1080P 周一5:30          ← 站名/分辨率/周几都能裸写
        /ptfind 天下第一 5-8集
        2 / 1-3

    `site_names`：站点口语名/域名清单；给了之后「观众」「馒头」这类裸词会被
    认成站点而不是片名的一部分（仅在句子里还有别的片名词时生效）。
    """
    raw = _clean(text)
    # 去掉 /ptsub、/ptfind 这类命令前缀，命令本身由调用方决定
    raw = re.sub(r"^/\s*[A-Za-z]+\s*", "", raw).strip()
    out: dict[str, Any] = {
        "name": "", "pick": None, "pick_end": None, "ep_start": None, "ep_end": None,
        "sites": [], "run_now": False, "schedule_mode": None, "schedule_time": None,
        "schedule_interval": None, "schedule_weekday": None, "season": None,
        "kind": None, "resolution": None, "year": None, "list_sites": False, "extra": raw,
    }
    if not raw:
        return out

    # 整条就是一个数字 / 数字区间 → 纯选择（选候选、选资源都走这个）
    if _RANGE_RE.match(raw):
        out["pick"] = int(_RANGE_RE.match(raw).group(1))
        tail = _RANGE_RE.match(raw).group(2)
        out["pick_end"] = int(tail) if tail else out["pick"]
        return out

    # 「用 馒头」「站点 馒头」这种拆成两个词的先合并，否则「用」会被当成空站点
    merged: list[str] = []
    tokens = raw.split(" ")
    skip_next = False
    for i, tok in enumerate(tokens):
        if skip_next:
            skip_next = False
            continue
        if tok in ("用", "站", "站点", "在") and i + 1 < len(tokens):
            merged.append(tok + tokens[i + 1])
            skip_next = True
        else:
            merged.append(tok)
    # 「周一 5:30」这种周几 + 时间拆成两个词的合并成「周一5:30」
    merged = _merge_weekday_time(merged)

    site_norm = {_norm(s) for s in (site_names or []) if _norm(s)}
    maybe_sites: list[str] = []
    name_parts: list[str] = []
    for tok in merged:
        tok = tok.strip(" ,、")
        if not tok:
            continue
        # 动词不是片名的一部分
        if tok in ("订阅", "下载", "搜索", "找", "找一下", "帮我", "添加", "来", "开始",
                   "查资源", "查片", "搜一下", "找资源", "查询", "查一下", "查",
                   "收", "收录", "收一下", "追剧", "追番", "订上"):
            continue

        # key=value 写法也认，方便老用户照抄
        if "=" in tok:
            key, _, value = tok.partition("=")
            key, value = key.strip(), value.strip()
            target = _ALIAS.get(key.lower()) or _ALIAS.get(key)
            if target and value:
                if target in ("ep_start", "ep_end", "season", "schedule_interval"):
                    num = _num(value)
                    if num is not None:
                        out[target] = num
                elif target == "sites":
                    out["sites"].extend(w for w in (_norm(x) for x in re.split(r"[,、/+]", value)) if w)
                elif target == "schedule_time":
                    out["schedule_time"] = value
                    out["schedule_mode"] = "daily"
                elif target == "kind":
                    out["kind"] = "movie" if value in ("movie", "电影", "影") else "series"
                continue

        if tok in _NOW_WORDS:
            out["run_now"] = True
            continue

        # 分辨率：1080P / 4K / 蓝光 / 720P
        res = _resolution_value(tok)
        if res:
            out["resolution"] = res
            continue

        # 每隔 N 分钟 / 每小时
        m = re.fullmatch(r"每\s*(\d{1,4})\s*(分钟|分|min|m|小时|h)", tok, re.I)
        if m:
            num = int(m.group(1))
            out["schedule_interval"] = num * 60 if m.group(2).lower() in ("小时", "h") else num
            out["schedule_mode"] = "interval"
            continue

        # 每周三 21:30 / 每周三21:30 / 每周三晚9点 / 周一5:30 / 周一 5:30 / 周三 21:30
        m = re.fullmatch(r"每?(?:周|星期)([一二三四五六日天1-7])\s*(?:晚|早上|上午|下午)?\s*"
                         r"(\d{1,2})(?::(\d{1,2}))?(?:点|时)?", tok)
        if m:
            out["schedule_mode"] = "weekly"
            out["schedule_weekday"] = _WEEK.get(m.group(1), "mon")
            hour = int(m.group(2))
            if "下午" in tok and hour < 12:
                hour += 12
            out["schedule_time"] = f"{hour:02d}:{int(m.group(3) or 0):02d}"
            continue

        # 每天 3:00 / 每天3点 / 3:00
        m = re.fullmatch(r"每?天?\s*(\d{1,2})(?::(\d{1,2}))?(?:点|时|:00)?", tok)
        if m and (":" in tok or "点" in tok or tok.startswith("每天")):
            hour = int(m.group(1))
            if 0 <= hour <= 23:
                out["schedule_mode"] = "daily"
                out["schedule_time"] = f"{hour:02d}:{int(m.group(2) or 0):02d}"
                continue

        # 从3集 / 第3集 / 从第3集开始 / 5-8集 / 从1到3集
        m = re.fullmatch(r"(?:从|第)?\s*第?\s*(\d{1,3})\s*[-~—到]\s*(\d{1,3})\s*[集话話]?", tok)
        if m:
            out["ep_start"], out["ep_end"] = int(m.group(1)), int(m.group(2))
            continue
        m = re.fullmatch(r"(?:从|第)?\s*第?\s*(\d{1,3})\s*[集话話](?:开始|起|走)?", tok)
        if m:
            out["ep_start"] = int(m.group(1))
            continue
        # 从5 / 从第5（省略「集」字）
        m = re.fullmatch(r"(?:从|第)\s*第?\s*(\d{1,3})", tok)
        if m:
            out["ep_start"] = int(m.group(1))
            continue

        # 站点馒头 / 站馒头,岛 / 用馒头 / 站点（单独出现=想看站点清单）
        m = re.fullmatch(r"(?:站点|站|用|在)\s*[:]?\s*(.*)", tok)
        if m:
            rest = m.group(1).strip()
            if not rest:
                out["list_sites"] = True
                continue
            if rest in ("全部", "所有", "全站"):
                out["sites"] = []
                continue
            out["sites"].extend(w for w in (_norm(x) for x in re.split(r"[,、/+和]", rest)) if w)
            continue

        if tok in ("电影", "movie", "影"):
            out["kind"] = "movie"
            continue
        if tok in ("剧集", "剧", "series", "tv"):
            out["kind"] = "series"
            continue
        # 四位年份：同名作品（天下第一 2005 / 1983）靠它区分，不当清晰度忽略。
        # 片名本身叫《2012》《2046》这种，出现在片名之前时仍按片名处理。
        if name_parts and re.fullmatch(r"(?:19|20)\d{2}", tok):
            out["year"] = tok
            continue
        if re.fullmatch(r"\d{1,4}", tok):
            # 开头的裸数字当「选第几个」；三位以上的（2012 这种片名）还是当片名
            if not name_parts and out.get("pick") is None and len(tok) <= 2:
                out["pick"] = int(tok)
                out["pick_end"] = int(tok)
                continue
            if not name_parts and len(tok) > 2:
                name_parts.append(tok)
            continue
        # 裸站名：「观众」「馒头」「馒头,岛」这些和站点清单对得上、又不是片名时当站点
        if site_norm and name_parts:
            parts = [p for p in re.split(r"[,、/+和]", tok) if p]
            if parts and all(_norm(p) in site_norm for p in parts):
                maybe_sites.extend(parts)
                continue
        name_parts.append(tok)

    # 句子里至少有一个片名词时，裸站名才算站点；只打了「观众」一个词就当片名
    if name_parts and maybe_sites:
        out["sites"].extend(_norm(x) for x in maybe_sites)
    elif maybe_sites and not name_parts:
        name_parts = maybe_sites

    out["name"] = _clean(" ".join(name_parts))
    # 「天下第一(2005)」这种把年份写在括号里的：抠出来当年份，片名保持干净（站点搜索用）
    if not out.get("year"):
        m = re.search(r"\(\s*((?:19|20)\d{2})\s*\)", out["name"])
        if m:
            out["year"] = m.group(1)
            out["name"] = _clean(re.sub(r"\(\s*(?:19|20)\d{2}\s*\)", "", out["name"]))
    return out


def _merge_weekday_time(tokens: list[str]) -> list[str]:
    """把「周一 5:30」合并成「周一5:30」，好让 weekly 解析一次吃下。"""
    out: list[str] = []
    i = 0
    while i < len(tokens):
        t = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if (re.fullmatch(r"(?:每)?(?:周|星期)[一二三四五六日天1-7]", t)
                and re.fullmatch(r"\d{1,2}[:：]\d{1,2}", nxt)):
            out.append(t + nxt)
            i += 2
            continue
        out.append(t)
        i += 1
    return out


def split_pick(text: str) -> tuple[int | None, str]:
    """「1 从5集 站点馒头」/「[1] [从5集]」→ (1, "从5集 站点馒头")。

    只认「开头是纯序号、后面跟空格分隔的参数」；「1-3」这种区间不当序号，
    留给 pick_rows 处理。
    """
    s = _clean(text)
    m = re.match(r"^(\d{1,3})(?:\s+|$)(.*)$", s)
    if not m:
        return None, s
    return int(m.group(1)), m.group(2).strip()


def extract_bare_sites(text: str, site_names: Iterable[str] | None = None) -> list[str]:
    """回复后缀里的裸站名：「观众」「馒头,岛」「站点馒头」→ ``['观众']`` 这类。

    和 ``parse_intent`` 的区别：这里整条都当参数看，只出现一个「观众」也算站点，
    不会再被当成片名。``site_names`` 是站点口语名 + 域名清单（``_site_labels()``）。
    """
    if not text or not site_names:
        return []
    known: set[str] = set()
    for name in site_names:
        norm = _norm(name)
        if norm:
            known.add(norm)
    if not known:
        return []
    cleaned = _clean(text)
    out: list[str] = []
    # 带「站点 / 用 / 在」前缀的交给 parse_intent 按原规则拆
    for word in (parse_intent(cleaned, site_names=site_names).get("sites") or []):
        norm = _norm(word)
        if norm and norm not in out:
            out.append(norm)
    if out:
        return out
    for tok in cleaned.split(" "):
        tok = re.sub(r"^(?:站点|站|用|在)\s*[:：]?\s*", "", tok.strip())
        for part in re.split(r"[,、/+和]", tok):
            norm = _norm(part)
            if norm and norm in known and norm not in out:
                out.append(norm)
    return out


def parse_dl_reply(text: str, total: int, *, multi: bool = True,
                   site_names: Iterable[str] | None = None,
                   ) -> tuple[list[int] | None, dict[str, Any]]:
    """「回序号 + 可选参数」：``1`` / ``1 观众`` / ``1 1080P`` / ``1-3 站点馒头``。

    序号对应上一次摆出来的列表（认片候选或资源行）：回 ``1 观众`` 时，1 指的是
    候选里第 1 部作品（待选状态里记着），「观众」是这次要用的站点；后面没写站点
    就按固定设置里的默认站点搜，没写清晰度就按固定设置里的规则筛。

    返回 ``(picks, opts)``；序号认不出返回 ``(None, {})``。
    """
    s = _clean(text)
    if not s or total <= 0:
        return None, {}
    m = re.match(r"^(\S+)(?:\s+(.*))?$", s)
    if not m:
        return None, {}
    picks = pick_rows(m.group(1), total, multi=multi)
    if not picks:
        return None, {}
    rest = (m.group(2) or "").strip()
    opts: dict[str, Any] = {"sites": [], "resolution": None, "year": None}
    if rest:
        intent = parse_intent(rest, site_names=site_names)
        opts["resolution"] = intent.get("resolution")
        opts["sites"] = extract_bare_sites(rest, site_names)
        ym = re.search(r"(?:19|20)\d{2}", rest)
        if ym:
            opts["year"] = ym.group(0)
    return picks, opts


# ------------------------------------------------------------ QQ 收资源：栏指令
# 栏菜单上回「1」= 打开第 1 栏看种子；「下载1」「1 全部」= 把第 1 栏的种子整栏下；
# 栏里回「全」= 整栏下，回「返回」= 回栏菜单重选。
LANE_ALL_WORDS = ("全部下载", "整栏全下", "下载全部", "全部下", "整栏", "都下",
                  "全下", "全部", "全")
LANE_BACK_WORDS = ("返回", "返回栏", "所有栏", "全部栏", "栏目", "重选", "回", "0")


def is_lane_all(text: str) -> bool:
    """栏里回「全 / 全部 / 整栏」：这一栏的种子全部下。"""
    return _clean(text).strip("。.!！ ") in LANE_ALL_WORDS


def is_lane_back(text: str) -> bool:
    """栏里回「返回 / 0」：回到栏菜单重选一栏。"""
    return _clean(text).strip("。.!！ ") in LANE_BACK_WORDS


def parse_lane_cmd(text: str, total: int) -> tuple[str, int] | None:
    """栏菜单上的整栏下载指令：``下载1`` / ``下1`` / ``1全`` / ``1 全部`` → ``("all", 1)``。

    光回「1」是打开第 1 栏看种子，不算整栏下载；认不出返回 None。
    """
    s = _clean(text)
    if not s or total <= 0:
        return None
    m = re.fullmatch(r"(?:全部|整栏|全下)?(?:下载|下)\s*第?\s*(\d{1,2})\s*栏?", s)
    if not m:
        m = re.fullmatch(
            r"第?\s*(\d{1,2})\s*栏?\s*(?:全部下载|整栏全下|全部下|下载全部|整栏|全下|都下|全部|全)", s)
    if not m:
        m = re.fullmatch(r"(?:全部|整栏|全下|全)\s*第?\s*(\d{1,2})\s*栏?", s)
    if not m:
        return None
    idx = int(m.group(1))
    if 1 <= idx <= total:
        return "all", idx
    return None


def parse_episodes(addr: str) -> tuple[int | None, int | None]:
    """「1」「3-5」→ (起始, 结束)；不是这种形态返回 (None, None)。"""
    hit = _RANGE_RE.match(_clean(addr))
    if not hit:
        return None, None
    start = int(hit.group(1))
    end = int(hit.group(2)) if hit.group(2) else start
    if start > end:
        start, end = end, start
    return start, end


def pick_rows(addr: str, total: int, *, multi: bool = False) -> list[int] | None:
    """把用户的回复翻成序号列表（1 起）。

    multi=False 只接受单个序号（选订阅候选）；multi=True 支持「1,3」「1-4」（挑资源）。
    非法 / 越界返回 None，由调用方决定怎么提示。
    """
    text = _clean(addr)
    if not text or total <= 0:
        return None
    nums: list[int] = []
    for piece in re.split(r"[,、/+\s]+", text):
        if not piece:
            continue
        start, end = parse_episodes(piece)
        if start is None:
            return None
        if not multi and start != end:
            return None
        for n in range(start, end + 1):
            if n < 1 or n > total:
                return None
            if n not in nums:
                nums.append(n)
    return nums or None


_WEEK_CN = {"mon": "一", "tue": "二", "wed": "三", "thu": "四",
            "fri": "五", "sat": "六", "sun": "日"}

# 「就这样吧」这类确认词：用户不想再改参数时一句话建订阅
_CONFIRM_WORDS = ("确定", "确认", "就这样", "就这个", "默认", "都行", "随便", "可以",
                  "好了", "开始", "ok", "OK", "Ok", "yes", "嗯")


def is_confirm(text: str) -> bool:
    """判断这句话是不是「按当前设置建吧」。"""
    s = _clean(text).strip("。.!！ ")
    if not s:
        return False
    if s in _CONFIRM_WORDS:
        return True
    # 「就这样吧」「那就确定」「默认就行」这类也不刁难用户
    return any(w in s for w in ("就这样", "就按这个", "默认", "都行", "照这个", "开始吧"))


# 「是 / 对 / 好」这类肯定词：认片屏只有一部候选时，等于「就第 1 部」
_AFFIRM_WORDS = ("是", "对", "好", "嗯", "是的", "对的", "好的", "没错", "就是",
                 "这个", "嗯嗯", "嗯哪", "行")


def is_affirm(text: str) -> bool:
    """单个肯定词（不是「1 是」这种带序号的，那种交给 ``parse_dl_reply``）。"""
    s = _clean(text).strip("。.!！ ")
    return s in _AFFIRM_WORDS


def schedule_text(opts: dict[str, Any] | None) -> str:
    """把计划字段翻成一句人话；没设就返回空串（由调用方补默认）。"""
    opts = dict(opts or {})
    mode = opts.get("schedule_mode")
    if mode == "interval":
        minutes = int(opts.get("schedule_interval") or 0)
        if minutes:
            return f"每 {minutes // 60} 小时" if minutes % 60 == 0 and minutes >= 60 else f"每 {minutes} 分钟"
    if mode == "weekly":
        day = _WEEK_CN.get(str(opts.get("schedule_weekday") or "mon"), "一")
        return f"每周{day} {opts.get('schedule_time') or '19:00'}"
    if mode == "recommend":
        rec = str(opts.get("recommend_date") or "").strip()
        return f"按推荐时间（{rec} 起）" if rec else "按推荐时间"
    if mode == "daily" and opts.get("schedule_time"):
        return f"每天 {opts['schedule_time']}"
    return ""


def opts_summary(
    opts: dict[str, Any] | None,
    *,
    site_total: int = 0,
    plan_text: str = "",
) -> str:
    """一行摘要：集数范围 · 站点 · 刷新计划。"""
    opts = dict(opts or {})
    bits: list[str] = []
    start = int(opts.get("ep_start") or 0)
    end = int(opts.get("ep_end") or 0)
    if start and end and end != start:
        bits.append(f"只下第{start}-{end}集")
    elif start:
        bits.append(f"从第{start}集起")
    else:
        bits.append("从第1集起")
    if opts.get("site_names"):
        bits.append(str(opts["site_names"]))
    elif opts.get("site_ids"):
        bits.append(f"{len(opts['site_ids'])} 个站点")
    elif site_total:
        bits.append(f"全部 {site_total} 个可搜站")
    else:
        bits.append("全部可搜站")
    if opts.get("resolution"):
        bits.append(f"只要{str(opts['resolution']).upper()}")
    plan = schedule_text(opts) or plan_text
    if plan:
        bits.append(plan)
    if opts.get("run_now"):
        bits.append("建完立即搜一轮")
    return " · ".join(bits)


def _cand_title(cand: dict) -> str:
    """候选标题 + 年份 / 类型 / 集数，一行说清是哪一部。"""
    kind = "剧集" if str(cand.get("kind")) == "series" else "电影"
    bits = [str(cand.get("year") or "年份未知"), kind]
    eps = int(cand.get("eps") or 0)
    if kind == "剧集" and eps:
        bits.append(f"{eps}集")
    if cand.get("is_anim"):
        bits.append("动画")
    return f"{cand.get('title') or ''}（{' · '.join(bits)}）"


def render_pick_menu(
    cand: dict,
    *,
    opts: dict[str, Any] | None = None,
    site_total: int = 0,
    plan_text: str = "",
) -> str:
    """选完候选后的第二屏：让用户定集数 / 站点 / 刷新时间。

    排版刻意短小分层（QQ 单条消息内多空行反而显得挤）：
    已选 → 当前设置 → 怎么改（三行）→ 怎么收尾。每行一个动作。
    """
    return "\n".join([
        f"已选：{_cand_title(cand)}",
        f"当前：{opts_summary(opts, site_total=site_total, plan_text=plan_text)}",
        "",
        "改一项回一句，方括号包起来（不包也认）：",
        "集数 [从5集] 或 [5-8集]",
        "站点 [站点馒头]（多个逗号：[站点馒头,岛]）",
        "清晰度 [1080P] / [4K] / [720P]",
        "刷新 [每天3:00] / [每30分钟] / [每周三21:30]",
        "",
        "不改就回「确定」，我按上面设置建订阅并立刻补搜一轮。",
    ])


def render_opts_state(
    cand: dict,
    *,
    opts: dict[str, Any] | None = None,
    site_total: int = 0,
    plan_text: str = "",
) -> str:
    """改完一项后的第三屏：回显当前设置 + 提示怎么收尾。"""
    return "\n".join([
        f"已记下：{_cand_title(cand)}",
        f"当前：{opts_summary(opts, site_total=site_total, plan_text=plan_text)}",
        "回「确定」开始；还能接着改 [从5集] [站点馒头] [每天3:00]。",
    ])


def render_no_choice(key: str = "sub") -> str:
    """没有进行中的选择时的提示。"""
    if key == "dl":
        return "没有待选资源。先发「收 片名」，我列资源给你选。"
    return "没有进行中的选择。先发「订阅 片名」，我列同名作品给你选。"


def render_intent_hint(kind: str) -> str:
    """用户只发了动词（收 / 查 / 订阅）没带片名时怎么用。"""
    if kind == "find":
        return ("用法：收 片名 站点 清晰度 —— 列资源后回序号直接下，不挂订阅。\n"
                "例：收 天下第一 织梦 / 查资源 仙逆 馒头 1080P")
    return ("用法：订阅 片名 站点 清晰度 周期 —— 一条说全，最省事。\n"
            "例：订阅 天下第一 观众 1080P 周一5:30\n"
            "只想下这一次就别订阅，直接发「收 天下第一 织梦」")


def split_intent(text: str) -> tuple[str, str]:
    """识别「订阅 X」「收 X」「查 X」这类自然语言入口，返回 (类型, 片名)。

    类型：sub（建订阅追更）/ find（只找资源、回序号直接下载）/ 空串（不是本插件入口）。
    用户在 QQ 里不带斜杠发消息时，宿主的原生交互链会抢先吃掉，
    插件要靠这个函数把「订阅 XXX」这类句子认出来并接管。

    「收 / 查」一律算 **找资源直接下**：用户说「收 天下第一 织梦」的本意是
    「去织梦找这部，列出来我挑一个下」，不是「挂一条每天追更的订阅」。
    要订阅请说「订阅 / 追剧 / 追番」；找资源那一屏回「订阅」也能转成追更。
    """
    s = _clean(text).strip()
    if not s:
        return "", ""
    # 问媒体库 / 评分这种不是下单：明确让给宿主的智能体，别被「收」「查」带跑
    if s.startswith(("媒体库", "资源库", "库里", "库中", "豆瓣", "评分", "海报")):
        return "", ""
    # 先去掉可能的命令前缀和礼貌词
    s = re.sub(r"^/\s*[A-Za-z]+\s*", "", s).strip()
    s = re.sub(r"^(?:帮我|帮忙|麻烦|请|给我|我要|我想|想)\s*", "", s).strip()
    # 「订阅列表」「我的订阅」是看订阅本身，不是要订阅某部叫「列表」的片。
    # 以前这里会掉进下面的「订阅 片名」分支，拿「列表」去搜 TMDB，白跑一圈。
    compact = re.sub(r"\s+", "", s)
    if compact in ("我的订阅", "订阅列表", "订阅清单", "订阅管理", "订阅情况", "订阅进度",
                   "订阅记录", "查看订阅", "看看订阅", "看下订阅", "看一下订阅",
                   "列出订阅", "显示订阅", "查订阅", "查一下订阅", "查订阅列表"):
        return "list", ""
    if re.fullmatch(r"(?:我的|查看|看看|看下|看一下|列出|显示|查一下?)订阅(?:列表|清单|情况|进度|管理)", compact):
        return "list", ""
    # 先把长动词认完（「查资源」「找资源」「直接下载」），否则会被下面的单字「查」截胡
    for verbs, kind in (
        (("找一下资源", "搜索资源", "找资源", "找片", "查一下资源", "查资源", "查片"),
         "find"),
        (("直接下载", "直接下", "下载这个", "只下载"), "find"),
        (("添加订阅", "订阅", "追剧", "追番", "追更", "订上"), "sub"),
    ):
        for verb in verbs:
            if s.startswith(verb):
                rest = s[len(verb):].strip(" ,，、:：")
                return kind, rest
    # 「收 片名」「查 片名」= 找资源直接下（要挡掉收到/收藏、查快递这类日常词）
    for verb in ("收一下", "收录", "收", "查一下", "查询", "查", "搜一下", "搜片"):
        if not s.startswith(verb):
            continue
        if verb == "收" and s[:2] in _DAILY_COLLECT:
            return "", ""
        if verb == "收录" and s.startswith("收录机"):
            return "", ""
        rest = s[len(verb):].strip(" ,，、:：")
        if not rest:
            return "find", ""
        # 片名至少两个字；「收了」「收好」「查了」是聊天，不是下单
        if len(rest) < 2 or rest in ("了", "到", "好", "吧", "过", "起", "下", "个"):
            return "", ""
        if verb in ("查", "查一下", "查询") and rest[:2] in _DAILY_CHECK:
            return "", ""
        return "find", rest
    return "", ""


def _short(text: str, limit: int = 70) -> str:
    """简介压成一行：去换行、超长截断加省略号。"""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s:
        return ""
    s = re.sub(r"^(?:又名|别名)[:：]?", "", s)
    return s if len(s) <= limit else s[: limit - 1].rstrip("，,。.、 ") + "…"


def _dw(text: str) -> int:
    """字符串在 QQ 里占的显示宽度：汉字/全角算 2，英文数字算 1。

    ``len()`` 数的是字符数，``我的天才女友 第三季`` 和 ``Season 3`` 一样长，
    实际前者占两倍宽度——QQ 一行只放得下 26 个汉字，按字符数掐必然溢出折行。
    """
    import unicodedata
    total = 0
    for ch in str(text or ""):
        total += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return total


def _cut_width(text: str, limit: int) -> str:
    """从前往后取不超过 ``limit`` 宽度的一段，切点尽量落在空格上。"""
    out: list[str] = []
    used = 0
    for ch in text:
        w = _dw(ch)
        if used + w > limit:
            break
        out.append(ch)
        used += w
    if len(out) < len(text):
        # 切在英文单词中间会像乱码（l'amica geni…），往前退到最近的空格
        for i in range(len(out) - 1, max(-1, len(out) - 9), -1):
            if out[i] == " ":
                del out[i:]
                break
    return "".join(out).strip()


def _balance_brackets(text: str) -> str:
    """收尾处没闭合的 ``【简`` ``（台`` 一律砍掉，别留半个括号在行尾。"""
    out = text.rstrip(" ，,。.、/·|")
    for open_ch, close_ch in (("【", "】"), ("（", "）")):
        if out.count(open_ch) > out.count(close_ch):
            cut = out.rfind(open_ch)
            if cut > 0:
                out = out[:cut].rstrip(" ，,。.、/·|")
    return out


def _fit_width(text: str, *, head_w: int = 38, tail_w: int = 8) -> str:
    """按**显示宽度**掐标题：留头留尾，够宽就原样给。

    ``_fit_title`` 是按字符数掐的，中英混排时估不准（中文按 1 算，实际占 2），
    长标题在 QQ 里还是会被宿主再折一次。这里直接用宽度算，保证标题行不折。
    """
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    s = (s.replace("[", "【").replace("]", "】")
          .replace("(", "（").replace(")", "）"))
    if _dw(s) <= head_w + tail_w:
        return _balance_brackets(s)
    # 省略号本身占 1 宽：从头部预算里先扣掉，整行才真的不超过 head_w + tail_w
    left = _balance_brackets(_cut_width(s, max(1, head_w - 1)))
    right = (_balance_brackets(_cut_width(s[::-1], tail_w)[::-1])
             if tail_w else "")
    if not left:
        return s[:1] + "…"
    return f"{left}…{right}" if right else f"{left}…"


def _fit_title(text: str, head: int = 48, tail: int = 26) -> str:
    """资源标题：短的原样给，长的掐中间、留头留尾，保证「看得全、分得清」。

    掐中间而不是掐尾，是因为 PT 标题的结构基本是「片名 / 别名 / 季集 / 清晰度 /
    字幕 / 版本」，真正用来区分同一部戏不同资源的信息（第几集、1080p、国语中字、
    修复版）全在末尾；只留开头会让一屏好几条长得一模一样，用户没法挑。

    同时把半角 `[]` `()` 换成全角：QQ 机器人的 Markdown 会把 `\\[` `\\]` 当块级
    公式定界符（`\\(` `\\)` 是行内公式），半角方括号出现在正文里会被渲染成一条
    居中公式——之前的序号 `[1]` 变成单独一行「1」就是这个原因。
    """
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    s = (s.replace("[", "【").replace("]", "】")
          .replace("(", "（").replace(")", "）"))
    if len(s) <= head + tail + 3:
        return s
    left = s[:_snap_at(s, head)].rstrip(" ，,。.、/·|")
    right = s[_snap_at(s, len(s) - tail):].lstrip(" ，,。.、/·|")
    return f"{left}…{right}"


def _snap_at(s: str, pos: int, *, slack: int = 9) -> int:
    """把切点往前吸附到最近的空格上，别把单词切成两半。

    `l'amica geniale` 从中间切开成了 `l'amica geni`，末尾又从 `HBO` 里切出
    `BO 出品`，两边都像乱码。PT 标题是空格分词的，切点前 slack 个字符内
    只要有空格就挪过去；两个切点都只往前挪（头少留一点、尾多留一点），
    保证不会因为吸附反而把有用的尾巴扔掉。中文标题没空格，就还按原位置硬切。
    """
    n = len(s)
    if pos <= 0 or pos >= n:
        return max(0, min(n, pos))
    for i in range(pos - 1, max(0, pos - slack) - 1, -1):
        if s[i] == " ":
            return i
    return pos


def _title_pick_bits(c: dict) -> str:
    """候选括号里那一段：``1999 · 剧集 · 家庭/冒险``；动画写 ``动漫``。

    动漫在站点分类里也算电视剧，认片屏是唯一能提前说清「这是动画还是真人」
    的地方——看到「剧集」以为是真人剧、下回来才发现是动画，是最常见的选错。
    """
    movie = str(c.get("kind")) == "movie"
    anim = bool(c.get("is_anim"))
    kind = "动画电影" if (movie and anim) else ("电影" if movie else ("动漫" if anim else "剧集"))
    bits = [str(c.get("year") or "年份未知"), kind]
    genres = [str(g).strip() for g in (c.get("genres") or []) if str(g).strip()]
    if anim:
        genres = [g for g in genres if g != "动画"]
    if genres:
        bits.append("/".join(genres[:2]))
    return " · ".join(bits)


def _soft_line(text: str, width: int) -> str:
    """按**显示宽度**压成一行简介，切点不落在空白中间。"""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s:
        return ""
    cut = _cut_width(s, width)
    if len(cut) < len(s):
        cut = cut.rstrip(" ，,。.、·|") + "…"
    return cut


def render_title_pick(query: str, cands: Iterable[dict], *,
                      limit: int = MAX_CANDIDATES) -> str:
    """没带站点时的第一屏：先请用户确认 TMDB 是哪一部，再去全站搜种子。

    和 ``render_candidates`` 的区别在用途：那边是建订阅（后面还要选集数、站点、
    计划），这边只是**认片**——所以每条说清「年份 / 类型 / 题材 / 一句简介」就够，
    末尾只给两个动作：回序号，或者带上站点直接搜。

    为什么要多这一步：不带站点意味着要在十几个站里同时搜，片名一旦重名
    （《海绵宝宝》有 1999 剧集、2024 大电影、还有一堆剧场版），全站搜回来的
    就是几部混在一起，用户还得自己从种子名里挑。先认一次片，等于把搜索词从
    「海绵宝宝」收窄成「海绵宝宝：拯救比奇堡 2024」，正确率高很多。
    """
    if is_rich():
        return _render_title_pick_md(query, cands, limit=limit)
    if is_qq():
        return _render_title_pick_qq(query, cands, limit=limit)
    items = list(cands)[:limit]
    lines = [f"「{query}」有 {len(items)} 个同名作品，回序号定是哪一部："]
    for i, c in enumerate(items, 1):
        title = str(c.get("title") or c.get("meta_title") or "")
        lines.append(f"{i}. {title}（{_title_pick_bits(c)}）")
        brief = _short(c.get("overview") or "", 50)
        if brief:
            lines.append(f"   {brief}")
    lines.append("回序号我去全站搜种子；带站点就直接搜：收 片名 站名")
    return "\n".join(lines)


def _render_title_pick_md(query: str, cands: Iterable[dict], *,
                          limit: int = MAX_CANDIDATES) -> str:
    items = list(cands)[:limit]
    lines = [f"**「{query}」有 {len(items)} 个同名作品，先定是哪一部**", ""]
    for i, c in enumerate(items, 1):
        title = str(c.get("title") or c.get("meta_title") or "")
        lines.append(f"{i}. **{title}**（{_title_pick_bits(c)}）")
        brief = _short(c.get("overview") or "", 60)
        if brief:
            lines.append(f"   {brief}")
    lines.append("")
    lines.append("回序号，我按它去全站搜种子；带站点就直接搜：收 片名 站名")
    return "\n".join(lines)


def _qq_meta_text(c: dict) -> str:
    """单片卡的「评分 · 地区 · 集数/时长」一行，缺哪项就跳哪项。"""
    bits: list[str] = []
    rating = str(c.get("rating") or "").strip()
    if rating and rating not in ("0", "0.0"):
        bits.append(f"评分 {rating}")
    country = str(c.get("country") or "").strip()
    if country:
        bits.append(country)
    eps = int(c.get("total_eps") or 0)
    runtime = int(c.get("runtime") or 0)
    if eps > 1:
        bits.append(f"共{eps}集")
    elif runtime:
        bits.append(f"{runtime}分钟")
    return " · ".join(bits)


def _last_punct(s: str, width: int) -> int:
    """``s`` 里「按显示宽度不超过 ``width``」能容纳的最后一个标点的下标，没有返回 -1。

    注意不能用 ``s.rfind("，", 0, width)``：那是**字符**下标，中文一个字占 2 宽，
    按字符数找会把 38 宽的预算当成 76 宽，切出来的行直接超宽折行（实测过一次）。
    """
    best, used = -1, 0
    for i, ch in enumerate(s):
        used += _dw(ch)
        if used > width:
            break
        if ch in "，。、；":
            best = i
    return best


def _qq_overview(text: str, *, width: int | None = None,
                 max_lines: int = 2) -> list[str]:
    """简介按显示宽度折成最多两行：优先断在标点后，末行还剩字才加省略号。

    两个坑都在这函数里：贪心按满宽切，第二行可能只剩「坤。」这种孤字；
    而切点刚好落在逗号前，下一行就会以「，」开头。所以先按「需要几行」把
    宽度平均分（两行时各占一半），再优先断到标点后面；实在没有合适的标点，
    就把最后一个字让给下一行，别让逗号跑到行首。
    """
    width = _QQ_META_W if width is None else int(width)
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s or max_lines <= 0:
        return []
    total = _dw(s)
    if total <= width:
        return [s]
    if max_lines == 1:
        return [_cut_width(s, max(8, width - 2)).rstrip(" ，,。.、·|") + "…"]

    # 需要几行就按几行平均分：一次能装下两行时，别让第二行只剩一两个字
    need = max(1, (total + width - 1) // width)
    if total <= width * max_lines:
        target = max(10, (total + need - 1) // need)
    else:
        target = width

    out: list[str] = []
    while s and len(out) < max_lines:
        last = len(out) == max_lines - 1
        cap = width if last else min(target, width)
        cut = _cut_width(s, cap)
        if not cut:
            break
        if last:
            # 末行还有剩余才加「…」；刚好装下就原样给。加省略号时先留 2 宽，
            # 否则「38 宽 + …」就变成 40，手机又折一行。
            if len(cut) < len(s):
                cut = _cut_width(s, max(8, width - 2))
                out.append(cut.rstrip(" ，,。.、·|") + "…")
            else:
                out.append(cut)
            break
        # 往后找一个标点（不超过整行宽），断在那里最自然；
        # 但别短到不像一行，也别把剩下的挤到下一行放不下
        p = _last_punct(s, width)
        if (p + 1 > len(cut) and _dw(s[:p + 1]) >= cap * 0.5
                and _dw(s[p + 1:]) <= width):
            cut = s[:p + 1]
        elif s[len(cut):len(cut) + 1] in ("，", "。", "、", "；") and len(cut) > 3:
            # 切点正好卡在标点前：把最后一个字让下去，别让下一行以「，」开头
            cut = cut[:-1].rstrip()
        out.append(cut.rstrip())
        s = s[len(cut):].lstrip()
        # 剩下的只有一个句号这种，不值得为它单开一行
        if not s.strip("，,。.、·|！!？?…—"):
            break
    return out
    return out


def _qq_card_lines(c: dict, *, width: int | None = None,
                   indent: str = "", overview_lines: int = 2) -> list[str]:
    """一部作品的信息块：类型行 / 评分·地区·集数 / 主演 / 多行简介。

    单片卡和「多部逐条发」共用同一套字段，两处看到的东西才一致。``width``
    是整行上限（含 ``indent``）；单条消息不用缩进，就多出 4 个半角宽度。
    ``overview_lines`` 控制简介最多折几行：多部认片屏去掉海报后把这块放大到
    5-6 行，纯文字也能看全剧情梗概；单片卡保留紧凑的两行。
    """
    width = _QQ_LINE_W if width is None else int(width)
    pad = _dw(indent)
    avail = max(12, width - pad)
    out: list[str] = []
    bits = _title_pick_bits(c)
    if bits:
        out.append(f"{indent}{_fit_width(bits, head_w=avail, tail_w=0)}")
    meta = _qq_meta_text(c)
    if meta:
        out.append(f"{indent}{_fit_width(meta, head_w=avail, tail_w=0)}")
    cast = _qq_cast_text(c, budget=max(6, avail - 7))
    if cast:
        out.append(f"{indent}主演 {cast}")
    for ln in _qq_overview(c.get("overview"), width=avail,
                           max_lines=max(1, int(overview_lines))):
        out.append(f"{indent}{ln}")
    return out


def _title_pick_cards_qq(query: str, items: list[dict]) -> str:
    """多部同名：先发一句总述，再一条一部连发（纯文字，不挂海报）。

    以前每条自带一张海报（QQ 一条消息只能挂一张图），但 QQ 素材库在发送瞬间
    偶发上传失败、回退到公网图床 URL 后 QQ 平台侧又拉不动 TMDB CDN，导致
    1/5、2/5 这种灰框破图、同一条消息里 3/5 却正常——用户反馈「还是一样」。
    干脆把海报从认片屏拿掉：多部同名本来就要靠片名 / 年份 / 类型 / 题材 / 主演
    / 简介来认，把简介从两行放大到 5-6 行，信息量只多不少，还彻底绕开 QQ 图片
    链路的不稳定。序号写成 ``2/5``，回数字就是选那部。

    返回总述那一条，其余卡片挂在上下文的待发队列上，由发送层依次发出。
    """
    total = len(items)
    lines = [f"「{query}」{total} 个同名作品"]
    lines.append("每条一部，回序号（1-%d）就行。" % total)
    lines.append("只搜某站就带站名：收 片名 站名")
    cards: list[dict] = []
    for i, c in enumerate(items, 1):
        title = str(c.get("title") or c.get("meta_title") or "")
        head = f"{i}/{total} {_fit_width(title, head_w=_QQ_LINE_W - 6, tail_w=0)}"
        # 认片屏去图后简介放大到 6 行：一张海报的版面让给文字，更清楚也更稳
        cards.append({"text": "\n".join(
            [head] + _qq_card_lines(c, overview_lines=6))})
    set_outbox(cards)
    return "\n".join(lines)


def _render_title_pick_qq(query: str, cands: Iterable[dict], *,
                          limit: int = MAX_CANDIDATES) -> str:
    """QQ 版认片屏：一部是「单片卡」，多部是「总述 + 一条一部」。

    两档都不挂海报（QQ 素材库发送瞬间偶发上传失败、回退公网图床 URL 又
    拉不动 TMDB CDN，会破图；认片要的字段纯文字就够），简介放大到 6 行，
    让「收 片名」的同名认片屏彻底绕开 QQ 图片链路、只靠文字认片。
    单片卡：片名 / 年份·类型·题材 / 评分·地区·集数 / 主演 / 6 行简介。
    多部同名：先发一句「N 个同名作品」，其余每部各占一条（``set_outbox``）。
    """
    items = list(cands)[:limit]
    if not items:
        return f"「{query}」没找到对得上的作品，带上站点直接搜：收 片名 站名"
    if len(items) > 1:
        return _title_pick_cards_qq(query, items)
    c = items[0]
    title = str(c.get("title") or c.get("meta_title") or "")
    # 首行是消息标题，宿主按标题字号渲染，比正文窄：写短一点才不会自己折行
    lines = [f"「{query}」1 个结果，是这部吗"]
    lines.append(f"1. {_fit_width(title, head_w=_QQ_LINE_W - 4, tail_w=0)}")
    # 单片卡同样去掉海报、简介放到 6 行：QQ 素材库上传偶发失败会破图，
    # 认片要的年份/类型/题材/主演/剧情梗概纯文字就够，还更稳。
    lines.extend(_qq_card_lines(c, indent=_QQ_INDENT, overview_lines=6))
    lines.append("回 1 或「是」，我去全站搜种子。")
    lines.append("只搜某站就带站名：收 片名 站名")
    return "\n".join(lines)


def render_candidates(
    query: str,
    cands: Iterable[dict],
    *,
    limit: int = MAX_CANDIDATES,
    with_hint: bool = True,
) -> str:
    """列候选：每部两行（标题 · 年份 · 类型 · 集数 · 题材 + 一句简介），末尾给下一步。

    同名作品光看「年份 + 剧集」经常还是分不清（《天下第一》1997/2002/2005
    三部剧、1983/2021 两部电影），所以每部再补一行：题材 + 简介开头 30 来字。
    简介只取一行、超长截断，5 部最多多占 5 行，不至于刷屏。
    """
    if is_rich():
        return _render_candidates_md(query, cands, limit=limit, with_hint=with_hint)
    if is_qq():
        return _render_candidates_qq(query, cands, limit=limit, with_hint=with_hint)
    items = list(cands)[:limit]
    lines = [f"「{query}」找到 {len(items)} 个同名作品，回序号选："]
    for i, c in enumerate(items, 1):
        kind = "剧集" if str(c.get("kind")) == "series" else "电影"
        bits = [str(c.get("year") or "年份未知"), kind]
        if c.get("is_anim"):
            bits.append("动画")
        eps = int(c.get("eps") or c.get("total_eps") or 0)
        if str(c.get("kind")) != "movie" and eps:
            bits.append(f"{eps}集")
        genres = [str(g).strip() for g in (c.get("genres") or []) if str(g).strip()][:2]
        if genres:
            bits.append("/".join(genres))
        title = c.get("title") or c.get("meta_title") or ""
        lines.append(f"【{i}】{title}（{' · '.join(bits)}）")
        # 认片的关键细节：一句简介（没有就跳过，不留空行）
        brief = _short(c.get("overview") or c.get("description") or "", 36)
        if brief:
            lines.append(f"· {brief}")
    if with_hint:
        lines.append("回序号选（如 1；也能一条说全：从5集 / 站点馒头 / 每天3:00）")
    return "\n".join(lines)


_UI_RES = {"4k": "4K", "1080p": "1080p", "720p": "720p", "480p": "480p"}
_UI_CODEC = {"h264": "x264", "h265": "x265", "av1": "AV1", "vc1": "VC-1", "xvid": "XviD"}
_UI_SOURCE = {"webdl": "WEB-DL", "bluray": "BluRay", "remux": "REMUX",
              "hdtv": "HDTV", "dvd": "DVD", "tc": "枪版"}
# 官组/官方发布词（与 rules.GROUP_RE 一致），用于判定「官种免费」
_GROUP_UI_RE = re.compile(r"官组|官方|原组|\bgz\b|\bwiki\b|\bcmct\b|\bfrds\b", re.I)

_YEAR_TEXT_RE = re.compile(r"(?:19|20)\d{2}")
_EP_PACK_RE = re.compile(r"(?:全|共)\s*(\d{1,4})\s*[集话話]")
_GROUP_TAIL_RE = re.compile(r"[-@]([A-Za-z][A-Za-z0-9@._]{1,13})$")
_GROUP_NOISE = {
    "1080p", "720p", "2160p", "480p", "4k", "uhd", "web", "webdl", "webrip", "dl",
    "hdtv", "bluray", "bdrip", "remux", "x264", "x265", "h264", "h265", "hevc",
    "avc", "aac", "ddp", "dts", "hdr", "dv", "chs", "cht", "gb", "big", "mkv", "mp4",
}


def row_year(r: dict) -> str:
    """资源年份：优先结构化字段，其次从标题/简介里捞 19xx / 20xx。

    PT 标题里年份是区分「同名不同版」最可靠的字段（天下第一 2005 剧集 vs
    1983 电影），而且标题被掐中间显示时年份常常正好被掐掉，所以单独抠出来。
    """
    year = str(r.get("year") or "").strip()
    if re.fullmatch(r"(?:19|20)\d{2}", year):
        return year
    hay = f"{r.get('title') or ''} {r.get('description') or ''}"
    m = _YEAR_TEXT_RE.search(hay)
    return m.group(0) if m else ""


def row_episode_text(r: dict) -> str:
    """「第5集」/「全35集」/「13-24集」：单集优先，其次读结构化覆盖集数和标题的包写法。"""
    return row_ep_label(r)


def row_subs(r: dict) -> str:
    """字幕标记：特效 / 中字 / 无字（选片时最影响观感的一项）。

    先信 MP 解析出来的 attrs；站点解析没给出时再退到标题/简介里看关键词——
    真实标题里「简繁字幕」「国语 带评论 简繁字幕」这类写法很常见，
    漏掉就等于让用户在两条几乎一样的种子里瞎猜。
    """
    attrs = r.get("attrs") or {}
    if attrs.get("specsub"):
        return "特效字幕"
    if attrs.get("cnsub"):
        return "中字"
    if attrs.get("nosub"):
        return "无字"
    hay = f"{r.get('title') or ''} {r.get('description') or ''}"
    if re.search(r"特效字幕|特效\s*字幕", hay):
        return "特效字幕"
    if re.search(r"简繁|简中|繁中|中字|中文字幕|简英|双语字幕|CHS|CHT", hay, re.I):
        return "中字"
    if re.search(r"无字|生肉|NoSub", hay, re.I):
        return "无字"
    return ""


def row_audio(r: dict) -> str:
    """音轨语言：国配 / 粤语（有就带一句，没有不占位）。"""
    hay = f"{r.get('title') or ''} {r.get('description') or ''}"
    if re.search(r"国语|国配|普通话|国语配音", hay):
        return "国配"
    if re.search(r"粤语", hay):
        return "粤语"
    return ""


def row_group(r: dict) -> str:
    """压制组/发布组：标题末尾的 -FRDS / -CHD 这类，认组的人一眼就知道质量。"""
    m = _GROUP_TAIL_RE.search(str(r.get("title") or "").strip())
    if not m:
        return ""
    name = m.group(1).strip("@._")
    if not name or name.lower() in _GROUP_NOISE or len(name) < 2:
        return ""
    return name


def _is_official(r: dict) -> bool:
    """是否官方发布（官种）：badges 带「官组」，或标题/描述带官组词。"""
    badges = [str(b) for b in (r.get("badges") or [])]
    badges += [str(b) for b in ((r.get("attrs") or {}).get("badges") or [])]
    if "官组" in badges:
        return True
    hay = f"{r.get('title') or ''} {r.get('description') or ''}"
    return bool(_GROUP_UI_RE.search(hay))


def _attrs_spec(r: dict) -> str:
    """资源行的清晰度/编码/来源：从 attrs 读，如「1080p·x265·WEB-DL」。

    资源行没有顶层 resolution 字段，真正的规格都在 `attrs`（resolutions /
    codecs / sources / hdr）里，之前没读所以一直不显示。用「·」紧凑连接，
    三个都齐时也只占十几个字宽。
    """
    attrs = r.get("attrs") or {}
    parts: list[str] = []
    for res in attrs.get("resolutions") or []:
        parts.append(_UI_RES.get(str(res).lower(), str(res)))
    for codec in attrs.get("codecs") or []:
        parts.append(_UI_CODEC.get(str(codec).lower(), str(codec)))
    for src in attrs.get("sources") or []:
        parts.append(_UI_SOURCE.get(str(src).lower(), str(src)))
    if attrs.get("hdr"):
        parts.append("HDR")
    return "·".join(parts)


def _res_meta(r: dict, show_site: bool = True) -> str:
    """一行的副信息：站点 · 年份 · 集数 · 做种/下载 · 字幕 · 规格 · 体积 · 标记。

    顺序按「挑片时眼睛怎么走」排：

    1. 年份 / 集数 / 字幕——**认片**用：同名作品（天下第一 2005 / 1983）光看
       被掐过的标题分不清，这几个字最靠前，回数字前能对一眼；
    2. 做种 / 下载——**下不下得动**；
    3. 清晰度/编码/来源/体积/压制组——**什么货**；
    4. 免费 / H&R / 促销——**划不划算**。

    站点名由调用方决定放哪（默认放参数行首，见 ``render_resources`` 里把站点
    提到标题行时传 ``show_site=False``）。
    """
    bits: list[str] = []
    if show_site and (r.get("site") or r.get("domain")):
        bits.append(str(r.get("site") or r.get("domain")))
    year = row_year(r)
    if year:
        bits.append(year)
    ep = row_episode_text(r)
    if ep:
        bits.append(ep)
    seed = r.get("seeders")
    if seed is not None:
        bits.append(f"做种 {seed}")
    peers = r.get("peers")
    if peers is not None:
        bits.append(f"下载 {peers}")
    # 「完成 xxx」不再显示：它对「下不下得动」没有参考价值，却要占十来个字，
    # 留着会把参数行挤成两行。做种/下载两个数已经够判断资源热不热。
    subs = row_subs(r)
    if subs:
        bits.append(subs)
    audio = row_audio(r)
    if audio:
        bits.append(audio)
    spec = _attrs_spec(r)
    if not spec:
        # 老数据没有 attrs 时退回顶层 resolution 兜底
        res = str(r.get("resolution") or "")
        if res:
            spec = (res.upper() if res.lower() in ("4k", "1080p", "720p", "480p") else res)
    if spec:
        bits.append(spec)
    size = r.get("size_gb")
    if size:
        try:
            v = float(size)
            bits.append(f"{v / 1024:.1f}T" if v >= 1024 else f"{v:.1f}G")
        except (TypeError, ValueError):
            pass
    group = row_group(r)
    if group:
        bits.append(group)
    if r.get("free") or "FREE" in (r.get("badges") or []):
        # 官种免费用下划线字符包住「官种免费」：QQ 里真正的 markdown 下划线
        # （__x__）会被 QQBot._escape_markdown 转义成字面双下划线，所以这里用
        # 全角下划线字符（＿），QQ 原样渲染、一定显示，比普通「免费」醒目。
        bits.append("＿官种免费＿" if _is_official(r) else "免费")
    else:
        for badge in (r.get("badges") or []):
            b = str(badge)
            if b in ("FREE", "2X", "2XFREE", "50%", "30%"):
                bits.append(b)
                break
    if r.get("hr") or "H&R" in (r.get("badges") or []):
        bits.append("H&R")
    return " · ".join(bits)


def render_resources(
    query: str,
    rows: Iterable[dict],
    *,
    offset: int = 0,
    page_size: int | None = None,
    total: int | None = None,
    limit: int | None = None,
    show_site: bool = True,
    note: str = "",
    other_from: int | None = None,
    hint: dict | None = None,
) -> str:
    """列资源：每条两行（「【序号】完整标题 + 站点」+「年份 · 集数 · 做种 · 规格 …」），分页。

    行数上限只是「一屏显示多少条」，不是搜到多少条；超出部分用「下一页」翻。
    排序由上层 `_rank_rows` 决定（名称精准命中优先，再按免费/做种）。

    ``note``：头部补充说明（例如「同名作品混着，可带年份缩小范围」）。
    ``other_from``：从第几条开始是「标题对不上片名的其他作品」，在那里插一条分隔。
    """
    if is_rich():
        return _render_resources_md(
            query, rows, offset=offset, page_size=page_size, total=total, limit=limit,
            show_site=show_site, note=note, other_from=other_from)
    if is_qq():
        return _render_resources_qq(
            query, rows, offset=offset, page_size=page_size, total=total, limit=limit,
            show_site=show_site, note=note, other_from=other_from, hint=hint)
    all_rows = list(rows)
    total = len(all_rows) if total is None else int(total)
    size = int(limit or page_size or page_limit())
    offset = max(0, int(offset))
    if offset >= total and total:
        offset = max(0, (total - 1) // size * size)
    items = all_rows[offset:offset + size]
    if not items:
        return (f"「{query}」没搜到符合条件的资源。\n"
                "换个片名重试，或去插件页把规则放宽（清晰度/体积/做种）。")
    first = offset + 1
    last = offset + len(items)
    if total > size:
        head = f"「{query}」共 {total} 条 · 第 {first}-{last} 条（做种降序）"
    else:
        head = f"「{query}」共 {total} 条（做种降序）"
    lines = [head]
    if note:
        lines.append(note)
    for idx in range(first, last + 1):
        if other_from and idx == other_from and other_from > first:
            lines.append("—— 以下标题对不上片名，可能是同名其他作品，认准再回序号 ——")
        r = all_rows[idx - 1]
        title = str(r.get("display_title") or r.get("title") or "").strip()
        site = str(r.get("site") or r.get("domain") or "").strip()
        # 标题行 = 「【序号】完整标题 + 站点名」：站点从参数行提到标题行，
        # 资源名和站点在同一行里对照，一眼看出「这条是哪个站的」；
        # 参数行只留年份/集数/做种/规格/体积/标记（show_site=False）。
        meta = _res_meta(r, show_site=False if (show_site and site) else show_site)
        t = _fit_title(title)
        if show_site and site:
            t = f"{t} {site}"
        # 标题独占一行（长标题让渠道自己折行，不再砍成 20 字），参数另起一行。
        lines.append(f"【{idx}】{t}")
        if meta:
            lines.append(meta)
    if total > size:
        if last < total:
            lines.append(f"共 {total} 条，还有 {total - last} 条 · 回「下一页」看第 {last + 1}-{min(total, last + size)} 条")
        else:
            lines.append(f"共 {total} 条 · 已是最后一页，回「上一页」往回翻")
    return "\n".join(lines)


def render_sub_created(sub: dict, **extra: Any) -> str:
    """订阅成功回执：认准的作品 + 站点 + 执行计划 + 下一步。"""
    name = sub.get("name") or ""
    kind = "剧集" if str(sub.get("kind") or "series") == "series" else "电影"
    bits: list[str] = []
    if sub.get("year"):
        bits.append(str(sub["year"]))
    bits.append(kind)
    if kind == "剧集":
        start, end = sub.get("ep_start"), sub.get("ep_end")
        if start and end and start != end:
            bits.append(f"第{start}-{end}集")
        elif start:
            bits.append(f"从第{start}集起")
        else:
            bits.append("从第1集起")
    sites = extra.get("site_names") or ""
    if not sites:
        n = len(sub.get("site_ids") or [])
        sites = f"{n} 个站点" if n else "未选站点"
    res = (sub.get("rules") or {}).get("resolutions") or []
    lines = [f"已订阅：{name}（{' · '.join(bits)}）", f"站点：{sites}"]
    if res:
        lines.append(f"清晰度：{', '.join(str(x).upper() for x in res)}")
    plan = extra.get("plan") or ""
    if plan:
        lines.append(f"计划：{plan}")
    if extra.get("ran"):
        lines.append(str(extra["ran"]))
    lines.append("要改集数/站点/时间去插件页；发「/ptlist」看全部订阅。")
    return "\n".join(lines)


def render_help() -> str:
    """第一次用或发错时的用法速查（尽量短）。"""
    return "\n".join([
        "【找资源 · 直接下载】",
        "收 片名 站点 —— 列资源，回 [1] 就下这条：[1-3] 下多条，不挂订阅",
        "例：收 天下第一 织梦 / 查资源 仙逆 馒头 1080P",
        "同名作品混在一起就带年份：收 天下第一 2005 织梦",
        "每条资源第二行带年份/集数/做种/规格/体积/字幕，按序号挑不会挑错",
        "【定时订阅追更】",
        "订阅 片名 站点 清晰度 周期 —— 一条说全：订阅 天下第一 观众 1080P 周一5:30",
        "建好订阅会先搜一轮，把能下的资源列出来：回 [1] 就下这条，回「不用」只挂着订阅",
        "列完候选回 [1] [从5集] [站点馒头] [每天3:00] —— 方括号可有可无",
        "找资源那一屏回「订阅」＝把这部改成定时追更",
        "TMDB 没收录也能用：带上站点（收 天下第一 织梦）就按资源名搜，不靠 TMDB",
        "排序：免费 → 同站上次的习惯 → 做种从多到少",
        "/ptlist 看订阅进度；/ptsub help 看这条",
    ])


def render_sub_list(subs: Iterable[dict], *, limit: int = 10) -> str:
    """我的订阅：一行一条，带进度，方便直接看状态。"""
    items = list(subs)
    if is_rich():
        return _render_sub_list_md(items, limit=limit)
    if is_qq():
        return _render_sub_list_qq(items, limit=limit)
    if not items:
        return "还没有订阅。发「订阅 片名」或「收 片名」开始。"
    lines = [f"共 {len(items)} 条订阅："]
    for i, s in enumerate(items[:limit], 1):
        name = s.get("name") or ""
        kind = "剧集" if str(s.get("kind") or "series") == "series" else "电影"
        flag = "" if s.get("enabled", True) else "（暂停）"
        done = s.get("done_eps")
        total = s.get("total_eps") or 0
        progress = ""
        if kind == "剧集" and total:
            progress = f" {int(done or 0)}/{int(total)}集"
        elif kind == "剧集" and done:
            progress = f" 已下{int(done)}集"
        lines.append(f"{i}. {name}{flag} · {kind}{progress}")
    if len(items) > limit:
        lines.append(f"…还有 {len(items) - limit} 条，去插件页看全部。")
    lines.append("回数字看详情：1 查看 · 也可直接发「删除 1」「暂停 1」「立即搜 1」。")
    return "\n".join(lines)


def _sub_kind_label(sub: dict) -> str:
    return "剧集" if str(sub.get("kind") or "series") == "series" else "电影"


def _sub_is_movie(sub: dict) -> bool:
    """电影／剧集判断只看原始 kind。

    别写成 ``_sub_kind_label(sub) == "movie"``——那是拿中文标签比英文值，
    永远不成立，电影会一路走到「剧集」那条分支上显示「未开始」。
    """
    return str(sub.get("kind") or "series") != "series"


def _sub_progress_text(sub: dict) -> str:
    """进度一句话：剧集看「已下/总集」，电影看「已入库 / 待下载」。"""
    if _sub_is_movie(sub):
        return "已入库" if sub.get("lib_in") else "待下载"
    total = int(sub.get("scope_total") or sub.get("total_eps") or 0)
    done = int(sub.get("scope_done") or sub.get("done_eps") or 0)
    end = int(sub.get("scope_end") or 0) or total
    start = int(sub.get("scope_start") or 0)
    # 没有总集数（TMDB 还没查到）时别硬写区间，否则会出现「第1-0集」这种鬼话
    if total:
        if start or end:
            span = f"第{start or 1}-{end or total}集"
            return f"{done}/{total}集（{span}）"
        return f"{done}/{total}集"
    return f"已下{done}集" if done else "未开始"


def _sub_state_text(sub: dict) -> str:
    if sub.get("archived"):
        return "已完结"
    return "订阅中" if sub.get("enabled", True) else "暂停"


def render_sub_detail(idx: int, sub: dict, *, site_label: str = "") -> str:
    """单条订阅详情 + 能做什么（纯文本版，窄渠道兜底）。"""
    if is_rich():
        return _render_sub_detail_md(idx, sub, site_label=site_label)
    if is_qq():
        return _render_sub_detail_qq(idx, sub, site_label=site_label)
    name = sub.get("name") or ""
    bits = [str(sub.get("year") or "年份未知"), _sub_kind_label(sub)]
    if sub.get("season"):
        bits.append(f"第{int(sub['season'])}季")
    lines = [f"{idx}. {name}（{' · '.join(bits)}）"]
    if site_label:
        lines.append(f"站点：{site_label}")
    rules = str(sub.get("rules_summary") or "").strip()
    if rules:
        lines.append(f"规则：{rules}")
    lines.append(f"计划：{sub.get('schedule_label') or '每天 19:00'}")
    lines.append(f"进度：{_sub_progress_text(sub)} · {_sub_state_text(sub)}")
    last = str(sub.get("last_run_at") or "")
    if last:
        status = str(sub.get("last_status") or "")
        lines.append(f"上次：{last[:16]}{(' · ' + status) if status else ''}")
    lines.append("")
    lines.append("可以这么操作：")
    lines.append(f"· 立即搜一轮 →「立即搜 {idx}」")
    lines.append(f"· {'恢复' if not sub.get('enabled', True) else '暂停'}订阅 →「{'恢复' if not sub.get('enabled', True) else '暂停'} {idx}」")
    lines.append(f"· 删除订阅 →「删除 {idx}」（会再问一次）")
    lines.append("· 回到列表 →「订阅列表」")
    return "\n".join(lines)


_WEEK = {"一": "mon", "二": "tue", "三": "wed", "四": "thu",
         "五": "fri", "六": "sat", "日": "sun", "天": "sun",
         "1": "mon", "2": "tue", "3": "wed", "4": "thu",
         "5": "fri", "6": "sat", "7": "sun"}


# ------------------------------------------------------------ Markdown 版排版
# 飞书 / TG / Slack 的聊天消息是「卡片 + Markdown」：能加粗、能画表格、能带按钮。
# 同一份内容在 QQ / 微信里只能给纯文本，所以上面那套（plain）保持不动，
# 这里只负责「好看的那一版」，由 ``is_rich()`` 决定走哪套。

def _md_cell(text: Any) -> str:
    """表格单元格：竖线会把列切断，换行会把行撑开，统一抹平。"""
    return re.sub(r"\s+", " ", str(text or "")).replace("|", "/").strip() or "—"


def md_table(headers: list[str], rows: list[list[Any]]) -> str:
    """Markdown 表格（飞书卡片里会渲染成真表格，带边框和斑马纹）。"""
    lines = ["| " + " | ".join(headers) + " |",
             "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        lines.append("| " + " | ".join(_md_cell(c) for c in row) + " |")
    return "\n".join(lines)


def _size_text(r: dict) -> str:
    size = r.get("size_gb")
    if not size:
        return ""
    try:
        v = float(size)
    except (TypeError, ValueError):
        return ""
    return f"{v / 1024:.1f}T" if v >= 1024 else f"{v:.1f}G"


def _res_free_text(r: dict) -> str:
    if r.get("free") or "FREE" in (r.get("badges") or []):
        return "官种免费" if _is_official(r) else "免费"
    for badge in (r.get("badges") or []):
        b = str(badge)
        if b in ("2X", "2XFREE", "50%", "30%"):
            return b
    return ""


def _res_bits_md(r: dict, *, show_site: bool = False) -> str:
    """资源行括号里那串信息：年份 · 集数 · 规格 · 体积 · 做种 · 特殊字幕 · 音轨 · 免费。

    和纯文本版相比刻意砍掉三样：下载人数（几乎恒为 0）、压制组（认组的人自己看标题）、
    「中字」（绝大多数都有，只有「特效字幕 / 无字」才值得点出来）。
    砍完一行能装下，手机上不用翻三屏才看完 8 条。
    """
    bits: list[str] = []
    year = row_year(r)
    if year:
        bits.append(year)
    ep = row_episode_text(r)
    if ep:
        bits.append(ep)
    spec = _attrs_spec(r).replace("·", " ")
    if not spec:
        res = str(r.get("resolution") or "")
        spec = res.upper() if res.lower() in ("4k", "1080p", "720p", "480p") else res
    if spec:
        bits.append(spec)
    size = _size_text(r)
    if size:
        bits.append(size)
    if r.get("seeders") is not None:
        bits.append(f"做种 {r['seeders']}")
    subs = row_subs(r)
    if subs and subs != "中字":
        bits.append(subs)
    audio = row_audio(r)
    if audio:
        bits.append(audio)
    free = _res_free_text(r)
    if free:
        bits.append(free)
    if show_site:
        site = str(r.get("site") or r.get("domain") or "").strip()
        if site:
            bits.append(site)
    return " · ".join(bits)


# QQ 一条资源占固定三行：标题行、参数行、主演·规格行。
# 手机端气泡一行实测约 38 个半角字符（39 就开始折），所以整行硬顶 38：
# 标题行吃满（序号 3 + 标题 35），参数行和第三行缩进 4、正文压到 34。
# 标题只留头、不留尾：PT 标题的尾巴多是别名/字幕组，掐出来的碎片
# （`…友【简意`）比省略号本身更像乱码，认片要的季数集数都在前头。
_QQ_LINE_W = 38
_QQ_CAST_W = 34
_QQ_META_W = 34
_QQ_INDENT = "\u3000\u3000"


def _qq_resolution(r: dict) -> str:
    """只报最高的那个清晰度：``1080p 720p x264`` 并列串在 QQ 里太占宽。"""
    rank = {"4k": 4, "2160p": 4, "1080p": 3, "720p": 2, "480p": 1}
    best, level = "", 0
    for res in (r.get("attrs") or {}).get("resolutions") or []:
        key = str(res).strip().lower()
        if rank.get(key, 0) > level:
            best, level = _UI_RES.get(key, str(res).strip()), rank.get(key, 0)
    if best:
        return best
    key = str(r.get("resolution") or "").strip().lower()
    return _UI_RES.get(key, key.upper() if key else "")


def _squash(text: str) -> str:
    """去掉所有空白，用来判断「标题里是不是已经有这句集数」。"""
    return re.sub(r"\s+", "", str(text or ""))


def _qq_cast_names(r: dict) -> list[str]:
    """演员名（去空白），第三行直接放全名：``汤姆·肯尼 比尔·法格巴克``。

    「汤姆·肯尼」只留姓会变成「肯尼」，三个译名都只剩姓时反而认不出是谁；
    全名占宽多一些，真放不下时 ``_qq_detail_text`` 会自己少放几个人。
    """
    names = r.get("cast") or r.get("actors") or []
    if isinstance(names, str):
        names = [names]
    out: list[str] = []
    for raw in names:
        name = re.sub(r"\s+", "", str(raw or "").strip())
        if name:
            out.append(name)
    return out


def _qq_short_name(name: str) -> str:
    """洋名只留姓（``玛格丽塔·马祖科`` → ``马祖科``），全名挤不下时用。"""
    return name.split("·")[-1] if "·" in name else name


def _qq_cast_text(r: dict, budget: int = _QQ_CAST_W) -> str:
    """主演塞进 ``budget`` 宽度：``郭晋安 叶璇``（挤不下就用姓）。"""
    out, used = "", 0
    for full in _qq_cast_names(r):
        for short in (_qq_short_name(full),):
            add = _dw(short) + (1 if out else 0)
            if used + add > budget:
                return out
            out = f"{out} {short}" if out else short
            used += add
    return out


def _qq_spec_text(r: dict) -> str:
    """第三行的规格部分：``x265 BluRay 简英 国配``。

    清晰度不重复——参数行已经写了 ``4K``，第三行再来一遍纯属占地方。
    """
    attrs = r.get("attrs") or {}
    parts: list[str] = []
    for codec in attrs.get("codecs") or []:
        parts.append(_UI_CODEC.get(str(codec).lower(), str(codec)))
    for src in attrs.get("sources") or []:
        parts.append(_UI_SOURCE.get(str(src).lower(), str(src)))
    if attrs.get("hdr"):
        parts.append("HDR")
    subs = row_subs(r)
    if subs and subs not in ("中字", "简中", "简"):
        parts.append(subs)
    audio = row_audio(r)
    if audio:
        parts.append(audio)
    return " ".join(p for p in parts if p)


def _qq_detail_text(r: dict, *, width: int = _QQ_META_W,
                    sep: str = " · ") -> str:
    """第三行：``郭晋安 叶璇 · x265 BluRay``——演员在前，压制规格在后。

    演员是认片用的（同名作品 2005 / 2021 光看年份还是分不清），规格是加分项。
    按「3 位 + 规格 → 3 位 → 2 位 + 规格 → …」依次试，全名挤不下就退成姓
    （``汤姆·肯尼`` → ``肯尼``），实在放不下规格才丢掉规格。
    两样都没有就返回空串，这一条仍只占两行，不会空出一个空行。
    """
    cast = _qq_cast_names(r)
    spec = _qq_spec_text(r)
    for take in (3, 2, 1):
        # 先全名，全名放不下再退成姓——「汤姆·肯尼」比「肯尼」好认
        for pool in (cast, [_qq_short_name(n) for n in cast]):
            head = " ".join(pool[:take])
            for tail in (spec, ""):
                line = sep.join(x for x in (head, tail) if x)
                if line and _dw(line) <= width:
                    return line
    return ""


def _qq_title_line(idx: int, r: dict, *, width: int = _QQ_LINE_W,
                   tag: str = "", lead: str = "") -> str:
    """一条资源的标题行：``序号｜[集数]｜片名``，整行卡在 ``width`` 以内。

    三行制之后标题不用再和主演挤一行，能吃掉整行 35 宽（约 16 个汉字），
    以前只能放 32 宽、长片名一路省略到认不出。

    ``tag`` 只在「一屏里混着动漫/剧集/电影」时才给：``1｜【动漫】凡人修仙传…``。
    同类只有一种时标签提到列表头，不占每条的标题宽度。
    ``lead`` 是分栏页里这一条的集数标签（``第22集`` / ``全24集``）：必须放在
    标题前，标题再长也不能把「这是哪一集」截掉。
    """
    raw = str(r.get("display_title") or r.get("title") or "").strip()
    num = f"{idx}｜"
    prefix = f"【{tag}】" if tag else ""
    mid = f"{lead}｜" if lead else ""
    head = f"{num}{prefix}{mid}"
    return f"{head}{_fit_width(raw, head_w=max(6, width - _dw(head)), tail_w=0)}"


def _pack_qq(items: list[tuple[int, str]], width: int = _QQ_META_W,
             sep: str = " · ") -> str:
    """按优先级往一行里塞，放不下就先丢低优先级的。

    以前是从尾往前砍：``2019 · 第95集 · 1080p · 0.1G · 种59`` 一超宽就把
    做种砍掉——偏偏做种是最该看的（能不能下得动）。现在做种、清晰度、年份
    的优先级高于体积，砍也先砍体积和站点。``sep`` 默认 `` · ``，QQ 资源列表
    按分栏展示时传 ``｜``。
    """
    keep = list(items)

    def render(rows: list[tuple[int, str]]) -> str:
        return sep.join(text for _prio, text in rows)

    for prio in sorted({p for p, _ in keep}):
        if _dw(render(keep)) <= width:
            break
        keep = [it for it in keep if it[0] > prio]
    out = render(keep)
    if _dw(out) > width:                     # 单项就超宽：退化成按顺序塞
        out, used = "", 0
        sep_w = _dw(sep)
        for _prio, text in keep:
            add = _dw(text) + (sep_w if out else 0)
            if out and used + add > width:
                break
            out = f"{out}{sep}{text}" if out else text
            used += add
    return out


# ------------------------------------------------------------------ 规格分栏
# 和网页找资源页的「分栏」同一套判定：先编码 → 分辨率 → 色调类型。
# 分辨率优先看 attrs，其次徽章，最后标题文本兜底；色调先认最专的杜比视界，
# 再认 HDR / 60fps / SDR，最后才是裸分辨率（「单 4K」= 只标了分辨率）。
_SPEC_DV_RE = re.compile(r"dolby\s*vision|杜比视界|\bdovi\b|\bdv\b", re.I)
_SPEC_HDR_RE = re.compile(r"hdr10\+?|\bhdr\b|\bhlg\b", re.I)
_SPEC_SDR_RE = re.compile(r"\bsdr\b", re.I)
_SPEC_60_RE = re.compile(r"60\s*fps|\b60p\b|高帧率", re.I)


def _row_spec(r: dict) -> tuple[str, str, str]:
    """一条资源的 ``(分辨率, 编码, 色调)`` 归类（网页分栏用的是同一套口径）。"""
    attrs = r.get("attrs") or {}
    badges = [str(b).lower() for b in (r.get("badges") or [])]
    hay = " ".join(str(x) for x in (
        r.get("title"), r.get("display_title"), r.get("original_title"),
        r.get("display_subtitle"), r.get("description"), " ".join(badges)) if x).lower()
    res_list = [str(x).lower() for x in (attrs.get("resolutions") or [])]
    if "4k" in res_list or re.search(r"2160p|\b4k\b|uhd", hay) or "4k" in badges:
        res = "4K"
    elif "1080p" in res_list or "1080p" in hay or "1080p" in badges:
        res = "1080p"
    elif "720p" in res_list or "720p" in hay or "720p" in badges:
        res = "720p"
    else:
        res = "其它规格"
    codec_list = [str(x).lower() for x in (attrs.get("codecs") or [])]
    if ("h265" in codec_list or re.search(r"x[\s.]?265|h[\s.]?265|hevc", hay)
            or "h.265" in badges):
        codec = "H.265"
    elif ("h264" in codec_list or re.search(r"x[\s.]?264|h[\s.]?264|\bavc\b", hay)
            or "h.264" in badges):
        codec = "H.264"
    else:
        codec = "其它编码"
    dv = bool(_SPEC_DV_RE.search(hay))
    fps = bool(_SPEC_60_RE.search(hay)) or "60fps" in (attrs.get("effects") or [])
    hdr = bool(_SPEC_HDR_RE.search(hay)) or bool(attrs.get("hdr"))
    if dv:
        tone = "杜比视界"
    elif hdr:
        tone = "HDR 60fps" if fps else "HDR"
    elif fps:
        tone = "HDR 60fps"
    elif _SPEC_SDR_RE.search(hay):
        tone = "SDR"
    elif res == "4K":
        tone = "单 4K"
    elif res == "1080p":
        tone = "单 1080p"
    elif res == "720p":
        tone = "单 720p"
    else:
        tone = "未标注类型"
    return res, codec, tone


def lane_key(r: dict) -> tuple[str, str, str]:
    """分栏键：``(编码, 分辨率, 色调)``——同键的就是同一栏。"""
    res, codec, tone = _row_spec(r)
    return codec, res, tone


def lane_label(r: dict) -> str:
    """栏标题：``1080p · H.265 · SDR``（「单 X / 未标注」是裸规格，不重复写）。"""
    res, codec, tone = _row_spec(r)
    parts = [res, codec]
    if not tone.startswith("单 ") and tone != "未标注类型":
        parts.append(tone)
    return " · ".join(parts)


def lane_order(rows: Iterable[dict]) -> list[dict]:
    """按规格栏稳定分组：栏的先后 = 各栏第一条在榜单里的先后，栏内顺序不动。

    排序逻辑一行没改（免费 → 站内偏好 → 做种仍是 ``_rank_rows`` 的活），这里只把
    同规格的归到一栏里连续摆，方便一栏一栏挑；栏头本身由渲染层画。
    """
    buckets: dict[tuple[str, str, str], list] = {}
    order: list[tuple[str, str, str]] = []
    for r in rows:
        key = lane_key(r)
        if key not in buckets:
            buckets[key] = []
            order.append(key)
        buckets[key].append(r)
    out: list = []
    for key in order:
        out.extend(buckets[key])
    return out


# ------------------------------------------------- QQ 收资源：按「分辨率 × 编码」分栏
# 「收 片名」在 QQ 里只列 4 类栏（4K·H.265 / 4K·H.264 / 1080p·H.265 / 1080p·H.264 …），
# 每栏是这部作品从最新一集倒着排到第 1 集的一整套种子：同一集有多个版本只留
# 榜单里排最前的那条（榜单顺序是 _rank_rows 的排序，逻辑不变），缺的集在栏头
# 标出来（「缺第3集」），不缺就不写。
_LANE_RES_ORDER = {"4K": 0, "1080p": 1, "720p": 2, "其它规格": 3}
_LANE_CODEC_ORDER = {"H.265": 0, "H.264": 1, "其它编码": 2}
# 集数后缀：集 / 话 / 話（日漫）/ 期（综艺）
_EP_SUF = r"[集话話期]"
_EP_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
                 "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_EP_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_EP_CN = "零〇一二两三四五六七八九十百千"
# 集号既可能是阿拉伯数字（22 / 022），也可能是中文数字（二十二 / 一百零三）
_EP_NUM = r"(?:\d{1,4}|[" + _EP_CN + r"]{1,6})"
_EP_TITLE_PATTERNS = (
    re.compile(r"(?<![A-Za-z])[sS]\d{1,2}[eE](\d{1,4})(?!\d)"),
    re.compile(r"第\s*(" + _EP_NUM + r")\s*" + _EP_SUF),
    re.compile(r"(?<![A-Za-z])[eE][pP]?[._-]?(\d{1,3})(?:v\d+)?(?![\dA-Za-z])"),
    # 裸「22集 / 22话 / 22期」（没有「第」也不是范围）：放最后，别抢「全24集」这类包
    re.compile(r"(?<![\dA-Za-z])(\d{1,3})\s*" + _EP_SUF),
)
# 标题里的「覆盖一段集数」写法：全24集 / 第1-24集 / 01-24集 / E01-E24 / S01 2023 1-50。
# 端点必须停在词边界（后面不能跟字母/数字）：E05-480p、E05-720p 里的 480/720 是
# 清晰度不是集号，以前会被当成「5-480 集」，栏头范围、缺集和排序全跟着错。
_EP_RANGE_PATTERNS = (
    re.compile(r"(?<![A-Za-z])[sS]\d{1,2}[eE](\d{1,3})(?:v\d+)?\s*[-~～—–至到]\s*"
               r"(?:[sS]\d{1,2})?[eE]?(\d{1,3})(?:v\d+)?(?![\dA-Za-z])"),
    re.compile(r"(?<![A-Za-z])[eE][pP]?[._-]?(\d{1,3})(?:v\d+)?\s*[-~～—–至到]\s*"
               r"(?:[eE][pP]?[._-]?)?(\d{1,3})(?:v\d+)?(?![\dA-Za-z])"),
    # 第22集-第24集 / 第01話-第24話
    re.compile(r"第\s*(\d{1,3})\s*" + _EP_SUF + r"\s*[-~～—–至到]\s*第?\s*(\d{1,3})\s*" + _EP_SUF),
    # 第1-24集 / 1-24集 / 1-24全集 / 1-24话
    re.compile(r"第?\s*(\d{1,3})\s*[-~～—–至到]\s*(\d{1,3})\s*(?:" + _EP_SUF + r"|全(?:集|季)?)"),
    re.compile(r"[\[【（(]\s*(\d{1,3})\s*[-~～—–至到]\s*(\d{1,3})\s*[\]】）)]"),
    # 裸数字区间（站点分季打包常写 S01 2023 1-50 / 51-100）：前后必须停在词边界，
    # 且避开 5.1-7.1 这种点分小数（前一位是「数字.」就不算）。
    re.compile(r"(?<![\dA-Za-z])(?<!\d\.)(\d{1,3})\s*[-~～—–至到]\s*(\d{1,3})(?![\dA-Za-z])"),
)
_EP_PROGRESS_RE = re.compile(r"(?:更新|更)\s*(?:至|到|出)?\s*第?\s*(" + _EP_NUM + r")\s*" + _EP_SUF)
_EP_PROGRESS_BARE_RE = re.compile(r"(?:更新|更)\s*(?:至|到)\s*第?\s*(\d{1,4})(?![\dA-Za-z])")
_EP_FULL_RE = re.compile(r"[全共]\s*(?:有\s*|计\s*)?(" + _EP_NUM + r")\s*" + _EP_SUF)
# 24集全 / 24话全集（数字在前、全在后）
_EP_FULL_SUFFIX_RE = re.compile(r"(?<![\dA-Za-z])(\d{1,4})\s*" + _EP_SUF + r"\s*全(?:集)?")
# 裸季号后跟的集号：末尾不能接字母数字，S01 2020 720p / 10bit / 4K 里的 720/10/4
# 是清晰度和位深，不是第 720 / 10 / 4 集（以前会凭空多出「第720集」，栏头集数全乱）。
_EP_LOOSE_AFTER_SEASON = re.compile(
    r"\bs\d{1,2}\b(?!\s*[eE]\d)(?:\s*[.\-_ ]\s*(?:19|20)\d{2})?"
    r"\s*[.\-_ ]\s*(0*\d{1,3})(?:v\d+)?(?![\dA-Za-z])", re.I)
_EP_BRACKET_NUM = re.compile(r"[\[【（(]\s*(0*\d{1,3})\s*[\]】）)]")
# 标题只写「全集 / 整季 / Complete / S01」但没写集数：当「全集」标注（不参与覆盖集数范围）
_EP_PACK_HINT_RE = re.compile(
    r"全集|全季|整季|合集|complete|boxset|box[\s._-]*set|"
    r"\bseason\s*\d{1,2}\b|\bs\d{1,2}\b(?![eE]\d)", re.I)


def _ep_num(raw: str) -> int | None:
    """集号文本转整数：``22`` / ``022`` / ``二十二`` / ``一百零三``；读不出返回 None。"""
    text = str(raw or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    total = cur = 0
    seen = False
    for ch in text:
        if ch in _EP_CN_DIGITS:
            cur = _EP_CN_DIGITS[ch]
            seen = True
        elif ch in _EP_CN_UNITS:
            total += (cur or 1) * _EP_CN_UNITS[ch]
            cur = 0
            seen = True
        else:
            return None
    return total + cur if seen else None


def _valid_span(lo: int, hi: int) -> tuple[int, int] | None:
    if 1 <= lo <= hi <= 999 and hi - lo <= 500:
        return lo, hi
    return None


def _title_ep_span(title: str) -> tuple[int, int] | None:
    """从标题里读这一条覆盖的集数范围：单集 ``(22, 22)``，整季包 ``(1, 24)``。

    站点常把集数写在标题最后（``新聊斋 2026 1080p ... 全24集`` / ``更至24集``），
    列表标题被截断时看不见，但这里读的是完整标题。包必须排在单集判定之前：
    ``第1-24集`` 不能只认成第 24 集。
    """
    text = str(title or "")
    if not text:
        return None
    for pat in _EP_RANGE_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        try:
            a, b = _ep_num(m.group(1)), _ep_num(m.group(2))
        except (TypeError, ValueError, IndexError):
            continue
        if a is None or b is None or a == b:
            continue
        span = _valid_span(min(a, b), max(a, b))
        if span:
            return span
    for pat in (_EP_PROGRESS_RE, _EP_PROGRESS_BARE_RE, _EP_FULL_RE,
                _EP_FULL_SUFFIX_RE):
        m = pat.search(text)
        if not m:
            continue
        hi = _ep_num(m.group(1)) or 0
        span = _valid_span(1, hi)
        if span:
            return span
    for idx, pat in enumerate(_EP_TITLE_PATTERNS):
        m = pat.search(text)
        if not m:
            continue
        raw = m.group(1)
        n = _ep_num(raw)
        if n is None:
            continue
        if idx == 0 and len(raw) == 4 and 1900 <= n <= 2099:
            # S01E2026：年份粘在集号后面（实际第 26 集 + 2026 年）
            n = n % 100
        if 1 <= n <= 999:
            return n, n
    m = _EP_LOOSE_AFTER_SEASON.search(text)
    if m:
        n = _ep_num(m.group(1)) or 0
        if 1 <= n <= 999:
            return n, n
    m = _EP_BRACKET_NUM.search(text)
    if m:
        n = _ep_num(m.group(1)) or 0
        if 1 <= n <= 999:
            return n, n
    return None


def _row_ep_texts(r: dict) -> list[str]:
    """这一条的集数线索：标题优先，其次简介（站点常把集数范围写在简介里）。

    有的站标题只写中文名（「新聊斋 新聊斋_新聊斋」），真正覆盖哪几集在简介里：
    「新聊斋/聊斋新编/聊斋 | 第23-24集 | 导演…」——多集打包不读简介就会被当成
    没有集号的资源，列表里几条长得一模一样、栏头也算不出范围。``display_title``
    是 MP 拆出来的中文名（有时也带「第23-24集」），一并当线索。
    """
    out: list[str] = []
    for key in ("title", "display_title", "description", "display_subtitle"):
        text = str(r.get(key) or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def row_ep_span(r: dict) -> tuple[int, int] | None:
    """这一条覆盖的集数范围：单集 ``(22, 22)``，整季包 ``(1, 24)``，认不出 None。

    标题里明写的范围最可信：filter_candidates 给的 ``episode`` 只认单集写法，
    「更新至第24集」「E01-E24」会被它认成第 24 / 第 1 集，所以先看完整标题
    （包 / 区间 / 更新进度 / 单集都认）；标题读不出再看简介里的集数范围
    （「第23-24集」这类多集打包），最后才用结构化 ``episodes``（filter_candidates
    算好的整季覆盖）和 ``episode``。
    """
    for text in _row_ep_texts(r):
        span = _title_ep_span(text)
        if span is not None:
            return span
    eps = r.get("episodes")
    if isinstance(eps, (list, tuple, set)):
        nums: list[int] = []
        for x in eps:
            try:
                n = int(x)
            except (TypeError, ValueError):
                continue
            if 1 <= n <= 999:
                nums.append(n)
        if nums:
            return min(nums), max(nums)
    ep = r.get("episode")
    if ep not in (None, ""):
        try:
            n = int(ep)
        except (TypeError, ValueError):
            n = 0
        if 1 <= n <= 999:
            return n, n
    return None


def _ep_is_unknown_pack(r: dict) -> bool:
    """标题 / 简介只写「全集 / 整季 / Complete / S01」没写集数：标成「全集」。"""
    if row_ep_span(r) is not None:
        return False
    hay = " ".join(_row_ep_texts(r))
    return bool(hay and _EP_PACK_HINT_RE.search(hay))


def row_ep_label(r: dict) -> str:
    """列表 / 回执里给这一条标的集数：``第22集`` / ``1-8集`` / ``13-24集`` / ``全集``。

    以前只要从第 1 集起算就写成「全8集」，可站点里明明是「第01-08集」
    （后面还有 09-16、17-24），用户对着站点列表看会以为读错了条目。
    只有标题自己写了「全N集」（真正完结打包）才保留「全N集」写法。
    """
    span = row_ep_span(r)
    if not span:
        return "全集" if _ep_is_unknown_pack(r) else ""
    lo, hi = span
    if lo == hi:
        return f"第{lo}集"
    if lo == 1:
        title = str(r.get("title") or "")
        if re.search(rf"全\s*0*{hi}\s*集", title):
            return f"全{hi}集"
    return f"{lo}-{hi}集"


def done_eps_label(eps: Iterable[int], *, short: bool = False) -> str:
    """同一规则下已经下过的集数提示：``已下1-10集`` / ``已下第5集`` / ``已下8集``。

    连续一段（含从 1 开始）写成「已下1-8集」，用户一眼知道下过哪几集；
    零散几集列出来（``已下3、5集``），再多只报总数。``short`` 给栏菜单用，
    只报个数（``已下8集``），省出宽度给集数范围和缺集。
    """
    nums: list[int] = []
    for e in eps or []:
        try:
            n = int(str(e).strip())
        except (TypeError, ValueError):
            continue
        if n > 0:
            nums.append(n)
    nums = sorted(set(nums))
    if not nums:
        return ""
    if short:
        return f"已下{len(nums)}集"
    if len(nums) == 1:
        return f"已下第{nums[0]}集"
    segs: list[list[int]] = []
    for n in nums:
        if segs and n == segs[-1][1] + 1:
            segs[-1][1] = n
        else:
            segs.append([n, n])
    if len(segs) == 1:
        return f"已下{segs[0][0]}-{segs[0][1]}集"
    parts = [str(a) if a == b else f"{a}-{b}" for a, b in segs]
    text = "已下" + "、".join(parts) + "集"
    if len(parts) <= 3 and _dw(text) <= 20:
        return text
    return f"已下{len(nums)}集"


def row_ep_num(r: dict) -> int | None:
    """这一条是第几集：单集返回集号，整季包 / 认不出返回 None。

    标题里的完整集数优先（S01E05 / 第5集 / EP05 / 裸集号 / 22集），
    再看结构化 ``episodes`` / ``episode``；整季包（全24集 / 1-24集）不当成单集。
    """
    span = row_ep_span(r)
    if span and span[0] == span[1]:
        return span[0]
    return None


def _ep_range_text(eps: Iterable[int]) -> str:
    """栏头的集数范围：最新一集到第一集，如 ``22-1集``（只有一集就是 ``第22集``）。"""
    nums = sorted({int(e) for e in (eps or [])})
    if not nums:
        return ""
    hi, lo = nums[-1], nums[0]
    return f"第{hi}集" if hi == lo else f"{hi}-{lo}集"


def _ep_missing_text(eps: Iterable[int], *, budget: int = 14) -> str:
    """这一栏缺了哪几集：``缺第3集`` / ``缺第3-5、7集``；不缺返回空串。

    栏菜单一行只有 38 宽，缺得多了整串会把栏号 / 规格挤成省略号；
    放不下就写前两段 + 共缺几集（``缺第2、4等12集``），至少知道缺了多少集。
    """
    nums = sorted({int(e) for e in (eps or [])})
    if len(nums) < 2:
        return ""
    have = set(nums)
    miss = [n for n in range(nums[0], nums[-1] + 1) if n not in have]
    if not miss:
        return ""
    parts: list[str] = []
    i = 0
    while i < len(miss):
        j = i
        while j + 1 < len(miss) and miss[j + 1] == miss[j] + 1:
            j += 1
        parts.append(str(miss[i]) if i == j else f"{miss[i]}-{miss[j]}")
        i = j + 1
    full = f"缺第{'、'.join(parts)}集"
    if _dw(full) <= budget:
        return full
    for keep in range(len(parts) - 1, 0, -1):
        line = f"缺第{'、'.join(parts[:keep])}等{len(miss)}集"
        if _dw(line) <= budget:
            return line
    return f"缺{len(miss)}集"


def build_lanes(rows: Iterable[dict], *, other: bool = False) -> list[dict]:
    """QQ 收资源的栏：按「分辨率 × 编码」归栏（4K 在前、H.265 在前）。

    栏内按集数从新到旧（第22集 → 第1集）；同一集多个版本只留榜单里最靠前的那条；
    没集号的（整季包、电影）排在带集号的后面，保持榜单原顺序。
    每项：``key / label / rows / eps / range / missing / other / rule``。
    ``rule`` 表示这一栏是否命中固定规则（默认下载的「规则栏」）：资源行带
    ``_rule_ok`` 标记时按它算（同栏有一条命中就算规则栏），没带标记时默认 True。
    """
    buckets: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        res, codec, _tone = _row_spec(r)
        buckets.setdefault((res, codec), []).append(r)
    keys = sorted(buckets, key=lambda k: (_LANE_RES_ORDER.get(k[0], 9),
                                          _LANE_CODEC_ORDER.get(k[1], 9)))
    lanes: list[dict] = []
    for key in keys:
        numbered: dict[int, dict] = {}
        packs: list[tuple[int, int, dict]] = []
        unknown_packs: list[dict] = []
        rest: list[dict] = []
        covered: set[int] = set()
        for r in buckets[key]:
            span = row_ep_span(r)
            if span is None:
                # 只写「全集 / 整季 / S01 / Complete」没写集数的包：排在整季包后、
                # 认不出的电影 / 无集号资源前，标「全集」，不参与覆盖集数范围。
                (unknown_packs if _ep_is_unknown_pack(r) else rest).append(r)
                continue
            lo, hi = span
            covered.update(range(lo, hi + 1))
            if lo == hi:
                if lo not in numbered:
                    numbered[lo] = r
            else:
                packs.append((lo, hi, r))
        eps = sorted(covered)
        # 单集从新到旧；整季包接在后面（覆盖集数多的在前），保持同分原顺序；
        # 认不出集数的（电影 / 没有集号的合集）放最后。
        pack_rows = [r for _lo, _hi, r in sorted(packs, key=lambda t: -t[1])]
        flags = [r.get("_rule_ok") for r in buckets[key]
                 if isinstance(r.get("_rule_ok"), bool)]
        lanes.append({
            "key": key,
            "res": key[0],
            "codec": key[1],
            "label": f"{key[0]}·{key[1]}",
            "rows": ([numbered[e] for e in sorted(numbered, reverse=True)]
                     + pack_rows + unknown_packs + rest),
            "eps": eps,
            "range": _ep_range_text(eps),
            "missing": _ep_missing_text(eps),
            "other": bool(other),
            # 规则栏（固定设置命中的默认栏）：有一行命中规则就算；未标注时默认 True
            "rule": any(flags) if flags else True,
        })
    return lanes


def _row_cat(r: dict, hint: dict | None = None) -> str:
    """这一条资源是哪一类：``动漫`` / ``剧集`` / ``电影``（认不出就空着）。

    站点给的 ``category`` 只有「电影/电视剧/未知」三档，动漫站在 MP 里也被
    归成电视剧——光看它分不出《凡人修仙传》2020 动画和 2025 真人剧。所以：

    1. 站点自己报了「动漫/动画」就用它；
    2. 认片（或一次 TMDB 快查）知道这部是动画，且年份对得上 → 动漫；
    3. 年份对不上（同名真人版）就退回站点分类，正好把两部区分开。

    ``hint`` 形如 ``{"kind": "series", "is_anim": True, "year": "2020"}``。
    """
    raw = str(r.get("category") or "").strip()
    h = hint or {}
    year = row_year(r)
    hint_year = str(h.get("year") or "")
    same_year = not hint_year or not year or year == hint_year
    anim = bool(h.get("is_anim")) and same_year
    if any(k in raw for k in ("动漫", "动画", "番")):
        return "动画电影" if "电影" in raw else "动漫"
    if anim:
        return "动画电影" if "电影" in raw else "动漫"
    if "电影" in raw:
        return "电影"
    if "剧" in raw:
        return "剧集"
    kind = str(h.get("kind") or "")
    if kind == "movie":
        return "电影"
    if kind == "series":
        return "剧集"
    return ""


def _res_bits_qq(r: dict, *, show_site: bool = False,
                 sep: str = " · ", width: int = _QQ_META_W,
                 show_ep: bool = True) -> str:
    """QQ 参数行：年份 · 集数 · 清晰度 · 体积 · 种N · 免，超宽先丢体积。

    以前直接把 Markdown 版那串「年份 · 集数 · 1080p·x265·BluRay · 体积 ·
    做种 · 字幕 · 音轨 · 官种免费」搬过来，一条就 30 多个汉字，加上标题必然
    被宿主折成两三行。这里只留挑片时真正会看的几项，并按优先级裁剪。
    ``sep`` 默认 `` · ``，QQ 资源列表按分栏展示时传 ``｜``。
    """
    items: list[tuple[int, str]] = []
    year = row_year(r)
    if year:
        items.append((100, year))
    ep = row_episode_text(r) if show_ep else ""
    if ep and _squash(ep) not in _squash(r.get("display_title") or r.get("title") or ""):
        # 标题里已经写了「全35集」，参数行再写一遍纯属重复——那 8 个宽度
        # 够把体积放进来了（第 1 条以前就是被这句「全35集」挤掉 41.0G 的）
        items.append((90, ep))
    res = _qq_resolution(r)
    if res:
        items.append((80, res))
    size = _size_text(r)
    if size:
        items.append((60, size))
    if r.get("seeders") is not None:
        items.append((85, f"种{r['seeders']}"))
    free = _res_free_text(r)
    if free:
        items.append((70, "官免" if _is_official(r) else ("免" if "免费" in free else free)))
    if r.get("hr") or "H&R" in (r.get("badges") or []):
        items.append((55, "H&R"))
    subs = row_subs(r)
    if subs and subs not in ("中字", "简中", "简"):
        items.append((50, subs))
    if show_site:
        site = str(r.get("site") or r.get("domain") or "").strip()
        if site:
            # 站点是用户对账用的（站点页 6 条 ↔ QQ 回读逐条对得上），
            # 优先级提到仅低于年份：宁可挤掉体积也不能把站点名裁没。
            items.append((95, site))
    return _pack_qq(items, width=width, sep=sep)


def receipt_line(r: dict, *, width: int = 38) -> str:
    """下载回执里的一行：``· 第24集｜1080p·H.265｜4.0G｜片名``。

    用户反馈以前回执只重复同一部片名，五条看着一模一样，不知道下的是哪一集、
    什么规格。这里把集数 / 规格 / 体积放最前，片名放最后，整行卡在 38 宽内，
    超长只切片名，不会把集数切掉。
    """
    parts: list[str] = []
    ep = row_ep_label(r)
    if ep:
        parts.append(ep)
    res, codec, _tone = _row_spec(r)
    spec = [x for x in (res, codec) if x and not x.startswith("其它")]
    if spec:
        parts.append("·".join(spec))
    size = _size_text(r)
    if size:
        parts.append(size)
    head = "· " + "｜".join(parts) if parts else "· "
    title = str(r.get("display_title") or r.get("title") or "").strip()
    if not parts:
        return _fit_width(head + title, head_w=width, tail_w=0)
    if not title:
        return head
    return _fit_width(f"{head}｜{title}", head_w=width, tail_w=0)


def _render_resources_md(
    query: str,
    rows: Iterable[dict],
    *,
    offset: int = 0,
    page_size: int | None = None,
    total: int | None = None,
    limit: int | None = None,
    show_site: bool = True,
    note: str = "",
    other_from: int | None = None,
) -> str:
    """资源列表的 Markdown 版：一条一段（加粗片名 + 括号里的关键信息）。

    和纯文本版的区别只有排版：不再「标题一行、参数一行」地堆 16 行，
    而是一行一条——加粗的片名一眼扫过去，括号里是年份/集数/规格/体积/做种。
    """
    all_rows = list(rows)
    total = len(all_rows) if total is None else int(total)
    size = int(limit or page_size or page_limit())
    offset = max(0, int(offset))
    if offset >= total and total:
        offset = max(0, (total - 1) // size * size)
    items = all_rows[offset:offset + size]
    if not items:
        return (f"「{query}」没搜到符合条件的资源。\n"
                "换个片名重试，或去插件页把规则放宽（清晰度/体积/做种）。")
    first = offset + 1
    last = offset + len(items)
    sites = {str(r.get("site") or r.get("domain") or "").strip() for r in items}
    sites.discard("")
    multi_site = bool(show_site and len(sites) > 1)

    head = f"**「{query}」** {total} 条资源"
    if total > size:
        head += f" · 第 {first}–{last} 条"
    lines = [head]
    if note:
        lines.append(note)
    # 规格分栏：整份结果里不止一种规格才插栏头；栏序 / 栏内顺序上游已排好
    keys = [lane_key(r) for r in all_rows]
    counts: dict[tuple, int] = {}
    for k in keys:
        counts[k] = counts.get(k, 0) + 1
    multi_lane = len(counts) > 1
    prev_lane = None
    for idx in range(first, last + 1):
        if other_from and idx == other_from and other_from > first:
            lines.append("---")
            lines.append("**以下标题对不上片名，可能是同名其他作品**")
            prev_lane = None
        r = all_rows[idx - 1]
        if multi_lane:
            k = keys[idx - 1]
            if k != prev_lane:
                lines.append(f"**{lane_label(r)}**（{counts.get(k, 0)} 条）")
                prev_lane = k
        title = _fit_title(str(r.get("display_title") or r.get("title") or "").strip(),
                           head=30, tail=12)
        bits = _res_bits_md(r, show_site=multi_site)
        lines.append(f"{idx}. **{title}**（{bits}）" if bits else f"{idx}. **{title}**")
    if total > size:
        if last < total:
            lines.append(f"还有 {total - last} 条 · 回「下一页」，或直接回序号下这一条")
        else:
            lines.append("已是最后一页 · 回「上一页」往回翻")
    if multi_site:
        lines.append("站点标在每条末尾（这次混了几个站的结果）")
    return "\n".join(lines)


def _render_candidates_md(query: str, cands: Iterable[dict], *,
                         limit: int = MAX_CANDIDATES, with_hint: bool = True) -> str:
    """候选列表的 Markdown 版：一部一行，标名加粗、括号里年份/类型/题材。"""
    items = list(cands)[:limit]
    lines = [f"**「{query}」** 找到 {len(items)} 个同名作品"]
    for i, c in enumerate(items, 1):
        kind = "剧集" if str(c.get("kind")) == "series" else "电影"
        bits = [str(c.get("year") or "年份未知"), kind]
        eps = int(c.get("eps") or c.get("total_eps") or 0)
        if kind == "剧集" and eps:
            bits.append(f"{eps}集")
        if c.get("is_anim"):
            bits.append("动画")
        genres = [str(g).strip() for g in (c.get("genres") or []) if str(g).strip()][:2]
        if genres:
            bits.append("/".join(genres))
        title = c.get("title") or c.get("meta_title") or ""
        lines.append(f"{i}. **{title}**（{' · '.join(bits)}）")
    if with_hint:
        lines.append("点下面的数字选一部；也能一次说全：从5集 / 站点馒头 / 每天3:00")
    return "\n".join(lines)


def _schedule_short(sub: dict) -> str:
    """列表里的「计划」要短：一句「每天 19:00」就够。

    ``schedule_label`` 是给详情页看的完整句（还带着「没更新就每 10 分钟再搜」），
    塞进表格/``｜`` 分列会把整行撑到两屏，所以列表只取「频率 + 时间」。
    """
    mode = str(sub.get("schedule_mode") or "recommend")
    time_text = str(sub.get("schedule_time") or "19:00")
    if mode == "interval":
        return f"每 {int(sub.get('schedule_interval') or 120)} 分钟"
    if mode == "weekly":
        names = {"mon": "周一", "tue": "周二", "wed": "周三", "thu": "周四",
                 "fri": "周五", "sat": "周六", "sun": "周日"}
        return f"每{names.get(str(sub.get('schedule_weekday') or 'mon'), '周一')} {time_text}"
    return f"每天 {time_text}"


def _sub_progress_short(sub: dict) -> str:
    """表格里的进度要短：只留数字，不带「第 1-8 集」这种括号。"""
    if _sub_is_movie(sub):
        return "已入库" if sub.get("lib_in") else "待下载"
    total = int(sub.get("scope_total") or sub.get("total_eps") or 0)
    done = int(sub.get("scope_done") or sub.get("done_eps") or 0)
    if total:
        return f"{done}/{total}"
    return f"已下 {done}" if done else "未开始"


def _render_sub_list_md(items: list[dict], *, limit: int = 10) -> str:
    """订阅列表的 Markdown 版：一张表 + 一行操作说明。"""
    if not items:
        return ("**还没有订阅**\n"
                "发「订阅 片名」挂一条定时追更，或发「收 片名」只下这一次。")
    shown = items[:limit]
    rows = [[i, s.get("name") or "", _sub_kind_label(s),
             _sub_progress_short(s), _sub_state_text(s), _schedule_short(s)]
            for i, s in enumerate(shown, 1)]
    lines = [f"**订阅列表** 共 {len(items)} 条",
             md_table(["#", "名称", "类型", "进度", "状态", "计划"], rows)]
    if len(items) > limit:
        lines.append(f"列表只显示最近 {limit} 条，其余去插件页看。")
    lines.append("回序号看详情和操作；也能直接说「删除 1」「暂停 1」「立即搜 1」。")
    return "\n".join(lines)


def _render_sub_detail_md(idx: int, sub: dict, *, site_label: str = "") -> str:
    """订阅详情的 Markdown 版：上面事实，下面步骤。"""
    name = sub.get("name") or ""
    bits = [str(sub.get("year") or "年份未知"), _sub_kind_label(sub)]
    if sub.get("season"):
        bits.append(f"第{int(sub['season'])}季")
    lines = [f"**{idx}. {name}**（{' · '.join(bits)}）"]
    facts: list[list[str]] = []
    if site_label:
        facts.append(["站点", site_label])
    rules = str(sub.get("rules_summary") or "").strip()
    if rules:
        facts.append(["规则", rules])
    facts.append(["计划", str(sub.get("schedule_label") or "每天 19:00")])
    facts.append(["进度", f"{_sub_progress_text(sub)} · {_sub_state_text(sub)}"])
    last = str(sub.get("last_run_at") or "")
    if last:
        status = str(sub.get("last_status") or "")
        facts.append(["上次", last[:16] + (f" · {status}" if status else "")])
    lines.append(md_table(["项目", "内容"], facts))
    paused = not sub.get("enabled", True)
    lines.append(f"**可以这么操作：**回「立即搜 {idx}」马上搜一轮，"
                 f"回「{'恢复' if paused else '暂停'} {idx}」{'恢复' if paused else '先停掉'}订阅，"
                 f"回「删除 {idx}」删除（会再确认一次），回「订阅列表」返回。")
    return "\n".join(lines)


# ------------------------------------------------------------- QQ 版（无表格）
# QQ 官方机器人：正文里的 ``* _ [ ]`` 会被宿主转义，``**加粗**`` 会变成字面量，
# 表格也不支持。能用的只有：换行、``｜``、``·``、``（）``，以及「消息标题」那一行
# （宿主自己包 ``**``）。所以这一档的做法是——标题行当小标题，正文一行一条。
def _qq_head(text: str, extra: str = "") -> str:
    """QQ 的标题行会被宿主加粗，因此把最重要的那句放第一行。"""
    return f"{text}{(' · ' + extra) if extra else ''}"


def _render_resources_qq(
    query: str,
    rows: Iterable[dict],
    *,
    offset: int = 0,
    page_size: int | None = None,
    total: int | None = None,
    limit: int | None = None,
    show_site: bool = True,
    note: str = "",
    other_from: int | None = None,
    hint: dict | None = None,
) -> str:
    """资源列表 QQ 版：一条**最多三行**——标题、参数、主演·规格。

    QQ 手机端一行只放得下约 38 个半角字符。之前标题和括号参数挤成一行，
    标题一长就被宿主自动折行：第一页标题都短看着还行，第二页长标题一多，
    每条变成「两行半、三行」，断点还落在单词中间，整屏就散了。现在按显示
    宽度主动断行，每条占几行是定死的，翻到第几页都是同一个节奏。

    第三行放演员和压制规格（``郭晋安 叶璇 · x265 BluRay``）：同名作品光看
    年份不一定想得起来是哪部，一个主演就分得清；规格则是挑版本用的。这两样
    都是加分项——查不到 TMDB 就退化成两行，不影响列表本身。
    """
    all_rows = list(rows)
    total = len(all_rows) if total is None else int(total)
    size = int(limit or page_size or page_limit())
    offset = max(0, int(offset))
    if offset >= total and total:
        offset = max(0, (total - 1) // size * size)
    items = all_rows[offset:offset + size]
    if not items:
        return (f"「{query}」没搜到符合条件的资源。\n"
                "换个片名重试，或去插件页把规则放宽（清晰度/体积/做种）。")
    first = offset + 1
    last = offset + len(items)
    sites = {str(r.get("site") or r.get("domain") or "").strip() for r in items}
    sites.discard("")
    multi_site = bool(show_site and len(sites) > 1)

    # 分类：一屏里只有一种就在表头说一次（不占每条宽度）；混着多种才在
    # 标题前挂【动漫】/【剧集】/【电影】——名字重复时靠它认。
    cats = [_row_cat(r, hint) for r in items]
    uniq = [c for c in dict.fromkeys(cats) if c]
    uniform = bool(uniq) and len(uniq) == 1 and all(cats)
    mixed = bool(uniq) and not uniform
    cat_note = f" · {uniq[0]}" if uniform else ""
    # 规格分栏：整份结果里不止一种规格才插栏头（只有一种就是普通列表，不白占
    # 一行）；栏序 / 栏内顺序上游 lane_order 已排好，这里按连续段落画头即可。
    keys = [lane_key(r) for r in all_rows]
    counts: dict[tuple, int] = {}
    for k in keys:
        counts[k] = counts.get(k, 0) + 1
    multi_lane = len(counts) > 1
    head = f"「{query}」{total} 条{cat_note} · 做种降序"
    if total > size:
        head = f"「{query}」{total} 条{cat_note} · 第 {first}-{last} 条 · 做种降序"
    lines = [head]
    if note:
        lines.append(note)
    prev_lane = None
    for idx in range(first, last + 1):
        if other_from and idx == other_from and other_from > first:
            lines.append("—— 以下可能是同名其他作品 ——")
            prev_lane = None
        r = all_rows[idx - 1]
        if multi_lane:
            k = keys[idx - 1]
            if k != prev_lane:
                lines.append(f"【{lane_label(r)}】{counts.get(k, 0)} 条")
                prev_lane = k
        # 每条内部也是「分栏」样式：序号｜片名，参数 ｜ 分列，主演｜规格 ｜ 分列
        bits = _res_bits_qq(r, show_site=show_site, sep="｜")
        tag = cats[idx - first] if mixed else ""
        lines.append(_qq_title_line(idx, r, tag=tag))
        if bits:
            lines.append(f"{_QQ_INDENT}{bits}")
        detail = _qq_detail_text(r, sep="｜")
        if detail:
            lines.append(f"{_QQ_INDENT}{detail}")
    if total > size:
        if last < total:
            lines.append(f"还有 {total - last} 条 · 回「下一页」继续")
        else:
            lines.append("已是最后一页 · 回「上一页」往回翻")
    return "\n".join(lines)


def render_lane_menu(query: str, lanes: Iterable[dict], *, cat_note: str = "",
                     note: str = "") -> str:
    """QQ「收 片名」第一屏：只列栏（规格 + 集数范围 + 缺集备注），回栏号再看种子。

    例::

        「剧集王」3 栏 · 到第22集
        1｜4K·H.265｜3条｜22-18集｜缺第3集
        2｜1080p·H.265｜6条｜22-1集｜已下3集
        3｜1080p·H.264｜1条｜22-10集
    """
    items = list(lanes)
    max_ep = max((max(l.get("eps") or [0]) for l in items), default=0)
    head = f"「{query}」{len(items)} 栏{cat_note}"
    if max_ep:
        head += f" · 到第{max_ep}集"
    lines = [_fit_width(head, head_w=38, tail_w=0)]
    if note:
        lines.append(note)
    # 有「其它规则」栏时才插分组标题：规则栏排前（默认下它，下载1 就是它），
    # 其它规则栏列出不满足固定设置的规格（4K / 其它编码），想下也能开栏下。
    labels = [str(l.get("rule_label") or "") for l in items]
    show_heads = any(x == "其它规则" for x in labels)
    said_other = False
    said_rule_head = False
    said_other_head = False
    for i, lane in enumerate(items, 1):
        if lane.get("other") and not said_other:
            lines.append("—— 以下可能是同名其他作品 ——")
            said_other = True
        if show_heads and not lane.get("other"):
            is_rule = lane.get("rule", True)
            if is_rule and not said_rule_head:
                lines.append("—— 规则栏（默认下载）——")
                said_rule_head = True
            elif not is_rule and not said_other_head:
                lines.append("—— 其它规则（不满足固定设置）——")
                said_other_head = True
        count = len(lane.get("rows") or [])
        right = lane.get("range") or f"{count} 条"
        miss = str(lane.get("missing") or "")
        done = str(lane.get("done_short") or "")
        # 每栏都报条数：站点有 6 条但分成 1080p·H.265(5) + 1080p·H.264(1)
        # 两栏时，菜单上一眼能看出「没丢，在另一栏」。
        line = f"{i}｜{lane.get('label') or ''}｜{count}条｜{right}"
        if done:
            # 已下提示放缺集前面：一行宽度吃紧时宁可缺集备注被省略号收尾，
            # 也别把用户新要的「已下N集」裁掉。
            line += f"｜{done}"
        if miss:
            line += f"｜{miss}"
            if _dw(line) > 38:
                # 一行只有 38 宽：缺集备注太长时去掉「第 / 集」省出 3 格，
                # 至少把缺哪几集都留住，而不是被省略号截掉一半。
                short_miss = miss
                if short_miss.startswith("缺第") and short_miss.endswith("集"):
                    short_miss = "缺" + short_miss[2:-1]
                cand = line[: -len(miss)] + short_miss
                if _dw(cand) < _dw(line):
                    line = cand
        lines.append(_fit_width(line, head_w=38, tail_w=0))
    return "\n".join(lines)


def render_lane_view(query: str, lane: dict, *, offset: int = 0,
                     page_size: int | None = None,
                     hint: dict | None = None, siblings: str = "") -> str:
    """QQ「收 片名」第二屏：某一栏的全部种子，按集数从新到旧，一条三行。"""
    all_rows = list(lane.get("rows") or [])
    total = len(all_rows)
    size = int(page_size or page_limit())
    offset = max(0, int(offset))
    if offset >= total and total:
        offset = max(0, (total - 1) // size * size)
    items = all_rows[offset:offset + size]
    if not items:
        return f"「{query}」这一栏没有种子了，回「返回」看其他栏。"
    first = offset + 1
    last = offset + len(items)
    label = str(lane.get("label") or "")
    # 第一行当消息标题（宿主加粗）：片名 + 规格；总数 / 集数范围 / 缺集放正文
    # 第一行，免得长片名把「缺第几集」挤成省略号。
    head = f"「{query}」{label}" if label else f"「{query}」"
    rule_label = str(lane.get("rule_label") or "")
    if rule_label:
        # 规则栏 / 其它规则直接写在标题上：不占正文宽度，也一眼知道这栏受不受固定设置约束
        head += f"（{rule_label}）"
    lines = [_fit_width(head, head_w=38, tail_w=0)]
    info = [f"共{total}条"]
    rng = str(lane.get("range") or "")
    if rng:
        info.append(rng)
    miss = str(lane.get("missing") or "")
    if miss:
        info.append(miss)
    if lane.get("other"):
        info.append("同名其他")
    done = str(lane.get("done_text") or "")
    if done:
        info.append(done)
    lines.append(_fit_width("｜".join(info), head_w=38, tail_w=0))
    if siblings:
        lines.append(_fit_width(siblings, head_w=38, tail_w=0))
    # 一屏里混着动漫/剧集/电影才在标题前挂【分类】；同类只在栏头说一次
    cats = [_row_cat(r, hint) for r in items]
    uniq = [c for c in dict.fromkeys(cats) if c]
    uniform = bool(uniq) and len(uniq) == 1 and all(cats)
    mixed = bool(uniq) and not uniform
    for idx in range(first, last + 1):
        r = all_rows[idx - 1]
        ep_label = row_ep_label(r)
        # 每条都带站点名：用户拿 QQ 回读和站点搜索结果一条条对，单站也要看得到。
        bits = _res_bits_qq(r, show_site=True, sep="｜",
                            show_ep=not ep_label)
        tag = cats[idx - first] if mixed else ""
        lines.append(_qq_title_line(idx, r, tag=tag, lead=ep_label))
        if bits:
            lines.append(f"{_QQ_INDENT}{bits}")
        detail = _qq_detail_text(r, sep="｜")
        if detail:
            lines.append(f"{_QQ_INDENT}{detail}")
    if total > size:
        if last < total:
            lines.append(f"还有 {total - last} 条 · 回「下一页」继续")
        else:
            lines.append("已是最后一页 · 回「上一页」往回翻")
    return "\n".join(lines)


def _render_candidates_qq(query: str, cands: Iterable[dict], *,
                          limit: int = MAX_CANDIDATES, with_hint: bool = True) -> str:
    """候选列表 QQ 版：一部一行，括号里年份/类型/集数/动画/题材。"""
    items = list(cands)[:limit]
    lines = [f"「{query}」找到 {len(items)} 个同名作品"]
    for i, c in enumerate(items, 1):
        kind = "剧集" if str(c.get("kind")) == "series" else "电影"
        bits = [str(c.get("year") or "年份未知"), kind]
        eps = int(c.get("eps") or c.get("total_eps") or 0)
        if kind == "剧集" and eps:
            bits.append(f"{eps}集")
        if c.get("is_anim"):
            bits.append("动画")
        genres = [str(g).strip() for g in (c.get("genres") or []) if str(g).strip()][:2]
        if genres:
            bits.append("/".join(genres))
        title = _fit_title(str(c.get("title") or c.get("meta_title") or ""), head=26, tail=10)
        lines.append(f"{i}. {title}（{' · '.join(bits)}）")
        # 同名同年的片子光看括号还是分不清，补一句简介（最多 5 部，多占不到 5 行）
        brief = _short(c.get("overview") or c.get("description") or "", 30)
        if brief:
            lines.append(f"· {brief}")
    if with_hint:
        lines.append("回序号选一部；也能一条说全：从5集 / 站点馒头 / 每天3:00")
    return "\n".join(lines)


def _render_sub_list_qq(items: list[dict], *, limit: int = 10) -> str:
    """订阅列表 QQ 版：一条一行、``｜`` 分列，像一张表但不需要表格语法。"""
    if not items:
        return ("还没有订阅\n发「订阅 片名」挂一条定时追更，或发「收 片名」只下这一次。")
    shown = items[:limit]
    lines = [_qq_head("订阅列表", f"共 {len(items)} 条")]
    for i, s in enumerate(shown, 1):
        cells = [str(i), str(s.get("name") or ""), _sub_kind_label(s),
                 _sub_progress_short(s), _sub_state_text(s), _schedule_short(s)]
        lines.append("｜".join(c for c in cells if c))
    if len(items) > limit:
        lines.append(f"只列最近 {limit} 条，其余去插件页看。")
    lines.append("回序号看详情和能做什么；也能直接发「删除 1」「暂停 1」「立即搜 1」。")
    return "\n".join(lines)


def _render_sub_detail_qq(idx: int, sub: dict, *, site_label: str = "") -> str:
    """订阅详情 QQ 版：``项目：内容`` 逐行 + 一行操作指引。"""
    name = sub.get("name") or ""
    bits = [x for x in (str(sub.get("year") or ""), _sub_kind_label(sub)) if x]
    if sub.get("season"):
        bits.append(f"第{int(sub['season'])}季")
    lines = [_qq_head(f"{idx}. {name}", " · ".join(bits))]
    if site_label:
        lines.append(f"站点：{site_label}")
    rules = str(sub.get("rules_summary") or "").strip()
    if rules:
        lines.append(f"规则：{rules}")
    plan = _schedule_short(sub)
    retry, window = int(sub.get("retry_interval") or 0), int(sub.get("retry_window") or 0)
    if retry and window:
        plan += f"（没更新就每 {retry} 分钟再搜，最多守 {window} 分钟）"
    lines.append(f"计划：{plan}")
    lines.append(f"进度：{_sub_progress_text(sub)}｜{_sub_state_text(sub)}")
    last = str(sub.get("last_run_at") or "")
    if last:
        status = str(sub.get("last_status") or "")
        lines.append(f"上次：{last[:16]}{('｜' + status) if status else ''}")
    paused = not sub.get("enabled", True)
    lines.append("")
    lines.append(f"可以这么回：立即搜 {idx}（马上搜一轮）"
                 f"｜{'恢复' if paused else '暂停'} {idx}（{'恢复' if paused else '先停掉'}订阅）"
                 f"｜删除 {idx}（会再问一次）")
    lines.append("回「订阅列表」看全部订阅。")
    return "\n".join(lines)


# ------------------------------------------------------------------- 按钮
def buttons_for_candidates(count: int, plugin_id: str) -> list[list[dict]]:
    """候选：一行 3 个数字按钮，选哪部点哪部。"""
    rows: list[list[dict]] = []
    row: list[dict] = []
    for i in range(1, max(0, int(count)) + 1):
        row.append(push_button(plugin_id, str(i), str(i)))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return rows


def buttons_for_resources(first: int, last: int, total: int, *,
                          page_size: int | None = None,
                          plugin_id: str = "") -> list[list[dict]]:
    """资源：本页序号按钮 + 上一页 / 下一页。"""
    rows: list[list[dict]] = []
    row: list[dict] = []
    for n in range(first, last + 1):
        row.append(push_button(plugin_id, str(n), str(n)))
        if len(row) == 3:
            rows.append(row)
            row = []
    nav: list[dict] = []
    if first > 1:
        nav.append(push_button(plugin_id, "上一页", "上一页"))
    if last < total:
        nav.append(push_button(plugin_id, "下一页", "下一页"))
    if nav:
        if row:
            rows.append(row)
            row = []
        rows.append(nav)
    elif row:
        rows.append(row)
    return rows[:8]


def buttons_for_subs(count: int, plugin_id: str) -> list[list[dict]]:
    """订阅列表：点数字看详情，外加刷新。"""
    rows = buttons_for_candidates(count, plugin_id)
    rows.append([push_button(plugin_id, "刷新列表", "订阅列表")])
    return rows[:8]


def buttons_for_sub_detail(idx: int, sub: dict, plugin_id: str) -> list[list[dict]]:
    """订阅详情：三个真能用的动作 + 返回。"""
    paused = not sub.get("enabled", True)
    return [
        [push_button(plugin_id, "立即搜一轮", f"立即搜 {idx}"),
         push_button(plugin_id, "恢复" if paused else "暂停", f"{'恢复' if paused else '暂停'} {idx}"),
         push_button(plugin_id, "删除", f"删除 {idx}")],
        [push_button(plugin_id, "返回列表", "订阅列表")],
    ]
