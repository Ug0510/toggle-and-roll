"""Deterministic rollout checks through the runtime and CLI entry points."""

import argparse
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from toggle_roll import __main__ as cli, rollout
from toggle_roll.core import CommandTimeout, Environment, Flagsmith


class RolloutFixture(Flagsmith):
    def __init__(self, percent, enabled, *, override=True, anonymous=False, unstable=False):
        self.origin = "https://flagsmith.example.com"
        self.project_id = 2
        self.environment = Environment(3, "Test", "fixture-key")
        self.classification = "test"
        self.commands = []
        self.percent = percent
        self.enabled = enabled
        self.override = override
        self.anonymous = anonymous
        self.unstable = unstable
        self.evaluations = []
        self.writes = []

    def read(self, *args, environment=None):
        if args == ("feature", "get", "checkout"):
            return {"id": 7, "name": "checkout", "type": "standard"}
        if args == ("flag", "list", "--feature", "7", "--identities"):
            return []
        if args == ("segment", "list", "--include-feature-specific"):
            return [{"name": "rollout-f7-e3", "id": 8, "feature": 7,
                     "rules": {"type": "ALL", "conditions": [{
                         "property": "$.identity.identifier", "operator": "PERCENTAGE_SPLIT", "value": self.percent,
                     }]}}]
        if args == ("api", "api/__future__/environments/fixture-key/features/7/", "--method", "GET"):
            return {"environment_default": {"enabled": False},
                    "segment_overrides": [{"segment": {"id": 8}, "enabled": self.override}]}
        if args == ("api", "api/v1/environments/fixture-key/", "--method", "GET"):
            return {"hide_disabled_flags": False}
        if args == ("evaluate", "checkout"):
            self.evaluations.append(None)
            return {"enabled": self.anonymous}
        if args[:3] == ("evaluate", "checkout", "--identity"):
            index = int(args[3].removeprefix("toggle-roll-check-"))
            enabled = index < self.enabled
            if self.unstable and index == 0 and index in self.evaluations:
                enabled = not enabled
            self.evaluations.append(index)
            return {"enabled": enabled}
        raise AssertionError(f"Unexpected read: {args}")

    def command(self, *args):
        self.writes.append(args)
        if args != ("flag", "update", "7", "--segment", "8", "--enable", "--yes"):
            raise AssertionError(f"Unexpected write: {args}")
        self.override = True


