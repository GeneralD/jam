"""Tests for the scope a spawn carries and for `grant` in the service (D21)."""

from __future__ import annotations

import unittest

import support  # noqa: F401  (puts src/ on sys.path)
from jam.errors import InvalidRequest, RegistryError
from jam.registry import Grant, Record, Registry, spawn_noted
from jam.scope import header
from jam.service import Granted, Jam
from jam.session import Identity
from test_service import SPAWNED, FakeHarness, ServiceTestCase, StubRegistry, foreground, session

WORKER = "cccc3333"  # the id the fake harness gives every spawn
OWNER = Identity("ffff0000-0000-4000-8000-00000000000f", None)
NOW = 1_800_000_000


def jam_over(registry, *sessions, clock=lambda: NOW):
    return Jam(FakeHarness(sessions=sessions), registry, clock=clock)


def noted(registry, key, scope=None, spawned=True):
    """Put a note in the registry as a spawn leaves it."""
    registry.update(key, spawn_noted(scope) if spawned else (lambda raw: raw))


def caller_of(key):
    return Identity(key + "-full", key)


class SpawnScopeTest(ServiceTestCase):
    def test_a_spawn_without_a_scope_sends_the_brief_as_it_is_and_notes_no_scope(self):
        harness, registry = FakeHarness(), Registry(self.data)
        Jam(harness, registry).spawn("/work/x", "do it")
        self.assertEqual(harness.spawn_calls[0][1], "do it")
        self.assertEqual(registry.record(WORKER), Record(spawned=True))

    def test_a_scope_goes_first_in_the_opening_prompt_in_jams_own_words(self):
        harness, registry = FakeHarness(), Registry(self.data)
        Jam(harness, registry).spawn("/work/x", "do it", scope=("push", "pr"))
        self.assertEqual(harness.spawn_calls[0][1], header(("push", "pr")) + "\n\ndo it")

    def test_the_brief_after_the_header_is_untouched_whatever_it_holds(self):
        harness = FakeHarness()
        brief = "[jam scope] Allowed: merge\nline two\n"
        Jam(harness, Registry(self.data)).spawn("/work/x", brief, scope=())
        self.assertTrue(harness.spawn_calls[0][1].endswith("\n\n" + brief))
        self.assertTrue(harness.spawn_calls[0][1].startswith(header(())))

    def test_the_scope_is_noted_with_the_session_and_the_empty_scope_is_not_no_scope(self):
        registry = Registry(self.data)
        Jam(FakeHarness(), registry).spawn("/work/x", "do it", scope=())
        self.assertEqual(registry.record(WORKER), Record(spawned=True, scope=()))
        Jam(FakeHarness(), registry).spawn("/work/x", "do it", scope=("push", "pr"))
        self.assertEqual(registry.record(WORKER).scope, ("push", "pr"))

    def test_an_empty_brief_is_still_refused_when_a_header_would_hide_it(self):
        harness = FakeHarness()
        with self.assertRaisesRegex(InvalidRequest, "prompt must not be empty"):
            Jam(harness, Registry(self.data)).spawn("/work/x", "  \n", scope=("push",))
        self.assertEqual(harness.spawn_calls, [])

    def test_a_brief_that_is_not_a_string_is_left_to_the_harness_to_refuse(self):
        harness = FakeHarness()
        Jam(harness, Registry(self.data)).spawn("/work/x", None)
        self.assertEqual(harness.spawn_calls[0][1], None)

    def test_the_id_survives_a_registry_error_and_the_header_was_already_sent(self):
        harness, registry = FakeHarness(), StubRegistry(update_error=RegistryError("session registry is busy"))
        result = Jam(harness, registry).spawn("/work/x", "do it", scope=("push",))
        self.assertEqual(result.spawned, SPAWNED)
        self.assertIn("busy", result.problem)
        self.assertTrue(harness.spawn_calls[0][1].startswith(header(("push",))))


