"""Developer-owned checkout gates and portable target isolation, without network access."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock, patch

LAYER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAYER))
import execute
import project_probe
from project_checkout import ProjectCheckout


CONFIG = {"origin": "https://flagsmith.example.test", "organisation_id": 19,
          "project_id": 42, "project_name": "Sample", "environment": "staging", "environment_id": 87,
          "feature": "checkout_v2", "checkout_file": "checkout.py"}
APP = (LAYER.parent / "layer2/eval/fixtures/existing-checkout/checkout.py").read_text()


@contextmanager
def checkout(source=APP, **overrides):
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        (root / ".toggle-roll").mkdir()
        (root / ".toggle-roll/checkout.json").write_text(json.dumps({**CONFIG, **overrides}))
        (root / "checkout.py").write_text(source)
        yield root


class ProjectCheckoutTests(unittest.TestCase):
    def test_application_hash_changes_and_path_cannot_link_outside_repository(self):
        with checkout() as root:
            before = ProjectCheckout.load(root)
            (root / "checkout.py").write_text(APP + "\n")
            self.assertNotEqual(before.public()["sha256"], ProjectCheckout.load(root).public()["sha256"])
            (root / "checkout.py").unlink()
            (root / "checkout.py").symlink_to(LAYER / "execute.py")
            with self.assertRaises(execute.SkillError):
                ProjectCheckout.load(root)
        with checkout(environment="production") as root, self.assertRaises(execute.SkillError):
            ProjectCheckout.load(root)

    def test_management_key_requires_separately_trusted_host_before_calling_cli(self):
        with checkout() as root:
            profile = ProjectCheckout.load(root)
            workflow = execute.normalize(CONFIG | {"percentage": 10}, [execute.PERCENTAGE_ROLLOUT], project=profile)
            with patch.dict(os.environ, {"TOGGLE_ROLL_MANAGEMENT_KEY":"test-only",
                                         "TOGGLE_ROLL_TRUSTED_ORIGIN":"https://another.example.test"}), \
                    patch.object(execute, "EvaluationFlagsmith") as cli:
                self.assertEqual(execute.run(workflow)["write_attempt_count"], 0)
                cli.assert_not_called()
            with patch.dict(os.environ, {"TOGGLE_ROLL_MANAGEMENT_KEY":"test-only",
                                         "TOGGLE_ROLL_TRUSTED_ORIGIN":CONFIG["origin"]}):
                self.assertEqual(profile.credential(), "FLAGSMITH_API_KEY_flagsmith_example_test")

    def test_router_plan_must_match_exact_project_dir_feature_and_scope(self):
        with checkout() as root:
            profile = ProjectCheckout.load(root)
            target = {**CONFIG, "repository": str(root), "percentage": 10}
            plan = {"schema_version": 1, "read_only": True, "missing_facts": [], "status":"planned",
                    "steps":[{"skill_id":execute.PERCENTAGE_ROLLOUT}], "target":target}
            self.assertEqual(execute.from_router(plan, project=profile).project, profile)
            for override in ({"repository":"/elsewhere"}, {"feature":"different"},
                             {"project_id": 2}, {"environment":"production"}, {"percentage":"50"}):
                with self.subTest(override=override), self.assertRaises(execute.SkillError):
                    execute.from_router(plan | {"target":target | override}, project=profile)
            with self.assertRaises(execute.SkillError):
                execute.from_router(plan)

    def test_snapshot_never_exports_raw_values_or_sdk_keys_and_marks_partial_inventory(self):
        with checkout() as root:
            profile = ProjectCheckout.load(root)
            context = Mock()
            context.read.side_effect = [[{"name":"a"},{"name":"archived"}],
                                        [{"feature":"a","type":"standard","enabled":False,"value":"private-value"}]]
            with patch.object(execute,"open_context",return_value=context):
                exported = execute.snapshot(profile, "flagsmith")
            self.assertFalse(exported["environments"]["staging"]["complete"])
            self.assertNotIn("private-value", json.dumps(exported))
            self.assertEqual(exported["environments"]["staging"]["flags"],{"a":{"type":"standard","enabled":False}})

    def test_pinned_live_inventory_drives_router_without_disclosing_traits_or_identities(self):
        cases = [
            ("redacted third-party split", "private-audience", 57, [], "hold_recommended", [45]),
            ("global segment with reserved name", "rollout-f57-e87", None, [], "hold_recommended", [45]),
            ("owned split", "rollout-f57-e87", 57, [], "planned", []),
            ("identity pin", "rollout-f57-e87", 57, [{"identifier": "private-account"}], "hold_recommended", []),
        ]
        router = LAYER.parent / "layer2/skills/toggle-roll-master/scripts/route.py"
        manifest = LAYER.parent / "layer2/eval/fixtures/existing-checkout/pyproject.toml"
        for label, name, owner, identities, status, cited in cases:
            with self.subTest(case=label), checkout() as root:
                profile = ProjectCheckout.load(root)
                context = Mock()
                context.environment.id = profile.environment_id
                context.environment.key = "private-sdk-key"
                rule = execute.rollout.split_rule("10")
                context.read.side_effect = [
                    [{"id": 57, "name": "checkout_v2"}],
                    [{"feature": "checkout_v2", "type": "standard", "enabled": False, "value": "private-value"}],
                    {"environment_default": {"enabled": False}, "segment_overrides": [
                        {"segment": {"id": 45}, "enabled": True, "priority": 1, "value": "private-value"}]},
                    {"id": 45, "name": name, "feature": owner, "rules": rule, "description": "private-description"},
                    identities,
                ]
                with patch.object(execute, "open_context", return_value=context):
                    snapshot = json.dumps(execute.snapshot(profile, "flagsmith"))
                self.assertNotIn("private-", snapshot)
                (root / ".toggle-roll/flagsmith-state.json").write_text(snapshot)
                (root / "pyproject.toml").write_bytes(manifest.read_bytes())
                run = subprocess.run([sys.executable, "-B", str(router), "--repository", str(root), "--request",
                                      "Roll out the new checkout to 10% in staging", "--format", "json"], capture_output=True, text=True)
                self.assertEqual(run.returncode, 2 if status == "hold_recommended" else 0, run.stderr)
                result = json.loads(run.stdout)
                self.assertEqual(result["status"], status)
                if status == "hold_recommended":
                    self.assertEqual(result["hold"]["override_ids"], cited)
                    self.assertEqual(result["steps"], [])
                    with self.assertRaises(execute.SkillError):
                        execute.from_router(result, project=profile)

    def test_application_probe_runs_real_gate_and_validates_identity_feature_and_fallback(self):
        class Unavailable(Exception):
            pass
        class Omitted(Exception):
            pass
        class FakeSDK:
            def __init__(self, **_kw):
                pass
            def close(self):
                pass
            def get_identity_flags(self, identifier, transient):
                assert transient
                return SimpleNamespace(get_flag=lambda _:SimpleNamespace(is_default=False,enabled=identifier=="allow"),
                                       is_feature_enabled=lambda _:identifier=="allow")
        modules={"flagsmith":SimpleNamespace(Flagsmith=FakeSDK),
                 "flagsmith.exceptions":SimpleNamespace(FlagsmithAPIError=Unavailable,FlagsmithFeatureDoesNotExistError=Omitted),
                 "urllib3.util.retry":SimpleNamespace(Retry=lambda **kw:None)}
        request={"mode":"live","origin":CONFIG["origin"], "environment_key":"public-sdk-key","feature":CONFIG["feature"],
                 "source":APP,"enabled_id":"allow","disabled_id":"deny","hide_disabled_flags":False}
        with patch.dict(sys.modules,modules), patch.object(project_probe,"version",return_value="6.6.0"), patch.dict(os.environ,{}):
            result=project_probe.probe(request)
            self.assertEqual(result["status"], "verified")
            self.assertEqual(result["sources"]["anonymous"], "application_guest_default")
            self.assertEqual(result["sources"]["unavailable"], "unavailable")
            for broken in [APP.replace('"checkout_v2"','"other"'), APP.replace("transient=True","transient=False"),
                           APP.replace("current_user.id,",'"another-account",')]:
                with self.subTest(broken=broken):
                    self.assertEqual(project_probe.probe(request | {"source":broken})["code"], "checkout_mismatch")


if __name__ == "__main__":
    unittest.main()
