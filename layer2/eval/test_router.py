"""Acceptance tests for the read-only Layer 2 request router."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


EVAL = Path(__file__).resolve().parent
ROUTE = EVAL.parent / "skills" / "toggle-roll-master" / "scripts" / "route.py"
FIXTURES = EVAL / "fixtures"
ROLLOUT_REQUEST = "Roll out the new checkout to 10% in staging"
ROLLOUT = "flagsmith-percentage-rollout"
CREATE_FLAG = "flagsmith-feature-flags"
REMOTE_CONFIGURATION = "flagsmith-remote-configuration"
SEGMENTATION = "flagsmith-segmentation"
SEARCH_REQUESTS = (
    "Change search page size to 20 in staging",
    "Set results per page to 20 in staging.",
)
BETA_REQUESTS = (
    "Show checkout only to beta users in staging",
    "Limit checkout to beta customers in staging.",
)
SKIP_SATISFIED = ["flagsmith-sdk-integration", CREATE_FLAG]
SKIP_EXISTING = [
    "flagsmith-project-discovery",
    "flagsmith-sdk-integration",
    CREATE_FLAG,
    "flagsmith-segmentation",
]
SKIP_MISSING = [skill_id for skill_id in SKIP_EXISTING if skill_id != CREATE_FLAG]


# The isolated child has its own audit hook. Record even an attempted side
# effect whose exception the router absorbs, so a returned plan cannot mask it.
GUARDED_PLAN = """
import importlib.util
import json
import os
import sys
from pathlib import Path

script, repository, request = sys.argv[1:]
blocked = []
guide_reads = []
mutations = {
    "os.mkdir", "os.rmdir", "os.remove", "os.rename", "os.link", "os.symlink",
    "os.chmod", "os.chown", "os.truncate", "os.utime", "os.setxattr",
    "os.removexattr", "os.mkfifo", "os.mknod",
}
process = {
    "subprocess.Popen", "os.system", "os.posix_spawn", "os.exec",
    "os.fork", "os.forkpty", "pty.spawn",
}
write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def deny_side_effects(event, args):
    opening_for_write = event == "open" and (
        bool(args[2] & write_flags)
        or (isinstance(args[1], str) and any(char in args[1] for char in "wax+"))
    )
    if opening_for_write or event.startswith("socket.") or event in mutations | process:
        blocked.append(event)
        raise RuntimeError("Router attempted a side effect: " + event)


read_text = Path.read_text


def record_text_read(path, *args, **kwargs):
    if path.name == "SKILL.md":
        guide_reads.append(path.parent.name)
    return read_text(path, *args, **kwargs)


sys.addaudithook(deny_side_effects)
Path.read_text = record_text_read
sys.path.insert(0, str(Path(script).parent))
spec = importlib.util.spec_from_file_location("guarded_toggle_roll_route", script)
route = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = route
try:
    spec.loader.exec_module(route)
    plan = route.plan_request(request, Path(repository))
finally:
    if blocked:
        raise SystemExit("Router attempted forbidden events: " + ", ".join(blocked))
