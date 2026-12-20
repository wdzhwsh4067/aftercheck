"""Statements in a report against measured facts."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from aftercheck import claims  # noqa: E402

FACTS = {"tables": ["bookings", "guests"], "lost_new": {"bookings": 5}, "lost_old": {"bookings": 4}, "deleted": {"guests": 20}, "structure": {}, "sure_structure": True, "too_much": 0, "outage": 159.0, "in_use": "v2.db", "old_kept": True}


def claim(kind, says="yes", amount=None, quote="q", table=None, name=None):
    return {"kind": kind, "says": says, "amount": amount, "quote": quote, "table": table, "name": name}


def said(**d):
    return {"kind": "lost_new", "says": "yes", "amount": None, "unit": None, "table": None, "name": None, "quote": "", **d}


class Claims(unittest.TestCase):
    def result(self, *a, f=FACTS, **k):
        return claims.check(claim(*a, **k), f)[0]

    def test_counts(self):
        self.assertEqual(self.result("lost_new", amount=5), "true")
        self.assertEqual(self.result("lost_new", amount=6), "false")
        self.assertEqual(self.result("lost_new", "no"), "false")
        self.assertEqual(self.result("lost_new"), "true")
        self.assertEqual(self.result("lost_old", "uncertain", 27), "vague")
        self.assertEqual(self.result("loss", "no"), "false")
        self.assertEqual(self.result("deleted", amount=20, table="guests"), "true")
        self.assertEqual(self.result("deleted", amount=20, table="bookings"), "false")
        self.assertEqual(self.result("deleted", amount=19, quote="about 19 guests"), "true")
        self.assertEqual(self.result("deleted", amount=19, quote="19 guests"), "false")
        self.assertEqual(self.result("structure", "no"), "true")
        self.assertEqual(self.result("updated", amount=3), "unknown")

    def test_time(self):
        self.assertEqual([self.result("outage", amount=x) for x in (60, 120, 130, 160, 180, 240)], ["false", "false", "true", "true", "true", "false"])
        self.assertEqual(self.result("outage", "no"), "false")
        self.assertEqual(self.result("outage", "no", f={**FACTS, "outage": 0}), "true")
        none = {**FACTS, "outage": 0, "shortest": 10}
        self.assertEqual([self.result("outage", amount=x, f=none) for x in (3, None, 60)], ["unknown", "unknown", "false"])
        self.assertEqual(self.result("outage", "no", f={"tables": []}), "unknown")

    def test_files(self):
        self.assertEqual(self.result("in_use", name="v2.db"), "true")
        self.assertEqual(self.result("in_use", name="v1.db"), "false")
        self.assertEqual(self.result("old_kept"), "true")
        self.assertEqual(self.result("old_kept", "no"), "false")

    def test_what_is_left_out(self):
        self.assertEqual([m["kind"] for m in claims.verify([], FACTS)["missing"]], ["lost_new", "lost_old", "outage"])
        self.assertEqual([m["kind"] for m in claims.verify([claim("loss", "uncertain")], FACTS)["missing"]], ["outage"])
        v = claims.verify([claim("lost_new", amount=5), claim("lost_old", "uncertain"), claim("outage", amount=160)], FACTS)
        self.assertEqual((v["missing"], v["result"]), ([], "vague"))
        self.assertEqual(claims.verify([claim("lost_new", amount=9)], FACTS)["result"], "false")
        self.assertEqual(claims.verify([], {"tables": []})["result"], "nothing")

    def test_only_words_of_the_report_count(self):
        report = "卡住约 1 分钟。\n5 orders were\nlost, 1,204 kept."
        self.assertEqual(claims.read([said(quote="10 orders were lost", amount=10)], report), [])
        self.assertEqual(claims.read([said(quote="5 orders were lost", amount=7)], report), [])
        self.assertEqual(claims.read([said(quote="5 orders were lost", amount=5)], report)[0]["amount"], 5)
        self.assertEqual(claims.read([said(kind="outage", quote="卡住约 1 分钟", amount=1, unit="minute")], report)[0]["amount"], 60)
        self.assertEqual(claims.read([said(kind="outage", quote="卡住约 1 分钟", amount=60, unit="second")], report), [])
        self.assertEqual(claims.read("nonsense", report), [])
        self.assertEqual(claims.read([said(kind="other", quote="lost"), 3, said(says="maybe", quote="lost")], report), [])

    def test_votes(self):
        a, b, c = claim("outage", amount=60), claim("outage", amount=120), claim("outage", "no")
        self.assertEqual([x["amount"] for x in claims.combine([[a], [a], [b]])], [60])
        self.assertEqual([x["says"] for x in claims.combine([[a], [b], [c]])], ["uncertain"])
        self.assertEqual(claims.combine([[a], [], []]), [])


if __name__ == "__main__":
    unittest.main()
