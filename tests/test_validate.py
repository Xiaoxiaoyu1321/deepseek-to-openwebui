import copy
import unittest

from ds2owui import deepseek
from ds2owui.openwebui import build_export
from ds2owui.validate import validate_chats

from . import SAMPLE_ZIP


def _built_chats():
    chats, _warnings = build_export(deepseek.load(SAMPLE_ZIP).conversations)
    return chats


class ValidateSampleTest(unittest.TestCase):
    def test_sample_export_is_valid(self):
        self.assertEqual(validate_chats(_built_chats()), [])

    def test_top_level_must_be_array(self):
        self.assertTrue(validate_chats({"chat": {}}))


class ValidateBrokenTest(unittest.TestCase):
    def setUp(self):
        self.chats = _built_chats()
        self.first = self.chats[0]["chat"]["history"]
        self.ids = list(self.first["messages"])

    def _expect(self, mutation, keyword):
        chats = copy.deepcopy(self.chats)
        mutation(chats[0]["chat"]["history"])
        problems = validate_chats(chats)
        self.assertTrue(any(keyword in p for p in problems), problems)

    def test_detects_missing_parent(self):
        def mutation(history):
            history["messages"][self.ids[1]]["parentId"] = "missing"

        self._expect(mutation, "parentId 不存在")

    def test_detects_two_roots(self):
        def mutation(history):
            history["messages"][self.ids[1]]["parentId"] = None

        self._expect(mutation, "只有 1 条根消息")

    def test_detects_bad_current_id(self):
        def mutation(history):
            history["currentId"] = "missing"

        self._expect(mutation, "currentId 不在")

    def test_detects_bad_role(self):
        def mutation(history):
            history["messages"][self.ids[0]]["role"] = "system"

        self._expect(mutation, "角色")

    def test_detects_broken_sources(self):
        def mutation(history):
            history["messages"][self.ids[1]]["sources"] = [{"document": "nope"}]

        self._expect(mutation, "source.document")


if __name__ == "__main__":
    unittest.main()
