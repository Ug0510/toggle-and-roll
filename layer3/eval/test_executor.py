"""Offline regressions for the staging-only Layer 3 workflow executor."""

import os
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch


LAYER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAYER))
import execute  # noqa: E402
import checkout_verification  # noqa: E402
from toggle_roll.core import AmbiguousCommandOutcome  # noqa: E402


ORIGIN = "https://flagsmith.udit-gupta.com"
FEATURE_FLAGS = "flagsmith-feature-flags"
ROLLOUT = "flagsmith-percentage-rollout"
EXISTING = "checkout_v2"
NEW = "l3_checkout_new"
FEATURE_ID = 41
SEGMENT_ID = 73
OPEN_CONTEXT = execute.open_context


def target(feature=EXISTING, environment="staging"):
    return {
        "origin": ORIGIN,
        "project_id": 2,
        "environment": environment,
        "environment_class": "staging",
        "feature": feature,
        "percentage": 10,
    }


def router_plan(scope, skills):
    return {
        "schema_version": 1,
        "status": "planned",
        "read_only": True,
        "target": {**scope, "repository": str(LAYER.parent)},
        "steps": [{"skill_id": skill} for skill in skills],
        "missing_facts": [],
        "skipped": [],
    }


def rollout_state(*changes, digest="a" * 64, segment_id=SEGMENT_ID):
    return {
        "skill": ROLLOUT,
        "feature": {"id": FEATURE_ID},
        "segment": {"id": segment_id},
        "changes": list(changes),
        "percentage": "10",
        "before": {"percentage": "10", "override_enabled": not changes},
    }, digest


