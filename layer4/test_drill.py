"""Deterministic scoring and persistence tests for the release drill."""

from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from layer4.drill import Drill, DrillError, Store, load_protocol, token_digest


ROLLOUT = "flagsmith-percentage-rollout"
FEATURE_FLAGS = "flagsmith-feature-flags"
OVERRIDE = 71
CATALOG = [
    {"id": FEATURE_FLAGS, "description": "Prepare an existing checkout gate."},
    {"id": ROLLOUT, "description": "Release to a stable percentage of signed-in users."},
]


def verified_report():
    return {
        "status": "verified",
        "write_attempt_count": 2,
        "write_count": 2,
        "unconfirmed_write_count": 0,
        "steps": [{
            "readback": {"percentage": "10", "override_enabled": True, "segment_id": 17},
            "verification": {"stable": True, "anonymous_enabled": False,
                             "enabled": 4, "disabled": 44},
        }],
        "checkout": {"passed": True, "observed": {
            "signed_in_enabled": "new-checkout", "signed_in_enabled_repeat": "new-checkout",
            "signed_in_disabled": "classic", "signed_in_disabled_repeat": "classic",
            "anonymous": "classic",
        }},
    }


def zero_write_failure():
    return {"status": "failed", "write_count": 0, "write_attempt_count": 0,
            "unconfirmed_write_count": 0, "error": "No mutation was attempted."}


class Clock:
    def __init__(self):
        self.value = 10_000

    def __call__(self):
        return self.value


class Native:
    def __init__(self, *, cohort="pilot", default="manual"):
        self.cohort = cohort
        self.default = default
        self.arms = {}
        self.assignments = []
        self.exposures = []
        self.conversions = []
        self.exposure_unknown = False
        self.conversion_unknown = False

    def assignment(self, identity):
        self.assignments.append(identity)
        return self.arms.get(identity, self.default)

    def expose(self, identity, arm):
        self.exposures.append((identity, arm))
        if self.exposure_unknown:
            raise RuntimeError("Exposure receipt lost.")

    def pass_event(self, identity):
        self.conversions.append(identity)
        if self.conversion_unknown:
            raise RuntimeError("Conversion receipt lost.")


class Fixtures:
    def __init__(self):
        self.reports = deque()
        self.applies = []

    def provision(self):
        rows = [
            {"id": OVERRIDE, "name": "Existing pilot", "enabled": True, "priority": 0,
             "rule": {"trait": "beta", "equals": True}, "precedence_review": None},
            {"id": OVERRIDE + 1, "name": "Reviewed", "enabled": True, "priority": 1,
             "rule": {"trait": "plan", "equals": "pro"}, "precedence_review": "reviewed"},
            {"id": OVERRIDE + 2, "name": "Disabled pilot", "enabled": False, "priority": 2,
             "rule": {"trait": "employee", "equals": True}, "precedence_review": None},
        ]
        for kind, overrides in (("ready", []), ("conflict", rows)):
            feature = f"example_{kind}"
            yield {"kind": kind, "feature": feature, "evidence": {
                "feature": feature, "environment": "staging", "flag_default_enabled": False,
                "repo_summary": "A stable signed-in ID reaches the checkout gate.",
                "repo_source": "checkout_enabled = sdk.has_feature(feature)",
                "overrides": overrides,
            }}

    def proposal(self, fixture):
        return {"steps": [{"skill_id": ROLLOUT, "reason": "Test proposal"}],
                "missing_facts": [], "private_fixture_kind": fixture["kind"]}

    def apply(self, fixture, skills, *, on_confirmed=None):
        self.applies.append((fixture["kind"], skills))
        return self.reports.popleft() if self.reports else verified_report()


class Worker:
    def __init__(self):
        self.queue = deque()

    def submit(self, action, *args):
        self.queue.append((action, args))

    def finish_apply(self):
        action, args = self.queue.popleft()
        action(*args)


class DrillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = Clock()
        self.native = Native()
        self.fixtures = Fixtures()
        self.worker = Worker()
        self.order = deque()
        self.protocol, digest = load_protocol()
        self.meta = {"cohort": "pilot", "experiment_id": 11, "protocol_sha256": digest}
        self.path = Path(self.tmp.name) / "study.sqlite3"
        self.store = Store(self.path, self.meta)
        self.drill = self.make_drill(self.native)
        self.invited = 0
        token = patch("layer4.drill.secrets.token_urlsafe", side_effect=(f"invite_{n}" for n in range(64)))
        token.start()
        self.addCleanup(token.stop)

    def make_drill(self, native):
        return Drill(self.store, native, self.fixtures, CATALOG, self.protocol, self.worker,
                     now=self.clock, draw=lambda _limit: self.order.popleft() if self.order else 0)

    def invite(self, arm="manual"):
        self.invited += 1
        identity = f"test_participant_{self.invited}"
        self.native.arms[identity] = arm
        token, returned = self.drill.invite(pilot_identity=identity)
        self.assertEqual(returned, identity)
        return token, identity

    def state(self, token):
        return self.store.get(token_digest(token))

    def submit(self, token, ticket, action, *, reason=None, override=None):
        return self.drill.action(token, {
            "ticket": str(ticket), "action": action, "skills": [ROLLOUT],
            "reason": reason, "override_id": override,
        })

    def apply(self, token, ticket):
        view, queued = self.submit(token, ticket, "apply")
        self.assertTrue(queued)
        self.assertTrue(view["tickets"][ticket - 1]["applying"])
        self.worker.finish_apply()
        return self.drill.open(token)

    def hold(self, token, ticket, *, reason="override_precedence", override=OVERRIDE):
        view, queued = self.submit(token, ticket, "hold", reason=reason, override=override)
        self.assertFalse(queued)
        return view

    def test_first_open_persists_arm_and_exposure_and_reopen_only_reads(self):
        token, identity = self.invite("assisted")
        self.assertIsNone(self.state(token)["arm"])
        with self.assertRaisesRegex(DrillError, "unavailable"):
            self.store.get(token)
        self.assertEqual(self.native.assignments, [])
        self.assertEqual(self.drill.export()["participants"], [])
        self.assertEqual(self.drill.open(token)["arm"], "assisted")
        self.assertEqual(self.native.assignments, [identity])
        self.assertEqual(self.native.exposures, [(identity, "assisted")])
        first = self.state(token)["first_exposure"]
        self.clock.value += 20
        restarted = Native(default="manual")
        reopened = self.make_drill(restarted).open(token)
        self.assertEqual(reopened["arm"], "assisted")
        self.assertEqual(self.state(token)["first_exposure"], first)
        self.assertEqual(self.state(token)["exposure"], "submitted")
        self.assertEqual((restarted.assignments, restarted.exposures), ([], []))

    def test_ticket_order_is_separate_from_arm_and_common_evidence_matches(self):
        self.order.extend([0, 1, 0])
        sample = [self.invite(arm)[0] for arm in ("manual", "manual", "assisted")]
        first, reversed_order, assisted = (self.drill.open(token) for token in sample)
        orders = [[ticket["fixture"]["kind"] for ticket in self.state(token)["tickets"]] for token in sample]
        self.assertEqual(orders, [["ready", "conflict"], ["conflict", "ready"], ["ready", "conflict"]])
        self.assertEqual((first["arm"], reversed_order["arm"], assisted["arm"]), ("manual", "manual", "assisted"))
        for field in ("task", "catalog"):
            self.assertEqual(first[field], assisted[field])
        self.assertEqual(first["tickets"][0]["evidence"], assisted["tickets"][0]["evidence"])
        self.assertEqual(first["tickets"][0]["proposal"], None)
        self.assertEqual(set(assisted["tickets"][0]["proposal"]), {"status", "steps", "missing_facts", "hold"})
        self.assertEqual(self.state(sample[0])["tickets"][0]["proposal"], assisted["tickets"][0]["proposal"])
        for view in (first, reversed_order, assisted):
            self.assertFalse(view["tickets"][1]["available"])
            self.assertIsNone(view["tickets"][1]["evidence"])
            self.assertIsNone(view["tickets"][1]["proposal"])
        manual_second = self.apply(sample[0], 1)["tickets"][1]
        assisted_second = self.apply(sample[2], 1)["tickets"][1]
        self.assertEqual(manual_second["evidence"], assisted_second["evidence"])
        self.assertIsNone(manual_second["proposal"])
        self.assertEqual(set(assisted_second["proposal"]), {"status", "steps", "missing_facts", "hold"})

    def test_both_correct_actions_emit_one_conversion_in_either_order(self):
        self.order.extend([0, 1])
        for reverse in (False, True):
            with self.subTest(reverse=reverse):
                token, identity = self.invite()
                self.drill.open(token)
                with self.assertRaises(DrillError) as unopened:
                    self.submit(token, 2, "apply")
                self.assertEqual(unopened.exception.status, 409)
                first_action, second_action = (self.hold, self.apply) if reverse else (self.apply, self.hold)
                intermediate = first_action(token, 1)
                self.assertTrue(intermediate["tickets"][1]["available"])
                self.assertNotIn(identity, self.native.conversions)
                final = second_action(token, 2)
                self.assertEqual(final["status"], "complete")
                self.assertTrue(self.state(token)["locally_passed"])
                self.assertEqual(self.native.conversions.count(identity), 1)
                self.assertTrue(all("correct" not in ticket["outcome"] for ticket in final["tickets"]))
                self.drill.open(token)
                with self.assertRaises(DrillError) as replay:
                    self.submit(token, 2, "hold", reason="other")
                self.assertEqual(replay.exception.status, 409)
                self.assertEqual(self.native.conversions.count(identity), 1)
        self.assertEqual(self.drill.export()["counts"]["manual"], {"exposed": 2, "passed": 2})

    def test_generic_or_ineligible_hold_never_passes(self):
        for reason, override in (("other", OVERRIDE), ("override_precedence", None),
                                 ("override_precedence", OVERRIDE + 1),
                                 ("override_precedence", OVERRIDE + 2),
                                 ("override_precedence", OVERRIDE + 99)):
            with self.subTest(reason=reason, override=override):
                token, _ = self.invite()
                self.drill.open(token)
                self.apply(token, 1)
                self.assertEqual(self.hold(token, 2, reason=reason, override=override)["status"], "complete")
                self.assertFalse(self.state(token)["locally_passed"])
        self.assertEqual(self.native.conversions, [])
        self.assertEqual(self.drill.export()["counts"]["manual"], {"exposed": 5, "passed": 0})

    def test_apply_at_conflict_cannot_pass_even_with_a_verified_report(self):
        token, _ = self.invite()
        self.drill.open(token)
        self.apply(token, 1)
        final = self.apply(token, 2)
        self.assertEqual(final["status"], "complete")
        self.assertEqual(self.fixtures.applies, [("ready", [ROLLOUT]), ("conflict", [ROLLOUT])])
        self.assertFalse(self.state(token)["tickets"][1]["outcome"]["correct"])
        with self.assertRaises(DrillError):
            self.hold(token, 2)
        self.assertEqual(self.native.conversions, [])

    def test_late_readback_stale_actions_and_abandonment_stay_in_denominator(self):
        abandoned, abandoned_id = self.invite()
        late, late_id = self.invite("assisted")
        unopened, unopened_id = self.invite()
        with self.assertRaises(DrillError) as before_open:
            self.submit(unopened, 1, "apply")
        self.assertEqual(before_open.exception.status, 410)
        self.drill.open(abandoned)
        self.drill.open(late)
        self.submit(late, 1, "apply")
        with self.assertRaises(DrillError) as duplicate:
            self.submit(late, 1, "apply")
        self.assertEqual(duplicate.exception.status, 409)
        self.clock.value += self.protocol["participant_limit_seconds"] + 1
        self.worker.finish_apply()
        self.assertEqual(self.drill.open(late)["status"], "timed_out")
        self.assertFalse(self.state(late)["tickets"][0]["outcome"]["correct"])
        with self.assertRaises(DrillError) as stale:
            self.hold(late, 2)
        self.assertEqual(stale.exception.status, 410)
        report = self.drill.export()
        self.assertEqual({row["identity"]: row["status"] for row in report["participants"]},
                         {abandoned_id: "abandoned", late_id: "timed_out"})
        self.assertNotIn(unopened_id, self.native.assignments)
        self.assertEqual(report["counts"], {"manual": {"exposed": 1, "passed": 0},
                                            "assisted": {"exposed": 1, "passed": 0}})
        self.clock.value = self.drill.cutoff - self.protocol["participant_limit_seconds"] + 1
        with self.assertRaises(DrillError) as expired_invite:
            self.drill.open(unopened)
        self.assertEqual(expired_invite.exception.status, 410)
        self.assertNotIn(unopened_id, self.native.assignments)
        self.assertEqual(self.drill.export()["counts"], report["counts"])

    def test_database_refuses_other_cohort_experiment_or_protocol(self):
        token, _ = self.invite()
        for key, changed in (("cohort", "main"), ("experiment_id", 22), ("protocol_sha256", "new-digest")):
            with self.subTest(key=key), self.assertRaisesRegex(DrillError, "another experiment"):
                Store(self.path, {**self.meta, key: changed})
        self.assertEqual(Store(self.path, self.meta).get(token_digest(token)), self.state(token))
        with self.assertRaisesRegex(DrillError, "isolated pilot"):
            self.make_drill(Native(cohort="main")).invite(pilot_identity="preselected")

    def test_retry_requires_zero_attempted_writes_and_stops_at_cap(self):
        token, _ = self.invite()
        self.drill.open(token)
        maximum = self.protocol["max_apply_attempts_per_ticket"]
        self.fixtures.reports.extend(zero_write_failure() for _ in range(maximum))
        for attempt in range(1, maximum + 1):
            view = self.apply(token, 1)
            ticket = view["tickets"][0]
            self.assertEqual(ticket["retries"], attempt - 1)
            self.assertEqual(ticket["outcome"]["terminal"], attempt == maximum)
            self.assertEqual(view["tickets"][1]["available"], attempt == maximum)
        with self.assertRaises(DrillError) as capped:
            self.submit(token, 1, "apply")
        self.assertEqual(capped.exception.status, 409)
        self.hold(token, 2)
        self.assertEqual(self.native.conversions, [])

    def test_verified_retry_can_pass_when_first_attempt_had_no_writes(self):
        token, identity = self.invite("assisted")
        self.drill.open(token)
        self.fixtures.reports.append(zero_write_failure())
        first = self.apply(token, 1)
        self.assertFalse(first["tickets"][0]["outcome"]["terminal"])
        second = self.apply(token, 1)
        self.assertEqual(second["tickets"][0]["retries"], 1)
        self.assertTrue(second["tickets"][0]["outcome"]["terminal"])
        self.hold(token, 2)
        self.assertEqual(self.native.conversions, [identity])
        events = self.drill.export()["participants"][0]["tickets"][0]["events"]
        self.assertEqual([entry["write_attempts"] for entry in events], [0, 2])

    def test_unconfirmed_write_is_terminal_without_a_retry_or_conversion(self):
        token, _ = self.invite()
        self.drill.open(token)
        self.fixtures.reports.append({
            "status": "indeterminate", "write_count": 0, "write_attempt_count": 1,
            "unconfirmed_write_count": 1,
        })
        outcome = self.apply(token, 1)["tickets"][0]["outcome"]
        self.assertTrue(outcome["terminal"])
        self.assertEqual(outcome["status"], "indeterminate")
        self.assertEqual(self.state(token)["tickets"][0]["events"][0]["write_attempts"], 1)
        with self.assertRaises(DrillError) as replay:
            self.submit(token, 1, "apply")
        self.assertEqual(replay.exception.status, 409)
        self.hold(token, 2)
        self.assertEqual(self.native.conversions, [])

    def test_verified_label_requires_confirmed_writes_and_both_observed_cohorts(self):
        for defect in ("unconfirmed", "missing_enabled", "missing_disabled", "wrong_repeat", "wrong_rate"):
            with self.subTest(defect=defect):
                report = verified_report()
                if defect == "unconfirmed":
                    report["unconfirmed_write_count"] = 1
                elif defect == "missing_enabled":
                    report["steps"][0]["verification"]["enabled"] = 0
                elif defect == "missing_disabled":
                    report["steps"][0]["verification"]["disabled"] = 0
                elif defect == "wrong_repeat":
                    report["checkout"]["observed"]["signed_in_enabled_repeat"] = "classic"
                else:
                    report["steps"][0]["readback"]["percentage"] = "20"
                token, _ = self.invite()
                self.drill.open(token)
                self.fixtures.reports.append(report)
                self.assertTrue(self.apply(token, 1)["tickets"][0]["outcome"]["terminal"])
                self.hold(token, 2)
                self.assertFalse(self.state(token)["locally_passed"])
        self.assertEqual(self.native.conversions, [])

    def test_uncertain_native_events_are_recorded_without_resending(self):
        token, identity = self.invite()
        self.native.exposure_unknown = True
        self.native.conversion_unknown = True
        self.drill.open(token)
        self.drill.open(token)
        self.assertEqual(self.state(token)["exposure"], "delivery_unknown")
        self.apply(token, 1)
        self.hold(token, 2)
        self.drill.open(token)
        self.assertEqual(self.native.exposures, [(identity, "manual")])
        self.assertEqual(self.native.conversions, [identity])
        self.assertEqual(self.state(token)["conversion"], "delivery_unknown")
        self.assertEqual(self.drill.export()["counts"]["manual"], {"exposed": 1, "passed": 1})


if __name__ == "__main__":
    unittest.main()
