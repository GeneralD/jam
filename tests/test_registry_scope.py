"""Tests for what the session note holds about authorization (D21): the scope given at spawn and the grants made later."""

from __future__ import annotations

import json
import unittest

import support  # noqa: F401  (puts src/ on sys.path)
from jam.registry import MAX_GRANTS, Grant, Record, grant_added, spawn_noted, spawned_marked
from test_registry import KEY, RegistryTestCase


class RecordTest(unittest.TestCase):
    def test_a_note_without_scope_fields_reads_as_no_scope_and_no_grants(self):
        record = Record.from_json({"spawned": True})
        self.assertEqual((record.scope, record.grants, record.allowed), (None, (), None))

    def test_the_scope_of_the_spawn_is_what_is_allowed(self):
        record = Record.from_json({"spawned": True, "scope": ["push"]})
        self.assertEqual((record.scope, record.allowed), (("push",), ("push",)))

    def test_an_empty_scope_is_not_the_absence_of_one(self):
        record = Record.from_json({"spawned": True, "scope": []})
        self.assertEqual((record.scope, record.allowed), ((), ()))

    def test_grants_widen_the_scope_in_vocabulary_order(self):
        record = Record.from_json(
            {"spawned": True, "scope": ["push"], "grants": [{"scope": ["merge"], "by": "bbbb2222", "at": 5}, {"scope": ["push", "pr"], "by": None, "at": 7}]}
        )
        self.assertEqual(record.allowed, ("push", "pr", "merge"))
        self.assertEqual(record.grants, (Grant(("merge",), "bbbb2222", 5), Grant(("push", "pr"), None, 7)))

    def test_grants_alone_make_a_scope_when_no_scope_was_given_at_spawn(self):
        record = Record.from_json({"spawned": True, "grants": [{"scope": ["pr"], "by": "bbbb2222", "at": 1}]})
        self.assertEqual((record.scope, record.allowed), (None, ("push", "pr")))

    def test_damaged_fields_read_as_absent_and_never_widen_anything(self):
        for raw in (
            {"scope": "push"},
            {"scope": ["push", "deploy"]},
            {"scope": [1]},
            {"scope": ["push", "push"]},
            {"scope": {"push": True}},
            {"scope": None},
        ):
            with self.subTest(raw=raw):
                self.assertEqual((Record.from_json(raw).scope, Record.from_json(raw).allowed), (None, None))

    def test_a_damaged_grant_is_dropped_and_the_others_stay(self):
        record = Record.from_json(
            {"grants": ["merge", {"scope": ["deploy"]}, {"scope": "merge"}, {"scope": []}, {"scope": ["merge"], "by": 5, "at": "late"}, {"scope": ["pr"], "by": "bbbb2222", "at": 3}]}
        )
        self.assertEqual(record.grants, (Grant(("merge",), None, None), Grant(("push", "pr"), "bbbb2222", 3)))

    def test_grants_that_are_not_a_list_read_as_none(self):
        self.assertEqual(Record.from_json({"grants": {"scope": ["merge"]}}).grants, ())

    def test_a_grant_by_an_id_that_is_not_safe_is_kept_without_its_author(self):
        record = Record.from_json({"grants": [{"scope": ["pr"], "by": "../x", "at": True}]})
        self.assertEqual(record.grants, (Grant(("push", "pr"), None, None),))


class WritersTest(unittest.TestCase):
    def test_a_spawn_notes_the_scope_and_keeps_every_other_key(self):
        self.assertEqual(spawn_noted(("push", "pr"))({"x": 1}), {"spawned": True, "x": 1, "scope": ["push", "pr"]})

    def test_an_empty_scope_is_written_as_an_empty_list(self):
        self.assertEqual(spawn_noted(())({}), {"spawned": True, "scope": []})

    def test_a_spawn_without_a_scope_notes_none(self):
        self.assertEqual(spawn_noted(None)({"x": 1}), {"spawned": True, "x": 1})

    def test_a_spawn_drops_the_scope_and_the_grants_an_earlier_session_left_under_the_same_id(self):
        old = {"spawned": True, "scope": ["push", "merge"], "grants": [{"scope": ["merge"], "by": None, "at": 1}], "x": 1}
        self.assertEqual(spawn_noted(None)(old), {"spawned": True, "x": 1})
        self.assertEqual(spawn_noted(("push",))(old), {"spawned": True, "x": 1, "scope": ["push"]})

    def test_grant_added_appends_and_keeps_the_rest(self):
        change = grant_added(("merge",), "bbbb2222", 9)
        once = change({"spawned": True, "scope": ["push"]})
        twice = grant_added(("pr",), None, 10)(once)
        self.assertEqual(twice["scope"], ["push"])
        self.assertEqual(twice["grants"], [{"scope": ["merge"], "by": "bbbb2222", "at": 9}, {"scope": ["pr"], "by": None, "at": 10}])

    def test_only_the_newest_grants_are_listed(self):
        raw = {}
        for number in range(MAX_GRANTS + 3):
            raw = grant_added(("merge",), None, number)(raw)
        self.assertEqual([entry["at"] for entry in raw["grants"]], list(range(3, MAX_GRANTS + 3)))

    def test_what_a_pushed_out_grant_allowed_is_folded_into_the_scope_and_never_lost(self):
        raw = grant_added(("merge",), None, 0)({"spawned": True, "scope": ["push"]})
        for number in range(1, MAX_GRANTS + 1):
            raw = grant_added(("push",), None, number)(raw)
        record = Record.from_json(raw)
        self.assertEqual(len(record.grants), MAX_GRANTS)
        self.assertEqual(record.scope, ("push", "merge"))
        self.assertEqual(record.allowed, ("push", "merge"))

    def test_nothing_is_folded_while_every_grant_still_fits(self):
        raw = grant_added(("merge",), None, 0)({"spawned": True})
        self.assertNotIn("scope", raw)


class StoredTest(RegistryTestCase):
    def test_the_scope_and_the_grants_survive_the_round_trip_through_the_file(self):
        self.registry.update(KEY, spawn_noted(("push",)))
        self.registry.update(KEY, grant_added(("merge",), "bbbb2222", 4))
        record = self.registry.record(KEY)
        self.assertEqual((record.spawned, record.scope, record.allowed), (True, ("push",), ("push", "merge")))
        self.assertEqual(json.loads(self.path_of().read_text(encoding="utf-8"))["grants"], [{"at": 4, "by": "bbbb2222", "scope": ["merge"]}])

    def test_a_later_spawn_mark_does_not_erase_a_grant(self):
        self.registry.update(KEY, grant_added(("pr",), None, 1))
        self.registry.update(KEY, spawned_marked)
        self.assertEqual(self.registry.record(KEY).allowed, ("push", "pr"))


if __name__ == "__main__":
    unittest.main()
