"""TMDB 元数据：海报、年份、总集数。

只做「查一下、拿回来」这一件事，任何一步失败都返回空字典，
绝不影响订阅本身的保存和补搜——没有海报照样能跑。
"""
from __future__ import annotations

import contextlib
import json
import logging
import re
from datetime import date
from typing import Any, Iterable

logger = logging.getLogger("PtSubscriber")

# TMDB 图片地址前缀。网页端用 w500（卡片要清晰），聊天里另换 w185。
_POSTER_CDN = "https://image.tmdb.org/t/p/"
IMAGE_BASE = _POSTER_CDN + "w500"
# 聊天里的海报：QQ 的 Markdown 图片是按「原图像素」当宽高用的，
# w500（500×750）会被压成 341×512，一条消息就占掉大半屏；五部同名连发时
# 还要同时去外网图床拉五张大图，个别拉不动就只剩一个灰块。
# 换成 w185（185×278）后一张图只有原来的三成大小，加载快、也不再刷屏。
IMAGE_THUMB = _POSTER_CDN + "w185"

# 落库的元数据字段（upsert 时沿用旧值，避免编辑一次就丢海报）
META_KEYS = ("tmdb_id", "meta_title", "year", "poster_path",
             "total_eps", "season_eps", "seasons", "genres", "is_anim", "meta_at")


def clean_seasons(raw: Any) -> list[dict]:
    """TMDB 的 seasons → [{'season': 1, 'eps': 200}]，跳过特典季（第 0 季）。"""
    out: list[dict] = []
    for item in raw or []:
        try:
            num = int(item.get("season_number"))
            eps = int(item.get("episode_count") or 0)
        except (AttributeError, TypeError, ValueError):
            continue
        if num <= 0 or eps <= 0:
            continue
        out.append({"season": num, "eps": eps})
    return sorted(out, key=lambda x: x["season"])


def pick_total(seasons: list[dict], season: int | None = None) -> int:
    """要补的总集数：优先那一季；只有一季正片就直接用；否则整部加起来。

    仙逆这种「一季 200 集」的，卡片上就显示 166/200，和 MP 订阅页一致。
    """
    if not seasons:
        return 0
    if season:
        for item in seasons:
            if item["season"] == int(season):
                return int(item["eps"])
        return sum(int(x["eps"]) for x in seasons)
    if len(seasons) == 1:
        return int(seasons[0]["eps"])
    return sum(int(x["eps"]) for x in seasons)


def poster_url(path: str | None, size: str = "w500") -> str:
    """TMDB poster_path → 完整地址；path 不像 TMDB 路径就返回空。"""
    text = str(path or "").strip()
    if not text.startswith("/"):
        return ""
    base = IMAGE_BASE if str(size) == "w500" else _POSTER_CDN + str(size)
    return base + text


def thumb(url: str) -> str:
    """把 w500 的海报地址换成 w185（聊天用），其余地址原样返回。

    QQ 官方机器人的图片是 ``![image #{宽}px #{高}px](url)``，宽高直接拿原图
    像素算——图有多大，消息里就占多大。认片屏一次要发好几张，500 宽的竖图
    在手机上占掉大半屏，还会让客户端同时去拉几张大图（拉不动的只剩灰块）。
    w185 是 TMDB 自带的最小竖版尺寸，缩小后仍认得出是哪部。
    """
    text = str(url or "").strip()
    if text.startswith(IMAGE_BASE + "/"):
        return IMAGE_THUMB + text[len(IMAGE_BASE):]
    return text


def genre_info(data: Any) -> tuple[list[str], bool]:
    """从 TMDB 详情里取题材名，并判断是不是动画（类型 16）。

    同名作品最容易混的就是「动漫版」和「真人版」，例如《凡人修仙传》2020 是动画、
    2025 是真人剧，光看年份和集数不好分，标出动画/真人一眼就能选对。
    """
    names: list[str] = []
    anim = False
    for item in (data or {}).get("genres") or []:
        try:
            gid = int((item or {}).get("id") or 0)
        except (AttributeError, TypeError, ValueError):
            gid = 0
        name = str((item or {}).get("name") or "").strip()
        if name:
            names.append(name)
        if gid == 16:
            anim = True
    return names, anim


def resolve(name: str, kind: str = "series", season: int | None = None,
            tmdb_id: int | None = None) -> dict:
    """按剧名去 TMDB 找条目，返回海报/年份/总集数等元数据。

    tmdb_id 有值时直接按 ID 取详情——用户在前端点选过同名候选，不能再按名字猜。
    在 MP 进程内才可用（依赖 app.modules.themoviedb）；单独跑单测时直接返回空。
    """
    title = str(name or "").strip()
    if not tmdb_id and not title:
        return {}
    if tmdb_id:
        try:
            meta = _details(int(tmdb_id), kind, season)
        except Exception as exc:
            logger.warning(f"[PtSubscriber] TMDB 详情失败：{type(exc).__name__}: {str(exc)[:120]}")
            return {}
        if not meta:
            return {}
        meta["tmdb_id"] = int(tmdb_id)
        return meta
    try:
        hit = _search(title, kind)
    except Exception as exc:  # 宿主没装 TMDB / 网络不通 / 接口变更
        logger.warning(f"[PtSubscriber] TMDB 匹配失败：{type(exc).__name__}: {str(exc)[:120]}")
        return {}
    tmdb_id = hit.get("id")
    if not tmdb_id:
        return {}
    try:
        meta = _details(int(tmdb_id), kind, season)
    except Exception as exc:
        logger.warning(f"[PtSubscriber] TMDB 详情失败：{type(exc).__name__}: {str(exc)[:120]}")
        return {}
    if not meta:
        return {}
    meta["tmdb_id"] = int(tmdb_id)
    return meta


def _norm_title(text: str) -> str:
    """去掉空格与常见分隔符，只比「片名骨架」。

    先剥掉括号括起来的年份尾巴（(2005) / （2005）），让「天下第一(2005)」
    等同「天下第一」（完全同名，排最前）；「天下第一 · 2005」这种不带括号的
    保留年份，按前缀匹配处理。
    """
    import re

    s = str(text or "")
    s = re.sub(r"[\(（](?:19|20)\d{2}[\)）]", "", s)
    return re.sub(r"[\s··\-_.()\[\]{}【】（）:：]+", "", s).lower()


def _match_rank(title: str, query: str) -> int:
    """候选相对用户输入的相关度：0 完全同名 → 1 同名加年份/季版后缀 → 2 含同名（另一部）→ 3 无关。

    《天下第一》这种输入，TMDB 常把「天下第一良配」排在前面，导致默认选中
    错的作品、再按它去站点搜就串了。按「骨架完全相等优先」重排，让正剧《天下第一》
    排第一；「天下第一 2025」这类同剧不同年份的算前缀级；「天下第一良配」这种
    后面还接着别字的算另一部作品，退到后面。
    """
    import re

    t = _norm_title(title)
    q = _norm_title(query)
    if not t or not q:
        return 3
    if t == q:
        return 0
    if t.startswith(q):
        rest = t[len(q):]
        # 后面只跟年份/季/部/集数这类后缀 → 同名不同版（天下第一 2025）；跟了别的字 → 另一部
        if rest and re.fullmatch(r"(?:19|20)\d{2}|s\d{1,2}|第[0-9一二三四五六七八九十]{1,3}[季部]?", rest):
            return 1
        return 2
    if q in t:
        return 2
    return 3


