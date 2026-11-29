"""检查生成的 OpenWebUI 导入数据是否自洽。

除了「能不能被 json 解析」，导入最容易踩的坑是消息树断裂：``currentId``
指向不存在的消息、``childrenIds`` 与 ``parentId`` 不一致、一个会话出现多棵树。
OpenWebUI 对这些问题不一定报错，但会少显示消息，所以写文件前先自检。
"""

from __future__ import annotations

from typing import Any, Dict, List, Set

_VALID_ROLES = ("user", "assistant")


def validate_chats(chats: Any) -> List[str]:
    """返回问题列表；空列表表示通过。"""

    if not isinstance(chats, list):
        return ["导入文件顶层必须是数组，当前是 %s。" % type(chats).__name__]

    problems: List[str] = []
    for index, item in enumerate(chats):
        label = "第 %d 个对话" % (index + 1)
        if not isinstance(item, dict):
            problems.append("%s：不是对象。" % label)
            continue
        chat = item.get("chat")
        if not isinstance(chat, dict):
            problems.append("%s：缺少 chat 对象。" % label)
            continue
        title = str(chat.get("title") or "")
        if title:
            label = "「%s」" % title
        problems.extend(_validate_chat(chat, label, item))
    return problems


def _validate_chat(chat: Dict[str, Any], label: str, item: Dict[str, Any]) -> List[str]:
    problems: List[str] = []

    for key in ("created_at", "updated_at"):
        if key in item and not isinstance(item[key], int):
            problems.append("%s：%s 必须是整数。" % (label, key))

    history = chat.get("history")
    if not isinstance(history, dict):
        return problems + ["%s：缺少 history。" % label]
    messages = history.get("messages")
    if not isinstance(messages, dict) or not messages:
        return problems + ["%s：history.messages 为空。" % label]

    current_id = history.get("currentId")
    if current_id not in messages:
        problems.append("%s：currentId 不在 messages 中。" % label)

    roots: List[str] = []
    for message_id, message in messages.items():
        if not isinstance(message, dict):
            problems.append("%s：消息 %s 不是对象。" % (label, message_id))
            continue
        if message.get("id") != message_id:
            problems.append("%s：消息 %s 的 id 字段与键不一致。" % (label, message_id))
        if message.get("role") not in _VALID_ROLES:
            problems.append("%s：消息 %s 的角色 %r 非法。" % (label, message_id, message.get("role")))
        if not isinstance(message.get("content"), str):
            problems.append("%s：消息 %s 的 content 不是字符串。" % (label, message_id))
        timestamp = message.get("timestamp")
        if not isinstance(timestamp, int) or timestamp < 0:
            problems.append("%s：消息 %s 的 timestamp 非法。" % (label, message_id))
        if not isinstance(message.get("done"), bool):
            problems.append("%s：消息 %s 的 done 不是布尔值。" % (label, message_id))

        parent_id = message.get("parentId")
        if parent_id is None:
            roots.append(message_id)
        elif parent_id not in messages:
            problems.append("%s：消息 %s 的 parentId 不存在。" % (label, message_id))
        else:
            siblings = messages[parent_id].get("childrenIds")
            if isinstance(siblings, list) and message_id not in siblings:
                problems.append("%s：消息 %s 未出现在父消息的 childrenIds 中。" % (label, message_id))

        children = message.get("childrenIds")
        if not isinstance(children, list):
            problems.append("%s：消息 %s 的 childrenIds 不是数组。" % (label, message_id))
        else:
            for child_id in children:
                child = messages.get(child_id)
                if child is None:
                    problems.append("%s：消息 %s 的子消息 %s 不存在。" % (label, message_id, child_id))
                elif child.get("parentId") != message_id:
                    problems.append("%s：消息 %s 与子消息 %s 的父子关系不一致。" % (label, message_id, child_id))

        sources = message.get("sources")
        if sources is not None:
            problems.extend(_validate_sources(sources, label, message_id))

    if len(roots) != 1:
        problems.append("%s：应当只有 1 条根消息，实际 %d 条。" % (label, len(roots)))
        return problems

    leaves = [mid for mid, message in messages.items() if isinstance(message.get("childrenIds"), list) and not message["childrenIds"]]
    if current_id in messages and current_id not in leaves:
        problems.append("%s：currentId 指向的消息不是叶子节点。" % label)

    reachable = _reachable(messages, roots[0])
    if len(reachable) != len(messages):
        missing = len(messages) - len(reachable)
        problems.append("%s：有 %d 条消息无法从根消息到达（出现环或断链）。" % (label, missing))
    return problems


def _reachable(messages: Dict[str, Any], root_id: str) -> Set[str]:
    seen: Set[str] = set()
    stack = [root_id]
    while stack:
        message_id = stack.pop()
        if message_id in seen or message_id not in messages:
            continue
        seen.add(message_id)
        children = messages[message_id].get("childrenIds")
        if isinstance(children, list):
            stack.extend(child for child in children if isinstance(child, str))
    return seen


def _validate_sources(sources: Any, label: str, message_id: str) -> List[str]:
    if not isinstance(sources, list):
        return ["%s：消息 %s 的 sources 不是数组。" % (label, message_id)]
    for source in sources:
        if not isinstance(source, dict):
            return ["%s：消息 %s 的 sources 元素不是对象。" % (label, message_id)]
        if not isinstance(source.get("document"), list):
            return ["%s：消息 %s 的 source.document 不是数组。" % (label, message_id)]
        metadata = source.get("metadata")
        if not isinstance(metadata, list) or not metadata or not isinstance(metadata[0].get("url"), str):
            return ["%s：消息 %s 的 source.metadata 缺少 url。" % (label, message_id)]
    return []
