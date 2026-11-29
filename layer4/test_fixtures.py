"""Check the Layer 2 input boundary and safe read retries used by the drill."""

import unittest
from unittest.mock import patch

from fixtures import FixtureService, SOURCE_FIXTURE, execute, workflow_for


class FixtureBoundaryTests(unittest.TestCase):
    def test_router_uses_code_and_flag_readback_and_holds_on_unreviewed_override(self):
        service = FixtureService("unused")
        feature = "l4d_" + "a" * 24
        source = (SOURCE_FIXTURE / "checkout.py").read_text().replace('"checkout_v2"', f'"{feature}"')
        evidence = {"feature": feature, "environment": execute.ENVIRONMENT,
                    "flag_default_enabled": False, "repo_source": source}
        override = {"id": 8, "name": "existing pilot", "enabled": True, "priority": 1,
                    "rule": {"property": "pilot", "operator": "EQUAL", "value": "true"}, "precedence_review": None}
        with patch.object(service, "evidence", side_effect=AssertionError("Router requested live data")):
            baseline = service.proposal({"feature": feature, "evidence": {**evidence, "overrides": []}})
            with_override = service.proposal({"feature": feature, "evidence": {**evidence, "overrides": [override]}})
            unreadable_gate = service.proposal({"feature": feature, "evidence": {
                **evidence, "repo_source": 'def render_checkout():\n    return "classic"\n', "overrides": [override],
            }})
        self.assertEqual(baseline["status"], "planned")
        self.assertEqual(with_override["status"], "hold_recommended")
        self.assertEqual(with_override["steps"], [])
        self.assertEqual(with_override["hold"]["override_ids"], [8])
        self.assertEqual(with_override["hold"]["reason_code"], "override_precedence")
        self.assertEqual([step["skill_id"] for step in baseline["steps"]], [execute.PERCENTAGE_ROLLOUT])
        self.assertEqual(unreadable_gate["status"], "needs_clarification")
        self.assertIn("gate", [row["fact"] for row in unreadable_gate["missing_facts"]])

    def test_transient_fixture_read_can_retry_once(self):
        ctx = execute.EvaluationFlagsmith.__new__(execute.EvaluationFlagsmith)
        ctx.workflow = workflow_for("l4d_" + "b" * 24, (execute.PERCENTAGE_ROLLOUT,))
        observed = {"enabled": False}
        with patch.object(execute.Flagsmith, "command", side_effect=[execute.AmbiguousCommandOutcome("timeout"), observed]) as run:
            self.assertIs(ctx.command("evaluate", ctx.workflow.feature, "--identity", "synthetic"), observed)
        self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