# 英文搜索词与候选名的停用词（跨语言匹配时过滤，避免 and/the/of 撞上无关候选）
_EN_STOP = {"a", "an", "and", "the", "of", "to", "in", "on", "for", "with",
            "at", "by", "from", "is", "it", "or", "as", "its", "my", "into"}


def _en_words(text: str) -> set:
    """英文标题 → 关键词集合（去停用词、去单字母）。"""
    import re

    s = re.sub(r"[^0-9A-Za-z]+", " ", str(text or "").lower())
    return {w for w in s.split() if len(w) > 1 and w not in _EN_STOP}


def _en_similar(query: str, cand: str) -> bool:
    """英文名之间的**关键词近似匹配**（跨语言场景用，见 ``_search_first_meta``）。

    ``_match_rank`` 要求字符串严格相等/包含，但**英文种子骨架**和 **TMDB 官方
    英文名（original_title）往往不完全一致**（词序不同、用词略异：种子
    ``Doraemon Nobita and the New Castle of the Undersea Devil`` vs TMDB
    ``Doraemon: Nobita's New Great Demon``），严格比对会误判「无关」，导致英文
    种子名的片子永远认不出。这里按**关键词集合的重合度**判：共享 ≥2 个关键词
    且交集占较小集合 ≥50% 才算接近。

    实机验证（《哆啦A梦：新·大雄的海底鬼岩城》1542261）：英文骨架能匹配到
    TMDB 英文名（共享 doraemon/nobita/new），而「Melody of Love」「Gift」
    「Frieren」等无关片共享 <2 词被拒——既能救回英文种子名，又不放宽到误认。
    """
    q = _en_words(query)
    c = _en_words(cand)
    if not q or not c:
        return False
    inter = q & c
    if not inter:
        return False
    return len(inter) >= 2 and len(inter) / min(len(q), len(c)) >= 0.5


def search(name: str, kind: str = "series", limit: int = 4) -> list[dict]:
    """按名字列出同名候选（含年份、动画/真人、季数、总集数），给前端点选用。

    同名作品很容易认错（《天下第一》既有 2005 剧集也有 2021 电影，
    《凡人修仙传》2020 是动画、2025 是真人剧），所以把候选都摆出来，
    用户点哪个就用哪个的 TMDB ID。候选先按「片名骨架与输入是否完全同名」重排，
    完全同名（如《天下第一》）排最前，避免默认选中「天下第一良配」这种同名短剧。
    """
    return _search_rows(name, kind, limit, with_detail=True)


def search_fast(name: str, kind: str = "series", limit: int = 5) -> list[dict]:
    """QQ / 微信这类纯文本渠道用的快查：不查图片、不逐个拉详情。

    只把 TV / Movie 的搜索接口返回的字段（年份、简介）用起来，少 2N 次请求，
    消息里也不出现图片，回复更快。前端点选候选仍用 search()（要海报和分季）。
    """
    return _search_rows(name, kind, limit, with_detail=False)


def _search_rows(name: str, kind: str, limit: int, *, with_detail: bool) -> list[dict]:
    title = str(name or "").strip()
    if len(title) < 1:
        return []
    try:
        # 不经过宿主 TmdbApi.search_movies/search_tvs：它们在中文 locale 下用
        # `if title in movie.get("title")` 子串过滤（title 是中文译名），英文种子名
        # 永远不是其中文 title 的子串 → 候选被全部滤空，插件所有匹配逻辑（别名表/
        # _en_similar）都饿死。这里直接调 raw tmdbv3api Search()（无此过滤器），
        # 让完整候选列表返回，再交给 _search_first_meta 的别名表 + 词集近似匹配兜底。
        from app.modules.themoviedb.tmdbv3api import Search

        search = Search()
    except Exception as exc:
        logger.warning(f"[PtSubscriber] TMDB 不可用：{type(exc).__name__}: {str(exc)[:120]}")
        return []
    try:
        tv_rows = search.tv_shows(term=title) or []
    except Exception:
        tv_rows = []
    try:
        movie_rows = search.movies(term=title) or []
    except Exception:
        movie_rows = []
    order = (("tv", tv_rows), ("movie", movie_rows))
    if str(kind) == "movie":
        order = (("movie", movie_rows), ("tv", tv_rows))
    out: list[dict] = []
    for mtype, rows in order:
        for row in list(rows)[:limit]:
            tid = row.get("id")
            if not tid or any(x["tmdb_id"] == int(tid) for x in out):
                continue
            if with_detail:
                try:
                    detail = (_tv_details(int(tid), None) if mtype == "tv"
                              else _movie_details(int(tid)))
                except Exception:
                    continue
            else:
                # 快查：直接用搜索结果里的名字/年份/简介，一次详情都不拉
                detail = _brief(row)
            seasons = detail.get("seasons") or []
            out.append({
                "tmdb_id": int(tid),
                "kind": "series" if mtype == "tv" else "movie",
                "meta_title": detail.get("meta_title") or "",
                # 原名：站点上很多种子只写英文/日文原名，中文名搜不到时拿它兜底
                "original_title": detail.get("original_title") or "",
                # 别名表（also_known_as：alternative_titles + translations）：
                # 英文种子名 vs 中文 meta_title / 日文 original_title 都不匹配时，
                # 拿全部语种译名做英文词集兜底（2026 新片英文名常只在别名表里）
                "aliases": detail.get("aliases") or [],
                "year": detail.get("year") or "",
                # QQ 认片屏也要海报：搜索结果自带 poster_path，不用再拉详情
                "poster_path": detail.get("poster_path") or "",
                "poster_url": poster_url(detail.get("poster_path")),
                "total_eps": int(detail.get("total_eps") or 0),
                "season_count": len(seasons),
                "seasons": seasons,
                "genres": detail.get("genres") or [],
                "is_anim": bool(detail.get("is_anim")),
                "rating": str(detail.get("rating") or ""),
                "country": str(detail.get("country") or ""),
                "overview": str(detail.get("overview") or ""),
            })
    # 完全同名优先；再让类型与当前选择一致（剧集/电影）的靠前；同类里旧作（经典正剧）在前
    out.sort(key=lambda x: (
        _match_rank(x["meta_title"], title),
        0 if (x["kind"] == "series") == (str(kind) == "series") else 1,
        str(x["year"] or ""),
    ))
    return out


