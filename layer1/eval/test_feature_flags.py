"""Local regression checks for guarded creation and uncertain responses."""

from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from toggle_roll.core import AmbiguousCommandOutcome, CommandTimeout, Environment, Flagsmith, SkillError
from toggle_roll.feature_flags import ensure_disabled, inspect


FEATURE = "checkout_v2"
MARKER = "Owned checkout fixture"
MISSING = {"feature": FEATURE, "state": "missing", "feature_id": None}
DISABLED = {"feature": FEATURE, "state": "disabled", "feature_id": 9}


class FixtureContext:
    project_id = 2
    classification = "staging"
    environment = Environment(3, "Staging", "client-key")

    def __init__(self, *, exists=False, created_marker=MARKER, lost_response=False, persists=True,
                 response_id=9, environment_enabled=False):
        self.exists = exists
        self.created_marker = created_marker
        self.lost_response = lost_response
        self.persists = persists
        self.response_id = response_id
        self.environment_enabled = environment_enabled
        self.writes = []
        self.spelling = FEATURE

    def read(self, *args, environment=None):
        if args == ("feature", "list", "--include-archived"):
            return [{"id": 9, "name": self.spelling, "type": "standard", "enabled": False,
                     "description": self.created_marker}] if self.exists else []
        if args == ("api", "api/v1/projects/2/features/9/", "--method", "GET"):
            return {"id": 9, "name": self.spelling, "project": 2, "type": "STANDARD",
                    "default_enabled": False, "is_archived": False, "description": self.created_marker}
        if args == ("api", "api/__future__/environments/client-key/features/9/", "--method", "GET"):
            assert environment == self.environment
            return {"environment_default": {"enabled": self.environment_enabled}}
        raise AssertionError(args)

    def command(self, *args):
        self.writes.append(args)
        self.exists = self.persists
        if self.lost_response:
            raise AmbiguousCommandOutcome("Response unavailable")
        return {"id": self.response_id}

    def target(self):
        return {"project_id": self.project_id, "environment": self.environment.public()}

    def result(self, skill, status, **fields):
        return {"skill": skill, "status": status, **fields}


class FeatureFlagsTests(unittest.TestCase):
    def test_lost_response_confirms_exact_disabled_flag_without_retry(self):
        fixture = FixtureContext(lost_response=True)
        outcome = ensure_disabled(fixture, FEATURE, MARKER, MISSING)
        self.assertEqual(outcome["status"], "verified")
        self.assertEqual(outcome["readback"], DISABLED)
        self.assertEqual(outcome["recovery"], "confirmed_after_ambiguous_create")
        self.assertEqual(outcome["writes"], 1)
        self.assertEqual(fixture.writes, [("feature", "create", FEATURE, "--description", MARKER)])

    def test_lost_response_requires_confirmed_owner_and_disabled_state(self):
        for options in ({"persists": False}, {"created_marker": "Unrelated fixture"}, {"environment_enabled": True}):
            with self.subTest(options=options):
                fixture = FixtureContext(lost_response=True, **options)
                with self.assertRaises(SkillError):
                    ensure_disabled(fixture, FEATURE, MARKER, MISSING)
                self.assertEqual(len(fixture.writes), 1)

    def test_success_response_id_must_match_and_owned_replay_writes_nothing(self):
        fixture = FixtureContext(response_id=10)
        with self.assertRaises(SkillError):
            ensure_disabled(fixture, FEATURE, MARKER, MISSING)
        self.assertEqual(len(fixture.writes), 1)
        self.assertEqual(ensure_disabled(fixture, FEATURE, MARKER, DISABLED)["writes"], 0)
        self.assertEqual(len(fixture.writes), 1)

    def test_stale_state_and_case_collision_do_not_write(self):
        fixture = FixtureContext(exists=True)
        with self.assertRaises(SkillError):
            ensure_disabled(fixture, FEATURE, MARKER, MISSING)
        self.assertFalse(fixture.writes)
        fixture.spelling = FEATURE.upper()
        with self.assertRaisesRegex(SkillError, "collision"):
            inspect(fixture, FEATURE)

    def test_preflight_requires_approval_before_creating_a_project_flag(self):
        fixture = FixtureContext()
        fixture.classification = "production"
        with self.assertRaises(SkillError) as blocked:
            ensure_disabled(fixture, FEATURE, MARKER, MISSING)
        self.assertEqual(blocked.exception.status, "approval_required")
        self.assertFalse(fixture.writes)

    def test_cli_classifies_uncertain_outcomes_without_parsing_messages_in_adapter(self):
        runner = Flagsmith.__new__(Flagsmith)
        runner.environments = []
        runner.commands = []
        runner.binary = "flagsmith"
        runner.process_env = {}
        with patch("toggle_roll.core.subprocess.run", side_effect=subprocess.TimeoutExpired("flagsmith", 25)):
            with self.assertRaises(CommandTimeout):
                runner._run(["feature", "create"])
        self.assertEqual(runner.commands[-1]["failure"], "cli_timeout")
        with patch("toggle_roll.core.subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "HTTP 503")):
            with self.assertRaises(AmbiguousCommandOutcome):
                runner._run(["feature", "create"])
        with patch("toggle_roll.core.subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "HTTP 409")):
            with self.assertRaises(SkillError) as failure:
                runner._run(["feature", "create"])
            self.assertNotIsInstance(failure.exception, AmbiguousCommandOutcome)


if __name__ == "__main__":
    unittest.main()
