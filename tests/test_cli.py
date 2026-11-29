import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from unittest import mock

from ds2owui import cli

from . import SAMPLE_ZIP


class ParseDateTest(unittest.TestCase):
    def test_supported_formats(self):
        expected = date(2026, 11, 29)
        for text in ("20261129", "2026-11-29", "2026/11/29", "2026.11.29"):
            self.assertEqual(cli.parse_date(text), expected, text)

    def test_rejects_bad_input(self):
        for text in ("", "abc", "2026-13-01", "1130"):
            self.assertIsNone(cli.parse_date(text), text)


class NonInteractiveTest(unittest.TestCase):
    def _run(self, argv):
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli.main(argv)
        return code, buffer.getvalue()

    def test_exports_everything_when_stdin_is_not_a_tty(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.json")
            code, output = self._run([SAMPLE_ZIP, out])
            self.assertEqual(code, 0)
            self.assertIn("找到 2 个对话", output)
            self.assertIn("导出完成", output)
            with open(out, encoding="utf-8") as handle:
                data = json.load(handle)
            self.assertEqual(len(data), 2)

    def test_all_flag_writes_expected_titles(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.json")
            code, _ = self._run(["-i", SAMPLE_ZIP, "-o", out, "--all", "--model", "deepseek-reasoner"])
            self.assertEqual(code, 0)
            with open(out, encoding="utf-8") as handle:
                data = json.load(handle)
            self.assertEqual({item["chat"]["models"][0] for item in data}, {"deepseek-reasoner"})

    def test_date_range_without_matches_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.json")
            code, output = self._run([SAMPLE_ZIP, "-o", out, "--from", "20260101", "--to", "20260102", "-y"])
            self.assertEqual(code, 0)
            self.assertFalse(os.path.exists(out))
            self.assertIn("没有匹配项", output)

    def test_date_range_with_matches_filters(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.json")
            code, _ = self._run([SAMPLE_ZIP, "-o", out, "--from", "20261129", "--to", "20261129", "-y"])
            self.assertEqual(code, 0)
            with open(out, encoding="utf-8") as handle:
                data = json.load(handle)
            self.assertEqual(len(data), 2)

    def test_invalid_date_argument_exits_with_usage_error(self):
        with redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                cli.main([SAMPLE_ZIP, "--from", "not-a-date"])
        self.assertEqual(raised.exception.code, 2)

    def test_missing_input_returns_error(self):
        buffer = io.StringIO()
        with redirect_stderr(buffer), redirect_stdout(io.StringIO()):
            code = cli.main(["/nope/missing.zip", "-o", "/tmp/x.json"])
        self.assertEqual(code, 1)
        self.assertIn("错误", buffer.getvalue())


class InteractiveTest(unittest.TestCase):
    def _run_with_answers(self, answers):
        """模拟 TTY 交互：逐行返回预设答案。"""

        iterator = iter(answers)
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        out = os.path.join(tmp, "out.json")

        def fake_input(prompt=""):
            return next(iterator)

        with mock.patch("sys.stdin.isatty", return_value=True), mock.patch(
            "builtins.input", side_effect=fake_input
        ):
            buffer = io.StringIO()
            with redirect_stdout(buffer):
                code = cli.main([SAMPLE_ZIP, "-o", out])
            return code, buffer.getvalue(), out

    def test_range_selection_and_confirmation(self):
        code, output, out = self._run_with_answers(["2", "20261129", "20261129", "y"])
        self.assertEqual(code, 0)
        self.assertIn("最早的记录日期：20261129", output)
        self.assertIn("找到 2 个匹配项", output)
        self.assertIn("是否确认导出", output)
        self.assertTrue(os.path.exists(out))
        with open(out, encoding="utf-8") as handle:
            self.assertEqual(len(json.load(handle)), 2)

    def test_declining_confirmation_writes_nothing(self):
        code, output, out = self._run_with_answers(["2", "20261129", "20261129", "n"])
        self.assertEqual(code, 0)
        self.assertIn("已取消", output)
        self.assertFalse(os.path.exists(out))

    def test_swapped_dates_are_corrected(self):
        code, output, out = self._run_with_answers(["2", "20261201", "20261101", "y"])
        self.assertEqual(code, 0)
        self.assertIn("已自动交换", output)
        self.assertTrue(os.path.exists(out))


if __name__ == "__main__":
    unittest.main()