class FakeContext:
    def __init__(self, backend):
        self.backend = backend
        self.origin = ORIGIN
        self.project_id = 2
        self.version = "flagsmith version v2.0.0"
        self.environment = SimpleNamespace(id=7, name="staging", key="synthetic-sdk-key")
        self.classification = "staging"
        self.commands = []
        self.write_attempts = []

    def target(self):
        return {
            "origin": self.origin,
            "project_id": self.project_id,
            "environment": {"id": self.environment.id, "name": self.environment.name},
            "classification": self.classification,
        }

    def result(self, skill, status, **fields):
        return {
            "skill": skill,
            "status": status,
            "target": self.target(),
            "commands": self.commands,
            **fields,
        }

    def read(self, *args, environment=None):
        self.commands.append({"argv": ["flagsmith", *args], "exit_code": 0})
        self.backend["events"].append(args)
        feature = self.backend["feature"]
        if args == ("project", "get", "2"):
            return {"id": 2, "name": "Layer 1 Evaluation", "organisation": 2}
        if args == ("feature", "list", "--include-archived"):
            return [dict(feature)] if feature else []
        if not feature:
            raise AssertionError(f"Unexpected read for absent feature: {args}")
        if args == ("api", f"api/v1/projects/2/features/{FEATURE_ID}/", "--method", "GET"):
            return {
                "id": FEATURE_ID,
                "name": feature["name"],
                "description": feature["description"],
                "project": 2,
                "type": "STANDARD",
                "default_enabled": False,
                "is_archived": False,
            }
        if args == (
            "api", f"api/__future__/environments/{self.environment.key}/features/{FEATURE_ID}/",
            "--method", "GET",
        ):
            return {"environment_default": {"enabled": False}}
        raise AssertionError(f"Unexpected read: {args}")

    def command(self, *args):
        if (
            not self.writes_allowed or args[:3] != ("feature", "create", NEW)
            or len(args) != 5 or args[3] != "--description"
            or self.backend["feature"] is not None
        ):
            raise AssertionError(f"Unexpected write: {args}")
        self.backend["events"].append(args)
        self.commands.append({"argv": ["flagsmith", *args]})
        self.write_attempts.append({"operation": "feature create", "outcome": "unconfirmed"})
        if self.backend["create_applied"]:
            self.backend["feature"] = {
                "id": FEATURE_ID, "name": NEW, "type": "standard", "enabled": False,
                "description": args[4],
            }
        raise AmbiguousCommandOutcome("The simulated CLI did not receive a response.")


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.backend = {
            "feature": {"id": FEATURE_ID, "name": EXISTING, "type": "standard",
                        "enabled": False, "description": ""},
            "events": [],
        }
        self.contexts = []
        self.open_context = self.mock(execute, "open_context", side_effect=self.new_context)
        self.inspect_rollout = self.mock(execute.rollout, "inspect", return_value=rollout_state())
        self.run_rollout = self.mock(
            execute.rollout, "run", return_value={"skill": ROLLOUT, "status": "verified"},
        )
        self.checkout = self.mock(execute, "verify_checkout", return_value={"passed": True})

    def mock(self, owner, name, **kwargs):
        patcher = patch.object(owner, name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def new_context(self, workflow, binary):
        context = FakeContext(self.backend)
        self.contexts.append(context)
        return context

    def assert_zero_writes(self, report):
        self.assertEqual(report["write_attempt_count"], 0)
        self.assertEqual(report["write_count"], 0)
        self.assertTrue(all(not context.write_attempts for context in self.contexts))

    def test_manual_and_router_normalize_to_the_same_workflow_and_plan(self):
        manual = execute.normalize(target(), [ROLLOUT])
        routed = execute.from_router(router_plan(target(), [ROLLOUT]))
        self.assertEqual(manual, routed)

        manual_plan = execute.run(manual)
        routed_plan = execute.run(routed)
        self.assertEqual(manual_plan["status"], "planned")
        self.assertEqual(routed_plan["status"], "planned")
        self.assertEqual(manual_plan["plan"], routed_plan["plan"])
        self.assertEqual(manual_plan["plan_sha256"], routed_plan["plan_sha256"])
        self.assert_zero_writes(manual_plan)
        self.assert_zero_writes(routed_plan)
        self.run_rollout.assert_not_called()
        self.checkout.assert_not_called()

    def test_stale_digest_stops_before_mutation_or_checkout(self):
        workflow = execute.normalize(target(), [ROLLOUT])
        self.inspect_rollout.return_value = rollout_state("enable_environment_override")
        preview = execute.run(workflow)
        self.assertEqual(preview["status"], "planned")

        self.inspect_rollout.return_value = rollout_state("enable_environment_override", digest="b" * 64)
        approved = execute.run(workflow, apply=True, expected_plan=preview["plan_sha256"])
        self.assertEqual(approved["status"], "approval_required")
        self.assertNotEqual(approved["plan_sha256"], preview["plan_sha256"])
        self.assert_zero_writes(approved)
        self.run_rollout.assert_not_called()
        self.checkout.assert_not_called()

    def test_missing_reviewed_digest_stops_before_mutation(self):
        workflow = execute.normalize(target(), [ROLLOUT])
        self.inspect_rollout.return_value = rollout_state("enable_environment_override")
        result = execute.run(workflow, apply=True)
        self.assertEqual(result["status"], "approval_required")
        self.assert_zero_writes(result)
        self.run_rollout.assert_not_called()
        self.checkout.assert_not_called()

    def test_feature_flags_failure_stops_before_rollout(self):
        workflow = execute.normalize(target(NEW), [FEATURE_FLAGS, ROLLOUT])
        self.backend["feature"] = None
        failure = self.mock(
            execute.feature_flags, "ensure_disabled",
            return_value={"skill": FEATURE_FLAGS, "status": "failed"},
        )
        preview = execute.run(workflow)
        result = execute.run(workflow, apply=True, expected_plan=preview["plan_sha256"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(
            [(step["skill"], step["status"]) for step in result["steps"]],
            [(FEATURE_FLAGS, "failed")],
        )
        failure.assert_called_once()
        self.inspect_rollout.assert_not_called()
        self.run_rollout.assert_not_called()
        self.checkout.assert_not_called()
        self.assert_zero_writes(result)

    def test_rollout_terminal_status_is_not_retried_or_checked_out(self):
        workflow = execute.normalize(target(), [ROLLOUT])
        for status in ("failed", "approval_required", "inconclusive"):
            with self.subTest(status=status):
                self.run_rollout.reset_mock()
                self.run_rollout.return_value = {"skill": ROLLOUT, "status": status}
                result = execute.run(workflow, apply=True)
                self.assertEqual(result["status"], status)
                self.assertEqual(
                    [(step["skill"], step["status"]) for step in result["steps"]],
                    [(ROLLOUT, status)],
                )
                self.assertNotIn("checkout", result)
                self.run_rollout.assert_called_once()
                self.checkout.assert_not_called()
                self.assert_zero_writes(result)

    def test_inconclusive_rollout_preserves_acknowledged_write_and_recovery_state(self):
        workflow = execute.normalize(target(), [ROLLOUT])
        self.inspect_rollout.return_value = rollout_state("enable_environment_override")
        preview = execute.run(workflow)
        self.assert_zero_writes(preview)
        readback = {"segment_id": SEGMENT_ID, "percentage": "10", "override_enabled": True}
        rollback = {**readback, "override_enabled": False}
        attempt = {"operation": "flag update", "outcome": "acknowledged"}
        command = {
            "argv": [
                "flagsmith", "flag", "update", str(FEATURE_ID), "--segment", str(SEGMENT_ID),
                "--enable", "--yes",
            ],
            "exit_code": 0,
        }
        expected = {"segment": {"id": SEGMENT_ID}, "percentage": "10", "override_enabled": True}

        def apply_with_one_sided_sample(context, args):
            self.assertTrue(context.writes_allowed)
            self.assertEqual(args.mode, "apply")
            context.write_attempts.append(attempt)
            context.commands.append(command)
            args.on_configuration_written(expected)
            self.assertFalse(context.writes_allowed)
            return context.result(
                ROLLOUT, "inconclusive", readback=readback, rollback=rollback,
                verification={"enabled": 0, "disabled": args.samples, "stable": True},
            )

        self.run_rollout.side_effect = apply_with_one_sided_sample
        confirmed = []
        result = execute.run(workflow, apply=True, expected_plan=preview["plan_sha256"], on_confirmed=confirmed.append)

        self.assertEqual(result["status"], "inconclusive")
        self.assertEqual([(step["skill"], step["status"]) for step in result["steps"]],
                         [(ROLLOUT, "inconclusive")])
        self.assertEqual(result["steps"][0]["readback"], readback)
        self.assertEqual(result["steps"][0]["rollback"], rollback)
        self.assertEqual(result["write_attempts"], [attempt])
        self.assertEqual(result["write_attempt_count"], 1)
        self.assertEqual(result["write_count"], 1)
        self.assertEqual(result["unconfirmed_write_count"], 0)
        self.assertEqual(confirmed, [{"expected_configuration": expected, "write_count": 1,
                                      "write_attempt_count": 1, "unconfirmed_write_count": 0}])
        self.assertEqual(result["commands"].count(command), 1)
        self.assertNotIn("checkout", result)
        self.run_rollout.assert_called_once()
        self.checkout.assert_not_called()

    def test_owned_rollout_replay_is_a_verified_zero_write_operation(self):
        workflow = execute.normalize(target(), [ROLLOUT])
        preview = execute.run(workflow)
        first = execute.run(workflow, apply=True)
        second = execute.run(workflow, apply=True)
        for report in (first, second):
            self.assertEqual(report["status"], "verified")
            self.assertIs(report["checkout"]["passed"], True)
            self.assertEqual(report["plan_sha256"], preview["plan_sha256"])
            self.assert_zero_writes(report)
        self.assertEqual(first["plan"], second["plan"])
        self.assertEqual(self.run_rollout.call_count, 2)
        self.assertEqual(self.checkout.call_count, 2)

    def test_preflight_denial_stops_before_inspection_or_verification(self):
        workflow = execute.normalize(target(), [ROLLOUT])
        self.open_context.side_effect = OPEN_CONTEXT
        context = self.new_context(workflow, "flagsmith")
        context.environment.id = 8
        with (
            patch.dict(os.environ, {execute.EVALUATION_KEY: "synthetic-evaluation-key"}),
            patch.object(execute, "EvaluationFlagsmith", return_value=context),
        ):
            result = execute.run(workflow, apply=True)
        self.assertEqual(result["status"], "failed")
        self.assertIn("did not match evaluation staging", result["error"])
        self.assertEqual(self.backend["events"], [("project", "get", "2")])
        self.assert_zero_writes(result)
        self.inspect_rollout.assert_not_called()
        self.run_rollout.assert_not_called()
        self.checkout.assert_not_called()

    def test_unsupported_skill_and_production_are_rejected_before_opening_context(self):
        with self.assertRaises((ValueError, execute.SkillError)):
            execute.normalize(target(), ["flagsmith-segmentation"])
        with self.assertRaises((ValueError, execute.SkillError)):
            execute.normalize(target(environment="Production"), [ROLLOUT])
        with self.assertRaises((ValueError, execute.SkillError)):
            execute.from_router(router_plan(target(), [ROLLOUT, FEATURE_FLAGS]))
        self.open_context.assert_not_called()

    def test_ambiguous_create_is_reconciled_and_replay_never_creates_again(self):
        workflow = execute.normalize(target(NEW), [FEATURE_FLAGS, ROLLOUT])
        self.backend.update(feature=None, create_applied=True)
        self.inspect_rollout.return_value = rollout_state(
            "create_feature_specific_segment", "enable_environment_override", segment_id=None,
        )
        preview = execute.run(workflow)
        self.assertEqual(preview["status"], "planned")
        self.assert_zero_writes(preview)
        self.inspect_rollout.assert_not_called()

        verified = execute.run(workflow, apply=True, expected_plan=preview["plan_sha256"])
        self.assertEqual(verified["status"], "verified")
        self.assertEqual(
            [(step["skill"], step["status"]) for step in verified["steps"]],
            [(FEATURE_FLAGS, "verified"), (ROLLOUT, "verified")],
        )
        flag_result = verified["steps"][0]
        self.assertEqual(flag_result["recovery"], "confirmed_after_ambiguous_create")
        self.assertEqual(
            flag_result["readback"], {"feature": NEW, "state": "disabled", "feature_id": FEATURE_ID},
        )
        self.assertEqual(verified["write_attempt_count"], 1)
        self.assertEqual(verified["write_count"], 1)
        self.assertEqual(verified["unconfirmed_write_count"], 0)
        self.assertEqual(verified["write_attempts"], [
            {"operation": "feature create", "outcome": "confirmed_by_readback"},
        ])
        self.run_rollout.assert_called_once()
        self.checkout.assert_called_once()

        create = ("feature", "create", NEW, "--description", execute.ownership_marker(workflow))
        events = self.backend["events"]
        self.assertEqual(events[events.index(create) + 1:], [
            ("feature", "list", "--include-archived"),
            ("api", f"api/v1/projects/2/features/{FEATURE_ID}/", "--method", "GET"),
            ("api", f"api/__future__/environments/synthetic-sdk-key/features/{FEATURE_ID}/",
             "--method", "GET"),
        ])

        self.inspect_rollout.return_value = rollout_state()
        replay = execute.run(workflow, apply=True)
        self.assertEqual(replay["status"], "verified")
        self.assertEqual(replay["steps"][0]["writes"], 0)
        self.assertEqual(replay["write_attempt_count"], 0)
        self.assertEqual(replay["write_count"], 0)
        self.assertEqual(events.count(create), 1)

    def test_unresolved_create_stops_without_a_retry(self):
        workflow = execute.normalize(target(NEW), [FEATURE_FLAGS, ROLLOUT])
        self.backend.update(feature=None, create_applied=False)
        preview = execute.run(workflow)
        result = execute.run(workflow, apply=True, expected_plan=preview["plan_sha256"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual([(step["skill"], step["status"]) for step in result["steps"]],
                         [(FEATURE_FLAGS, "failed")])
        self.assertEqual(result["write_attempt_count"], 1)
        self.assertEqual(result["write_count"], 0)
        self.assertEqual(result["unconfirmed_write_count"], 1)
        self.assertEqual(self.backend["events"][-1], ("feature", "list", "--include-archived"))
        self.inspect_rollout.assert_not_called()
        self.run_rollout.assert_not_called()
        self.checkout.assert_not_called()

    def test_recheck_distinguishes_checkout_mismatch_from_unavailable_sdk(self):
        feature = "l4d_" + "a" * 24
        self.backend["feature"]["name"] = feature
        workflow = execute.normalize(target(feature), [ROLLOUT], evaluation_fixture=True)
        self.backend["feature"]["description"] = execute.ownership_marker(workflow)
        scope = {"origin": ORIGIN, "project_id": 2, "environment": {"id": 7, "name": "staging"},
                 "classification": "staging"}
        saved = {"target": scope, "feature": {"id": FEATURE_ID, "name": feature},
                 "segment": {"id": SEGMENT_ID, "name": f"rollout-f{FEATURE_ID}-e7"},
                 "percentage": "10", "override_enabled": True, "hide_disabled_flags": False}
        self.inspect_rollout.return_value = ({
            "skill": ROLLOUT, "target": scope, "feature": saved["feature"], "segment": saved["segment"],
            "percentage": "10", "before": {"percentage": "10", "override_enabled": True},
            "changes": [], "hide_disabled_flags": False,
        }, "a" * 64)

        def sample(_context, _flag, _percent, count, _hidden, *, timings, sample_offset):
            self.assertEqual(sample_offset, 48)
            timings["signed_in_sampling"] = 0.1
            return "verified", {"anonymous_enabled": False, "enabled": 1, "disabled": count - 1, "stable": True,
                                "enabled_sample_indices": [0], "sample_offset": sample_offset}

        real_verify = checkout_verification.verify_checkout
        self.checkout.side_effect = real_verify

        class SDKUnavailable(Exception):
            pass

        class FlagOmitted(Exception):
            pass

        class SDK:
            mode = "verified"
            identities = []

            def __init__(self, *, api_url, **_kwargs):
                self.offline = api_url == checkout_verification.OFFLINE_API

            def close(self):
                pass

            def get_environment_flags(self):
                return self.flags(False)

            def get_identity_flags(self, identity, *, transient):
                assert transient
                if self.offline or self.mode == "unavailable":
                    raise SDKUnavailable
                self.identities.append(identity)
                return self.flags(self.mode == "verified" and identity == "toggle-roll-check-48")

            @staticmethod
            def flags(enabled):
                return SimpleNamespace(get_flag=lambda _feature: SimpleNamespace(is_default=False, enabled=enabled))

        modules = {"flagsmith": SimpleNamespace(Flagsmith=SDK),
                   "flagsmith.exceptions": SimpleNamespace(FlagsmithAPIError=SDKUnavailable,
                                                           FlagsmithFeatureDoesNotExistError=FlagOmitted),
                   "urllib3.util.retry": SimpleNamespace(Retry=lambda **_kwargs: None)}
        with (patch.dict(sys.modules, modules), patch.object(execute.rollout, "evaluate", side_effect=sample),
              patch.object(checkout_verification, "version", return_value=checkout_verification.SDK_VERSION)):
            for mode, status, code in (("mismatch", "contradicted", "checkout_mismatch"),
                                       ("unavailable", "incomplete", "sdk_unavailable"),
                                       ("verified", "verified", "verified")):
                with self.subTest(mode=mode):
                    SDK.mode = mode
                    SDK.identities.clear()
                    result = execute.recheck(workflow, saved)
                    diagnostic = result["verification"]
                    self.assertEqual((diagnostic["status"], diagnostic["code"], diagnostic["phase"]),
                                     (status, code, "checkout_behavior"))
                    self.assertGreaterEqual(diagnostic["timings_seconds"]["total"], 0.1)
                    self.assertEqual(result["expected_configuration"], saved)
                    self.assert_zero_writes(result)
                    if mode == "mismatch":
                        self.assertEqual(diagnostic["evidence"]["expected"], "new-checkout")
                        self.assertEqual(diagnostic["evidence"]["observed"], {"signed_in_enabled": "classic"})
                    if mode == "verified":
                        self.assertEqual(SDK.identities, ["toggle-roll-check-48", "toggle-roll-check-49"] * 2)
                        self.assertEqual(result["checkout"]["observed"]["anonymous"], "classic")


if __name__ == "__main__":
    unittest.main()
