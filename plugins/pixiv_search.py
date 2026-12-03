"""Custom plugin: Pixiv illustration search & ranking via ws-guard (zero LLM tokens)."""

from __future__ import annotations

import base64
import html
import json
import os
import random
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from bot_plugins import BotPlugin
from plugins._helpers import extract_plain_text, is_bot_mentioned
import onebot_common
import qq_actions

_PIXIV_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.pixiv.net/",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}

_MAX_IMAGE_BYTES = 15 * 1024 * 1024
_ILLUST_ID_RE = re.compile(r"^(?:id\s*[:：]?\s*)?(\d{5,12})$", re.IGNORECASE)
_RANK_MODE_MAP = {
    "日榜": "daily",
    "daily": "daily",
    "周榜": "weekly",
    "weekly": "weekly",
    "月榜": "monthly",
    "monthly": "monthly",
}

_cooldown_lock = threading.Lock()
_cooldown_map: Dict[str, float] = {}


def _build_opener(proxy_url: str = "") -> urllib.request.OpenerDirector:
    proxy = str(proxy_url or "").strip()
    if proxy:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        )
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _fetch_json(url: str, proxy_url: str = "", timeout: float = 10.0) -> Dict[str, Any]:
    opener = _build_opener(proxy_url)
    req = urllib.request.Request(url, headers=_PIXIV_HEADERS)
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Pixiv 返回格式异常")
    return data


def _is_pximg_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" and (host == "pximg.net" or host.endswith(".pximg.net"))


def _download_pixiv_image(
    url: str, proxy_url: str = "", timeout: float = 15.0
) -> Optional[bytes]:
    if not _is_pximg_url(url):
        return None
    opener = _build_opener(proxy_url)
    req = urllib.request.Request(url, headers=_PIXIV_HEADERS)
    try:
        with opener.open(req, timeout=timeout) as resp:
            if not _is_pximg_url(resp.geturl()):
                return None
            raw = resp.read(_MAX_IMAGE_BYTES + 1)
            if len(raw) > _MAX_IMAGE_BYTES:
                return None
    except Exception:
        return None
    if raw and qq_actions.is_valid_image_bytes(raw):
        return raw
    return None


def _split_csv(raw: Any) -> List[str]:
    return [x.strip() for x in str(raw or "").split(",") if x.strip()]


def _match_command(
    text: str, search_prefixes: List[str], rank_prefixes: List[str]
) -> Optional[Tuple[str, str]]:
    if not text:
        return None
    lowered = text.lower()
    for p in sorted(rank_prefixes, key=len, reverse=True):
        pl = p.lower()
        if lowered == pl or lowered.startswith(pl + " "):
            arg = text[len(p) :].strip()
            return "rank", arg
    for p in sorted(search_prefixes, key=len, reverse=True):
        pl = p.lower()
        if lowered.startswith(pl):
            rest = text[len(p) :]
            if not rest or rest[0].isspace():
                return "search", rest.strip()
    return None


def _to_master_url(thumb_or_url: str) -> str:
    u = str(thumb_or_url or "").strip()
    if not u:
        return ""
    if "i.pximg.net" in u and "/img-master/" in u:
        return u
    m = re.search(r"/img/(\d{4}/\d{2}/\d{2}/\d{2}/\d{2}/\d{2}/\d+_p\d+)", u)
    if m:
        return f"https://i.pximg.net/img-master/img/{m.group(1)}_master1200.jpg"
    return u


def _fetch_illust_detail(
    illust_id: str, safe_mode: bool, proxy_url: str = ""
) -> Optional[Dict[str, str]]:
    data = _fetch_json(f"https://www.pixiv.net/ajax/illust/{illust_id}", proxy_url)
    if data.get("error"):
        return None
    body = data.get("body")
    if not isinstance(body, dict):
        return None
    if safe_mode and int(body.get("xRestrict") or 0) != 0:
        return None
    urls = body.get("urls") if isinstance(body.get("urls"), dict) else {}
    img_url = str(urls.get("regular") or urls.get("small") or urls.get("original") or "")
    if not img_url:
        return None
    return {
        "id": str(body.get("illustId") or illust_id),
        "title": html.unescape(str(body.get("illustTitle") or body.get("title") or "")),
        "author": html.unescape(str(body.get("userName") or "")),
        "img_url": img_url,
    }


