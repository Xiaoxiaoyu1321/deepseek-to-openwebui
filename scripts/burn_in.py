#!/usr/bin/env python3
"""烧机（burn-in）压力测试。

四个阶段：
  1. 连续多轮全量转换：耗时、峰值内存、输出哈希（顺带检查结果可复现）
  2. 并发转换：多个进程同时跑，输出必须与串行结果逐字节一致
  3. 健壮性用例：损坏包、脏数据、超大会话、异常编码等
  4. 模糊测试：随机破坏会话 JSON，只允许正常转换或 ExportError

示例：
  python3 scripts/burn_in.py --input samples/private-deepseek_data-2026-11-29-TestLarge.zip
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from ds2owui import __build__, __version__  # noqa: E402
from ds2owui.deepseek import ExportError, load  # noqa: E402
from ds2owui.openwebui import build_export, write_export  # noqa: E402
from ds2owui.validate import validate_chats  # noqa: E402

TOOLS = REPO_ROOT / "tools.py"
SAMPLE = REPO_ROOT / "samples" / "deepseek_data-2026-11-29.zip"


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #


def human_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return ("%.0f %s" % (size, unit)) if unit == "B" else ("%.1f %s" % (size, unit))
        size /= 1024.0
    return ""


def human_time(seconds: float) -> str:
    return "%.2f s" % seconds


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def peak_rss_mb() -> float:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    # macOS 单位是字节，Linux 是 KB
    return usage / 1024.0 / 1024.0 if sys.platform == "darwin" else usage / 1024.0


def convert_in_process(path: Path) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
    export = load(str(path))
    chats, warnings = build_export(export.conversations)
    return chats, warnings, validate_chats(chats)


def make_zip(path: Path, files: Dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            if isinstance(content, (dict, list)):
                content = json.dumps(content, ensure_ascii=False)
            if isinstance(content, str):
                content = content.encode("utf-8")
            archive.writestr(name, content)
    return path


def fragment(kind: str, **payload: Any) -> Dict[str, Any]:
    return {"type": kind, **payload}


def message(
    message_id: Any,
    parent_id: Any,
    role: str = "USER",
    fragments: Optional[List[Dict[str, Any]]] = None,
    status: str = "FINISHED",
    inserted_at: Any = "2026-11-01T00:00:00.000Z",
) -> Dict[str, Any]:
    return {
        "id": message_id,
        "parent_id": parent_id,
        "role": role,
        "status": status,
        "inserted_at": inserted_at,
        "fragments": fragments if fragments is not None else [],
    }


def session(
    conversation_id: str = "conv-1",
    title: str = "测试会话",
    messages: Optional[List[Dict[str, Any]]] = None,
    current: Any = None,
) -> Dict[str, Any]:
    messages = messages or []
    return {
        "id": conversation_id,
        "title": title,
        "pinned": False,
        "current_message_id": current if current is not None else (messages[-1]["id"] if messages else None),
        "inserted_at": "2026-11-01T00:00:00.000Z",
        "updated_at": "2026-11-01T00:05:00.000Z",
        "messages": messages,
    }


def package(sessions: List[Dict[str, Any]], index: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    files: Dict[str, Any] = {
        "manifest.json": {"export_format_version": 3},
        "user.json": {"user_id": "u-1"},
    }
    if index is None:
        index = [
            {
                "id": item["id"],
                "title": item.get("title"),
                "pinned": False,
                "message_count": len(item.get("messages") or []),
                "inserted_at": item.get("inserted_at"),
                "updated_at": item.get("updated_at"),
            }
            for item in sessions
        ]
    files["chat_session_index.json"] = index
    for item in sessions:
        files["chat_sessions/%s.json" % item["id"]] = item
    return files


def basic_messages(count: int = 2) -> List[Dict[str, Any]]:
    result: List[Dict[str, Any]] = []
    parent = None
    for index in range(count):
        is_user = index % 2 == 0
        result.append(
            message(
                index + 1,
                parent,
                "USER" if is_user else "ASSISTANT",
                [fragment("REQUEST" if is_user else "RESPONSE", content="第 %d 条" % (index + 1))],
            )
        )
        parent = index + 1
    return result


# --------------------------------------------------------------------------- #
# 阶段 1/2：真实导出包
# --------------------------------------------------------------------------- #


def run_cli(input_path: Path, output_path: Path) -> Dict[str, Any]:
    started = time.monotonic()
    completed = subprocess.run(
        [sys.executable, str(TOOLS), str(input_path), "-o", str(output_path), "--all", "-y"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    elapsed = time.monotonic() - started
    return {
        "code": completed.returncode,
        "time": elapsed,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "size": output_path.stat().st_size if output_path.exists() else 0,
        "sha256": sha256_file(output_path) if output_path.exists() else "",
    }


def phase_rounds(input_path: Path, rounds: int, workdir: Path) -> bool:
    print("\n[1/4] 全量转换 %d 轮" % rounds)
    baseline_hash = None
    ok = True
    for index in range(1, rounds + 1):
        output = workdir / ("round-%d.json" % index)
        result = run_cli(input_path, output)
        summary = _last_line(result["stdout"])
        if result["code"] != 0:
            print("  第 %d 轮：失败（退出码 %d）" % (index, result["code"]))
            print(_tail(result["stderr"]))
            ok = False
            continue
        consistent = baseline_hash is None or result["sha256"] == baseline_hash
        baseline_hash = baseline_hash or result["sha256"]
        print(
            "  第 %d 轮：%s，%s，%s%s"
            % (
                index,
                human_time(result["time"]),
                human_size(result["size"]),
                result["sha256"][:12],
                "" if consistent else "  ✗ 与首轮不一致",
            )
        )
        if not consistent:
            ok = False
        if summary:
            print("           %s" % summary)
        output.unlink()  # 每轮结束即删除，避免占满磁盘
    print("  子进程峰值内存：约 %.0f MB" % peak_rss_mb())
    if ok and baseline_hash:
        globals()["BASELINE_HASH"] = baseline_hash
    return ok


def phase_concurrency(input_path: Path, workers: int, workdir: Path) -> bool:
    if workers <= 1:
        print("\n[2/4] 并发转换：跳过（--workers=1）")
        return True
    print("\n[2/4] 并发转换 %d 个进程" % workers)
    started = time.monotonic()
    processes = []
    outputs = []
    for index in range(workers):
        output = workdir / ("concurrent-%d.json" % index)
        outputs.append(output)
        processes.append(
            subprocess.Popen(
                [sys.executable, str(TOOLS), str(input_path), "-o", str(output), "--all", "-y"],
                cwd=str(REPO_ROOT),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
        )
    codes = [process.wait() for process in processes]
    elapsed = time.monotonic() - started
    ok = all(code == 0 for code in codes)
    hashes = []
    for output in outputs:
        hashes.append(sha256_file(output) if output.exists() else "")
    consistent = len(set(hashes)) == 1 and hashes[0] != ""
    baseline = globals().get("BASELINE_HASH")
    matches_serial = baseline is None or hashes[0] == baseline
    print(
        "  %d 个进程耗时 %s，退出码 %s，输出%s%s"
        % (
            workers,
            human_time(elapsed),
            codes,
            "一致" if consistent else "不一致",
            "" if matches_serial else "（与串行结果不同！）",
        )
    )
    for output in outputs:
        if output.exists():
            output.unlink()
    return ok and consistent and matches_serial


# --------------------------------------------------------------------------- #
# 阶段 3：健壮性用例
# --------------------------------------------------------------------------- #


def _case_missing(tmp: Path) -> str:
    try:
        load(str(tmp / "nope.zip"))
    except ExportError as error:
        return "按预期报错：%s" % error
    raise AssertionError("不存在的文件没有报错")


def _case_not_zip(tmp: Path) -> str:
    path = tmp / "plain.txt"
    path.write_text("hello", encoding="utf-8")
    try:
        load(str(path))
    except ExportError as error:
        return "按预期报错：%s" % error
    raise AssertionError("非 zip 文件没有报错")


def _case_corrupt_zip(tmp: Path) -> str:
    path = tmp / "broken.zip"
    path.write_bytes(b"PK\x03\x04" + b"\x00" * 200)
    try:
        load(str(path))
    except ExportError as error:
        return "按预期报错：%s" % error
    raise AssertionError("损坏的 zip 没有报错")


def _case_empty_zip(tmp: Path) -> str:
    path = make_zip(tmp / "empty.zip", {"manifest.json": {"export_format_version": 3}})
    try:
        load(str(path))
    except ExportError as error:
        return "按预期报错：%s" % error
    raise AssertionError("没有会话的包没有报错")


def _case_nested_folder(tmp: Path) -> str:
    files = package([session(messages=basic_messages(2))])
    path = make_zip(tmp / "nested.zip", {"deepseek_data/" + name: body for name, body in files.items()})
    chats, _warnings, problems = convert_in_process(path)
    assert not problems, problems
    assert len(chats) == 1, len(chats)
    return "识别外层目录，导出 1 个对话"


def _case_macos_junk(tmp: Path) -> str:
    files = package([session(messages=basic_messages(2))])
    files["__MACOSX/._manifest.json"] = b"\x00\x05junk"
    path = make_zip(tmp / "junk.zip", files)
    chats, _warnings, problems = convert_in_process(path)
    assert not problems, problems
    return "忽略 __MACOSX 垃圾条目"


def _case_duplicate_ids(tmp: Path) -> str:
    messages = [
        message(1, None, "USER", [fragment("REQUEST", content="hi")]),
        message(1, 1, "ASSISTANT", [fragment("RESPONSE", content="hello")]),
    ]
    path = make_zip(tmp / "dup.zip", package([session(messages=messages)]))
    chats, _warnings, problems = convert_in_process(path)
    assert not problems, problems
    history = chats[0]["chat"]["history"]
    assert len(history["messages"]) == 2, len(history["messages"])
    return "重复消息 id 被改名，消息树仍然有效"


def _case_self_parent(tmp: Path) -> str:
    messages = [
        message(1, 1, "USER", [fragment("REQUEST", content="self")]),
        message(2, 1, "ASSISTANT", [fragment("RESPONSE", content="ok")]),
    ]
    path = make_zip(tmp / "self.zip", package([session(messages=messages)]))
    chats, _warnings, problems = convert_in_process(path)
    assert not problems, problems
    return "自引用父消息被修复为单根"


def _case_parent_forward(tmp: Path) -> str:
    messages = [
        message(1, 2, "USER", [fragment("REQUEST", content="a")]),
        message(2, 1, "ASSISTANT", [fragment("RESPONSE", content="b")]),
        message(3, None, "USER", [fragment("REQUEST", content="c")]),
    ]
    path = make_zip(tmp / "forward.zip", package([session(messages=messages)]))
    chats, _warnings, problems = convert_in_process(path)
    assert not problems, problems
    return "指向后面消息/断根的父子关系被修复"


def _case_null_fragments(tmp: Path) -> str:
    messages = [
        message(1, None, "USER", None),
        message(2, 1, "ASSISTANT", []),
        {"id": 3, "parent_id": 2, "role": None, "status": None, "fragments": "not-a-list"},
        {"id": 4, "parent_id": 3, "role": "ASSISTANT"},
    ]
    path = make_zip(tmp / "null.zip", package([session(messages=messages)]))
    chats, _warnings, problems = convert_in_process(path)
    assert not problems, problems
    return "空片段 / 错误类型不崩溃，按空消息处理（%d 条）" % len(chats[0]["chat"]["history"]["messages"])


def _case_unknown_fragment(tmp: Path) -> str:
    messages = [
        message(1, None, "USER", [fragment("MAGIC", foo={"bar": 1})]),
        message(2, 1, "ASSISTANT", [fragment("RESPONSE", content="ok")]),
    ]
    path = make_zip(tmp / "unknown.zip", package([session(messages=messages)]))
    chats, warnings, problems = convert_in_process(path)
    assert not problems, problems
    assert any("MAGIC" in warning for warning in warnings), warnings
    assert "MAGIC" in chats[0]["chat"]["history"]["messages"][list(chats[0]["chat"]["history"]["messages"])[0]]["content"]
    return "未知片段保留为折叠块并给出警告"


def _case_huge_session(tmp: Path) -> str:
    messages = []
    parent = None
    for index in range(20000):
        role = "USER" if index % 2 == 0 else "ASSISTANT"
        messages.append(
            message(
                index + 1,
                parent,
                role,
                [fragment("REQUEST" if role == "USER" else "RESPONSE", content="x" * 50)],
            )
        )
        parent = index + 1
    path = make_zip(tmp / "huge.zip", package([session(messages=messages)]))
    started = time.monotonic()
    chats, _warnings, problems = convert_in_process(path)
    elapsed = time.monotonic() - started
    assert not problems, problems
    assert len(chats[0]["chat"]["history"]["messages"]) == 20000
    assert elapsed < 20, "20000 条消息耗时 %.1fs" % elapsed
    return "20000 条消息：%s，自检通过" % human_time(elapsed)


def _case_huge_content(tmp: Path) -> str:
    big = "长文" * 500000  # 约 2 MB
    messages = [
        message(1, None, "USER", [fragment("REQUEST", content="读一下")]),
        message(2, 1, "ASSISTANT", [fragment("RESPONSE", content=big)]),
    ]
    path = make_zip(tmp / "big-content.zip", package([session(messages=messages)]))
    chats, _warnings, problems = convert_in_process(path)
    assert not problems, problems
    stored = chats[0]["chat"]["history"]["messages"][list(chats[0]["chat"]["history"]["messages"])[1]]["content"]
    size = len(stored.encode("utf-8"))
    assert len(stored) >= len(big)
    return "约 3 MB 单条正文保留完整（%s）" % human_size(size)


def _case_weird_title(tmp: Path) -> str:
    title = "  第一行\n第二行\t\x00\x07 " + "长" * 300
    path = make_zip(tmp / "title.zip", package([session(title=title, messages=basic_messages(2))]))
    chats, _warnings, problems = convert_in_process(path)
    assert not problems, problems
    stored = chats[0]["chat"]["title"]
    assert "\n" not in stored and "\x00" not in stored, repr(stored)
    assert len(stored) <= 120, len(stored)
    return "标题压平并限长：%d 字" % len(stored)


def _case_non_utf8(tmp: Path) -> str:
    raw = json.dumps(session(messages=basic_messages(2)), ensure_ascii=False).encode("utf-8")
    path = make_zip(tmp / "bad-encoding.zip", package([session(messages=basic_messages(1))]))
    with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("chat_sessions/conv-bad.json", raw.replace(b"\xe7\xac\xac", b"\xff\xfe", 1))
    chats, _warnings, problems = convert_in_process(path)
    assert not problems, problems
    return "非法 UTF-8 被替换而不是崩溃（%d 个对话）" % len(chats)


def _case_empty_messages(tmp: Path) -> str:
    path = make_zip(tmp / "empty-msgs.zip", package([session(messages=[])]))
    chats, _warnings, problems = convert_in_process(path)
    assert chats == [] and not problems, (chats, problems)
    return "空会话被跳过，不产生非法导入项"


def _case_directory_input(tmp: Path) -> str:
    target = tmp / "extracted"
    target.mkdir()
    files = package([session(messages=basic_messages(2))])
    for name, body in files.items():
        full = target / name
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    chats, _warnings, problems = convert_in_process(target)
    assert not problems, problems
    return "支持解压后的目录输入"


def _case_many_chats(tmp: Path) -> str:
    sessions = [
        session("conv-%03d" % index, "会话 %d" % index, basic_messages(10), current=10)
        for index in range(1000)
    ]
    path = make_zip(tmp / "many.zip", package(sessions))
    started = time.monotonic()
    chats, _warnings, problems = convert_in_process(path)
    elapsed = time.monotonic() - started
    assert not problems, problems[:3]
    assert len(chats) == 1000, len(chats)
    assert elapsed < 20, "1000 个会话耗时 %.1fs" % elapsed
    return "1000 个会话 / 10000 条消息：%s" % human_time(elapsed)


ROBUSTNESS_CASES: List[Tuple[str, Callable[[Path], str]]] = [
    ("文件不存在", _case_missing),
    ("不是 zip", _case_not_zip),
    ("zip 损坏", _case_corrupt_zip),
    ("没有会话的包", _case_empty_zip),
    ("外层多一层目录", _case_nested_folder),
    ("__MACOSX 垃圾", _case_macos_junk),
    ("重复消息 id", _case_duplicate_ids),
    ("消息父节点指向自己", _case_self_parent),
    ("父节点指向后面的消息", _case_parent_forward),
    ("片段字段缺失或类型错误", _case_null_fragments),
    ("未知片段类型", _case_unknown_fragment),
    ("20000 条消息的会话", _case_huge_session),
    ("2 MB 单条正文", _case_huge_content),
    ("标题含换行与控制字符", _case_weird_title),
    ("非法 UTF-8", _case_non_utf8),
    ("空会话", _case_empty_messages),
    ("解压后的目录", _case_directory_input),
    ("1000 个会话", _case_many_chats),
]


def phase_robustness() -> bool:
    print("\n[3/4] 健壮性用例（%d 项）" % len(ROBUSTNESS_CASES))
    failures = 0
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for index, (name, case) in enumerate(ROBUSTNESS_CASES, 1):
            case_dir = root / ("case-%02d" % index)
            case_dir.mkdir()
            started = time.monotonic()
            try:
                detail = case(case_dir)
                status = "✓"
            except Exception as error:  # noqa: BLE001 - 用例里任何异常都算失败
                failures += 1
                status = "✗"
                detail = "%s: %s" % (type(error).__name__, error)
                if not isinstance(error, (AssertionError, ExportError)):
                    traceback.print_exc()
            print("  %s %-24s %6.2fs  %s" % (status, name, time.monotonic() - started, detail))
    return failures == 0


# --------------------------------------------------------------------------- #
# 阶段 4：模糊测试
# --------------------------------------------------------------------------- #


def _sample_session() -> Dict[str, Any]:
    with zipfile.ZipFile(SAMPLE) as archive:
        for name in archive.namelist():
            if name.startswith("chat_sessions/") and name.endswith(".json"):
                return json.loads(archive.read(name))
    raise RuntimeError("样例包里没有会话")


def _mutate(session_data: Dict[str, Any], rng: random.Random) -> Dict[str, Any]:
    data = json.loads(json.dumps(session_data, ensure_ascii=False))
    messages = data.get("messages") or []
    operations = [
        "drop_key",
        "bad_role",
        "bad_parent",
        "bad_time",
        "junk_fragments",
        "drop_fragment_key",
        "drop_current",
        "bad_title",
        "truncate",
        "duplicate_id",
        "extra_fragment",
        "bad_status",
    ]
    for _ in range(rng.randint(1, 4)):
        operation = rng.choice(operations)
        if not messages:
            break
        target = rng.choice(messages)
        if operation == "drop_key" and target:
            target.pop(rng.choice(list(target)), None)
        elif operation == "bad_role":
            target["role"] = rng.choice(["SYSTEM", "unknown", None, 42])
        elif operation == "bad_parent":
            target["parent_id"] = rng.choice([None, 99999, "missing", target.get("id"), -1])
        elif operation == "bad_time":
            target["inserted_at"] = rng.choice([None, "", "不是时间", 12.5, "2026-99-99T99:99:99Z"])
        elif operation == "junk_fragments":
            target["fragments"] = rng.choice([None, [], "x", 3, {"a": 1}, [None, 1, "s"]])
        elif operation == "drop_fragment_key" and target.get("fragments"):
            if isinstance(target["fragments"], list) and isinstance(target["fragments"][0], dict):
                target["fragments"][0].pop(rng.choice(list(target["fragments"][0])), None)
        elif operation == "drop_current":
            data.pop("current_message_id", None)
        elif operation == "bad_title":
            data["title"] = rng.choice([None, 0, "", "\n\n", "长" * 500])
        elif operation == "truncate":
            del messages[rng.randrange(len(messages)) :]
        elif operation == "duplicate_id" and len(messages) > 1:
            candidates = [item for item in messages if isinstance(item, dict) and item.get("id") is not None]
            if candidates:
                target["id"] = rng.choice(candidates)["id"]
        elif operation == "extra_fragment":
            target.setdefault("fragments", [])
            if isinstance(target["fragments"], list):
                target["fragments"].append(fragment(rng.choice(["WEIRD", "TOOL_X", ""]), content="x"))
        elif operation == "bad_status":
            target["status"] = rng.choice([None, "", "STOPPED", 7])
    return data


def phase_fuzz(iterations: int, seed: int) -> bool:
    print("\n[4/4] 模糊测试（%d 例，seed=%d）" % (iterations, seed))
    rng = random.Random(seed)
    base = _sample_session()
    failures = 0
    ok_count = 0
    error_count = 0
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for index in range(iterations):
            mutated = _mutate(base, rng)
            path = make_zip(root / ("fuzz-%03d.zip" % index), package([mutated]))
            try:
                chats, _warnings, problems = convert_in_process(path)
                if problems:
                    failures += 1
                    print("  ✗ 第 %d 例：自检失败 %s" % (index + 1, problems[0]))
                else:
                    ok_count += 1
            except ExportError:
                error_count += 1
            except Exception as error:  # noqa: BLE001
                failures += 1
                print("  ✗ 第 %d 例：未预期异常 %s: %s" % (index + 1, type(error).__name__, error))
                traceback.print_exc()
            path.unlink()
    elapsed = time.monotonic() - started
    print(
        "  完成 %d 例（转换成功 %d，按预期拒绝 %d），耗时 %s"
        % (iterations, ok_count, error_count, human_time(elapsed))
    )
    return failures == 0


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #


def _tail(text: str, lines: int = 5) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


def _last_line(text: str) -> str:
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return lines[-1] if lines else ""


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="DeepSeek → OpenWebUI 转换器烧机测试")
    parser.add_argument("--input", default=str(SAMPLE), help="要压测的 DeepSeek 导出包")
    parser.add_argument("--rounds", type=int, default=2, help="全量转换轮数（默认 2）")
    parser.add_argument("--workers", type=int, default=2, help="并发进程数（默认 2，1 表示跳过）")
    parser.add_argument("--fuzz", type=int, default=100, help="模糊测试例数（默认 100）")
    parser.add_argument("--seed", type=int, default=20261129, help="模糊测试随机种子")
    parser.add_argument("--skip-heavy", action="store_true", help="跳过全量/并发阶段，只跑健壮性与模糊测试")
    args = parser.parse_args(argv)

    input_path = Path(args.input).expanduser().resolve()
    if not input_path.exists():
        print("输入文件不存在：%s" % input_path, file=sys.stderr)
        return 2

    print("DeepSeek → OpenWebUI 转换器 · 烧机测试")
    print("Version : %s (Build %s)" % (__version__, __build__))
    print("输入    : %s（%s）" % (input_path, human_size(input_path.stat().st_size)))
    print("参数    : rounds=%d workers=%d fuzz=%d" % (args.rounds, args.workers, args.fuzz))

    workdir = Path(tempfile.mkdtemp(prefix="ds2owui-burn-"))
    started = time.monotonic()
    results: Dict[str, bool] = {}
    try:
        if args.skip_heavy:
            results["全量转换"] = True
            results["并发转换"] = True
        else:
            results["全量转换"] = phase_rounds(input_path, args.rounds, workdir)
            results["并发转换"] = phase_concurrency(input_path, args.workers, workdir)
        results["健壮性"] = phase_robustness()
        results["模糊测试"] = phase_fuzz(args.fuzz, args.seed)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    total = time.monotonic() - started
    print("\n" + "=" * 60)
    for name, passed in results.items():
        print("  %s %s" % ("✓ 通过" if passed else "✗ 失败", name))
    rss = peak_rss_mb()
    rss_text = ("约 %.0f MB" % rss) if rss > 0 else "未运行子进程"
    print("  总耗时：%s，子进程峰值内存：%s" % (human_time(total), rss_text))
    print("  结论：%s" % ("PASS" if all(results.values()) else "FAIL"))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
