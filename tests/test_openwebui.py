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

    def test_assistant_messages_have_model_and_done(self):
        for item in self.chats:
            for message in item["chat"]["history"]["messages"].values():
                if message["role"] == "assistant":
                    self.assertEqual(message["model"], "deepseek-chat")
                self.assertIsInstance(message["done"], bool)


class DateFilterTest(unittest.TestCase):
    def setUp(self):
        self.export = deepseek.load(SAMPLE_ZIP)

    def test_conversation_summary(self):
        titles = {conversation_summary(c) for c in self.export.conversations}
        self.assertEqual(titles, {"[20261129] 广州今日天气晴朗", "[20261129] 问候回应"})

    def test_empty_history_is_skipped(self):
        conversation = self.export.conversations[0]
        conversation.messages = []
        chat, warnings = build_chat(conversation)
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


if __name__ == "__main__":
    unittest.main()
