"""交互式命令行界面（CUI）。

用法::

    tools.py -i deepseek_data-2026-11-29.zip output.json
    tools.py deepseek_data-2026-11-29.zip --all -o output.json
    tools.py export.zip --from 20261101 --to 20261130 -y
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date, datetime
from typing import Any, List, Optional, Sequence, Tuple

from . import __author__, __build__, __version__
from .deepseek import Conversation, ExportError, conversation_date_range, load
from .openwebui import DEFAULT_MODEL, build_export, conversation_summary, write_export
from .validate import validate_chats

MENU_ALL = 1
MENU_RANGE = 2

# 匹配列表最多展示多少条，避免大导出刷屏。
LIST_LIMIT = 30

DATE_FORMATS = ("%Y%m%d", "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y %m %d")


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    try:
        return _run(args)
    except ExportError as error:
        print("错误：%s" % error, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        return 130


def _run(args: argparse.Namespace) -> int:
    input_path = args.input
    if not input_path:
        input_path = _ask("请拖入或输入 DeepSeek 导出包路径：", "").strip()
    if not input_path:
        print("错误：未指定输入文件。", file=sys.stderr)
        return 2
    input_path = os.path.abspath(os.path.expanduser(input_path))

    output_path = args.output or _default_output(input_path)
    output_path = os.path.abspath(os.path.expanduser(output_path))

    _print_banner(input_path, output_path)

    print("正在解析文件..........")
    export = load(input_path)
    conversations = export.conversations
    print("找到 %d 个对话。" % len(conversations))
    for warning in export.warnings:
        print("⚠ %s" % warning)

    selected = _select(conversations, args)
    if selected is None:
        return 0
    if not selected:
        print("没有匹配的对话，未生成文件。")
        return 0

    print("\n正在导出.......")
    chats, warnings = build_export(selected, model=args.model)
    for warning in _dedupe(warnings):
        print("⚠ %s" % warning)
    if not chats:
        print("没有可导出的对话，未生成文件。")
        return 0

    problems = validate_chats(chats)
    if problems:
        print("\n生成的数据没有通过自检，未写出文件：", file=sys.stderr)
        for problem in problems[:20]:
            print(" - %s" % problem, file=sys.stderr)
        if len(problems) > 20:
            print(" …… 其余 %d 条问题略。" % (len(problems) - 20), file=sys.stderr)
        return 1

    for index, conversation in enumerate(selected, 1):
        print("[%d/%d] %s" % (index, len(selected), conversation_summary(conversation)))
    total_messages = sum(len(item["chat"]["history"]["messages"]) for item in chats)

    parent = os.path.dirname(output_path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    write_export(chats, output_path)

    print("\n导出完成。")
    print(
        "文件已保存到 %s（%d 个对话，%d 条消息）"
        % (_pretty_path(output_path), len(chats), total_messages)
    )
    return 0


# --------------------------------------------------------------------------- #
# 交互流程
# --------------------------------------------------------------------------- #


def _select(conversations: List[Conversation], args: argparse.Namespace) -> Optional[List[Conversation]]:
    """返回要导出的会话列表；``None`` 表示用户取消。"""

    if args.all:
        return list(conversations)

    range_from, range_to = args.date_from, args.date_to
    if range_from or range_to:
        return _select_by_range(conversations, range_from, range_to, args.yes)

    print("\n选择一个导出方案(1)：")
    print("1.导出全部")
    print("2.指定的时间段")

    choice = _ask("\n> ", "1").strip()
    if choice == "2":
        return _select_by_range(conversations, None, None, args.yes)
    if choice not in ("", "1"):
        print("未识别的选项「%s」，按「导出全部」处理。" % choice)
    return list(conversations)


def _select_by_range(
    conversations: List[Conversation],
    start: Optional[date],
    end: Optional[date],
    assume_yes: bool,
) -> Optional[List[Conversation]]:
    print("\n分析中......")
    earliest, latest = _date_bounds(conversations)
    if earliest is None:
        print("这些对话都没有可用的时间信息，无法按时间段筛选。")
        return None
    print("最早的记录日期：%s" % earliest.strftime("%Y%m%d"))
    print("最晚的记录日期：%s" % latest.strftime("%Y%m%d"))

    if start is None:
        start = _ask_date("请输入要导出的起始日期(%s)：" % earliest.strftime("%Y%m%d"), earliest)
    if end is None:
        end = _ask_date("请输入要导出的结束日期(%s)：" % latest.strftime("%Y%m%d"), latest)
    if start > end:
        print("起始日期晚于结束日期，已自动交换。")
        start, end = end, start

    matched = [c for c in conversations if _matches(c, start, end)]

    print("\n分析中.....")
    if not matched:
        print("%s ~ %s 之间没有匹配项。" % (start.strftime("%Y%m%d"), end.strftime("%Y%m%d")))
        return []
    print("找到 %d 个匹配项：" % len(matched))
    for index, conversation in enumerate(matched[:LIST_LIMIT], 1):
        print("%d.%s" % (index, conversation_summary(conversation)))
    if len(matched) > LIST_LIMIT:
        print("…… 其余 %d 个未列出，仍会全部导出。" % (len(matched) - LIST_LIMIT))

    if assume_yes:
        return matched
    answer = _ask("\n是否确认导出(Y/n)：", "y").strip().lower()
    if answer in ("n", "no"):
        print("已取消。")
        return None
    return matched


def _date_bounds(conversations: List[Conversation]) -> Tuple[Optional[date], Optional[date]]:
    starts = []
    ends = []
    for conversation in conversations:
        start, end = conversation_date_range(conversation)
        if start is not None:
            starts.append(start)
        if end is not None:
            ends.append(end)
    return (min(starts) if starts else None, max(ends) if ends else None)


def _matches(conversation: Conversation, start: date, end: date) -> bool:
    conv_start, conv_end = conversation_date_range(conversation)
    if conv_start is None or conv_end is None:
        return False
    return conv_start <= end and conv_end >= start


def _ask(prompt: str, default: str) -> str:
    """读一行输入；stdin 不可交互（EOF）时返回默认值。"""

    if not sys.stdin.isatty():
        return default
    print(prompt, end="", flush=True)
    try:
        return input() or default
    except EOFError:
        print()
        return default


def _ask_date(prompt: str, default: date) -> date:
    while True:
        raw = _ask(prompt, default.strftime("%Y%m%d")).strip()
        parsed = parse_date(raw)
        if parsed is not None:
            return parsed
        print("无法识别日期「%s」，请使用 20261129 / 2026-11-29 这类格式。" % raw)


def parse_date(text: str) -> Optional[date]:
    text = text.strip()
    if not text:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


# --------------------------------------------------------------------------- #
# 输出与参数
# --------------------------------------------------------------------------- #


def _print_banner(input_path: str, output_path: str) -> None:
    print("DeepSeek → OpenWebUI 聊天记录转换")
    print("Version : %s (Build %s)" % (__version__, __build__))
    print("By %s" % __author__)
    print("开发：DeepSeek Harness · 许可：Apache License 2.0")
    print("输入文件：%s" % _pretty_path(input_path))
    print("目标文件：%s" % _pretty_path(output_path))


def _default_output(input_path: str) -> str:
    stem, _ext = os.path.splitext(input_path)
    return stem + "_openwebui.json"


def _pretty_path(path: str) -> str:
    home = os.path.expanduser("~")
    if home and path.startswith(home + os.sep):
        return "~" + path[len(home):]
    return path


def _dedupe(items: List[str]) -> List[str]:
    seen = set()
    result = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _parse_args(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="tools.py",
        description="把 DeepSeek 网页版导出的聊天记录转换为 OpenWebUI 可导入的 JSON。",
        add_help=True,
    )
    parser.add_argument("paths", nargs="*", help="输入导出包与输出 JSON（也可用 -i / -o）")
    parser.add_argument("-i", "--input", help="DeepSeek 导出的 zip 或已解压目录")
    parser.add_argument("-o", "--output", help="输出的 OpenWebUI JSON 路径")
    parser.add_argument("-a", "--all", action="store_true", help="导出全部对话，跳过交互选择")
    parser.add_argument("--from", dest="date_from", help="起始日期，例如 20261101")
    parser.add_argument("--to", dest="date_to", help="结束日期，例如 20261130")
    parser.add_argument("-y", "--yes", action="store_true", help="不再询问确认")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="写入对话的模型名（默认 %s）" % DEFAULT_MODEL)
    version_text = "%(prog)s " + __version__ + " (Build " + __build__ + ")"
    parser.add_argument("-V", "--version", action="version", version=version_text)
    args = parser.parse_args(argv)

    paths = list(args.paths)
    if args.input is None and paths:
        args.input = paths.pop(0)
    if args.output is None and paths:
        args.output = paths.pop(0)
    if paths:
        parser.error("多余的参数：%s" % " ".join(paths))
    args.date_from = _parse_date_arg(parser, args.date_from, "--from")
    args.date_to = _parse_date_arg(parser, args.date_to, "--to")
    return args


def _parse_date_arg(parser: argparse.ArgumentParser, value: Optional[str], flag: str) -> Optional[date]:
    if not value:
        return None
    parsed = parse_date(value)
    if parsed is None:
        parser.error("%s 不是合法日期：%s" % (flag, value))
    return parsed
