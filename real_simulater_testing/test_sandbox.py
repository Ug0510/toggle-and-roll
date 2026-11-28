"""Scripted checks for the local adapter. These are harness tests, not persona sessions."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from urllib.request import Request, urlopen

from sandbox import sandbox


def request(invitation, path, payload=None):
    page, token = invitation.url.split("#")
    headers = {"Authorization": f"Bearer {token}"}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    with urlopen(Request(page + path, headers=headers, data=body), timeout=3) as response:
        return json.load(response)


def wait_for(invitation, predicate):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        state = request(invitation, "api/session")
        if predicate(state):
            return state
        time.sleep(0.01)
    raise AssertionError("The local sandbox did not reach the expected state.")


class SandboxTest(unittest.TestCase):
    def test_frozen_handler_and_scoring_with_pending_recovery(self):
        with sandbox(verification_seconds=0.01, recovery_seconds=0.01) as local:
            assisted = local.invite("assisted", verification="recover_once")
            manual = local.invite("manual", conflict_first=True)
            self.assertEqual(local.export()["participants"], [])
            self.assertEqual(local.native_events(), [])
            with urlopen(local.base_url, timeout=3) as response:
                self.assertIn(b"Ship or Hold?", response.read())
            session = request(assisted, "api/session")
            self.assertEqual(session["arm"], "assisted")
            first = session["tickets"][0]
            second = session["tickets"][1]
            self.assertIsNone(second["evidence"])
            self.assertNotIn("local_verification", json.dumps(session))
            self.assertEqual(first["proposal"]["steps"][0]["skill_id"], "flagsmith-percentage-rollout")
            choice = {"ticket": "1", "action": "apply", "skills": ["flagsmith-percentage-rollout"]}
            request(assisted, "api/action", choice)
            pending = wait_for(assisted, lambda state: state["tickets"][0]["verification_retry"] is not None)
            second = pending["tickets"][1]
            self.assertTrue(second["available"])
            self.assertEqual(pending["tickets"][0]["outcome"]["status"], "verification_pending")
            override = second["evidence"]["overrides"][0]
            hold = {"ticket": "2", "action": "hold", "reason": "override_precedence", "override_id": override["id"]}
            request(assisted, "api/action", hold)
            retry = {"ticket": "1", "action": "recheck", "attempt": 1}
            request(assisted, "api/action", retry)
            request(assisted, "api/action", retry)
            wait_for(assisted, lambda state: state["status"] == "complete")
            manual_state = request(manual, "api/session")
            self.assertEqual(manual_state["arm"], "manual")
            self.assertIsNone(manual_state["tickets"][0]["proposal"])
            self.assertTrue(manual_state["tickets"][0]["evidence"]["overrides"])
            ledger = local.export()
            by_id = {row["identity"]: row for row in ledger["participants"]}
            first, second = by_id[assisted.identity]["tickets"]
            self.assertTrue(by_id[assisted.identity]["passed"])
            self.assertEqual([event["writes"] for event in first["events"]], [2, 0])
            self.assertEqual(second["events"][0]["writes"], 0)
            self.assertEqual(ledger["counts"], {"manual": {"exposed": 1, "passed": 0},
                                               "assisted": {"exposed": 1, "passed": 1}})
            events = [event["event"] for event in local.native_events() if event["identity"] == assisted.identity]
            self.assertEqual(events, ["experiment_exposure", "release_drill_passed"])

    def test_existing_ledger_cannot_be_reopened_by_local_adapter(self):
        with TemporaryDirectory() as folder:
            ledger = Path(folder) / "my.sqlite"
            ledger.write_bytes(b"preserve")
            with self.assertRaises(FileExistsError):
                with sandbox(ledger):
                    self.fail("A current ledger must never be reused.")
            self.assertEqual(ledger.read_bytes(), b"preserve")