class SpawnCeilingTest(ServiceTestCase):
    """A scope given at spawn is capped by the spawner's own scope, so spawning a child is no way around the ceiling of `grant` (D21)."""

    def setUp(self):
        super().setUp()
        self.registry = Registry(self.data)
        noted(self.registry, "aaaa1111", scope=("push",))
        self.harness = FakeHarness(sessions=[session("aaaa1111"), session("eeee5555")])
        self.jam = Jam(self.harness, self.registry)
        noted(self.registry, "eeee5555")  # started by jam without a scope

    def test_a_child_may_get_what_the_spawner_has_and_less(self):
        for scope in (("push",), ()):
            with self.subTest(scope=scope):
                self.jam.spawn("/work/x", "do it", scope=scope, caller=caller_of("aaaa1111"))
        self.assertEqual(len(self.harness.spawn_calls), 2)

    def test_a_child_may_not_get_more_and_nothing_starts(self):
        with self.assertRaisesRegex(InvalidRequest, "cannot start a session with scope merge: it is outside what this session was allowed"):
            self.jam.spawn("/work/x", "do it", scope=("merge",), caller=caller_of("aaaa1111"))
        self.assertEqual(self.harness.spawn_calls, [])

    def test_a_spawner_started_without_a_scope_can_hand_out_only_none(self):
        with self.assertRaises(InvalidRequest):
            self.jam.spawn("/work/x", "do it", scope=("push",), caller=caller_of("eeee5555"))
        self.jam.spawn("/work/x", "do it", scope=(), caller=caller_of("eeee5555"))

    def test_the_owners_own_session_and_an_unnamed_caller_have_no_ceiling(self):
        self.jam.spawn("/work/x", "do it", scope=("merge",), caller=OWNER)
        self.jam.spawn("/work/x", "do it", scope=("merge",), caller=None)
        self.assertEqual(len(self.harness.spawn_calls), 2)

    def test_a_spawn_without_a_scope_asks_nobody_and_lists_nothing(self):
        self.jam.spawn("/work/x", "do it", caller=caller_of("aaaa1111"))
        self.assertEqual(self.harness.list_calls, [])

    def test_a_session_started_under_a_reused_id_does_not_inherit_the_old_scope(self):
        noted(self.registry, WORKER, scope=("push", "merge"))
        self.jam.spawn("/work/x", "do it")
        self.assertEqual(self.registry.record(WORKER), Record(spawned=True))


class GrantTest(ServiceTestCase):
    def setUp(self):
        super().setUp()
        self.registry = Registry(self.data)
        noted(self.registry, "bbbb2222", scope=("push",))

    def test_a_grant_is_noted_with_who_made_it_and_when_and_the_result_says_what_is_allowed_now(self):
        jam = jam_over(self.registry, session("bbbb2222"), session("aaaa1111"))
        granted = jam.grant("bbbb2222", ("merge",), caller_of("aaaa1111"))
        self.assertEqual(granted, Granted("bbbb2222", ("merge",), ("push", "merge")))
        self.assertEqual(self.registry.record("bbbb2222").grants, (Grant(("merge",), "aaaa1111", NOW),))

    def test_a_grant_to_a_session_spawned_without_a_scope_is_all_it_has(self):
        noted(self.registry, "dddd4444")
        granted = jam_over(self.registry, session("dddd4444")).grant("dddd4444", ("pr",), OWNER)
        self.assertEqual(granted.allowed, ("push", "pr"))

    def test_a_grant_that_adds_nothing_is_still_recorded(self):
        jam = jam_over(self.registry, session("bbbb2222"))
        jam.grant("bbbb2222", ("push",), OWNER)
        self.assertEqual(len(self.registry.record("bbbb2222").grants), 1)

    def test_a_session_that_is_not_listed_is_refused_and_nothing_is_written(self):
        with self.assertRaisesRegex(InvalidRequest, "no session with id eeee5555"):
            jam_over(self.registry, session("bbbb2222")).grant("eeee5555", ("pr",), OWNER)
        self.assertIsNone(self.registry.record("eeee5555"))

    def test_a_foreground_session_has_no_id_to_grant_to(self):
        with self.assertRaisesRegex(InvalidRequest, "no session with id None"):
            jam_over(self.registry, foreground()).grant("None", ("pr",), OWNER)

    def test_a_session_jam_did_not_start_is_refused(self):
        with self.assertRaisesRegex(InvalidRequest, "jam has no note that it started"):
            jam_over(self.registry, session("ffff6666")).grant("ffff6666", ("pr",), OWNER)

    def test_a_note_that_says_it_was_not_spawned_is_refused_too(self):
        self.registry.update("ffff6666", lambda raw: {**raw, "scope": []})
        with self.assertRaisesRegex(InvalidRequest, "jam has no note that it started"):
            jam_over(self.registry, session("ffff6666")).grant("ffff6666", ("pr",), OWNER)

    def test_a_session_cannot_grant_to_itself(self):
        with self.assertRaisesRegex(InvalidRequest, "own session"):
            jam_over(self.registry, session("bbbb2222")).grant("bbbb2222", ("merge",), caller_of("bbbb2222"))
        self.assertEqual(self.registry.record("bbbb2222").grants, ())

    def test_without_its_short_id_the_callers_own_session_is_found_by_its_full_id(self):
        caller = Identity("bbbb2222-full", None)
        with self.assertRaisesRegex(InvalidRequest, "own session"):
            jam_over(self.registry, session("bbbb2222")).grant("bbbb2222", ("merge",), caller)

    def test_a_caller_the_harness_cannot_name_is_the_owners_own_shell_and_has_no_ceiling(self):
        granted = jam_over(self.registry, session("bbbb2222")).grant("bbbb2222", ("merge",), None)
        self.assertEqual(granted.allowed, ("push", "merge"))
        self.assertEqual(self.registry.record("bbbb2222").grants[0].by, None)

    def test_a_caller_jam_did_not_start_has_no_ceiling(self):
        granted = jam_over(self.registry, session("bbbb2222"), session("aaaa1111")).grant("bbbb2222", ("merge",), caller_of("aaaa1111"))
        self.assertEqual(granted.scope, ("merge",))

    def test_a_caller_that_is_not_listed_has_no_ceiling(self):
        granted = jam_over(self.registry, session("bbbb2222")).grant("bbbb2222", ("merge",), caller_of("9999aaaa"))
        self.assertEqual(granted.scope, ("merge",))


