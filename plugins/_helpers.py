"""Internal line-filtering helpers shared by built-in plugins (ignored by discovery)."""

import re
from typing import Any, Callable, Dict, List


def extract_plain_text(event: Dict[str, Any]) -> str:
    """Extract plain text from a OneBot v11 message event, stripping CQ/at segments."""
    msg = event.get("message")
    if isinstance(msg, list):
        parts: List[str] = []
        for seg in msg:
            if isinstance(seg, dict) and seg.get("type") == "text":
                txt = str((seg.get("data") or {}).get("text") or "")
                if txt:
                    parts.append(txt)
        return "".join(parts).strip()
    raw = str(event.get("raw_message") or "")
    raw = re.sub(r"\[CQ:[^\]]+\]", "", raw)
    return raw.strip()


def is_bot_mentioned(event: Dict[str, Any], ctx: Dict[str, Any]) -> bool:
    """Return True if the OneBot message event explicitly @-mentions the bot."""
    bot_qq = str(ctx.get("bot_qq_id") or event.get("self_id") or "").strip()
    if not bot_qq:
        return False
    msg = event.get("message")
    if isinstance(msg, list):
        for seg in msg:
            if isinstance(seg, dict) and seg.get("type") == "at":
                qq = str((seg.get("data") or {}).get("qq") or "").strip()
                if qq == bot_qq:
                    return True
    raw = str(event.get("raw_message") or (msg if isinstance(msg, str) else "") or "")
    return bool(re.search(rf"\[CQ:at,[^\]]*qq={re.escape(bot_qq)}(?:[,\]])", raw))


def strip_markdown_items(
    lines: List[str], predicate: Callable[[str], bool]
) -> List[str]:
    """Remove top-level list items matching ``predicate(line)`` along with indented continuation lines."""
    out: List[str] = []
    skipping = False
    for line in lines:
        stripped = line.lstrip()
        is_indented = len(line) > len(stripped) and stripped != ""
        if skipping:
            if is_indented:
                continue
            skipping = False
        if not is_indented and stripped and predicate(stripped):
            skipping = True
            continue
        out.append(line)
    return out


def strip_markdown_section(lines: List[str], heading_prefix: str) -> List[str]:
    """Remove an entire ``## ...`` section starting with ``heading_prefix`` until the next ``## `` or EOF."""
    out: List[str] = []
    in_section = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("## "):
            if in_section:
                in_section = False
            if stripped.startswith(heading_prefix):
                in_section = True
                continue
        if not in_section:
            out.append(line)
    return out
