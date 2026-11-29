import json
import os
import tempfile
import unittest

from ds2owui import deepseek
from ds2owui.openwebui import build_export, build_chat, conversation_summary, write_export

from . import SAMPLE_ZIP


def _load_chats():
    export = deepseek.load(SAMPLE_ZIP)
    chats, warnings = build_export(export.conversations)
    return chats, warnings


class ImportShapeTest(unittest.TestCase):
    def setUp(self):
        self.chats, self.warnings = _load_chats()

    def test_top_level_is_array_of_wrapped_chats(self):
        self.assertIsInstance(self.chats, list)
        self.assertEqual(len(self.chats), 2)
        for item in self.chats:
            for key in ("chat", "meta", "pinned", "created_at", "updated_at"):
                self.assertIn(key, item)
            self.assertIn("title", item["chat"])
            self.assertIn("models", item["chat"])
            self.assertIn("history", item["chat"])
            self.assertEqual(item["chat"]["models"], ["deepseek-chat"])

    def test_titles_and_pinned(self):
        titles = sorted(item["chat"]["title"] for item in self.chats)
        self.assertEqual(titles, sorted(["广州今日天气晴朗", "问候回应"]))
        self.assertTrue(all(item["pinned"] is False for item in self.chats))

    def test_history_tree_is_consistent(self):
        for item in self.chats:
            history = item["chat"]["history"]
            messages = history["messages"]
            self.assertTrue(messages)
            self.assertEqual(len(messages), len({m["id"] for m in messages.values()}))
            self.assertIn(history["currentId"], messages)

            for message in messages.values():
                self.assertIn(message["role"], ("user", "assistant"))
                self.assertIsInstance(message["content"], str)
                self.assertIsInstance(message["timestamp"], int)
                for child_id in message["childrenIds"]:
                    self.assertIn(child_id, messages)
                    self.assertEqual(messages[child_id]["parentId"], message["id"])
                parent_id = message["parentId"]
                if parent_id is not None:
                    self.assertIn(parent_id, messages)
                    self.assertIn(message["id"], messages[parent_id]["childrenIds"])

            roots = [m for m in messages.values() if m["parentId"] is None]
            self.assertEqual(len(roots), 1)
            self.assertEqual(roots[0]["role"], "user")

            leaf = messages[history["currentId"]]
            self.assertEqual(leaf["childrenIds"], [])

    def test_timestamps_are_ordered_and_inside_chat_range(self):
        for item in self.chats:
            messages = list(item["chat"]["history"]["messages"].values())
            stamps = [m["timestamp"] for m in messages]
            self.assertEqual(stamps, sorted(stamps))
            self.assertLessEqual(item["created_at"], item["updated_at"])
            self.assertLessEqual(item["created_at"], stamps[0])
            self.assertGreaterEqual(item["updated_at"], stamps[-1])


class ContentTest(unittest.TestCase):
    def setUp(self):
        self.chats, _ = _load_chats()
        self.by_title = {item["chat"]["title"]: item for item in self.chats}

    def _assistant_content(self, title):
        messages = list(self.by_title[title]["chat"]["history"]["messages"].values())
        return messages[-1]["content"]

    def test_user_content_is_plain_text(self):
        messages = list(self.by_title["问候回应"]["chat"]["history"]["messages"].values())
        self.assertEqual(messages[0]["content"], "你好")

    def test_thinking_becomes_details_block(self):
        content = self._assistant_content("问候回应")
        self.assertIn('<details type="reasoning" done="true">', content)
        self.assertIn("<summary>已深度思考</summary>", content)
        self.assertNotIn("THINK", content)

    def test_search_results_become_sources(self):
        messages = list(self.by_title["广州今日天气晴朗"]["chat"]["history"]["messages"].values())
        assistant = messages[-1]
        self.assertGreater(len(assistant["sources"]), 0)
        first = assistant["sources"][0]
        self.assertIn("source", first)
        self.assertIn("document", first)
        self.assertIn("metadata", first)
        self.assertTrue(first["metadata"][0]["url"].startswith("http"))
        urls = [s["metadata"][0]["url"] for s in assistant["sources"]]
        self.assertEqual(len(urls), len(set(urls)), "sources 不应重复")

    def test_assistant_messages_have_model_and_are_done(self):
        for item in self.chats:
            for message in item["chat"]["history"]["messages"].values():
                if message["role"] == "assistant":
                    self.assertEqual(message["model"], "deepseek-chat")
                self.assertTrue(message["done"])