# TMDB 题材 id → 中文名（只用于 QQ 候选列表里的一行说明，不追求全）
_GENRE_NAMES = {
    12: "冒险", 14: "奇幻", 16: "动画", 18: "剧情", 27: "恐怖", 28: "动作",
    35: "喜剧", 36: "历史", 37: "西部", 53: "惊悚", 80: "犯罪", 99: "纪录",
    878: "科幻", 9648: "悬疑", 10402: "音乐", 10749: "爱情", 10751: "家庭",
    10752: "战争", 10759: "动作冒险", 10765: "科幻奇幻", 10768: "战争政治",
}


def _genre_names(ids: Any) -> list[str]:
    """genre_ids → 中文题材名（认不出的 id 直接跳过）。"""
    out: list[str] = []
    for gid in ids or []:
        try:
            name = _GENRE_NAMES.get(int(gid))
        except (TypeError, ValueError):
            continue
        if name and name not in out:
            out.append(name)
    return out


_COUNTRY_NAMES = {
    "CN": "中国", "HK": "中国香港", "MO": "中国澳门", "TW": "中国台湾",
    "JP": "日本", "KR": "韩国", "US": "美国", "GB": "英国", "CA": "加拿大",
    "AU": "澳大利亚", "NZ": "新西兰", "FR": "法国", "DE": "德国", "IT": "意大利",
    "ES": "西班牙", "RU": "俄罗斯", "IN": "印度", "TH": "泰国", "SG": "新加坡",
    "MY": "马来西亚", "PH": "菲律宾", "VN": "越南", "ID": "印度尼西亚",
    "TR": "土耳其", "PL": "波兰", "NL": "荷兰", "BE": "比利时", "CH": "瑞士",
    "AT": "奥地利", "IE": "爱尔兰", "SE": "瑞典", "DK": "丹麦", "NO": "挪威",
    "FI": "芬兰", "BR": "巴西", "MX": "墨西哥",
}


def _country_name(values: Any) -> str:
    """TMDB 的 origin_country → 中文地区名（只取第一个认识的）。"""
    if isinstance(values, str):
        values = [values]
    for code in values or []:
        name = _COUNTRY_NAMES.get(str(code or "").upper())
        if name:
            return name
    return ""


def _rating_text(value: Any) -> str:
    """TMDB 评分 → ``8.6``；没评分/0 分返回空串，别在卡片上写「评分 0.0」。"""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return ""
    return f"{num:.1f}" if num > 0 else ""


def _brief(row: dict) -> dict:
    """快查版详情：只用搜索结果自带的字段，一次详情请求都不发。

    搜索接口本身就有 name/title、first_air_date/release_date、overview、genre_ids，
    对「让用户认出是哪一部」已经够用；集数/分季/海报这些只在点选确认后再补。
    """
    raw = row if isinstance(row, dict) else {}
    original = str(raw.get("original_name") or raw.get("original_title") or "").strip()
    title = (raw.get("name") or raw.get("title")
             or raw.get("original_name") or raw.get("original_title") or "")
    date = str(raw.get("first_air_date") or raw.get("release_date") or "")
    ids = raw.get("genre_ids") or []
    try:
        anim = 16 in [int(x) for x in ids]
    except (TypeError, ValueError):
        anim = False
    return {
        "meta_title": title,
        "original_title": "" if original == title else original,
        "year": date[:4],
        # 搜索结果本身就有海报；带上它，认片屏才能直接给用户看图
        "poster_path": str(raw.get("poster_path") or ""),
        "total_eps": 0,
        "season_eps": 0,
        "seasons": [],
        "genres": _genre_names(ids),
        "rating": _rating_text(raw.get("vote_average")),
        "country": _country_name(raw.get("origin_country")),
        "is_anim": anim,
        "overview": str(raw.get("overview") or ""),
    }


def _search(title: str, kind: str) -> dict:
    """按订阅类型精确搜：剧集只搜电视剧，电影只搜电影。

    match_multi 是「电影+剧集混搜」，同名作品时会串（例如《天下第一》会被
    匹配成 2021 年的同名电影），所以先按类型搜，搜不到再退回混搜。

    注意：这里同样绕过宿主 TmdbApi.search_movies/search_tvs 的中文子串过滤器
    （英文种子名会被滤空），直接调 raw tmdbv3api Search() 拿完整候选。
    """
    from app.modules.themoviedb.tmdbv3api import Search

    search = Search()
    try:
        rows = (search.movies(term=title) if str(kind) == "movie"
                else search.tv_shows(term=title)) or []
    except Exception:
        rows = []
    if rows:
        return rows[0] or {}
    # 兜底：raw multi 混搜（无子串过滤）；同样不依赖宿主的 match_multi
    try:
        for item in (search.multi(term=title) or []):
            if (item or {}).get("media_type") in ("movie", "tv"):
                return item
    except Exception:
        pass
    return {}


def _details(tmdb_id: int, kind: str, season: int | None) -> dict:
    """取详情；电影只关心海报和年份，剧集还要算出总集数。"""
    if str(kind) == "movie":
        return _movie_details(tmdb_id)
    try:
        return _tv_details(tmdb_id, season)
    except Exception:
        # 名字可能是电影：退一步按电影查，总比什么都不显示好
        try:
            return _movie_details(tmdb_id)
        except Exception:
            return {}


def _alias_list(data: dict, *, is_movie: bool) -> list[str]:
    """从 TMDB 详情收集**别名表**（also_known_as 语义）：alternative_titles + translations。

    站点种子常写英文/日文原名（尤其 2026 新片：TMDB 的 ``title`` 可能是日文、
    ``original_title`` 也是日文，真正的英文译名挂在 ``alternative_titles`` /
    ``translations`` 里）。收集所有语种名字供 ``_search_first_meta`` 英文分路
    按别名表兜底匹配，避免「英文种子名 vs 中文 meta_title / 日文 original_title」
    被 ``_match_rank`` 或词集匹配误杀。

    电影：``alternative_titles.titles[]``（每项 ``title``）+ ``translations[].data.title``
    剧集：``alternative_titles.results[]``（每项 ``name``）+ ``translations[].data.name``
    """
    out: list[str] = []
    try:
        if is_movie:
            alt = (data.get("alternative_titles") or {}).get("titles") or []
            for item in alt:
                t = (item or {}).get("title")
                if t:
                    out.append(str(t).strip())
        else:
            alt = (data.get("alternative_titles") or {}).get("results") or []
            for item in alt:
                t = (item or {}).get("name")
                if t:
                    out.append(str(t).strip())
    except Exception:  # noqa: BLE001 - 别名缺失不影响主体
        pass
    try:
        for tr in (data.get("translations") or {}).get("translations") or []:
            node = (tr or {}).get("data") or {}
            t = node.get("title") if is_movie else node.get("name")
            if t:
                out.append(str(t).strip())
    except Exception:  # noqa: BLE001
        pass
    # 去重且去掉空串
    seen: list[str] = []
    for t in out:
        if t and t not in seen:
            seen.append(t)
    return seen


