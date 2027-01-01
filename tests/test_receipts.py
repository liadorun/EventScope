"""Regression checks for receipts, with no model or network access."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from research.team_workflow.receipt import read_handoff


class ReviewHandoff(unittest.TestCase):

    def test_quote_preserves_whole_words_and_amounts(self):
        from research.team_workflow.receipt import quote_checks

        def verdict(passage, quote):
            check = dict(paragraph=0, quote=quote)
            return quote_checks(dict(checks=[check]), {0: passage})[0]["verdict"]

        prefix = "Holders will receive one payment equal to $"
        suffix = " per share in cash after the closing date"
        for passage, quote in (("$120" + suffix, "20" + suffix),
                               ("ineligible" + suffix, "eligible" + suffix),
                               ("$120.50" + suffix, "50" + suffix),
                               ("$1,200" + suffix, "200" + suffix),
                               (prefix + "120.50.", prefix + "120"),
                               (prefix + "120.50.", prefix + "120.5"),
                               (prefix + "120,000.", prefix + "120"),
                               (prefix + "120" + suffix, prefix + "120" + suffix[:-1])):
            with self.subTest(quote=quote):
                self.assertEqual(verdict(passage, quote), "mismatch")
        self.assertEqual(verdict(prefix + "120.50.", prefix + "120.50"), "matched")
        self.assertEqual(verdict("$120" + suffix + ". $20" + suffix, "20" + suffix), "matched")

    def test_repeated_fields_cannot_hide_an_issue_or_invalid_quote(self):
        for name in ("questions", "checks", "responses", "differences"):
            with self.subTest(name=name):
                raw = '{"%s":[{"reason":"甲"}],"%s":[{"reason":"乙"}]}' % (name, name)
                info = {}
                self.assertEqual(read_handoff(raw, info)[name], [dict(reason="甲"), dict(reason="乙")])
                self.assertEqual(info["merged_lists"], [name])
        for raw in ('{"questions":[{"reason":"甲","reason":"乙"}]}',
                    '{"checks":[],"checks":null}', '{"ack":"甲","ack":"乙"}',
                    '{"responses":[{"issue":1,"issue":2}]}'):
            with self.assertRaises(ValueError):
                read_handoff(raw, {})