class DateFilterTest(unittest.TestCase):
    def setUp(self):
        self.export = deepseek.load(SAMPLE_ZIP)

    def test_conversation_summary(self):
        titles = {conversation_summary(c) for c in self.export.conversations}
        self.assertEqual(titles, {"[20261129] 广州今日天气晴朗", "[20261129] 问候回应"})

    def test_empty_history_is_skipped(self):
        conversation = self.export.conversations[0]
        conversation.messages = []
        chat, warnings, _repairs = build_chat(conversation)
        self.assertIsNone(chat)
        self.assertTrue(warnings)


class WriteTest(unittest.TestCase):
    def test_write_export_keeps_chinese_readable(self):
        chats, _ = _load_chats()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "out.json")
            write_export(chats, path)
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
            self.assertIn("广州今日天气晴朗", text)
            self.assertTrue(text.endswith("\n"))
            self.assertEqual(len(json.loads(text)), 2)



def _conversation(messages):
    from ds2owui.deepseek import Conversation

    return Conversation(
        id="conv-test",
        title="测试会话",
        pinned=False,
        inserted_at=None,
        updated_at=None,
        messages=messages,
        current_message_id=messages[-1].id if messages else None,
    )


def _message(message_id, parent_id, role, fragments, status="FINISHED", timestamp=None):
    from datetime import datetime, timezone

    from ds2owui.deepseek import Fragment, Message

    return Message(
        id=message_id,
        parent_id=parent_id,
        role=role,
        status=status,
        inserted_at=datetime(2026, 11, 1, tzinfo=timezone.utc) if timestamp is None else timestamp,
        fragments=[Fragment(type=kind, raw={"type": kind, **payload}) for kind, payload in fragments],
    )