def _movie_details(tmdb_id: int) -> dict:
    from app.modules.themoviedb.tmdbv3api import Movie

    # append_to_response 拉 alternative_titles + translations（即别名表/also_known_as），
    # 供英文种子名按别名兜底匹配；不加这个参数 tmdbv3api 默认只返回电影基础字段。
    data = Movie().details(tmdb_id, append_to_response="alternative_titles,translations") or {}
    genres, anim = genre_info(data)
    return {
        "meta_title": data.get("title") or data.get("original_title") or "",
        "original_title": data.get("original_title") or "",
        "aliases": _alias_list(data, is_movie=True),
        "year": str(data.get("release_date") or "")[:4],
        "poster_path": data.get("poster_path") or "",
        "total_eps": 1,
        "season_eps": 1,
        "seasons": [],
        "genres": genres,
        "is_anim": anim,
        "overview": str(data.get("overview") or ""),
        "rating": _rating_text(data.get("vote_average")),
        "country": _country_name(data.get("origin_country")),
    }


def _tv_details(tmdb_id: int, season: int | None) -> dict:
    from app.modules.themoviedb.tmdbv3api import TV

    data = TV().details(tmdb_id, append_to_response="alternative_titles,translations") or {}
    seasons = clean_seasons(data.get("seasons"))
    total = pick_total(seasons, season)
    genres, anim = genre_info(data)
    return {
        "meta_title": data.get("name") or data.get("original_name") or "",
        "original_title": data.get("original_name") or "",
        "aliases": _alias_list(data, is_movie=False),
        "year": str(data.get("first_air_date") or "")[:4],
        "poster_path": data.get("poster_path") or "",
        "total_eps": total or int(data.get("number_of_episodes") or 0),
        "season_eps": total or int(data.get("number_of_episodes") or 0),
        "seasons": seasons,
        "genres": genres,
        "is_anim": anim,
        "overview": str(data.get("overview") or ""),
        "rating": _rating_text(data.get("vote_average")),
        "country": _country_name(data.get("origin_country")),
    }


# ------------------------------------------------------------ 主演（认片用）

# 资源列表只有种子标题，没有演员。同名作品（天下第一 2005 郭晋安 / 2021 新版）
# 光看年份不一定想得起来是哪部，一个主演就分得清。查询结果按 (片名, 年份) 缓存，
# 翻页、重搜同一部不再发请求——TMDB 是外网，能少一次是一次。
_CAST_CACHE: dict[tuple, dict[str, list[str]]] = {}
_CAST_SEARCH: dict[str, list] = {}


def _credits_names(kind: str, tmdb_id: Any, limit: int) -> list[str]:
    """拉一次 credits，取前几位主演的名字；失败就返回空，列表照旧显示。"""
    try:
        if str(kind) == "movie":
            from app.modules.themoviedb.tmdbv3api import Movie as _Obj
        else:
            from app.modules.themoviedb.tmdbv3api import TV as _Obj
        data = _Obj().details(int(tmdb_id), append_to_response="credits") or {}
    except Exception as exc:  # noqa: BLE001 - 演员只是加分项，不能拖垮列表
        logger.warning(f"[PtSubscriber] TMDB credits 失败：{type(exc).__name__}: {str(exc)[:120]}")
        return []
    rows = (data.get("credits") or {}).get("cast") or []
    out: list[str] = []
    for row in rows:
        name = str((row or {}).get("name") or "").strip()
        if name:
            out.append(name)
        if len(out) >= limit:
            break
    return out


_CARD_CACHE: dict[tuple, dict] = {}
_IDENT_CACHE: dict[tuple, dict] = {}


def card(tmdb_id: Any, kind: str = "series", cast_limit: int = 3) -> dict:
    """认片屏的单片信息：评分、地区、集数/时长、主演、完整简介。

    认片屏只有一部候选时才会调，一次 ``details(append_to_response="credits")``
    把要的全拿回来（评分、国家、集数、演员都在同一个响应里），不再分两次请求。
    失败返回空字典，认片屏退回快查里那点信息。
    """
    try:
        tid = int(tmdb_id)
    except (TypeError, ValueError):
        return {}
    key = ("movie" if str(kind) == "movie" else "series", tid, int(cast_limit))
    hit = _CARD_CACHE.get(key)
    if hit is not None:
        return dict(hit)
    try:
        if str(kind) == "movie":
            from app.modules.themoviedb.tmdbv3api import Movie as _Obj
        else:
            from app.modules.themoviedb.tmdbv3api import TV as _Obj
        data = _Obj().details(tid, append_to_response="credits") or {}
    except Exception as exc:  # noqa: BLE001 - 卡片是加分项，不能拖垮认片
        logger.warning(f"[PtSubscriber] TMDB 认片详情失败：{type(exc).__name__}: {str(exc)[:120]}")
        return {}
    names: list[str] = []
    for row in ((data.get("credits") or {}).get("cast") or []):
        name = str((row or {}).get("name") or "").strip()
        if name:
            names.append(name)
        if len(names) >= int(cast_limit):
            break
    out: dict[str, Any] = {
        "rating": _rating_text(data.get("vote_average")),
        "country": _country_name(data.get("origin_country")),
        "cast": names,
        "overview": str(data.get("overview") or ""),
        # 搜索结果里偶尔没有 poster_path（有些条目只挂在详情里），补一份兜底
        "poster_path": str(data.get("poster_path") or ""),
    }
    if str(kind) == "movie":
        out["total_eps"] = 1
        out["runtime"] = int(data.get("runtime") or 0)
    else:
        out["total_eps"] = int(data.get("number_of_episodes") or 0)
    _CARD_CACHE[key] = out
    return dict(out)


def identify(name: str, kind: str = "series") -> dict:
    """不带站点直搜时，用一次 TMDB 快查判断「这部是动画还是真人」。

    站点给的分类只有电影/电视剧，动漫在 MP 里也算电视剧；没有这一步，
    列表里就会把动画标成剧集。只取搜索结果里最像的第一条，按名字缓存，
    同一部反复搜也只用查一次。查不到返回空字典——列表退回站点分类。
    """
    title = str(name or "").strip()
    if not title:
        return {}
    key = (_norm_title(title), "movie" if str(kind) == "movie" else "series")
    hit = _IDENT_CACHE.get(key)
    if hit is not None:
        return dict(hit)
    out: dict[str, Any] = {}
    try:
        rows = search_fast(title, kind, limit=3) or []
    except Exception:  # noqa: BLE001
        rows = []
    if rows:
        top = rows[0]
        try:
            tid = int(top.get("tmdb_id") or 0)
        except (TypeError, ValueError):
            tid = 0
        out = {
            # 带上 TMDB 编号：「已下集数」按媒体库统计时不用再查一次 TMDB
            "tmdb_id": tid,
            "kind": str(top.get("kind") or ""),
            "is_anim": bool(top.get("is_anim")),
            "year": str(top.get("year") or ""),
            "title": str(top.get("meta_title") or title),
        }
    _IDENT_CACHE[key] = out
    return dict(out)


