"""解析 DeepSeek 网页版导出的聊天记录包。

导出包（``deepseek_data-YYYY-MM-DD.zip``）的结构::

    manifest.json                 {"export_format_version": 3}
    user.json                     账号信息（仅展示，不转换）
    chat_session_index.json       会话列表
    chat_sessions/<uuid>.json     每个会话的完整消息树

聊天记录里一条消息由若干 ``fragments`` 组成，常见类型为
``REQUEST`` / ``THINK`` / ``TOOL_SEARCH`` / ``TOOL_OPEN`` / ``RESPONSE``。
本模块只负责把文件读成结构化对象，不关心 OpenWebUI 格式。
"""

from __future__ import annotations

import json
import os
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

# 目前实测通过的导出格式版本。
SUPPORTED_FORMAT_VERSIONS = (3,)

ROLE_ALIASES = {
    "USER": "user",
    "ASSISTANT": "assistant",
    "SYSTEM": "system",
}


class ExportError(Exception):
    """导出包无法读取，或内容不符合 DeepSeek 导出格式。"""


def clean_title(value: Any, limit: int = 120) -> str:
    """标题里的换行、连续空白和控制字符会让列表/导入后的标题很难看，这里压平。"""

    text = str(value or "")
    text = "".join(" " if char.isspace() or ord(char) < 32 else char for char in text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


@dataclass
class Fragment:
    """消息里的一个片段，``raw`` 保留原始字段以便上层按需取用。"""

    type: str
    raw: Dict[str, Any]

    @property
    def content(self) -> str:
        value = self.raw.get("content")
        return value if isinstance(value, str) else ""


@dataclass
class Message:
    id: str
    parent_id: Optional[str]
    role: str
    status: str
    inserted_at: Optional[datetime]
    fragments: List[Fragment] = field(default_factory=list)

    @property
    def done(self) -> bool:
        return self.status.upper() == "FINISHED"


@dataclass
class Conversation:
    id: str
    title: str
    pinned: bool
    inserted_at: Optional[datetime]
    updated_at: Optional[datetime]
    messages: List[Message]
    current_message_id: Optional[str] = None


@dataclass
class Export:
    conversations: List[Conversation]
    format_version: Optional[int] = None
    user: Dict[str, Any] = field(default_factory=dict)
    # 解析过程中遇到的、需要提醒用户的问题（未知角色/未知片段等）。
    warnings: List[str] = field(default_factory=list)


def parse_timestamp(value: Any) -> Optional[datetime]:
    """把导出里的时间转成 UTC ``datetime``；无法识别时返回 ``None``。"""

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None

    text = str(value).strip()
    if not text:
        return None
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def local_date(value: Optional[datetime]):
    """转成本机时区的日期，用于「指定时间段」筛选。"""

    return value.astimezone().date() if value is not None else None


def load(path: str) -> Export:
    """读取 zip 或已解压的目录，返回 :class:`Export`。"""

    files = _read_export_files(path)
    manifest = _load_json(files.get("manifest.json"))
    user = _load_json(files.get("user.json"))
    index = _load_json(files.get("chat_session_index.json"))

    format_version = manifest.get("export_format_version")
    warnings: List[str] = []
    if isinstance(format_version, int) and format_version not in SUPPORTED_FORMAT_VERSIONS:
        warnings.append(
            "导出格式版本为 %s，工具按版本 %s 解析，个别字段可能需要人工检查。"
            % (format_version, "/".join(str(v) for v in SUPPORTED_FORMAT_VERSIONS))
        )

    titles = {}
    pinned = {}
    if isinstance(index, list):
        for item in index:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            titles[str(item["id"])] = clean_title(item.get("title"))
            pinned[str(item["id"])] = bool(item.get("pinned"))

    conversations = []
    for name, text in files.items():
        if not _looks_like_session_file(name):
            continue
        payload = _load_json(text)
        if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
            continue
        conversations.append(_build_conversation(payload, titles, pinned, warnings))

    conversations.sort(key=_conversation_sort_key)
    if not conversations:
        raise ExportError("在导出包里没有找到任何聊天记录（chat_sessions/*.json）。")

    return Export(
        conversations=conversations,
        format_version=format_version if isinstance(format_version, int) else None,
        user=user if isinstance(user, dict) else {},
        warnings=warnings,
    )


def conversation_date_range(conversation: Conversation) -> Tuple[Any, Any]:
    """会话的起止日期（本机时区），用于时间段筛选和列表展示。"""

    stamps = [m.inserted_at for m in conversation.messages if m.inserted_at is not None]
    if not stamps:
        stamps = [conversation.inserted_at, conversation.updated_at]
        stamps = [s for s in stamps if s is not None]
    if not stamps:
        return None, None
    dates = [local_date(s) for s in stamps]
    return min(dates), max(dates)


# --------------------------------------------------------------------------- #
# 内部实现
# --------------------------------------------------------------------------- #


def _conversation_sort_key(conversation: Conversation):
    start, _ = conversation_date_range(conversation)
    return (
        conversation.inserted_at or datetime.max.replace(tzinfo=timezone.utc),
        conversation.title,
        conversation.id,
    )


def _looks_like_session_file(name: str) -> bool:
    if name.startswith("chat_sessions/") and name.endswith(".json"):
        return True
    return False


def _build_conversation(
    payload: Dict[str, Any],
    titles: Dict[str, str],
    pinned: Dict[str, bool],
    warnings: List[str],
) -> Conversation:
    conversation_id = str(payload.get("id") or "").strip()
    if not conversation_id:
        raise ExportError("会话文件缺少 id 字段。")

    messages = []
    seen_ids = set()
    unknown_roles = set()
    for index, raw in enumerate(payload.get("messages") or []):
        if not isinstance(raw, dict):
            continue
        message_id = str(raw.get("id") if raw.get("id") is not None else index)
        if message_id in seen_ids:  # 防御性处理：重复 id 加后缀
            message_id = "%s#%d" % (message_id, index)
        seen_ids.add(message_id)

        raw_role = str(raw.get("role") or "").strip().upper()
        role = ROLE_ALIASES.get(raw_role)
        if role is None:
            role = "user"
            unknown_roles.add(raw_role or "<空>")

        fragments = []
        raw_fragments = raw.get("fragments")
        for frag in raw_fragments if isinstance(raw_fragments, list) else []:
            if not isinstance(frag, dict):
                continue
            fragments.append(Fragment(type=str(frag.get("type") or "").upper(), raw=frag))

        parent = raw.get("parent_id")
        messages.append(
            Message(
                id=message_id,
                parent_id=str(parent) if parent is not None else None,
                role=role,
                status=str(raw.get("status") or ""),
                inserted_at=parse_timestamp(raw.get("inserted_at")),
                fragments=fragments,
            )
        )

    if unknown_roles:
        warnings.append(
            "会话「%s」出现了未识别的角色 %s，已按 user 处理。"
            % (titles.get(conversation_id) or conversation_id, "、".join(sorted(unknown_roles)))
        )

    current = payload.get("current_message_id")
    return Conversation(
        id=conversation_id,
        title=clean_title(titles.get(conversation_id) or payload.get("title")),
        pinned=bool(payload.get("pinned", pinned.get(conversation_id, False))),
        inserted_at=parse_timestamp(payload.get("inserted_at")),
        updated_at=parse_timestamp(payload.get("updated_at")),
        messages=messages,
        current_message_id=str(current) if current is not None else None,
    )


def _read_export_files(path: str) -> Dict[str, str]:
    if os.path.isdir(path):
        return _read_directory(path)
    if zipfile.is_zipfile(path):
        return _read_zip(path)
    if os.path.isfile(path):
        raise ExportError("这不是一个 zip 导出包：%s" % path)
    raise ExportError("文件不存在：%s" % path)


def _read_directory(path: str) -> Dict[str, str]:
    files = {}
    for root, _dirs, names in os.walk(path):
        for name in names:
            if not name.endswith(".json"):
                continue
            full = os.path.join(root, name)
            relative = os.path.relpath(full, path).replace(os.sep, "/")
            files[relative] = _read_text(full)
    return _strip_common_prefix(files)


def _read_zip(path: str) -> Dict[str, str]:
    files = {}
    try:
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                name = info.filename.replace("\\", "/")
                if info.is_dir() or not name.endswith(".json"):
                    continue
                if name.startswith("__MACOSX/"):
                    continue
                files[name] = archive.read(info).decode("utf-8-sig", errors="replace")
    except zipfile.BadZipFile as error:
        raise ExportError("zip 文件已损坏：%s" % error) from error
    return _strip_common_prefix(files)


def _strip_common_prefix(files: Dict[str, str]) -> Dict[str, str]:
    """兼容「导出包整体被套了一层目录」的情况。"""

    if not files:
        return files
    first_parts = {name.split("/", 1)[0] for name in files}
    if len(first_parts) == 1 and all("/" in name for name in files):
        prefix = first_parts.pop() + "/"
        return {name[len(prefix):]: text for name, text in files.items()}
    return files


def _read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            return handle.read()
    except OSError as error:
        raise ExportError("读取文件失败：%s（%s）" % (path, error)) from error


def _load_json(text: Optional[str]) -> Any:
    if text is None:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None