class FragmentRenderTest(unittest.TestCase):
    def _render(self, role, fragments, status="FINISHED"):
        chat, warnings, repairs = build_chat(_conversation([_message("1", None, role, fragments, status)]))
        message = list(chat["chat"]["history"]["messages"].values())[0]
        return message, warnings, repairs

    def test_file_fragment_lists_attachments(self):
        message, _, _ = self._render(
            "user",
            [
                (
                    "FILE",
                    {
                        "files": [
                            {"file_name": "a.png", "is_image": True, "width": 368, "height": 448, "file_size": 11482},
                            {"file_name": "notes.txt", "is_image": False, "file_size": 5872},
                        ]
                    },
                ),
                ("REQUEST", {"content": "看看这张图"}),
            ],
        )
        self.assertIn("**附件**", message["content"])
        self.assertIn("368×448", message["content"])
        self.assertIn("11.2 KB", message["content"])
        self.assertIn("notes.txt", message["content"])
        self.assertIn("看看这张图", message["content"])

    def test_content_risk_and_partial_read_are_quotes(self):
        message, _, _ = self._render(
            "assistant",
            [
                ("RESPONSE", {"content": "答案"}),
                ("CONTENT_RISK", {"content": "This response is AI-generated, for reference only.", "style": "WARNING"}),
                ("PARTIAL_FILE_READ", {"ratio": 93.5}),
            ],
        )
        content = message["content"]
        self.assertIn("> ⚠️ This response is AI-generated", content)
        self.assertIn("93.5%", content)

    def test_template_response_is_plain_text(self):
        message, warnings, _ = self._render(
            "assistant", [("TEMPLATE_RESPONSE", {"content": "这个问题我暂时无法回答。"})]
        )
        self.assertEqual(message["content"], "这个问题我暂时无法回答。")
        self.assertEqual(warnings, [])

    def test_read_link_and_image_search_become_sources(self):
        message, _, _ = self._render(
            "assistant",
            [
                ("TOOL_IMAGE_SEARCH", {"status": "FINISHED", "results": [{"title": "图片结果", "source_page_url": "https://a.example/1"}]}),
                ("READ_LINK", {"results": [{"title": "链接结果", "url": "https://b.example/2"}]}),
            ],
        )
        urls = [item["metadata"][0]["url"] for item in message["sources"]]
        self.assertEqual(urls, ["https://a.example/1", "https://b.example/2"])
        self.assertIn("图片搜索", message["content"])
        self.assertIn("读取链接", message["content"])

    def test_interrupted_status_is_noted_and_done(self):
        message, _, _ = self._render("assistant", [("RESPONSE", {"content": "说到一半"})], status="INCOMPLETE")
        self.assertTrue(message["done"])
        self.assertIn("DeepSeek 状态：INCOMPLETE", message["content"])

    def test_system_role_becomes_user(self):
        message, _, _ = self._render("system", [("REQUEST", {"content": "系统提示"})])
        self.assertEqual(message["role"], "user")

    def test_current_id_mid_chain_moves_to_leaf(self):
        messages = [
            _message("1", None, "user", [("REQUEST", {"content": "a"})]),
            _message("2", "1", "assistant", [("RESPONSE", {"content": "b"})]),
        ]
        conversation = _conversation(messages)
        conversation.current_message_id = "1"
        chat, _warnings, _repairs = build_chat(conversation)
        history = chat["chat"]["history"]
        leaf = history["messages"][history["currentId"]]
        self.assertEqual(leaf["childrenIds"], [])
        self.assertEqual(leaf["role"], "assistant")

    def test_unknown_fragment_warns(self):
        message, warnings, _ = self._render("assistant", [("MAGIC", {"foo": "bar"})])
        self.assertIn("未识别的片段类型：MAGIC", warnings)
        self.assertIn("MAGIC", message["content"])


class ParentRepairTest(unittest.TestCase):
    def test_multiple_roots_are_chained(self):
        messages = [
            _message("1", None, "user", [("REQUEST", {"content": "第一问"})]),
            _message("2", "1", "assistant", [("RESPONSE", {"content": "第一答"})]),
            _message("3", None, "user", [("REQUEST", {"content": "第二问"})]),
            _message("4", "3", "assistant", [("RESPONSE", {"content": "第二答"})]),
        ]
        chat, warnings, repairs = build_chat(_conversation(messages))
        self.assertEqual(repairs, 1)
        self.assertTrue(any("断开的父消息链接" in w for w in warnings) is False)
        history = chat["chat"]["history"]
        entries = list(history["messages"].values())
        roots = [item for item in entries if item["parentId"] is None]
        self.assertEqual(len(roots), 1)
        second = entries[2]
        self.assertEqual(second["parentId"], entries[1]["id"])
        self.assertEqual(history["currentId"], entries[-1]["id"])
        chain = []
        cursor = history["currentId"]
        while cursor:
            chain.append(entries.index([e for e in entries if e["id"] == cursor][0]))
            cursor = entries[chain[-1]]["parentId"]
        self.assertEqual(list(reversed(chain)), [0, 1, 2, 3])

    def test_repair_count_is_aggregated(self):
        messages = [
            _message("1", None, "user", [("REQUEST", {"content": "hi"})]),
            _message("2", None, "user", [("REQUEST", {"content": "hi again"})]),
        ]
        chats, warnings = build_export([_conversation(messages)])
        self.assertEqual(len(chats), 1)
        self.assertTrue(any("修复了 1 处断开的父消息链接" in w for w in warnings))


if __name__ == "__main__":
    unittest.main()