def _pick_cast_row(cands: list, title: str, year: str):
    """从搜索结果里挑「最像这部、年份也对得上」的一条。"""
    best, best_score = None, None
    for row, mtype in cands:
        if not (row or {}).get("id"):
            continue
        name = row.get("name") or row.get("title") or ""
        ry = str(row.get("first_air_date") or row.get("release_date") or "")[:4]
        score = (_match_rank(name, title),
                 0 if (year and ry == year) else 1,
                 0 if ry else 1)
        if best_score is None or score < best_score:
            best, best_score = (row, mtype), score
    return best


def cast_map(name: str, years: Iterable[Any] = (), limit: int = 2) -> dict[str, list[str]]:
    """按「片名 + 年份」查主演，返回 ``{年份: [主演, ...]}``。

    整屏 12 条资源通常只有两三个年份（天下第一 2005 / 2021），所以是「一次
    搜索 + 每个年份一次详情」，不会因为每条都查把回复拖到十几秒。查不到就是
    空字典，调用方退化成纯片名。
    """
    title = str(name or "").strip()
    wanted = list(dict.fromkeys(str(y or "").strip() for y in (years or ())))
    if not title or not wanted:
        return {}
    norm = _norm_title(title)
    key = (norm, tuple(wanted), int(limit))
    hit = _CAST_CACHE.get(key)
    if hit is not None:
        return hit

    cands = _CAST_SEARCH.get(norm)
    if cands is None:
        try:
            from app.modules.themoviedb.tmdbapi import TmdbApi

            api = TmdbApi()
            tv_rows = api.search_tvs(title, "") or []
            mv_rows = api.search_movies(title, "") or []
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[PtSubscriber] TMDB 主演搜索失败：{type(exc).__name__}: {str(exc)[:120]}")
            _CAST_CACHE[key] = {}
            return {}
        cands = [(r, "tv") for r in list(tv_rows)] + [(r, "movie") for r in list(mv_rows)]
        if cands:                     # 只有搜到东西才缓存，别把一次网络失败记成永久空
            _CAST_SEARCH[norm] = cands

    out: dict[str, list[str]] = {}
    for want in wanted:
        best = _pick_cast_row(cands, title, want)
        if not best:
            continue
        row, mtype = best
        names = _credits_names(mtype, row.get("id"), int(limit))
        if names:
            out[want] = names
    _CAST_CACHE[key] = out
    return out


# ------------------------------------------------------------ 播出日期 / 媒体库补全

def air_dates(tmdb_id: int, season: int | None = None) -> dict:
    """读 TMDB 每集的播出日期，算「下一集什么时候更」。

    靠 details(tmdb_id, append_to_response="season/N") 一次请求把该季的
    episodes（含 air_date / episode_number / name）带回来，不多发请求。
    season 没指定就取季号最大的一季（用户追的通常是当前季）。

    返回：
        {
          "last_ep": 20, "last_air_date": "2026-11-14",   # 已播的最后一集
          "next_ep": 21, "next_air_date": "2026-11-21",   # 还没播的下一集（推荐更新时间）
          "eps": [{"ep": 1, "air_date": "2026-11-01", "name": "..."}, ...],
        }
    读不到或已完结时对应字段为空 / None，绝不影响订阅本身。
    """
    try:
        from app.modules.themoviedb.tmdbv3api import TV

        tv = TV()
        detail = tv.details(int(tmdb_id)) or {}
        seasons = clean_seasons(detail.get("seasons"))
        if not seasons:
            return {}
        target = int(season) if season else seasons[-1]["season"]
        season_data = tv.details(int(tmdb_id), append_to_response=f"season/{target}") or {}
        rows = (season_data.get(f"season/{target}") or {}).get("episodes") or []
    except Exception as exc:
        logger.warning(f"[PtSubscriber] TMDB 播出日期失败：{type(exc).__name__}: {str(exc)[:120]}")
        return {}
    eps: list[dict] = []
    for row in rows or []:
        try:
            num = int(row.get("episode_number") or 0)
        except (TypeError, ValueError):
            continue
        aired = str(row.get("air_date") or "").strip()
        if num >= 1 and aired:
            eps.append({"ep": num, "air_date": aired,
                        "name": str(row.get("name") or "")[:40]})
    eps.sort(key=lambda x: x["ep"])
    if not eps:
        return {}
    today = date.today().isoformat()
    last = next_ = None
    for item in eps:
        if item["air_date"] <= today:
            last = item
        elif next_ is None:
            next_ = item
    return {
        "last_ep": last["ep"] if last else None,
        "last_air_date": last["air_date"] if last else "",
        "next_ep": next_["ep"] if next_ else None,
        "next_air_date": next_["air_date"] if next_ else "",
        # 整季播出表全给：订阅 1-59 时用户要看到全部集（不只最近 40 集），
        # 否则「每集更新时间」只列后半段，像从第 20 集才开始（11/27 用户反馈）。
        # 单季一般不到百集，全返回压力不大；前端会按订阅区间过滤展示。
        "eps": eps,
    }


@contextlib.contextmanager
def _db():
    """借一个 MoviePilot 的数据库会话，用完关掉。

    MP 的 ``get_db()`` 是生成器，只 ``next()`` 一下不关会把连接一直占着；
    入库巡检每几分钟就跑一轮，不关迟早把连接池吃干，所以统一走这个上下文。
    """
    from app.db import get_db

    gen = get_db()
    try:
        yield next(gen)
    finally:
        try:
            gen.close()          # 触发 get_db 的 finally: db.close()
        except Exception:
            pass


def _lib_rows(tmdb_id: int) -> list:
    """按 tmdb id 取 MediaServerItem 记录，兼容几种不同的落库姿势。

    新版 MP 用 ``media_source + media_id``（"themoviedb" / "12345"），老版本或
    别的媒体服务器插件可能写成 ``tmdb:12345`` 前缀，或者只填了 ``tmdbid`` 列。
    按顺序试，取到就不再往下试；全都不通就返回空。
    """
    from app.db import models as M
    from sqlalchemy import or_

    tid = int(tmdb_id)
    src = or_(M.MediaServerItem.media_source == "themoviedb",
              M.MediaServerItem.media_source == "tmdb")
    with _db() as db:
        rows = db.query(M.MediaServerItem).filter(
            src, M.MediaServerItem.media_id == str(tid)).all()
        if rows:
            return rows
        try:
            rows = db.query(M.MediaServerItem).filter(
                src, M.MediaServerItem.media_id.in_([f"tmdb:{tid}", f"themoviedb:{tid}"])).all()
        except Exception:
            rows = []
        if rows:
            return rows
        try:
            col = getattr(M.MediaServerItem, "tmdbid", None)
            if col is None:
                return []
            return db.query(M.MediaServerItem).filter(col == tid).all() or []
        except Exception:
            return []


