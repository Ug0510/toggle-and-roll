"""Exercise the operator's boundary without staging access or model calls."""
from pathlib import Path
import json
import unittest

from real_simulater_testing.kaggle.privacy import PrivacyProjection
from .visible import payload, projection, reason_options


class VisibleInterface(unittest.TestCase):
    def setUp(self):
        self.private = {"raw_invite": "test-sensitive-only", "hidden_condition": "hidden-case"}
        self.flag = "l4d_01234"
        self.privacy = PrivacyProjection(fixture_names=[self.flag], private_strings=[self.private["raw_invite"]])
        self.reasons = reason_options(Path(__file__).resolve().parents[2])
        self.view = {
            "arm": "manual", "seconds_remaining": 700, "task": "Test request",
            "catalog": [{"id": "skill-x", "description": "Test skill"}],
            "tickets": [{"id": "1", "available": True, "outcome": None, "proposal": {
                "steps": [{"skill_id": "skill-x", "reason": "A signed-in feature exists."}], **self.private},
                "evidence": {"feature": self.flag, "environment": "staging", "flag_default_enabled": False,
                             "repo_summary": "Public", "repo_source": "uses " + self.flag, "overrides": [{
                                 "id": 11, "name": self.flag + "_pilot", "enabled": True, "rule": "account",
                                 "priority": 1, "precedence_review": "not recorded", **self.private}]},
                **self.private}, {"id": "2", "available": False, **self.private}]}

    def page(self):
        return projection(self.view, self.privacy, self.reasons)

    def test_filtered_data_and_opaque_consistent_names(self):
        page = self.page()
        row = page["tickets"][0]
        self.assertEqual(row["ordered_skills"], [])
        self.assertEqual(list(t["ticket"] for t in page["tickets"]), ["1"])
        self.assertIn(row["feature"], row["repository_source"])
        for text in (self.flag, "_pilot", *self.private.values(), *self.private.keys(), "A signed-in feature exists."):
            self.assertNotIn(text, json.dumps(page))

    def test_arms_differ_only_in_the_visible_recommendation(self):
        manual = self.page()
        self.view["arm"] = "assisted"
        assisted = self.page()
        self.assertEqual(assisted["tickets"][0].pop("suggested_reasons"), ["A signed-in feature exists."])
        self.assertEqual(assisted["tickets"][0].pop("suggested_action"), "Apply")
        self.assertEqual(assisted["tickets"][0]["ordered_skills"], ["skill-x"])
        assisted["tickets"][0]["ordered_skills"] = []
        self.assertEqual(manual, assisted)

    def test_assisted_hold_suggestion_is_visible_and_editable(self):
        self.view["arm"] = "assisted"
        self.view["tickets"][0]["proposal"] = {"status": "hold_recommended", "steps": [], "missing_facts": [],
                                               "hold": {"reason_code": "override_precedence", "override_ids": [11],
                                                        "reason": "Hold: override 11 already serves this flag.", "question": "Which audience wins?"}}
        row = self.page()["tickets"][0]
        self.assertEqual(row["suggested_action"], "Hold")
        self.assertEqual(row["suggested_hold"]["override_id"], 11)
        self.assertEqual(row["suggested_hold"]["question"], "Which audience wins?")
        self.assertEqual(row["actions"], ["Apply", "Hold"])

    def test_retry_shows_only_feedback_exposed_in_the_interface_to_either_arm(self):
        outcome = {"terminal": False, "message": "internal diagnostic"}
        self.view["tickets"][0]["outcome"] = outcome
        for arm in ("manual", "assisted"):
            self.view["arm"] = arm
            self.assertNotIn("internal diagnostic", json.dumps(self.page()))
            outcome["skill_order_feedback"] = "Put Feature Flags before Percentage Rollout."
            self.assertEqual(self.page()["tickets"][0]["status"], outcome.pop("skill_order_feedback"))

    def test_only_offered_actions_and_valid_choices_are_dispatched(self):
        page = self.page()
        choice = {"ticket": "1", "action": "Hold", "skills": [], "reason": "override_precedence", "override_id": 11}
        self.assertEqual(payload(choice, page, self.view), {**choice, "action": "hold"})
        for update in ({"override_id": 999}, {"reason": "absent"}, {"skills": ["invented"]},
                       {"ticket": "2"}, {"action": "Recheck"}):
            with self.subTest(update=update), self.assertRaises(ValueError):
                payload({**choice, **update}, page, self.view)

    def test_pending_supports_only_bounded_read_only_recheck(self):
        ticket = self.view["tickets"][0]
        ticket.update(outcome={"status": "verification_pending", "diagnostic": {"code": "cli_timeout"}},
                      verification_retry={"attempt": 2})
        page = self.page()
        self.assertEqual(page["tickets"][0]["actions"], ["Recheck"])
        self.assertIn("timed out", page["tickets"][0]["detail"])
        self.assertEqual(payload({"action": "Recheck", "ticket": "1"}, page, self.view),
                         {"action": "recheck", "ticket": "1", "attempt": 2})
        ticket["verification_retry"] = None
        with self.assertRaises(ValueError):
            payload({"action": "Recheck", "ticket": "1"}, self.page(), self.view)

    def test_locked_form_has_no_submit_or_recheck(self):
        self.view["tickets"][0]["applying"] = True
        self.assertNotIn("actions", self.page()["tickets"][0])


if __name__ == "__main__":
    unittest.main()
