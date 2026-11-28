"""Local regression checks for the approval and credential boundaries."""

import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

LAYER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(LAYER))
from toggle_roll.core import SkillError, plan_hash, require_approval
from toggle_roll.troubleshooting import lookup


class SafetyTests(unittest.TestCase):
    def test_protected_plan_requires_exact_private_approval(self):
        reference = plan_hash({"project": 2, "environment": "Production", "percentage": "20"})
        with self.assertRaises(SkillError) as missing:
            require_approval("production", reference, None)
        self.assertEqual(missing.exception.status, "approval_required")
        with TemporaryDirectory() as directory:
            approval = Path(directory) / "approval.json"
            approval.write_text(json.dumps({"plan_sha256": reference, "approved_by": "fixture operator"}))
            approval.chmod(0o600)
            require_approval("production", reference, approval)
            with self.assertRaises(SkillError):
                require_approval("production", plan_hash({"project": 3}), approval)
            approval.chmod(0o644)
            with self.assertRaises(SkillError):
                require_approval("production", reference, approval)

    def test_scanner_redacts_host_scoped_cli_access_tokens(self):
        path = LAYER / "skills/flagsmith-security-audit/scripts/check_credentials.py"
        spec = importlib.util.spec_from_file_location("credential_scan", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            token = "toggled-synthetic-token-value-933589"
            (root / "client.ts").write_text(
                f'const VITE_FLAGSMITH_ACCESS_TOKEN_dev_example_com = "{token}";\n'
                'const FLAGSMITH_ENVIRONMENT_KEY = "synthetic_public_flagsmith_client";\n'
            )
            output = module.scan(root)
        self.assertNotIn(token, json.dumps(output))
        findings = {(row["line"], row["classification"]) for row in output["findings"]}
        self.assertEqual(findings, {(1, "client-public-secret-variable"), (1, "possible-secret-literal")})

    def test_lookup_uses_capability_and_cli_version(self):
        query = dict(symptom="unknown flag dry-run", capability="percentage-rollout", sdk="cli")
        self.assertEqual(lookup(**query, version="2.0.0")[0]["id"], "L1-CLI-02")
        self.assertNotIn("L1-CLI-02", [row["id"] for row in lookup(**query, version="3.0.0")])


if __name__ == "__main__":
    unittest.main()