def _movie_transferred(tmdb_id: int) -> bool:
    """下载完成并成功转移过的电影（TransferHistory 里有没有这条）。

    媒体库（MediaServerItem）要等 MP 定时同步媒体服务器才有记录，刚刮削完那段时间
    查不到——用户就会看到「媒体库明明有了，卡片还写没下载」。转移历史在转移成功时
    立刻落库，先用它兜底，等媒体库同步过来再自然接上。
    读不到数据库时直接抛给调用方区分「没入库」和「没读上」。
    """
    from app.db import models as M
    from sqlalchemy import or_

    with _db() as db:
        rows = db.query(M.TransferHistory).filter(
            or_(M.TransferHistory.media_source == "themoviedb",
                M.TransferHistory.media_source == "tmdb"),
            M.TransferHistory.media_id == str(int(tmdb_id))).all()
    # 转移历史里剧集和电影的 tmdb id 是两套编号，理论上不会撞；能拿到 type 就再确认一次
    for row in rows or []:
        kind = str(getattr(row, "type", "") or "")
        if not kind or kind == "电影":
            return True
    return False


def _movie_same_name(year: Any, title: str) -> bool:
    """媒体库里没按 tmdb 编号查到这部电影时，按「片名 + 年份」再认一次。

    飞牛 / Emby 那边自己刮削出来的条目，tmdb 编号可能和订阅用的对不上（剧场版、
    同名前传最容易），只按 ID 查就会一直显示「还没入库」。电影里同名片同年的撞车
    很少，这里只认 item_type=movie、片名骨架完全相等，年份都有时还要年份一致。
    """
    name = _norm_title(title)
    if not name:
        return False
    from app.db import models as M

    with _db() as db:
        q = db.query(M.MediaServerItem)
        try:
            q = q.filter(M.MediaServerItem.item_type == "movie")
        except Exception:
            pass
        rows = q.filter(M.MediaServerItem.title.contains(str(title).strip())).all()
    want_year = str(year or "").strip()
    for row in rows or []:
        if _norm_title(getattr(row, "title", "")) != name:
            continue
        got_year = str(getattr(row, "year", "") or "").strip()
        if want_year and got_year and got_year != want_year:
            continue
        return True
    return False


def library_movie(tmdb_id: int, title: str = "", year: Any = "") -> bool | None:
    """电影订阅是不是已经入库了。

    电影没有季集概念，``seasoninfo`` 是空的，按集数解析永远得 0 —— 所以不能复用
    ``library_eps``：只要媒体库里有这条 tmdb_id 的记录，就算已入库。
    媒体库记录还没同步过来时，用「转移成功」兜底；编号对不上时按「片名 + 年份」再认一次，
    别让卡片一直停在「还没下载」。
    """
    if not tmdb_id:
        return False
    # 三种来源依次试：媒体库编号 → 转移历史 → 片名+年份。
    # 全都没查上（数据库不可用）时返回 None，让调用方保持原状态，别把「已入库」误判成没入库。
    unknown = False
    checks = (
        ("媒体库", lambda: bool(_lib_rows(tmdb_id))),
        ("转移历史", lambda: _movie_transferred(int(tmdb_id))),
        ("片名年份", lambda: _movie_same_name(year, title)),
    )
    for label, probe in checks:
        try:
            if probe():
                return True
        except Exception as exc:
            unknown = True
            logger.debug(f"[PtSubscriber] {label}读电影失败：{type(exc).__name__}: {str(exc)[:120]}")
    return None if unknown else False


def library_eps_checked(tmdb_id: int, season: int | None = None) -> list[int] | None:
    """查媒体库里已入库的集数；数据库读不到时返回 ``None``（区别于「库里没有」）。

    自动清理「已下载资源」台账要靠这个区分：``None`` 是查不了、不能据此删记录；
    ``[]`` 是查到了、库里确实一集都没有。提示类调用仍用 ``library_eps``（失败当空）。
    """
    try:
        rows = _lib_rows(int(tmdb_id))
    except Exception as exc:
        logger.debug(f"[PtSubscriber] 媒体库读取失败：{type(exc).__name__}: {str(exc)[:120]}")
        return None
    eps: set[int] = set()
    for row in rows or []:
        info = getattr(row, "seasoninfo", None) or {}
        if isinstance(info, str):
            try:
                info = json.loads(info)
            except Exception:
                info = {}
        if not isinstance(info, dict):
            continue
        for season_key, ep_list in info.items():
            if season and str(season_key) != str(int(season)):
                continue
            for raw in ep_list or []:
                try:
                    num = int(raw)
                except (TypeError, ValueError):
                    continue
                if num >= 1:
                    eps.add(num)
    return sorted(eps)


def library_eps(tmdb_id: int, season: int | None = None) -> list[int]:
    """查 MoviePilot 媒体库（MediaServerItem 表）里已入库的集数。

    用户要求「订阅好了可以读取媒体库有没有下载好入库了的补全其它」——
    已入库的集数直接视为已下过，订阅只补缺失的。查不到就返回空，不影响订阅。
    """
    return library_eps_checked(tmdb_id, season) or []


def library_info(tmdb_id: int) -> dict:
    """媒体库里这条的落库位置：媒体服务器名 / 媒体库名 / 路径。

    入库通知要写清「进的是哪个媒体库、文件放哪了」，这些信息只在
    MediaServerItem 里，查不到就返回空字段，不影响入库同步本身。
    """
    out: dict[str, list[str]] = {"servers": [], "libraries": [], "paths": []}
    try:
        rows = _lib_rows(int(tmdb_id))
    except Exception as exc:
        logger.debug(f"[PtSubscriber] 媒体库位置读取失败：{type(exc).__name__}: {str(exc)[:120]}")
        return out
    for row in rows or []:
        for attr, key in (("server", "servers"), ("library", "libraries"), ("path", "paths")):
            val = str(getattr(row, attr, "") or "").strip()
            if val and val not in out[key]:
                out[key].append(val)
    return out


def _row_eps(row, season: int | None = None) -> list[int]:
    """从 TransferHistory / DownloadHistory 的一条记录里解析集号（按季过滤）。"""
    s_raw = str(getattr(row, "seasons", "") or "").lower().replace("s", "").strip()
    if season:
        try:
            if s_raw and int(s_raw) != int(season):
                return []
        except (TypeError, ValueError):
            pass
    eps: set[int] = set()
    for m in re.findall(r"E(\d+)", str(getattr(row, "episodes", "") or "")):
        try:
            num = int(m)
        except (TypeError, ValueError):
            continue
        if num >= 1:
            eps.add(num)
    return sorted(eps)