def _search_pixiv(
    keyword: str, max_results: int, safe_mode: bool, proxy_url: str = ""
) -> List[Dict[str, str]]:
    id_match = _ILLUST_ID_RE.match(keyword)
    if id_match:
        item = _fetch_illust_detail(id_match.group(1), safe_mode, proxy_url)
        return [item] if item else []

    q = urllib.parse.quote(keyword, safe="")
    mode = "safe" if safe_mode else "all"
    url = (
        f"https://www.pixiv.net/ajax/search/artworks/{q}"
        f"?order=date_d&mode={mode}&p=1&s_mode=s_tag&type=all"
    )
    data = _fetch_json(url, proxy_url)
    if data.get("error"):
        return []
    body = data.get("body") or {}
    illusts = ((body.get("illustManga") or {}).get("data")) or []
    candidates: List[Dict[str, str]] = []
    for it in illusts:
        if not isinstance(it, dict) or it.get("isAdContainer"):
            continue
        if safe_mode and int(it.get("xRestrict") or 0) != 0:
            continue
        iid = str(it.get("id") or "").strip()
        if not iid:
            continue
        candidates.append({
            "id": iid,
            "title": html.unescape(str(it.get("title") or "")),
            "author": html.unescape(str(it.get("userName") or "")),
            "img_url": _to_master_url(str(it.get("url") or "")),
        })
        if len(candidates) >= 24:
            break
    if len(candidates) > max_results:
        return random.sample(candidates, max_results)
    return candidates[:max_results]


def _ranking_pixiv(
    arg: str, max_results: int, safe_mode: bool, proxy_url: str = ""
) -> List[Dict[str, str]]:
    mode = _RANK_MODE_MAP.get(arg.strip().lower(), "daily")
    url = f"https://www.pixiv.net/ranking.php?mode={mode}&content=illust&p=1&format=json"
    data = _fetch_json(url, proxy_url)
    contents = data.get("contents") or []
    results: List[Dict[str, str]] = []
    for it in contents:
        if not isinstance(it, dict):
            continue
        if safe_mode and int(it.get("illust_content_type", {}).get("sexual", 0) or 0) > 0:
            continue
        iid = str(it.get("illust_id") or "").strip()
        if not iid:
            continue
        results.append({
            "id": iid,
            "title": html.unescape(str(it.get("title") or "")),
            "author": html.unescape(str(it.get("user_name") or "")),
            "img_url": _to_master_url(str(it.get("url") or "")),
        })
        if len(results) >= max_results:
            break
    return results


def _send_text(
    text: str, is_group: bool, group_id: str, user_id: str
) -> None:
    segs = [{"type": "text", "data": {"text": text}}]
    if is_group and group_id:
        qq_actions._default_napcat_post(
            "send_group_msg", {"group_id": int(group_id), "message": segs}, timeout=8.0
        )
    elif user_id:
        qq_actions._default_napcat_post(
            "send_private_msg", {"user_id": int(user_id), "message": segs}, timeout=8.0
        )