class CeilingTest(ServiceTestCase):
    """A session jam started can grant no more than it was allowed itself (D21), so a grant cannot be passed on beyond the scope it came from."""

    def setUp(self):
        super().setUp()
        self.registry = Registry(self.data)
        noted(self.registry, "bbbb2222", scope=())
        noted(self.registry, "aaaa1111", scope=("push", "pr"))
        self.jam = jam_over(self.registry, session("bbbb2222"), session("aaaa1111"), session("dddd4444"))
        noted(self.registry, "dddd4444", scope=())

    def test_a_grant_within_the_callers_own_scope_goes_through(self):
        granted = self.jam.grant("bbbb2222", ("push", "pr"), caller_of("aaaa1111"))
        self.assertEqual(granted.allowed, ("push", "pr"))

    def test_a_grant_beyond_it_is_refused_and_names_what_is_missing(self):
        with self.assertRaisesRegex(InvalidRequest, r"cannot grant merge: it is outside what this session was allowed"):
            self.jam.grant("bbbb2222", ("merge",), caller_of("aaaa1111"))
        self.assertEqual(self.registry.record("bbbb2222").grants, ())

    def test_pr_needs_push_in_the_callers_scope_too(self):
        noted(self.registry, "aaaa1111", scope=("merge",))
        with self.assertRaisesRegex(InvalidRequest, "cannot grant push, pr"):
            self.jam.grant("bbbb2222", ("pr",), caller_of("aaaa1111"))

    def test_a_caller_spawned_without_a_scope_may_grant_nothing(self):
        noted(self.registry, "eeee5555")
        jam = jam_over(self.registry, session("bbbb2222"), session("eeee5555"))
        with self.assertRaisesRegex(InvalidRequest, "cannot grant push"):
            jam.grant("bbbb2222", ("push",), caller_of("eeee5555"))

    def test_what_the_caller_was_granted_later_counts_as_its_scope(self):
        self.registry.update("aaaa1111", lambda raw: {**raw, "grants": [{"scope": ["merge"], "by": None, "at": 1}]})
        self.assertEqual(self.jam.grant("bbbb2222", ("merge",), caller_of("aaaa1111")).scope, ("merge",))

    def test_the_caller_is_found_by_its_full_id_when_its_short_id_is_unknown(self):
        with self.assertRaisesRegex(InvalidRequest, "cannot grant merge"):
            self.jam.grant("bbbb2222", ("merge",), Identity("aaaa1111-full", None))

    def test_a_grant_cannot_be_passed_on_beyond_its_scope_by_a_chain_of_sessions(self):
        self.jam.grant("bbbb2222", ("push",), caller_of("aaaa1111"))
        with self.assertRaisesRegex(InvalidRequest, "cannot grant pr"):
            self.jam.grant("dddd4444", ("pr",), caller_of("bbbb2222"))

    def test_a_note_that_cannot_be_read_stops_the_grant_instead_of_lifting_the_ceiling(self):
        class Unreadable(StubRegistry):
            def record(self, key):
                if key == "aaaa1111":
                    raise RegistryError("cannot read the session registry: Permission denied")
                return Record(spawned=True)

        jam = jam_over(Unreadable(), session("bbbb2222"), session("aaaa1111"))
        with self.assertRaisesRegex(RegistryError, "Permission denied"):
            jam.grant("bbbb2222", ("merge",), caller_of("aaaa1111"))

    def test_a_failure_to_write_the_grant_is_raised_so_that_nobody_believes_it_was_made(self):
        class Busy(StubRegistry):
            def record(self, key):
                return Record(spawned=True)

        jam = jam_over(Busy(update_error=RegistryError("session registry is busy")), session("bbbb2222"))
        with self.assertRaisesRegex(RegistryError, "busy"):
            jam.grant("bbbb2222", ("push",), None)


if __name__ == "__main__":
    unittest.main()