def transfer_files(tmdb_id: int, season: int | None = None) -> dict[int, dict]:
    """每集最近一次成功整理的入库信息：dest / src / title / date。

    入库通知按集分条推送时，用它带上「文件整理到哪了、几时入库的」。
    读不到数据库返回空字典，通知里省略对应行即可，不能让巡检挂掉。
    """
    out: dict[int, dict] = {}
    if not tmdb_id:
        return out
    try:
        from app.db import models as M

        with _db() as db:
            rows = db.query(M.TransferHistory).filter(
                M.TransferHistory.media_id == str(int(tmdb_id))).all()
    except Exception as exc:
        logger.debug(f"[PtSubscriber] 整理记录读取失败：{type(exc).__name__}: {str(exc)[:120]}")
        return out
    rows = sorted(rows or [], key=lambda r: (str(getattr(r, "date", "") or ""),
                                             int(getattr(r, "id", 0) or 0)))
    for row in rows:
        if str(getattr(row, "media_source", "") or "").lower() not in ("themoviedb", "tmdb"):
            continue
        if getattr(row, "status", True) is False:
            continue
        typ = str(getattr(row, "type", "") or "")
        if typ and typ != "电视剧":
            continue
        info = {
            "dest": str(getattr(row, "dest", "") or "").strip(),
            "src": str(getattr(row, "src", "") or "").strip(),
            "title": str(getattr(row, "title", "") or "").strip(),
            "date": str(getattr(row, "date", "") or "").strip(),
        }
        for ep in _row_eps(row, season):
            out[ep] = info
    return out


def movie_transfer_record(tmdb_id: int) -> dict:
    """电影最近一次成功整理的入库信息（dest / src / title / date）。"""
    out: dict = {}
    if not tmdb_id:
        return out
    try:
        from app.db import models as M

        with _db() as db:
            rows = db.query(M.TransferHistory).filter(
                M.TransferHistory.media_id == str(int(tmdb_id))).all()
    except Exception as exc:
        logger.debug(f"[PtSubscriber] 电影整理记录读取失败：{type(exc).__name__}: {str(exc)[:120]}")
        return out
    rows = sorted(rows or [], key=lambda r: (str(getattr(r, "date", "") or ""),
                                             int(getattr(r, "id", 0) or 0)))
    for row in rows:
        if str(getattr(row, "media_source", "") or "").lower() not in ("themoviedb", "tmdb"):
            continue
        if getattr(row, "status", True) is False:
            continue
        typ = str(getattr(row, "type", "") or "")
        if typ and typ != "电影":
            continue
        out = {
            "dest": str(getattr(row, "dest", "") or "").strip(),
            "src": str(getattr(row, "src", "") or "").strip(),
            "title": str(getattr(row, "title", "") or "").strip(),
            "date": str(getattr(row, "date", "") or "").strip(),
        }
    return out


VIDEO_EXTS = (".mkv", ".mp4", ".avi", ".mov", ".ts", ".m4v", ".rmvb",
              ".flv", ".webm", ".wmv", ".mpg", ".mpeg", ".m2ts", ".iso")


def transfer_dest_files(*, download_hash: str = "", path: str = "",
                        tmdb_id: int = 0, kind: str = "series",
                        season: int | None = None,
                        episodes: list[int] | None = None) -> list[str]:
    """这条下载整理入库后落到的视频文件（TransferHistory.dest，只认视频后缀）。

    「下载满 N 小时自动删除种子和视频文件」用它找入库后的视频副本：只返回
    简单文件路径（目录不返回，免得删掉整季/整部目录），并且只认与这条下载
    （hash / 源路径 / TMDB 身份）对得上的成功整理记录。查不到返回 []。
    """
    try:
        tid = int(tmdb_id or 0)
    except (TypeError, ValueError):
        tid = 0
    try:
        from app.db import models as M
    except Exception:
        return []
    want_eps = {int(x) for x in (episodes or []) if str(x).strip().isdigit()}
    rows: list = []
    try:
        from sqlalchemy import or_

        with _db() as db:
            if download_hash:
                rows = (db.query(M.TransferHistory)
                        .filter(M.TransferHistory.download_hash == str(download_hash))
                        .all() or [])
            if not rows and path:
                s = str(path).strip().rstrip("/")
                if s:
                    rows = (db.query(M.TransferHistory)
                            .filter(or_(M.TransferHistory.src == s,
                                        M.TransferHistory.src.like(f"%{s}/%"),
                                        M.TransferHistory.src.like(f"%{s}")))
                            .all() or [])
            # 只在同一条下载查不到时，才退回按 TMDB 身份 + 季/集匹配
            if not rows and tid:
                rows = (db.query(M.TransferHistory)
                        .filter(M.TransferHistory.media_id == str(tid))
                        .all() or [])
    except Exception as exc:  # noqa: BLE001 - 读不到库就不删文件
        logger.debug(f"[PtSubscriber] 读取整理目标失败：{type(exc).__name__}: {str(exc)[:120]}")
        return []
    out: list[str] = []
    for row in rows or []:
        if getattr(row, "status", True) is False:
            continue
        if str(getattr(row, "media_source", "") or "").lower() not in ("themoviedb", "tmdb"):
            continue
        typ = str(getattr(row, "type", "") or "")
        if kind == "movie":
            if typ and typ != "电影":
                continue
        else:
            if typ and typ != "电视剧":
                continue
            s_raw = str(getattr(row, "seasons", "") or "").lower().replace("s", "").strip()
            if season not in (None, "") and s_raw:
                try:
                    if int(s_raw) != int(season):
                        continue
                except (TypeError, ValueError):
                    pass
            if want_eps:
                row_eps = {int(m) for m in re.findall(r"E(\d+)", str(getattr(row, "episodes", "") or ""))}
                if row_eps and not (row_eps & want_eps):
                    continue
        dest = str(getattr(row, "dest", "") or "").strip()
        if not dest or not dest.lower().endswith(VIDEO_EXTS):
            continue
        if dest not in out:
            out.append(dest)
    return out


def _history_eps(model_name: str, tmdb_id: int, season: int | None = None) -> list[int]:
    """从 MP 的历史表里解析「某部剧下到过哪几集」。

    TransferHistory（下载并转移成功）和 DownloadHistory（下载完成）字段结构一致：
    media_source 标记数据源、seasons 形如 "S01"、episodes 形如 "E43"/"E1,E2,E3"。
    查不到就返回空，不影响订阅。
    """
    try:
        from app.db import models as M

        model = getattr(M, model_name)
        with _db() as db:
            rows = db.query(model).filter(model.media_id == str(int(tmdb_id))).all()
    except Exception as exc:
        logger.debug(f"[PtSubscriber] {model_name} 读取失败：{type(exc).__name__}: {str(exc)[:120]}")
        return []
    eps: set[int] = set()
    for row in rows or []:
        if str(getattr(row, "media_source", "") or "").lower() not in ("themoviedb", "tmdb"):
            continue
        # 整理失败的行不算入库（TransferHistory.status=False）：文件没进媒体库，
        # 不能因为「曾经试过整理」就把这集当成下过——跟 transfer_files 同一口径
        if getattr(row, "status", True) is False:
            continue
        # seasons 形如 "S01"/"S1"；去掉 S 再按整数比，避免 "01" != "1" 把整季过滤掉
        s_raw = str(getattr(row, "seasons", "") or "").lower().replace("s", "").strip()
        if season:
            try:
                if s_raw and int(s_raw) != int(season):
                    continue
            except (TypeError, ValueError):
                pass
        # episodes 形如 "E43" / "E1,E2,E3" / "E01"
        for m in re.findall(r"E(\d+)", str(getattr(row, "episodes", "") or "")):
            try:
                num = int(m)
            except (TypeError, ValueError):
                continue
            if num >= 1:
                eps.add(num)
    return sorted(eps)