class RolloutTests(unittest.TestCase):
    def run_rollout(self, context, on_configuration_written=None):
        plan, digest = rollout.inspect(context, "checkout", context.percent)
        result = rollout.run(context, argparse.Namespace(
            feature="checkout", percent=context.percent, mode="apply", approval_file=None,
            expected_plan=digest if plan["changes"] else None, samples=24,
            on_configuration_written=on_configuration_written,
        ))
        return result

    def test_intermediate_one_sided_sample_is_inconclusive(self):
        for enabled in (0, 24):
            with self.subTest(enabled=enabled):
                context = RolloutFixture("20", enabled, override=False)
                result = self.run_rollout(context)
                self.assertEqual(result["status"], "inconclusive")
                self.assertEqual(result["readback"], {"percentage": "20", "segment_id": 8, "override_enabled": True})
                self.assertEqual(result["rollback"], {"percentage": "20", "segment_id": 8, "override_enabled": False})
                self.assertEqual(result["verification"]["enabled"], enabled)
                self.assertEqual(result["verification"]["disabled"], 24 - enabled)
                self.assertEqual(result["verification_diagnostic"]["code"], "one_sided_sample")
                self.assertTrue(result["verification"]["stable"])
                self.assertFalse(result["verification"]["anonymous_enabled"])
                self.assertEqual(context.writes, [("flag", "update", "7", "--segment", "8", "--enable", "--yes")])
                self.assertEqual(Counter(context.evaluations), Counter([None, *range(24), 0, 1]))

    def test_mixed_intermediate_sample_is_verified(self):
        context = RolloutFixture("20", 1)
        result = self.run_rollout(context)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["verification"]["enabled_sample_indices"], [0])
        self.assertEqual(context.writes, [])

    def test_cli_timeout_distinguishes_incomplete_samples_after_the_write(self):
        context = RolloutFixture("10", 49, override=False)
        read = context.read
        written = []

        def capture(configuration):
            self.assertTrue(context.override)
            self.assertEqual(context.evaluations, [])
            written.append(configuration)

        def failing_sample(*args, **kwargs):
            if args == ("evaluate", "checkout", "--identity", "toggle-roll-check-0"):
                raise CommandTimeout("The CLI subprocess exceeded its deadline.")
            return read(*args, **kwargs)

        with patch.object(context, "read", side_effect=failing_sample):
            initial = self.run_rollout(context, capture)
            recovery = rollout.verify_saved(context, initial["expected_configuration"], 24, sample_offset=48)

        self.assertEqual(initial["status"], "failed")
        self.assertEqual(written, [initial["expected_configuration"]])
        self.assertEqual(initial["readback"], {"segment_id": 8, "percentage": "10", "override_enabled": True})
        diagnostic = initial["verification_diagnostic"]
        self.assertEqual((diagnostic["status"], diagnostic["code"], diagnostic["phase"]),
                         ("incomplete", "cli_timeout", "signed_in_sampling"))
        self.assertEqual(set(diagnostic["timings_seconds"]),
                         {"configuration_readback", "anonymous_evaluation", "signed_in_sampling", "total"})
        self.assertEqual(recovery["status"], "verified")
        self.assertEqual(recovery["verification"]["sample_offset"], 48)
        self.assertEqual(recovery["verification"]["enabled_sample_indices"], [0])
        self.assertEqual(context.writes, [("flag", "update", "7", "--segment", "8", "--enable", "--yes")])

    def test_read_only_recheck_reports_changed_saved_percentage_without_sampling(self):
        context = RolloutFixture("10", 1)
        initial = self.run_rollout(context)
        context.percent = "12"
        context.evaluations.clear()
        result = rollout.verify_saved(context, initial["expected_configuration"], 24)

        self.assertEqual(result["status"], "failed")
        diagnostic = result["verification_diagnostic"]
        self.assertEqual((diagnostic["status"], diagnostic["code"]), ("contradicted", "configuration_changed"))
        self.assertEqual(diagnostic["evidence"]["observed"]["percentage"], "12")
        self.assertEqual(context.evaluations, [])
        self.assertEqual(context.writes, [])

    def test_endpoint_samples(self):
        for percent, enabled, status in (("0", 0, "verified"), ("0", 1, "failed"),
                                         ("100", 24, "verified"), ("100", 23, "failed")):
            with self.subTest(percent=percent, enabled=enabled):
                context = RolloutFixture(percent, enabled)
                self.assertEqual(self.run_rollout(context)["status"], status)
                self.assertEqual(context.writes, [])

    def test_one_sided_sample_with_unstable_identity_fails(self):
        context = RolloutFixture("20", 0, unstable=True)
        self.assertEqual(self.run_rollout(context)["status"], "failed")

    def test_enabled_anonymous_fallback_fails(self):
        context = RolloutFixture("20", 1, anonymous=True)
        self.assertEqual(self.run_rollout(context)["status"], "failed")
        self.assertEqual(context.evaluations, [None])

    def test_cli_exit_and_json_for_inconclusive(self):
        context = RolloutFixture("20", 0)
        argv = ["toggle-roll", "rollout", "--origin", context.origin, "--project", "2",
                "--environment", "Test", "--environment-class", "test", "--feature", "checkout",
                "--percent", "20", "--mode", "apply"]
        output = StringIO()
        with patch.object(cli, "Flagsmith", return_value=context), patch.object(sys, "argv", argv):
            with redirect_stdout(output):
                exit_code = cli.main()
        self.assertEqual(json.loads(output.getvalue())["status"], "inconclusive")
        self.assertEqual(exit_code, 4)
        self.assertEqual(context.writes, [])


if __name__ == "__main__":
    unittest.main()