def _send_results(
    items: List[Tuple[Dict[str, str], bytes]],
    is_group: bool,
    group_id: str,
    user_id: str,
    bot_qq_id: str,
    use_forward_msg: bool,
) -> None:
    if use_forward_msg:
        nodes: List[Dict[str, Any]] = []
        uin_str = str(bot_qq_id or "10000")
        for meta, img_bytes in items:
            b64 = base64.b64encode(img_bytes).decode("ascii")
            caption = (
                f"{meta['title']}\n"
                f"画师: {meta['author']} | PID: {meta['id']}\n"
                f"https://www.pixiv.net/artworks/{meta['id']}"
            )
            nodes.append({
                "type": "node",
                "data": {
                    "user_id": uin_str,
                    "nickname": "Pixiv 搜图",
                    "content": [
                        {"type": "image", "data": {"file": "base64://" + b64}},
                        {"type": "text", "data": {"text": caption}},
                    ],
                },
            })
        if is_group and group_id:
            ok, _d, _e = qq_actions._default_napcat_post(
                "send_group_forward_msg",
                {"group_id": int(group_id), "messages": nodes},
                timeout=20.0,
            )
            if ok:
                return
        elif user_id:
            ok, _d, _e = qq_actions._default_napcat_post(
                "send_private_forward_msg",
                {"user_id": int(user_id), "messages": nodes},
                timeout=20.0,
            )
            if ok:
                return

    for meta, img_bytes in items:
        b64 = base64.b64encode(img_bytes).decode("ascii")
        caption = f"{meta['title']} ({meta['author']}) PID:{meta['id']}\n"
        segs = [
            {"type": "text", "data": {"text": caption}},
            {"type": "image", "data": {"file": "base64://" + b64}},
        ]
        if is_group and group_id:
            qq_actions._default_napcat_post(
                "send_group_msg",
                {"group_id": int(group_id), "message": segs},
                timeout=15.0,
            )
        elif user_id:
            qq_actions._default_napcat_post(
                "send_private_msg",
                {"user_id": int(user_id), "message": segs},
                timeout=15.0,
            )


def _handle_pixiv_task(
    action: str,
    arg: str,
    ctx: Dict[str, Any],
    settings: Dict[str, Any],
) -> None:
    is_group = bool(ctx.get("is_group"))
    group_id = str(ctx.get("group_id") or "")
    user_id = str(ctx.get("user_id") or "")
    bot_qq_id = str(ctx.get("bot_qq_id") or "")
    max_results = max(1, min(5, int(settings.get("max_results") or 3)))
    safe_mode = bool(settings.get("safe_mode", True))
    use_forward_msg = bool(settings.get("use_forward_msg", True))
    proxy_url = str(settings.get("proxy_url") or "").strip()

    try:
        if action == "rank":
            metas = _ranking_pixiv(arg, max_results, safe_mode, proxy_url)
        else:
            if not arg:
                _send_text(
                    "用法：/pixiv <关键词或PID> 或 /pixiv排行 [日榜/周榜/月榜]",
                    is_group,
                    group_id,
                    user_id,
                )
                return
            metas = _search_pixiv(arg, max_results, safe_mode, proxy_url)
    except Exception as exc:
        _send_text(f"Pixiv 请求失败：{exc}", is_group, group_id, user_id)
        return

    if not metas:
        _send_text("没有找到符合条件的 Pixiv 插画。", is_group, group_id, user_id)
        return

    downloaded: List[Tuple[Dict[str, str], bytes]] = []
    for meta in metas:
        img_url = meta.get("img_url") or ""
        raw = _download_pixiv_image(img_url, proxy_url=proxy_url)
        if not raw and meta.get("id"):
            detail = _fetch_illust_detail(meta["id"], safe_mode, proxy_url)
            if detail and detail.get("img_url"):
                meta = detail
                raw = _download_pixiv_image(detail["img_url"], proxy_url=proxy_url)
        if raw:
            downloaded.append((meta, raw))

    if not downloaded:
        _send_text("插画图片下载失败，请稍后再试。", is_group, group_id, user_id)
        return

    _send_results(downloaded, is_group, group_id, user_id, bot_qq_id, use_forward_msg)