def transferred_eps(tmdb_id: int, season: int | None = None) -> list[int]:
    """下载并**成功转移进媒体库**的集数（文件删了记录仍在）。

    用户把看完的集删掉腾空间后，媒体库（MediaServerItem）里就没有这些集了，
    TransferHistory 仍留着「哪几集曾经成功下载并转移过」。
    """
    return _history_eps("TransferHistory", tmdb_id, season)


def downloaded_eps(tmdb_id: int, season: int | None = None) -> list[int]:
    """**下载完成过**的集数（DownloadHistory），比转移历史更宽。

    有些集下载完成了但转移失败（命名/硬链接报错、或者用户直接删了下载目录），
    这类在 TransferHistory 里查不到，只认转移历史就会把下过的集再下一遍。
    DownloadHistory 记着「下载器确实收完过这一集」，一并算作已下。
    """
    return _history_eps("DownloadHistory", tmdb_id, season)


def resolve_download_history(download_hash: str) -> dict:
    """按下载 hash 从 DownloadHistory 反查 MP 已确认的媒体身份。

    下载历史在提交下载/下载器回写时就落了库，``media_id`` 是 MP 当时识别到的
    TMDB 编号（``media_source=themoviedb``），比拿种子名去猜可靠得多——这正是
    MP 硬链刮削能识别而我们靠 ``_clean_torrent_name`` 猜不出的那类种子名的正解。

    返回 ``{"tmdb_id": int, "kind": "series|movie", "season": int, "title": str,
    "subtitle": str}``；``subtitle`` 是站点副标题（``torrent_description``，站点种子
    列表里的中文副标题，比种子名更干净、更易识别）。查不到返回空字典，调用方退回按
    种子名识别。

    v1.10.140：身份门槛（media_id=0 / media_source 非 themoviedb）只挡 ``tmdb_id``
    的返回，**不再挡 ``subtitle``**——副标题是独立信息，MP 还没把这条下载识别写回
    media_id 时（用户实机：Doraemon 种子名刮不出、下载历史 media_id 未回写），
    第 4 层副标题兜底照样能拿到副标题去搜，而不是被前置门槛直接饿死。
    """
    if not str(download_hash or "").strip():
        return {}
    try:
        from app.db import models as M

        with _db() as db:
            row = (db.query(M.DownloadHistory)
                   .filter(M.DownloadHistory.download_hash == str(download_hash).strip())
                   .order_by(M.DownloadHistory.id.desc()).first())
    except Exception as exc:  # noqa: BLE001 - 宿主缺模型/接口变更就退回按名猜
        logger.debug(f"[PtSubscriber] 下载历史反查失败：{type(exc).__name__}: {str(exc)[:120]}")
        return {}
    if row is None:
        return {}
    try:
        tid = int(str(getattr(row, "media_id", "") or "").strip())
    except (TypeError, ValueError):
        tid = 0
    typ = str(getattr(row, "type", "") or "")
    kind = "movie" if typ == "电影" else "series"
    season = 0
    s_raw = str(getattr(row, "seasons", "") or "").lower().replace("s", "").strip()
    try:
        season = int(s_raw) if s_raw else 0
    except (TypeError, ValueError):
        season = 0
    title = str(getattr(row, "title", "") or getattr(row, "name", "") or "").strip()
    subtitle = str(getattr(row, "torrent_description", "") or "").strip()
    if not tid or str(getattr(row, "media_source", "") or "").lower() not in ("themoviedb", "tmdb"):
        # 身份还没确认 / 不是 TMDB 来源：不返回可信 tmdb_id，但副标题照给
        # （副标题兜底只依赖副标题本身，不依赖身份已确认）
        if subtitle:
            return {"tmdb_id": 0, "kind": kind, "season": season,
                    "title": title, "subtitle": subtitle}
        return {}
    return {"tmdb_id": tid, "kind": kind, "season": season, "title": title,
            "subtitle": subtitle}


def metainfo_identity(name: str) -> dict:
    """用 MP 内置的 ``MetaInfo`` 从种子名提取干净标题（复刻 MP 硬链刮削的识别）。

    MP 硬链刮削靠 ``app.core.metainfo.MetaInfo`` 从资源名提取片名（内部用完整
    正则剥离发布组/分辨率/编码/季集词），再用它去 TMDB 搜——我们之前自己拼的
    ``_clean_torrent_name`` 剥不干净（漏了 TX/HHWEB/ADWeb/AAC 这类纯字母发布组
    和音轨词），才导致「手动点击识别却识别不出」。这里直接借 MP 的引擎。

    返回 ``{"titles": [候选干净片名...], "kind": "series|movie", "season": int}``；
    MP 宿主不可用时返回空字典，调用方退回 ``_clean_torrent_name``。
    """
    raw = str(name or "").strip()
    if not raw:
        return {}
    try:
        from app.core.metainfo import MetaInfo
        from app.schemas.types import MediaType
    except Exception as exc:  # noqa: BLE001 - 宿主版本没这接口就退回自研清理
        logger.debug(f"[PtSubscriber] MetaInfo 不可用：{type(exc).__name__}: {str(exc)[:120]}")
        return {}
    try:
        meta = MetaInfo(raw)
    except Exception as exc:  # noqa: BLE001 - 解析失败不致命
        logger.debug(f"[PtSubscriber] MetaInfo 解析失败：{type(exc).__name__}: {str(exc)[:120]}")
        return {}
    titles: list[str] = []
    for f in ("cn_name", "en_name", "name"):
        v = str(getattr(meta, f, "") or "").strip()
        if v and v not in titles and v.lower() != raw.lower():
            titles.append(v)
    mtype = getattr(meta, "type", None)
    kind = "movie" if mtype == MediaType.MOVIE else "series"
    season = 0
    try:
        season = int(getattr(meta, "begin_season", 0) or 0)
    except (TypeError, ValueError):
        season = 0
    if not season:
        try:
            season = int(getattr(meta, "season", 0) or 0)
        except (TypeError, ValueError):
            season = 0
    return {"titles": titles, "kind": kind, "season": season}
