"""把 :mod:`ds2owui.deepseek` 的对象转换成 OpenWebUI 可导入的 JSON。

OpenWebUI 的导入文件是一个 **JSON 数组**，数组里每个元素形如::

    {"chat": {...}, "meta": {...}, "pinned": false,
     "created_at": 1700000000, "updated_at": 1700000005}

其中 ``chat.history`` 是消息树：``currentId`` 指向当前分支末端，
``messages`` 是 id -> 消息 的字典，消息之间用 ``parentId`` / ``childrenIds`` 关联。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from .deepseek import Conversation, Fragment, Message

DEFAULT_MODEL = "deepseek-chat"

# 固定命名空间，保证同一份导出多次转换得到相同的消息 id（便于去重、对比）。
_ID_NAMESPACE = uuid.UUID("8f2f0d0c-6a3e-5b51-9c4d-2f7a4e1b6c88")

_THINK_SUMMARY = "已深度思考"
_MAX_SOURCES = 60
_MAX_DOCUMENT = 800


def build_export(
    conversations: List[Conversation], model: str = DEFAULT_MODEL
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """返回 ``(可导入的数组, 警告列表)``。空会话会被跳过。"""

    chats = []
    warnings: List[str] = []
    for conversation in conversations:
        chat, chat_warnings = build_chat(conversation, model=model)
        warnings.extend(chat_warnings)
        if chat is not None:
            chats.append(chat)
    return chats, warnings


def build_chat(
    conversation: Conversation, model: str = DEFAULT_MODEL
) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    warnings: List[str] = []
    if not conversation.messages:
        return None, ["会话「%s」没有消息，已跳过。" % (conversation.title or conversation.id)]

    id_map = {message.id: _message_id(conversation.id, message.id) for message in conversation.messages}
    children: Dict[str, List[str]] = {new_id: [] for new_id in id_map.values()}

    messages: Dict[str, Dict[str, Any]] = {}
    previous_ts = _epoch(conversation.inserted_at)
    for message in conversation.messages:
        new_id = id_map[message.id]
        parent_id = id_map.get(message.parent_id) if message.parent_id is not None else None
        timestamp = _epoch(message.inserted_at)
        if timestamp is None:
            timestamp = previous_ts
        timestamp = max(timestamp, previous_ts)
        previous_ts = timestamp

        content, sources = _render_message(message, warnings)
        entry: Dict[str, Any] = {
            "id": new_id,
            "parentId": parent_id,
            "childrenIds": [],
            "role": message.role,
            "content": content,
            "timestamp": timestamp,
            "done": message.done,
        }
        if message.role == "assistant":
            entry["model"] = model
        if sources:
            entry["sources"] = sources
        messages[new_id] = entry
        if parent_id is not None and parent_id in children:
            children[parent_id].append(new_id)

    for message_id, child_ids in children.items():
        messages[message_id]["childrenIds"] = child_ids

    current_id = id_map.get(conversation.current_message_id or "")
    if current_id is None:
        current_id = _last_message_id(conversation, id_map)

    created_at = _epoch(conversation.inserted_at)
    if created_at is None:
        created_at = min(entry["timestamp"] for entry in messages.values())
    updated_at = _epoch(conversation.updated_at)
    if updated_at is None:
        updated_at = max(entry["timestamp"] for entry in messages.values())
    updated_at = max(updated_at, created_at)

    chat = {
        "title": conversation.title or "未命名对话",
        "models": [model],
        "history": {"currentId": current_id, "messages": messages},
        "options": {},
    }
    return (
        {
            "chat": chat,
            "meta": {"tags": []},
            "pinned": conversation.pinned,
            "archived": False,
            "created_at": created_at,
            "updated_at": updated_at,
        },
        warnings,
    )


def write_export(chats: List[Dict[str, Any]], path: str) -> None:
    """把导入数组写到 ``path``（UTF-8、不转义中文、缩进 2）。"""

    with open(path, "w", encoding="utf-8") as handle:
        json.dump(chats, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


# --------------------------------------------------------------------------- #
# 消息内容
# --------------------------------------------------------------------------- #


def _render_message(message: Message, warnings: List[str]) -> Tuple[str, List[Dict[str, Any]]]:
    sources: List[Dict[str, Any]] = []
    if message.role == "user":
        return _join_text([f.content for f in message.fragments if f.type == "REQUEST"]) or "(空消息)", sources

    blocks: List[str] = []
    think_buffer: List[str] = []
    seen_sources = set()

    def flush_think() -> None:
        if think_buffer:
            blocks.append(_details("reasoning", _THINK_SUMMARY, "\n\n".join(think_buffer)))
            think_buffer.clear()

    for fragment in message.fragments:
        if fragment.type == "THINK":
            text = fragment.content.strip()
            if text:
                think_buffer.append(text)
            continue
        flush_think()
        if fragment.type == "RESPONSE":
            text = fragment.content.strip()
            if text:
                blocks.append(text)
        elif fragment.type == "TOOL_SEARCH":
            blocks.append(_render_search(fragment))
            _collect_sources(fragment, sources, seen_sources)
        elif fragment.type == "TOOL_OPEN":
            blocks.append(_render_open(fragment))
            _collect_open_source(fragment, sources, seen_sources)
        else:
            warnings.append("未识别的片段类型：%s" % (fragment.type or "<空>"))
            blocks.append(_render_unknown(fragment))
    flush_think()

    if not blocks:
        return "(空消息)", sources
    return "\n\n".join(blocks), sources[:_MAX_SOURCES]


def _join_text(parts: List[str]) -> str:
    return "\n\n".join(part.strip() for part in parts if isinstance(part, str) and part.strip())


def _details(kind: Optional[str], summary: str, body: str) -> str:
    if kind == "reasoning":
        attribute = ' type="reasoning" done="true"'
    elif kind:
        attribute = ' type="%s"' % kind
    else:
        attribute = ""
    return "<details%s>\n<summary>%s</summary>\n\n%s\n\n</details>" % (attribute, summary, body)


def _render_search(fragment: Fragment) -> str:
    queries = [str(q).strip() for q in (fragment.raw.get("queries") or []) if str(q).strip()]
    results = [r for r in (fragment.raw.get("results") or []) if isinstance(r, dict)]
    lines = []
    if queries:
        lines.append("**搜索词**：" + "、".join(queries))
    if results:
        lines.append("**搜索结果**：")
        for index, result in enumerate(results, 1):
            title = str(result.get("title") or result.get("url") or "未命名结果")
            url = str(result.get("url") or "")
            lines.append("%d. [%s](%s)" % (index, title, url) if url else "%d. %s" % (index, title))
    summary = "🔍 联网搜索" + ("：%s" % queries[0] if queries else "")
    return _details(None, summary, "\n".join(lines) or "（无结果）")


def _render_open(fragment: Fragment) -> str:
    title = str(fragment.raw.get("title") or fragment.raw.get("url") or "网页")
    url = str(fragment.raw.get("url") or "")
    body = "- [%s](%s)" % (title, url) if url else "- %s" % title
    snippet = str(fragment.raw.get("snippet") or "").strip()
    if snippet:
        body += "\n\n> " + snippet.replace("\n", "\n> ")
    return _details(None, "📄 阅读网页：%s" % title, body)


def _render_unknown(fragment: Fragment) -> str:
    label = fragment.type or "UNKNOWN"
    text = fragment.content.strip()
    if text:
        body = text
    else:
        payload = {k: v for k, v in fragment.raw.items() if k != "type"}
        body = "```json\n%s\n```" % json.dumps(payload, ensure_ascii=False, indent=2)
    return _details(None, "⚙️ %s" % label, body)


def _collect_sources(fragment: Fragment, sources: List[Dict[str, Any]], seen: set) -> None:
    for result in fragment.raw.get("results") or []:
        if not isinstance(result, dict):
            continue
        _append_source(
            sources,
            seen,
            url=str(result.get("url") or ""),
            title=str(result.get("title") or ""),
            snippet=str(result.get("snippet") or ""),
        )


def _collect_open_source(fragment: Fragment, sources: List[Dict[str, Any]], seen: set) -> None:
    _append_source(
        sources,
        seen,
        url=str(fragment.raw.get("url") or ""),
        title=str(fragment.raw.get("title") or ""),
        snippet=str(fragment.raw.get("snippet") or ""),
    )


def _append_source(sources: List[Dict[str, Any]], seen: set, url: str, title: str, snippet: str) -> None:
    key = url or title
    if not key or key in seen or len(sources) >= _MAX_SOURCES:
        return
    seen.add(key)
    name = title or url
    sources.append(
        {
            "source": {"id": url or name, "name": name},
            "document": [(snippet or name)[:_MAX_DOCUMENT]],
            "metadata": [{"source": url or name, "url": url or name, "name": name}],
        }
    )


# --------------------------------------------------------------------------- #
# 辅助
# --------------------------------------------------------------------------- #


def _message_id(conversation_id: str, message_id: str) -> str:
    return str(uuid.uuid5(_ID_NAMESPACE, "%s:%s" % (conversation_id, message_id)))


def _last_message_id(conversation: Conversation, id_map: Dict[str, str]) -> str:
    last = conversation.messages[-1]
    return id_map[last.id]


def _epoch(value: Optional[datetime]) -> int:
    if value is None:
        return 0
    return int(value.timestamp())


def conversation_summary(conversation: Conversation) -> str:
    """命令行列表里显示的一行：``[20261129] 广州今日天气晴朗``。"""

    start, _end = _conversation_dates(conversation)
    return "[%s] %s" % (start.strftime("%Y%m%d") if start else "未知日期", conversation.title or "未命名对话")


def _conversation_dates(conversation: Conversation):
    from .deepseek import conversation_date_range

    return conversation_date_range(conversation)