class PixivSearchPlugin(BotPlugin):
    id = "pixiv_search"
    name = "Pixiv 插画搜索与推荐"
    version = "1.0.0"
    category = "custom"
    order = 120
    description = (
        "独立实现的 Pixiv 插画搜索、PID 直达与排行榜插件（支持合并转发卡片），"
        "在 ws-guard 网关层直接响应指令，不依赖 NapCat 第三方插件且零 LLM Token 消耗。"
    )
    author = "自定义"
    builtin = False
    default_enabled = True
    hot_reload = True
    affects_sandbox_prompt = False

    token_impact = {
        "level": "none",
        "per_turn_tokens": 0,
        "per_session_tokens": 0,
        "background_llm": False,
        "extra_turns": False,
        "summary": "在 ws-guard 网关层直接拦截 Pixiv 指令并回复图片，零 LLM Token 开销",
    }

    settings_schema = (
        {
            "key": "command_prefixes",
            "label": "搜图指令前缀",
            "type": "str",
            "default": "/pixiv,/搜图,pixiv",
            "description": "逗号分隔的搜图指令前缀，支持关键词或 PID，例如 /pixiv 初音未来",
        },
        {
            "key": "rank_commands",
            "label": "排行榜指令",
            "type": "str",
            "default": "/pixiv排行,/pixiv推荐,/p站排行",
            "description": "逗号分隔的排行榜指令，可附加 日榜 / 周榜 / 月榜",
        },
        {
            "key": "max_results",
            "label": "单次返回张数",
            "type": "int",
            "default": 3,
            "min": 1,
            "max": 5,
            "description": "每次搜索或排行榜最多发送的插画数量（1~5）",
        },
        {
            "key": "use_forward_msg",
            "label": "合并转发发送",
            "type": "bool",
            "default": True,
            "description": "优先使用 QQ 合并转发卡片发送插画，失败时自动回退普通图文消息",
        },
        {
            "key": "safe_mode",
            "label": "安全模式（过滤 R-18）",
            "type": "bool",
            "default": True,
            "description": "开启后仅检索全年龄作品（mode=safe 且过滤 xRestrict != 0）",
        },
        {
            "key": "allow_group",
            "label": "允许群聊触发",
            "type": "bool",
            "default": True,
            "description": "是否允许在群聊中触发 Pixiv 指令",
        },
        {
            "key": "require_at_in_group",
            "label": "群聊需 @机器人",
            "type": "bool",
            "default": True,
            "description": "开启后群聊必须 @机器人 才会响应 Pixiv 指令",
        },
        {
            "key": "allow_dm",
            "label": "允许私聊触发",
            "type": "bool",
            "default": True,
            "description": "是否允许在私聊中触发 Pixiv 指令",
        },
        {
            "key": "cooldown_sec",
            "label": "会话冷却（秒）",
            "type": "int",
            "default": 5,
            "min": 0,
            "max": 120,
            "description": "同一会话两次 Pixiv 指令之间的最小间隔秒数（0 表示不限）",
        },
        {
            "key": "proxy_url",
            "label": "可选 HTTP 代理",
            "type": "str",
            "default": "",
            "description": "留空则直连；如网络受限可填 http://127.0.0.1:7890",
        },
    )

    def on_ws_inbound(
        self, event: Dict[str, Any], ctx: Dict[str, Any], settings: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        if event.get("post_type") != "message":
            return None
        is_group = bool(ctx.get("is_group"))
        is_dm = bool(ctx.get("is_dm"))
        if is_group and not settings.get("allow_group", True):
            return None
        if is_group and settings.get("require_at_in_group", True) and not is_bot_mentioned(event, ctx):
            return None
        if is_dm and not settings.get("allow_dm", True):
            return None

        text = extract_plain_text(event)
        matched = _match_command(
            text,
            _split_csv(settings.get("command_prefixes") or "/pixiv,/搜图,pixiv"),
            _split_csv(settings.get("rank_commands") or "/pixiv排行,/pixiv推荐,/p站排行"),
        )
        if not matched:
            return None

        cooldown = max(0, int(settings.get("cooldown_sec") or 0))
        chat_key = str(ctx.get("chat_key") or "")
        if cooldown > 0 and chat_key:
            now = time.monotonic()
            with _cooldown_lock:
                last = _cooldown_map.get(chat_key, 0.0)
                if now - last < cooldown:
                    return {"drop": True}
                _cooldown_map[chat_key] = now

        action, arg = matched
        t = threading.Thread(
            target=_handle_pixiv_task,
            args=(action, arg, dict(ctx), dict(settings)),
            daemon=True,
        )
        t.start()
        return {"drop": True}
