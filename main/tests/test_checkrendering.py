import gzip
import json
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import PropertyMock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from main import models


class CheckRenderingTests(SimpleTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.corpus = Path(directory.name) / "corpus.jsonl.gz"
        self.baseline = Path(directory.name) / "baseline.jsonl"
        self.stdout = StringIO()
        self.stderr = StringIO()

    def write_corpus(self, *rows):
        with gzip.open(self.corpus, "wt", encoding="utf-8") as file:
            for row in rows:
                file.write(json.dumps(row) + "\n")

    def check(self, **options):
        call_command(
            "checkrendering",
            str(self.corpus),
            str(self.baseline),
            stdout=self.stdout,
            stderr=self.stderr,
            **options,
        )

    def test_record_and_replay_all_fields_without_private_text(self):
        self.write_corpus(
            ["post", "**private text** — こんにちは\n\nNext paragraph"],
            ["page", None],
            ["comment", "private text"],
            ["byline", "[private text](/about/)"],
            ["footer", ""],
        )
        self.check(record=True)
        original = self.baseline.read_text()
        self.check(workers=2)
        self.assertEqual(self.stdout.getvalue().count("5 rows, 7 outputs"), 2)
        self.assertEqual(self.baseline.read_text(), original)
        self.assertNotIn("private text", original + self.stdout.getvalue())
        self.assertEqual(self.stderr.getvalue(), "")

    def test_reports_each_changed_property_and_its_row(self):
        self.write_corpus(["page", "OK"], ["byline", "one"], ["byline", "two"])
        self.check(record=True)
        with (
            patch.object(models.User, "blog_byline_as_text", "private change"),
            self.assertRaisesMessage(CommandError, "2 rendering differences"),
        ):
            self.check()
        self.assertEqual(
            self.stderr.getvalue().splitlines(),
            [
                "Row 2 byline.blog_byline_as_text changed.",
                "Row 3 byline.blog_byline_as_text changed.",
            ],
        )

    def test_preserves_existing_baseline(self):
        self.write_corpus(["page", "one"])
        self.check(record=True)
        original = self.baseline.read_bytes()
        self.write_corpus(["page", "two"])
        with self.assertRaises(CommandError):
            self.check(record=True)
        self.assertEqual(self.baseline.read_bytes(), original)

    def test_different_inputs_and_lengths_are_errors(self):
        row = ["comment", "a"]
        self.write_corpus(row, ["post", "b"])
        self.check(record=True)
        for rows in ([row], [row, ["post", "c"]], [row, ["post", "b"], row]):
            with (
                self.subTest(rows=rows),
                self.assertRaisesMessage(CommandError, "Baseline"),
            ):
                self.write_corpus(*rows)
                self.check()

    def test_render_error_does_not_log_private_text(self):
        self.write_corpus(["comment", "private text"], ["footer", "ok"])
        with (
            patch.object(
                models.Comment,
                "body_as_html",
                new_callable=PropertyMock,
                side_effect=ValueError("private text"),
            ),
            self.assertRaisesMessage(CommandError, "1 rendering error"),
        ):
            self.check(record=True)
        self.assertFalse(self.baseline.exists())
        self.assertIn(
            "Row 1 comment.body_as_html raised ValueError", self.stderr.getvalue()
        )
        self.assertNotIn(
            "private text", self.stderr.getvalue() + self.stdout.getvalue()
        )

    def test_corrupt_corpus_cannot_publish_a_partial_baseline(self):
        self.write_corpus(["page", "one"], ["page", "two"])
        self.corpus.write_bytes(self.corpus.read_bytes()[:-6])
        with self.assertRaises(CommandError):
            self.check(record=True)
        self.assertFalse(self.baseline.exists())

    def test_rejects_empty_or_invalid_input(self):
        for rows in ([], [["other", "abc"]], [["page", 42]], [["post"]]):
            self.write_corpus(*rows)
            with self.subTest(rows=rows), self.assertRaises(CommandError):
                self.check(record=True)
            self.assertFalse(self.baseline.exists())