print(json.dumps({"plan": plan, "full_skill_reads": guide_reads}))
"""


def snapshot(root):
    """Capture names, modes, timestamps and file digests before and after."""
    entries = {}
    for path in [root, *sorted(root.rglob("*"))]:
        state = path.lstat()
        content = None
        if stat.S_ISREG(state.st_mode):
            content = hashlib.sha256(path.read_bytes()).hexdigest()
        elif stat.S_ISLNK(state.st_mode):
            content = str(path.readlink())
        entries[str(path.relative_to(root))] = (state.st_mode, state.st_mtime_ns, content)
    return entries


class RouterAcceptance(unittest.TestCase):
    def setUp(self):
        self.assertTrue(ROUTE.is_file(), f"Router script missing: {ROUTE}")
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.environment = {
            key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR")
            if key in os.environ
        }

    def repo(self, fixture):
        repository = self.workspace / fixture
        shutil.copytree(FIXTURES / fixture, repository)
        return repository

    def cli(self, repository, request, output_format="json"):
        args = [
            sys.executable, "-B", str(ROUTE), "--repository", str(repository),
            "--request", request,
        ]
        if output_format:
            args.extend(["--format", output_format])
        return subprocess.run(
            args, cwd=self.workspace, env=self.environment,
            capture_output=True, text=True, timeout=30,
        )

    def plan(self, repository, request, exit_code=0):
        before = snapshot(self.workspace)
        guarded = subprocess.run(
            [sys.executable, "-B", "-c", GUARDED_PLAN, str(ROUTE), str(repository), request],
            cwd=self.workspace, env=self.environment,
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(guarded.returncode, 0, guarded.stderr)
        self.assertEqual(snapshot(self.workspace), before)
        cli = self.cli(repository, request)
        self.assertEqual(cli.returncode, exit_code, cli.stderr or cli.stdout)
        self.assertEqual(snapshot(self.workspace), before)
        result = json.loads(cli.stdout)
        guarded_result = json.loads(guarded.stdout)
        self.assertEqual(result, guarded_result["plan"])
        self.assertEqual(guarded_result["full_skill_reads"], result["loaded_instructions"])
        self.assertIs(result["read_only"], True)
        return result

    def assert_plan(self, result, expected_steps, expected_skipped, feature="checkout_v2"):
        self.assertEqual(result["status"], "planned")
        self.assertEqual(result["missing_facts"], [])
        self.assertEqual([step["skill_id"] for step in result["steps"]], expected_steps)
        self.assertEqual([step["skill_id"] for step in result["skipped"]], expected_skipped)
        self.assertEqual(result["loaded_instructions"], expected_steps)
        self.assertEqual(result["target"]["feature"], feature)
        self.assertEqual(result["target"]["environment"], "staging")
        self.assertEqual(result["target"]["origin"], "https://flagsmith.example.test")
        self.assertEqual(result["target"]["project_id"], 42)
        for step in result["steps"]:
            self.assertTrue(step["reason"].strip())
            self.assertTrue(step["evidence"])
            self.assertTrue(step["verification"])
            for item in step["evidence"]:
                self.assertTrue(item["source"].strip())
                self.assertTrue(item["observation"].strip())
            for check in step["verification"]:
                self.assertTrue(check.strip())
        for skipped in result["skipped"]:
            self.assertTrue(skipped["reason"].strip())

    def assert_clarification(self, result, missing_facts):
        self.assertEqual(result["status"], "needs_clarification")
        for field in ("steps", "skipped", "loaded_instructions"):
            self.assertEqual(result[field], [])
        self.assertEqual([item["fact"] for item in result["missing_facts"]], missing_facts)
        for item in result["missing_facts"]:
            self.assertTrue(item["question"].strip())

    def checkout_boolean(self, repository, *evaluation):
        checkout = repository / "checkout.py"
        source = checkout.read_text(encoding="utf-8")
        before, _, body = source.partition("    try:\n")
        _, _, after = body.partition("    except ")
        self.assertTrue(body and after, "Checkout fixture needs a guarded SDK evaluation")
        source = before + "    try:\n" + "".join(f"        {line}\n" for line in evaluation)
        source += "    except " + after
        checkout.write_text(
            source.replace("render_checkout", "checkout_enabled").replace('"classic"', "False"),
            encoding="utf-8",
        )

    def checkout_audience(self, trait, value):
        repository = self.repo("checkout-and-search")
        self.write_checkout_audience(repository, trait, value)
        return repository

    def write_checkout_audience(self, repository, trait, value):
        source = (FIXTURES / "checkout-and-search" / "checkout.py").read_text(encoding="utf-8")
        (repository / "checkout.py").write_text(
            source.replace('{"beta": current_user.account.beta}', f'{{"{trait}": {value}}}'),
            encoding="utf-8",
        )

    def assert_audience_plan(self, repository, audience, trait, requests):
        for request in requests:
            with self.subTest(request=request):
                result = self.plan(repository, request)
                self.assert_plan(result, [SEGMENTATION], SKIP_SATISFIED)
                self.assertEqual(result["target"]["rule"], {"trait": trait, "equals": True})
                self.assertEqual(result["target"]["segment"], f"checkout_v2-{audience}")
                self.assertTrue(any(
                    item["source"].startswith("checkout.py:")
                    for item in result["steps"][0]["evidence"]
                ))

    def test_existing_checkout_routes_only_to_rollout(self):
        result = self.plan(self.repo("existing-checkout"), ROLLOUT_REQUEST)
        self.assert_plan(result, [ROLLOUT], SKIP_EXISTING)
        self.assertEqual(result["target"]["percentage"], "10")

    def test_missing_checkout_plans_flag_before_rollout(self):
        result = self.plan(self.repo("missing-checkout"), ROLLOUT_REQUEST)
        self.assert_plan(result, [CREATE_FLAG, ROLLOUT], SKIP_MISSING)
        self.assertEqual(result["target"]["percentage"], "10")

    def test_search_page_size_routes_to_typed_remote_configuration(self):
        repository = self.repo("checkout-and-search")
        for request in SEARCH_REQUESTS:
            with self.subTest(request=request):
                result = self.plan(repository, request)
                self.assert_plan(result, [REMOTE_CONFIGURATION], SKIP_SATISFIED, "search_page_size")
                self.assertEqual(result["target"]["value_spec"], {"type": "integer", "value": 20})
                self.assertTrue(any(
                    item["source"].startswith("search.py:")
                    for item in result["steps"][0]["evidence"]
                ))

    def test_checkout_routes_to_trusted_beta_segmentation(self):
        repository = self.repo("checkout-and-search")
        for request in BETA_REQUESTS:
            with self.subTest(request=request):
                result = self.plan(repository, request)
                self.assert_plan(result, [SEGMENTATION], SKIP_SATISFIED)
                self.assertEqual(result["target"]["rule"], {"trait": "beta", "equals": True})
                self.assertEqual(result["target"]["segment"], "checkout_v2-beta")
                self.assertTrue(any(
                    item["source"].startswith("checkout.py:")
                    for item in result["steps"][0]["evidence"]
                ))

    def test_checkout_does_not_trust_a_beta_request_parameter(self):
        repository = self.repo("checkout-and-search")
        checkout = repository / "checkout.py"
        source = checkout.read_text(encoding="utf-8")
        checkout.write_text(
            source.replace("def render_checkout(current_user):", "def render_checkout(current_user, request):")
            .replace("current_user.account.beta", 'request.args.get("beta")'),
            encoding="utf-8",
        )
        result = self.plan(repository, BETA_REQUESTS[0], exit_code=2)
        self.assert_clarification(result, ["trait"])
        self.assertNotIn("rule", result["target"])

    def with_overrides(self, repository, overrides, identity_overrides=None):
        snapshot_file = repository / ".toggle-roll" / "flagsmith-state.json"
        state = json.loads(snapshot_file.read_text(encoding="utf-8"))
        flag = state["environments"]["staging"]["flags"]["checkout_v2"]
        state["environments"]["staging"]["id"] = 7
        flag["id"] = 57
        flag["segment_overrides"] = overrides
        if identity_overrides is not None:
            flag["identity_overrides"] = identity_overrides
        snapshot_file.write_text(json.dumps(state), encoding="utf-8")
        return repository

    PILOT = {"id": 47, "name": "pilot", "enabled": True, "priority": 0, "precedence_review": None,
             "rule": {"type": "ALL", "conditions": [{"property": "pilot", "operator": "EQUAL", "value": "true"}]}}

    def test_competing_pilot_override_recommends_hold(self):
        repository = self.with_overrides(self.repo("existing-checkout"), [self.PILOT])
        result = self.plan(repository, ROLLOUT_REQUEST, exit_code=2)
        self.assertEqual(result["status"], "hold_recommended")
        self.assertEqual(result["steps"], [])
        self.assertEqual(result["missing_facts"], [])
        self.assertEqual(result["hold"]["reason_code"], "override_precedence")
        self.assertEqual(result["hold"]["override_ids"], [47])
        self.assertIn("override 47 (pilot)", result["hold"]["reason"])
        self.assertTrue(result["hold"]["question"].strip())
        self.assertTrue(any(item["source"].startswith("flagsmith-percentage-rollout/SKILL.md:")
                            for item in result["hold"]["evidence"]))
        self.assertEqual(result["loaded_instructions"], [ROLLOUT])

    def test_identity_overrides_recommend_hold(self):
        repository = self.with_overrides(self.repo("existing-checkout"), [], identity_overrides=[{"identifier": "acct-1"}])
        result = self.plan(repository, ROLLOUT_REQUEST, exit_code=2)
        self.assertEqual(result["status"], "hold_recommended")
        self.assertEqual(result["hold"]["override_ids"], [])
        self.assertIn("identity override", result["hold"]["reason"])

    def test_own_rollout_segment_or_reviewed_or_disabled_override_still_plans(self):
        own = {"id": 45, "name": "rollout-f57-e7", "feature_id": 57, "enabled": True, "priority": 0, "precedence_review": None,
               "rule": {"type": "ALL", "conditions": [{"property": "$.identity.identifier",
                                                         "operator": "PERCENTAGE_SPLIT", "value": "10"}]}}
        cases = {
            "own rollout": [own],
            "reviewed": [{**self.PILOT, "precedence_review": "Pilot keeps priority 0; rollout applies to everyone else."}],
            "disabled": [{**self.PILOT, "enabled": False}],
        }
        for name, overrides in cases.items():
            with self.subTest(case=name):
                repository = self.workspace / name.replace(" ", "-")
                shutil.copytree(FIXTURES / "existing-checkout", repository)
                result = self.plan(self.with_overrides(repository, overrides), ROLLOUT_REQUEST)
                self.assert_plan(result, [ROLLOUT], SKIP_EXISTING)
                self.assertNotIn("hold", result)

        for name, change in (("other percentage segment", {"name": "experiment"}),
                             ("different environment", {"name": "rollout-f57-e9"}),
                             ("global segment", {"feature_id": None}),
                             ("unverified owner", {"feature_id": 91})):
            with self.subTest(case=name):
                repository = self.workspace / name.replace(" ", "-")
                shutil.copytree(FIXTURES / "existing-checkout", repository)
                result = self.plan(self.with_overrides(repository, [{**own, **change}]), ROLLOUT_REQUEST, exit_code=2)
                self.assertEqual(result["status"], "hold_recommended")
                self.assertEqual(result["hold"]["override_ids"], [45])

    def test_missing_override_reference_requests_fresh_inventory(self):
        repository = self.with_overrides(self.repo("existing-checkout"), [{"enabled": True}])
        result = self.plan(repository, ROLLOUT_REQUEST, exit_code=2)
        self.assert_clarification(result, ["override_inventory"])

    def test_hold_markdown_names_the_override(self):
        repository = self.with_overrides(self.repo("existing-checkout"), [self.PILOT])
        completed = subprocess.run([sys.executable, "-B", str(ROUTE), "--repository", str(repository),
                                    "--request", ROLLOUT_REQUEST, "--format", "markdown"],
                                   capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertIn("## Hold recommended", completed.stdout)
        self.assertIn("override 47 (pilot)", completed.stdout)

    def test_missing_target_environment_requests_clarification(self):
        result = self.plan(
            self.repo("existing-checkout"), "Roll out the new checkout to 10%", exit_code=2,
        )
        self.assert_clarification(result, ["environment"])

    def test_incomplete_snapshot_asks_for_flag_evidence(self):
        repository = self.repo("missing-checkout")
        snapshot_file = repository / ".toggle-roll" / "flagsmith-state.json"
        state = json.loads(snapshot_file.read_text(encoding="utf-8"))
        state["aliases"]["checkout"] = "checkout_v2"
        state["environments"]["staging"]["complete"] = False
        snapshot_file.write_text(json.dumps(state), encoding="utf-8")
        for request in (ROLLOUT_REQUEST, "Roll out checkout to 10% in staging"):
            with self.subTest(request=request):
                result = self.plan(repository, request, exit_code=2)
                self.assert_clarification(result, ["flag"])
                self.assertEqual(result["target"]["feature"], "checkout_v2")

    def test_directly_returned_checkout_check_routes_to_rollout(self):
        repository = self.repo("existing-checkout")
        self.checkout_boolean(
            repository,
            'return client.get_identity_flags(current_user.id, transient=True).is_feature_enabled("checkout_v2")',
        )
        for request in (ROLLOUT_REQUEST, "Roll out the new checkout to 10 percent in staging."):
            with self.subTest(request=request):
                result = self.plan(repository, request)
                self.assert_plan(result, [ROLLOUT], SKIP_EXISTING)
                self.assertEqual(result["target"]["percentage"], "10")

    def test_assigned_then_returned_checkout_check_routes_to_rollout(self):
        repository = self.repo("existing-checkout")
        self.checkout_boolean(
            repository,
            "flags = client.get_identity_flags(current_user.id, transient=True)",
            'enabled = flags.is_feature_enabled("checkout_v2")',
            "return enabled",
        )
        result = self.plan(repository, ROLLOUT_REQUEST)
        self.assert_plan(result, [ROLLOUT], SKIP_EXISTING)
        self.assertEqual(result["target"]["percentage"], "10")

    def test_unused_checkout_check_does_not_prove_a_gate(self):
        repository = self.repo("existing-checkout")
        self.checkout_boolean(
            repository,
            "flags = client.get_identity_flags(current_user.id, transient=True)",
            'enabled = flags.is_feature_enabled("checkout_v2")',
            "return False",
        )
        result = self.plan(repository, ROLLOUT_REQUEST, exit_code=2)
        self.assertEqual(result["status"], "needs_clarification")
        self.assertIn("gate", [item["fact"] for item in result["missing_facts"]])
        for field in ("steps", "skipped", "loaded_instructions"):
            self.assertEqual(result[field], [])
        self.assertNotIn("gate", result.get("confirmed_evidence", {}))

    def test_checkout_targets_a_trusted_enterprise_check(self):
        repository = self.checkout_audience("enterprise", 'current_user.account.tier == "enterprise"')
        self.assert_audience_plan(repository, "enterprise", "enterprise", (
            "Show checkout only to enterprise users in staging",
            "Limit checkout to enterprise customers in staging.",
        ))

    def test_checkout_targets_a_trusted_internal_trait(self):
        repository = self.checkout_audience("internal", "current_user.account.internal")
        self.assert_audience_plan(repository, "internal", "internal", (
            "Show checkout only to internal users in staging",
            "Limit checkout to internal customers in staging.",
        ))

    def test_checkout_targets_a_trusted_vip_trait(self):
        repository = self.checkout_audience("vip", "current_user.account.vip")
        self.assert_audience_plan(repository, "vip", "vip", (
            "Show checkout only to VIP users in staging",
            "Limit checkout to vip customers in staging.",
        ))

    def test_checkout_audience_with_no_environment_asks_only_for_environment(self):
        repository = self.checkout_audience("internal", "current_user.account.internal")
        result = self.plan(repository, "Show checkout only to internal users", exit_code=2)
        self.assert_clarification(result, ["environment"])
        self.assertNotIn("environment", result["target"])
        self.assertNotIn("rule", result["target"])

    def test_checkout_does_not_assume_a_generic_tier_is_enterprise(self):
        repository = self.checkout_audience("tier", "current_user.account.tier")
        result = self.plan(repository, "Show checkout only to enterprise users in staging", exit_code=2)
        self.assert_clarification(result, ["trait"])
        self.assertNotIn("rule", result["target"])

    def test_scoped_requests_do_not_plan_a_conflicting_change(self):
        repository = self.repo("checkout-and-search")
        with self.subTest(conflict="quoted string for an integer setting"):
            result = self.plan(repository, 'Set search_page_size to "20" in staging', exit_code=2)
            self.assert_clarification(result, ["value_spec"])
            self.assertNotIn("value_spec", result["target"])
        with self.subTest(conflict="two target environments"):
            result = self.plan(repository, "Restrict checkout to beta users in staging and production", exit_code=2)
            self.assert_clarification(result, ["environment"])
            self.assertNotIn("environment", result["target"])
        with self.subTest(conflict="explicit negation"):
            result = self.plan(repository, "Do not restrict checkout to beta users in staging")
            self.assertEqual(result["status"], "unrelated")
            for field in ("steps", "skipped", "loaded_instructions", "missing_facts"):
                self.assertEqual(result[field], [])
        for predicate in ('current_user.account.tier == "free"', 'current_user.account.tier != "enterprise"'):
            with self.subTest(conflict=predicate):
                self.write_checkout_audience(repository, "enterprise", predicate)
                result = self.plan(repository, "Show checkout only to enterprise users in staging", exit_code=2)
                self.assert_clarification(result, ["trait"])
                self.assertNotIn("rule", result["target"])

    def test_banner_message_routes_to_typed_string_remote_configuration(self):
        repository = self.repo("checkout-and-search")
        inventory = repository / ".toggle-roll" / "flagsmith-state.json"
        state = json.loads(inventory.read_text(encoding="utf-8"))
        state["aliases"]["welcome banner"] = "banner_message"
        state["environments"]["staging"]["flags"]["banner_message"] = {
            "type": "standard", "enabled": True, "value": "Welcome",
        }
        inventory.write_text(json.dumps(state), encoding="utf-8")
        source = (repository / "search.py").read_text(encoding="utf-8")
        (repository / "banner.py").write_text(
            source.replace("Read the search result page size with an integer fallback.",
                           "Read the welcome banner with a text fallback.")
            .replace("search_page_size", "banner_message")
            .replace("type(raw) is int", "isinstance(raw, str)")
            .replace("return 10", 'return "Welcome"'),
            encoding="utf-8",
        )
        for request in (
            'Set banner_message to "Welcome back" in staging',
            "Update welcome banner to 'Welcome back' in staging.",
        ):
            with self.subTest(request=request):
                result = self.plan(repository, request)
                self.assert_plan(result, [REMOTE_CONFIGURATION], SKIP_SATISFIED, "banner_message")
                self.assertEqual(result["target"]["value_spec"], {"type": "string", "value": "Welcome back"})
                self.assertTrue(any(
                    item["source"].startswith("banner.py:")
                    for item in result["steps"][0]["evidence"]
                ))

    def test_direct_banner_read_preserves_evidence_and_quoted_value(self):
        repository = self.repo("checkout-and-search")
        (repository / "banner.py").write_text(
            'from flagsmith import Flagsmith\n\n'
            'def banner():\n'
            '    client = Flagsmith(environment_key="fixture")\n'
            '    return client.get_environment_flags().get_feature_value("banner_message") or "Welcome"\n',
            encoding="utf-8",
        )
        inventory = repository / ".toggle-roll" / "flagsmith-state.json"
        state = json.loads(inventory.read_text(encoding="utf-8"))
        staging = state["environments"]["staging"]
        staging["complete"] = False
        inventory.write_text(json.dumps(state), encoding="utf-8")
        request = 'Set `banner_message` in staging to "Welcome back in production!"'
        partial = self.plan(repository, request, exit_code=2)
        self.assert_clarification(partial, ["flag"])
        self.assertEqual(partial["target"]["feature"], "banner_message")
        self.assertTrue(partial["confirmed_evidence"]["config"][0]["source"].startswith("banner.py:"))

        staging["flags"]["banner_message"] = {"type": "standard", "enabled": True}
        inventory.write_text(json.dumps(state), encoding="utf-8")
        ready = self.plan(repository, request)
        self.assert_plan(ready, [REMOTE_CONFIGURATION], SKIP_SATISFIED, "banner_message")
        self.assertEqual(ready["target"]["value_spec"], {"type": "string", "value": "Welcome back in production!"})
        self.assertTrue(any("before changing" in check for check in ready["steps"][0]["verification"]))

        unscoped = self.plan(repository, 'Set banner_message to "Welcome back in staging"', exit_code=2)
        self.assert_clarification(unscoped, ["environment"])

    def test_partial_inventory_preserves_confirmed_checkout_code_facts(self):
        repository = self.repo("checkout-and-search")
        self.checkout_boolean(
            repository,
            'return client.get_identity_flags(current_user.id, transient=True).is_feature_enabled("checkout_v2")',
        )
        inventory = repository / ".toggle-roll" / "flagsmith-state.json"
        state = json.loads(inventory.read_text(encoding="utf-8"))
        state["aliases"]["new checkout"] = "checkout_v2"
        staging = state["environments"]["staging"]
        staging["complete"] = False
        del staging["flags"]["checkout_v2"]
        inventory.write_text(json.dumps(state), encoding="utf-8")
        for request in (ROLLOUT_REQUEST, "Roll out checkout to 10% in staging"):
            with self.subTest(request=request):
                result = self.plan(repository, request, exit_code=2)
                self.assert_clarification(result, ["flag"])
                self.assertEqual(result["target"]["feature"], "checkout_v2")
                for fact in ("sdk", "identity", "gate"):
                    self.assertTrue(any(
                        item["source"].startswith("checkout.py:") and item["observation"].strip()
                        for item in result["confirmed_evidence"][fact]
                    ), f"Missing confirmed {fact} evidence")

    def test_unrelated_request_does_not_load_skills(self):
        repository = self.repo("existing-checkout")
        for request in ("Translate the release notes to French.", 'Set the release notes title to "Coming soon".'):
            with self.subTest(request=request):
                result = self.plan(repository, request)
                self.assertEqual(result["status"], "unrelated")
                for field in ("steps", "skipped", "loaded_instructions", "missing_facts"):
                    self.assertEqual(result[field], [])

    def test_human_output_formats_are_read_only(self):
        repository = self.repo("existing-checkout")
        before = snapshot(self.workspace)
        markdown = self.cli(repository, ROLLOUT_REQUEST, "markdown")
        both = self.cli(repository, ROLLOUT_REQUEST, output_format=None)
        self.assertEqual(markdown.returncode, 0, markdown.stderr)
        self.assertEqual(both.returncode, 0, both.stderr)
        self.assertIn(ROLLOUT, markdown.stdout)
        self.assertIn(markdown.stdout.strip(), both.stdout)
        self.assertRegex(both.stdout, r'"status"\s*:\s*"planned"')
        self.assertEqual(snapshot(self.workspace), before)


if __name__ == "__main__":
    unittest.main()
