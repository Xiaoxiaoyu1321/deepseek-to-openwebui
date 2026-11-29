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
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from .deepseek import Conversation, Fragment, Message, conversation_date_range

DEFAULT_MODEL = "deepseek-chat"

# 固定命名空间，保证同一份导出多次转换得到相同的消息 id（便于去重、对比）。
_ID_NAMESPACE = uuid.UUID("8f2f0d0c-6a3e-5b51-9c4d-2f7a4e1b6c88")

_THINK_SUMMARY = "已深度思考"
_MAX_SOURCES = 60
_MAX_DOCUMENT = 800

# 非 FINISHED 状态在正文末尾补一句说明，避免看起来像正常结束。
_STATUS_NOTES = {
    "INCOMPLETE": "这条回复没有正常结束",
    "TIMEOUT": "这条回复因超时中断",
    "CONTENT_FILTER": "这条回复被内容安全策略拦截",
    "CONTEXT_LENGTH_EXCEEDED": "这条回复因超出上下文长度而中断",
}


def build_export(
    conversations: List[Conversation], model: str = DEFAULT_MODEL
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """返回 ``(可导入的数组, 警告列表)``。空会话会被跳过。"""

    chats = []
    warnings: List[str] = []
    repaired = 0
    for conversation in conversations:
        chat, chat_warnings, repairs = build_chat(conversation, model=model)
        warnings.extend(chat_warnings)
        repaired += repairs
        if chat is not None:
            chats.append(chat)
    if repaired:
        warnings.append(
            "修复了 %d 处断开的父消息链接（DeepSeek 导出中部分轮次的 parent_id 为空）。" % repaired
        )
    return chats, warnings


def build_chat(
    conversation: Conversation, model: str = DEFAULT_MODEL
) -> Tuple[Optional[Dict[str, Any]], List[str], int]:
    """返回 ``(聊天对象, 警告列表, 修复的父链接数)``。"""

    warnings: List[str] = []
    if not conversation.messages:
        return None, ["会话「%s」没有消息，已跳过。" % (conversation.title or conversation.id)], 0

    id_map = {message.id: _message_id(conversation.id, message.id) for message in conversation.messages}
    parents, repairs = _resolve_parents(conversation.messages, id_map)
    children: Dict[str, List[str]] = {new_id: [] for new_id in id_map.values()}

    messages: Dict[str, Dict[str, Any]] = {}
    previous_ts = _epoch(conversation.inserted_at)
    for message in conversation.messages:
        new_id = id_map[message.id]
        parent_id = parents.get(message.id)
        timestamp = _epoch(message.inserted_at)
        if timestamp is None:
            timestamp = previous_ts
        timestamp = max(timestamp, previous_ts)
        previous_ts = timestamp

        # OpenWebUI 的导入只接受 user / assistant 两种角色；system 等按用户消息保留。
        role = "assistant" if message.role == "assistant" else "user"
        content, sources = _render_message(message, warnings)
        entry: Dict[str, Any] = {
            "id": new_id,
            "parentId": parent_id,
            "childrenIds": [],
            "role": role,
            "content": content,
            # 导入的是已经结束的历史记录，done 一律为 True，中断状态写在正文里。
            "done": True,
            "timestamp": timestamp,
        }
        if role == "assistant":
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
        current_id = id_map[conversation.messages[-1].id]
    else:
        current_id = _descend_to_leaf(messages, current_id)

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
        repairs,
    )


