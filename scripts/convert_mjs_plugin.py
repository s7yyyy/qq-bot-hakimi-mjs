"""Convert a NapCat .mjs plugin (single file or directory) into a QQ Bot「哈基米」 plugins/*.py wrapper."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from typing import Any, Dict, Tuple

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGINS_DIR = os.path.join(PROJECT_DIR, "plugins")
BUNDLES_DIR = os.path.join(PLUGINS_DIR, "napcat_mjs_bundles")


def _safe_identifier(raw: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_]+", "_", str(raw or "").strip().lower()).strip("_")
    if not s or s[0].isdigit():
        s = "mjs_" + s
    return s


def _to_class_name(safe_id: str) -> str:
    parts = [p.capitalize() for p in safe_id.split("_") if p]
    return "".join(parts) + "MjsPlugin"


def _extract_mjs_meta(mjs_path: str) -> Dict[str, str]:
    meta: Dict[str, str] = {}
    try:
        with open(mjs_path, "r", encoding="utf-8", errors="ignore") as f:
            head = f.read(8192)
        for key in ("name", "version", "author", "description"):
            m = re.search(
                rf"(?:plugin_{key}|@{key})\s*[:=]\s*['\"]([^'\"]+)['\"]",
                head,
                re.IGNORECASE,
            )
            if m:
                meta[key] = m.group(1).strip()
    except OSError:
        pass
    return meta


def _resolve_source(src_path: str) -> Tuple[str, str, Dict[str, str]]:
    src = os.path.abspath(src_path.strip().strip('"'))
    if not os.path.exists(src):
        raise FileNotFoundError(f"找不到路径：{src}")

    if os.path.isfile(src):
        if not src.lower().endswith((".mjs", ".js")):
            raise ValueError("单文件模式仅支持 .mjs 或 .js 插件文件")
        stem = os.path.splitext(os.path.basename(src))[0]
        mjs_meta = _extract_mjs_meta(src)
        meta = {
            "id": stem,
            "name": mjs_meta.get("name") or stem,
            "version": mjs_meta.get("version") or "1.0.0",
            "author": mjs_meta.get("author") or "NapCat(.mjs)",
            "description": mjs_meta.get("description") or f"由 {os.path.basename(src)} 转换的 NapCat 插件",
            "entry_rel": os.path.basename(src),
        }
        return src, "file", meta

    if os.path.isdir(src):
        pkg_path = os.path.join(src, "package.json")
        pkg: Dict[str, Any] = {}
        if os.path.isfile(pkg_path):
            with open(pkg_path, "r", encoding="utf-8-sig") as f:
                loaded = json.load(f)
                if isinstance(loaded, dict):
                    pkg = loaded
        entry_rel = ""
        for cand in (str(pkg.get("main") or "").strip(), "index.mjs", "index.js"):
            if cand and os.path.isfile(os.path.join(src, cand)):
                entry_rel = cand
                break
        if not entry_rel:
            raise FileNotFoundError(f"插件目录中未找到入口文件（index.mjs / package.json main）：{src}")

        mjs_meta = _extract_mjs_meta(os.path.join(src, entry_rel))
        author = pkg.get("author")
        if isinstance(author, dict):
            author = author.get("name") or ""
        dir_name = os.path.basename(src)
        raw_id = str(pkg.get("name") or dir_name).strip() or dir_name
        meta = {
            "id": raw_id,
            "name": str(pkg.get("plugin") or pkg.get("displayName") or pkg.get("name") or mjs_meta.get("name") or dir_name).strip(),
            "version": str(pkg.get("version") or mjs_meta.get("version") or "1.0.0").strip(),
            "author": str(author or mjs_meta.get("author") or "NapCat(.mjs)").strip(),
            "description": str(pkg.get("description") or mjs_meta.get("description") or f"由 {dir_name} 转换的 NapCat 插件").strip(),
            "entry_rel": entry_rel,
        }
        return src, "dir", meta

    raise ValueError(f"不支持的路径类型：{src}")


_PY_TEMPLATE = '''"""Auto-generated wrapper for NapCat .mjs plugin: {plugin_id}."""

from __future__ import annotations

import json
import os
import subprocess
import threading
from typing import Any, Dict, Optional

from bot_plugins import BotPlugin
from plugins._helpers import extract_plain_text, is_bot_mentioned

_PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_DIR = os.path.dirname(_PLUGIN_DIR)
_SHIM_PATH = os.path.join(_PLUGIN_DIR, "_napcat_mjs_shim.mjs")
_ENTRY_PATH = os.path.join(_PLUGIN_DIR, "napcat_mjs_bundles", {safe_id!r}, {entry_rel!r})
_DATA_DIR = os.path.join(_PROJECT_DIR, "data", "mjs_plugins", {safe_id!r})

_proc_lock = threading.Lock()
_proc: Optional[subprocess.Popen] = None


def _ensure_worker(node_exe: str = "node") -> Optional[subprocess.Popen]:
    global _proc
    with _proc_lock:
        if _proc is not None and _proc.poll() is None:
            return _proc
        if not os.path.isfile(_SHIM_PATH) or not os.path.isfile(_ENTRY_PATH):
            return None
        os.makedirs(_DATA_DIR, exist_ok=True)
        _proc = subprocess.Popen(
            [node_exe or "node", _SHIM_PATH, _ENTRY_PATH, {plugin_id!r}, _DATA_DIR],
            cwd=_PROJECT_DIR,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return _proc


def _dispatch_event(event: Dict[str, Any], node_exe: str) -> None:
    proc = _ensure_worker(node_exe)
    if proc is None or proc.stdin is None:
        return
    try:
        line = json.dumps({{"type": "event", "event": event}}, ensure_ascii=False)
        with _proc_lock:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(line + "\\n")
                proc.stdin.flush()
    except Exception:
        pass


class {class_name}(BotPlugin):
    id = {safe_id!r}
    name = {display_name!r}
    version = {version!r}
    category = "custom"
    order = 150
    description = {description!r}
    author = {author!r}
    builtin = False
    default_enabled = True
    hot_reload = True
    affects_sandbox_prompt = False

    token_impact = {{
        "level": "none",
        "per_turn_tokens": 0,
        "per_session_tokens": 0,
        "background_llm": False,
        "extra_turns": False,
        "summary": "通过 Node.js NapCat 兼容层运行原生 .mjs 插件，零 LLM Token 开销",
    }}

    settings_schema = (
        {{
            "key": "node_exe",
            "label": "Node.js 可执行文件",
            "type": "str",
            "default": "node",
            "description": "运行 .mjs 插件兼容层的 Node.js 路径",
        }},
        {{
            "key": "slash_only",
            "label": "仅响应斜杠指令",
            "type": "bool",
            "default": True,
            "description": "开启后仅当消息以 / 开头时才转发给该 .mjs 插件",
        }},
        {{
            "key": "drop_matched",
            "label": "拦截已匹配消息（不转给 AI）",
            "type": "bool",
            "default": True,
            "description": "开启后触发该插件的指令不会再交给大模型回复，节省 Token",
        }},
        {{
            "key": "allow_group",
            "label": "允许群聊触发",
            "type": "bool",
            "default": True,
            "description": "是否允许在群聊中触发该插件",
        }},
        {{
            "key": "require_at_in_group",
            "label": "群聊需 @机器人",
            "type": "bool",
            "default": True,
            "description": "开启后群聊必须 @机器人 才会触发",
        }},
        {{
            "key": "allow_dm",
            "label": "允许私聊触发",
            "type": "bool",
            "default": True,
            "description": "是否允许在私聊中触发该插件",
        }},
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
        if settings.get("slash_only", True) and not text.startswith("/"):
            return None

        node_exe = str(settings.get("node_exe") or "node").strip() or "node"
        threading.Thread(
            target=_dispatch_event, args=(dict(event), node_exe), daemon=True
        ).start()
        if settings.get("drop_matched", True):
            return {{"drop": True}}
        return None
'''


def convert_plugin(src_path: str) -> str:
    src, kind, meta = _resolve_source(src_path)
    safe_id = _safe_identifier(meta["id"])
    bundle_dir = os.path.join(BUNDLES_DIR, safe_id)
    os.makedirs(BUNDLES_DIR, exist_ok=True)

    if os.path.exists(bundle_dir):
        shutil.rmtree(bundle_dir)

    if kind == "file":
        os.makedirs(bundle_dir, exist_ok=True)
        shutil.copy2(src, os.path.join(bundle_dir, meta["entry_rel"]))
    else:
        shutil.copytree(
            src,
            bundle_dir,
            ignore=shutil.ignore_patterns(".git", "__pycache__", "*.log"),
        )

    py_path = os.path.join(PLUGINS_DIR, f"{safe_id}.py")
    content = _PY_TEMPLATE.format(
        plugin_id=meta["id"],
        safe_id=safe_id,
        entry_rel=meta["entry_rel"].replace("\\", "/"),
        class_name=_to_class_name(safe_id),
        display_name=meta["name"],
        version=meta["version"],
        description=meta["description"],
        author=meta["author"],
    )
    with open(py_path, "w", encoding="utf-8") as f:
        f.write(content)
    return py_path


def main() -> int:
    if len(sys.argv) < 2 or not sys.argv[1].strip():
        print("用法：python scripts/convert_mjs_plugin.py <mjs文件或插件目录路径>")
        return 1
    src = sys.argv[1]
    py_path = convert_plugin(src)
    print(f"[成功] 已生成插件：{py_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
