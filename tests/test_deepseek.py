import json
import os
import tempfile
import unittest
import zipfile
from datetime import date, datetime, timezone

from ds2owui import deepseek
from ds2owui.deepseek import ExportError, conversation_date_range

from . import SAMPLE_ZIP


class LoadSampleTest(unittest.TestCase):
    def test_reads_sample_archive(self):
        export = deepseek.load(SAMPLE_ZIP)
        self.assertEqual(export.format_version, 3)
        self.assertEqual(len(export.conversations), 2)
        self.assertEqual(export.warnings, [])

        by_title = {c.title: c for c in export.conversations}
        self.assertIn("广州今日天气晴朗", by_title)
        self.assertIn("问候回应", by_title)

        weather = by_title["广州今日天气晴朗"]
        self.assertEqual(len(weather.messages), 2)
        self.assertEqual([m.role for m in weather.messages], ["user", "assistant"])
        self.assertEqual(weather.messages[0].fragments[0].type, "REQUEST")
        self.assertEqual(weather.messages[0].fragments[0].content, "今天的天气")

        assistant_types = [f.type for f in weather.messages[1].fragments]
        self.assertEqual(assistant_types[0], "THINK")
        self.assertIn("TOOL_SEARCH", assistant_types)
        self.assertIn("TOOL_OPEN", assistant_types)
        self.assertEqual(assistant_types[-1], "RESPONSE")

    def test_sample_is_sorted_by_start_time(self):
        export = deepseek.load(SAMPLE_ZIP)
        starts = [conversation_date_range(c)[0] for c in export.conversations]
        self.assertEqual(starts, sorted(starts))

    def test_reads_extracted_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(SAMPLE_ZIP) as archive:
                archive.extractall(tmp)
            export = deepseek.load(tmp)
            self.assertEqual(len(export.conversations), 2)

    def test_reads_archive_with_wrapping_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "wrapped.zip")
            with zipfile.ZipFile(SAMPLE_ZIP) as source, zipfile.ZipFile(target, "w") as dest:
                for name in source.namelist():
                    dest.writestr("deepseek_data/" + name, source.read(name))
            export = deepseek.load(target)
            self.assertEqual(len(export.conversations), 2)

    def test_missing_file_raises(self):
        with self.assertRaises(ExportError):
            deepseek.load("/definitely/not/here.zip")

    def test_empty_archive_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "empty.zip")
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("manifest.json", json.dumps({"export_format_version": 3}))
            with self.assertRaises(ExportError):
                deepseek.load(path)


class TitleTest(unittest.TestCase):
    def test_collapses_newlines_and_spaces(self):
        self.assertEqual(deepseek.clean_title("第一行\n第二行   多了空格"), "第一行 第二行 多了空格")

    def test_strips_control_characters(self):
        self.assertEqual(deepseek.clean_title("abc\x00\x1fdef"), "abc def")

    def test_truncates_long_titles(self):
        title = deepseek.clean_title("长" * 200)
        self.assertEqual(len(title), 120)
        self.assertTrue(title.endswith("…"))


class TimestampTest(unittest.TestCase):
    def test_iso_with_z(self):
        parsed = deepseek.parse_timestamp("2026-11-29T04:19:08.087Z")
        self.assertEqual(parsed, datetime(2026, 11, 29, 4, 19, 8, 87000, tzinfo=timezone.utc))

    def test_iso_with_offset(self):
        parsed = deepseek.parse_timestamp("2026-11-29T12:19:08+08:00")
        self.assertEqual(parsed, datetime(2026, 11, 29, 4, 19, 8, tzinfo=timezone.utc))

    def test_epoch_seconds(self):
        parsed = deepseek.parse_timestamp(1795925948)
        self.assertEqual(parsed.year, 2026)

    def test_invalid_values(self):
        for value in (None, "", "not a date", "2026-13-45T00:00:00Z", True):
            self.assertIsNone(deepseek.parse_timestamp(value), value)


class FormatVersionTest(unittest.TestCase):
    def test_unknown_version_warns_but_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            with zipfile.ZipFile(SAMPLE_ZIP) as source, zipfile.ZipFile(
                os.path.join(tmp, "v99.zip"), "w"
            ) as dest:
                for name in source.namelist():
                    data = source.read(name)
                    if name == "manifest.json":
                        data = json.dumps({"export_format_version": 99}).encode()
                    dest.writestr(name, data)
            export = deepseek.load(os.path.join(tmp, "v99.zip"))
            self.assertTrue(any("99" in w for w in export.warnings))


class ConversationTest(unittest.TestCase):
    def test_date_range_matches_message_date(self):
        export = deepseek.load(SAMPLE_ZIP)
        for conversation in export.conversations:
            start, end = conversation_date_range(conversation)
            self.assertEqual(start, date(2026, 11, 29))
            self.assertEqual(end, date(2026, 11, 29))

    def test_local_copy_is_not_modified(self):
        """load 不应改写 samples 里的原始包。"""

        before = os.path.getsize(SAMPLE_ZIP)
        deepseek.load(SAMPLE_ZIP)
        self.assertEqual(os.path.getsize(SAMPLE_ZIP), before)


if __name__ == "__main__":
    unittest.main()