def write_export(chats: List[Dict[str, Any]], path: str) -> None:
    """把导入数组写到 ``path``（UTF-8、不转义中文、缩进 2）。"""

    with open(path, "w", encoding="utf-8") as handle:
        json.dump(chats, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


# --------------------------------------------------------------------------- #
# 消息树
# --------------------------------------------------------------------------- #


def _resolve_parents(
    messages: List[Message], id_map: Dict[str, str]
) -> Tuple[Dict[str, Optional[str]], int]:
    """计算 ``消息 id -> 新 parentId``。

    DeepSeek 的导出里，同一会话中较早轮次的 ``parent_id`` 偶尔会变成 ``null``，
    使一个会话出现多棵树；OpenWebUI 只会显示 ``currentId`` 所在的那条链。
    这里把这类「断根」按原始顺序接回上一条消息，其余父子关系保持不变。
    """

    positions = {message.id: index for index, message in enumerate(messages)}
    parents: Dict[str, Optional[str]] = {}
    repaired = 0
    for index, message in enumerate(messages):
        parent = message.parent_id
        if parent is None:
            if index == 0:
                parents[message.id] = None
                continue
            parent = messages[index - 1].id
            repaired += 1
        elif positions.get(parent, len(messages)) >= index:
            # 理论上不该出现；避免把消息挂到后面的消息上形成环。
            if index == 0:
                parents[message.id] = None
                continue
            parent = messages[index - 1].id
            repaired += 1
        parents[message.id] = id_map[parent]
    return parents, repaired


# --------------------------------------------------------------------------- #
# 消息内容
# --------------------------------------------------------------------------- #


def _render_message(message: Message, warnings: List[str]) -> Tuple[str, List[Dict[str, Any]]]:
    sources: List[Dict[str, Any]] = []
    seen_sources = set()
    blocks: List[str] = []
    think_buffer: List[str] = []

    def flush_think() -> None:
        if think_buffer:
            blocks.append(_details("reasoning", _THINK_SUMMARY, "\n\n".join(think_buffer)))
            think_buffer.clear()

    for fragment in message.fragments:
        kind = fragment.type
        if kind == "THINK":
            text = fragment.content.strip()
            if text:
                think_buffer.append(text)
            continue

        flush_think()
        if kind in ("REQUEST", "RESPONSE", "TEMPLATE_RESPONSE"):
            text = fragment.content.strip()
            if text:
                blocks.append(text)
        elif kind == "FILE":
            block = _render_files(fragment)
            if block:
                blocks.append(block)
        elif kind == "CONTENT_RISK":
            blocks.append(_render_content_risk(fragment))
        elif kind == "PARTIAL_FILE_READ":
            blocks.append(_render_partial_read(fragment))
        elif kind == "TOOL_SEARCH":
            blocks.append(_render_search(fragment))
            _collect_sources(fragment, sources, seen_sources, "results", "url")
        elif kind == "TOOL_IMAGE_SEARCH":
            blocks.append(_render_image_search(fragment))
            _collect_sources(fragment, sources, seen_sources, "results", "source_page_url")
        elif kind == "TOOL_OPEN":
            blocks.append(_render_open(fragment))
            _append_source(
                sources,
                seen_sources,
                url=str(fragment.raw.get("url") or ""),
                title=str(fragment.raw.get("title") or ""),
                snippet=str(fragment.raw.get("snippet") or ""),
            )
        elif kind == "READ_LINK":
            blocks.append(_render_read_link(fragment))
            _collect_sources(fragment, sources, seen_sources, "results", "url")
        else:
            warnings.append("未识别的片段类型：%s" % (kind or "<空>"))
            blocks.append(_render_unknown(fragment))
    flush_think()

    if message.status.upper() != "FINISHED":
        blocks.append(_status_note(message.status))

    if not blocks:
        return "(空消息)", sources
    return "\n\n".join(blocks), sources[:_MAX_SOURCES]


def _status_note(status: str) -> str:
    description = _STATUS_NOTES.get(status.upper(), "这条回复没有正常结束")
    return "> ⚠️ %s（DeepSeek 状态：%s）" % (description, status or "未知")


def _details(kind: Optional[str], summary: str, body: str) -> str:
    if kind == "reasoning":
        attribute = ' type="reasoning" done="true"'
    elif kind:
        attribute = ' type="%s"' % kind
    else:
        attribute = ""
    return "<details%s>\n<summary>%s</summary>\n\n%s\n\n</details>" % (attribute, summary, body)


def _render_files(fragment: Fragment) -> Optional[str]:
    files = [item for item in _as_list(fragment.raw.get("files")) if isinstance(item, dict)]
    if not files:
        return None
    lines = ["**附件**"]
    for item in files:
        name = str(item.get("file_name") or "未命名文件")
        meta = []
        if item.get("is_image") and item.get("width") and item.get("height"):
            meta.append("%s×%s" % (item["width"], item["height"]))
        size = _human_size(item.get("file_size"))
        if size:
            meta.append(size)
        icon = "🖼" if item.get("is_image") else "📄"
        lines.append("- %s `%s`%s" % (icon, name, "（%s）" % "，".join(meta) if meta else ""))
    return "\n".join(lines)


def _render_content_risk(fragment: Fragment) -> str:
    text = fragment.content.strip() or "内容存在风险提示"
    return "> ⚠️ %s" % text


def _render_partial_read(fragment: Fragment) -> str:
    ratio = fragment.raw.get("ratio")
    if isinstance(ratio, (int, float)):
        return "> ⚠️ 附件内容仅读取了 %.1f%%，回复可能不完整。" % float(ratio)
    return "> ⚠️ 附件内容没有完整读取，回复可能不完整。"


def _render_search(fragment: Fragment) -> str:
    queries = [str(q).strip() for q in _as_list(fragment.raw.get("queries")) if str(q).strip()]
    results = [r for r in _as_list(fragment.raw.get("results")) if isinstance(r, dict)]
    lines = []
    if queries:
        lines.append("**搜索词**：" + "、".join(queries))
    if results:
        lines.append("**搜索结果**：")
        for index, result in enumerate(results, 1):
            lines.append(_link_line(index, result.get("title"), result.get("url")))
    summary = "🔍 联网搜索" + ("：%s" % queries[0] if queries else "")
    return _details(None, summary, "\n".join(lines) or "（没有搜索结果）")


def _render_image_search(fragment: Fragment) -> str:
    results = [r for r in _as_list(fragment.raw.get("results")) if isinstance(r, dict)]
    lines = []
    for index, result in enumerate(results, 1):
        lines.append(_link_line(index, result.get("title"), result.get("source_page_url")))
    status = str(fragment.raw.get("status") or "").upper()
    summary = "🖼 图片搜索" + ("（失败）" if status and status != "FINISHED" and not lines else "")
    return _details(None, summary, "\n".join(lines) or "（没有图片搜索结果）")


def _render_read_link(fragment: Fragment) -> str:
    results = [r for r in _as_list(fragment.raw.get("results")) if isinstance(r, dict)]
    lines = [_link_line(index, r.get("title"), r.get("url")) for index, r in enumerate(results, 1)]
    return _details(None, "🔗 读取链接", "\n".join(lines) or "（没有读取到有效内容）")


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


def _as_list(value: Any) -> List[Any]:
    """把可能被人为破坏成非列表的字段安全地当成列表用。"""

    return value if isinstance(value, list) else []


def _link_line(index: int, title: Any, url: Any) -> str:
    text = str(title or url or "未命名结果")
    link = str(url or "")
    return "%d. [%s](%s)" % (index, text, link) if link else "%d. %s" % (index, text)


# --------------------------------------------------------------------------- #
# sources
# --------------------------------------------------------------------------- #


def _collect_sources(
    fragment: Fragment,
    sources: List[Dict[str, Any]],
    seen: set,
    list_key: str,
    url_key: str,
) -> None:
    for result in _as_list(fragment.raw.get(list_key)):
        if not isinstance(result, dict):
            continue
        _append_source(
            sources,
            seen,
            url=str(result.get(url_key) or ""),
            title=str(result.get("title") or ""),
            snippet=str(result.get("snippet") or ""),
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


def _descend_to_leaf(messages: Dict[str, Dict[str, Any]], message_id: str) -> str:
    """``currentId`` 必须是叶子；数据有歧义时（如重复 id）沿最后一个子节点往下找。"""

    for _ in range(len(messages)):
        message = messages.get(message_id)
        if message is None:
            return message_id
        children = message.get("childrenIds") or []
        if not children:
            return message_id
        message_id = children[-1]
    return message_id


def _message_id(conversation_id: str, message_id: str) -> str:
    return str(uuid.uuid5(_ID_NAMESPACE, "%s:%s" % (conversation_id, message_id)))


def _epoch(value: Optional[datetime]) -> int:
    if value is None:
        return 0
    return int(value.timestamp())


def _human_size(value: Any) -> str:
    try:
        size = float(value)
    except (TypeError, ValueError):
        return ""
    if size <= 0:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return ("%d %s" % (size, unit)) if unit == "B" else ("%.1f %s" % (size, unit))
        size /= 1024.0
    return ""


def conversation_summary(conversation: Conversation) -> str:
    """命令行列表里显示的一行：``[20261129] 广州今日天气晴朗``。"""

    start, _end = conversation_date_range(conversation)
    stamp = start.strftime("%Y%m%d") if start else "未知日期"
    return "[%s] %s" % (stamp, conversation.title or "未命名对话")
