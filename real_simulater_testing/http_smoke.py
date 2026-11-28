"""Send seeded synthetic traffic to the isolated Ship or Hold? HTTP server."""

import argparse
from collections import Counter
from http.client import HTTPConnection
import json
import random
from time import monotonic, sleep
from urllib.parse import urlsplit

from .sandbox import sandbox


ROLLOUT = "flagsmith-percentage-rollout"


def request(invitation, payload=None):
    route = urlsplit(invitation.url)
    connection = HTTPConnection("127.0.0.1", route.port, timeout=40)
    headers = {"Authorization": f"Bearer {route.fragment}"}
    try:
        if payload is None:
            connection.request("GET", "/api/session", headers=headers)
        else:
            connection.request("POST", "/api/action", body=json.dumps(payload),
                               headers={**headers, "Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status not in {200, 202}:
            raise RuntimeError(f"The synthetic request received HTTP {response.status}.")
        return json.load(response)
    finally:
        connection.close()


def wait_for_ticket(invitation, index, state, *, allow_recheck):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        ticket = state["tickets"][index]
        if (ticket["outcome"] or {}).get("terminal") or (allow_recheck and ticket["verification_retry"]):
            return state
        sleep(0.01)
        state = request(invitation)
    raise RuntimeError("The synthetic fixture did not settle in time.")


def play(invitation, arm, rng, traffic):
    state = request(invitation)
    if arm is not None and state["arm"] != arm:
        raise RuntimeError("The returned arm did not match the synthetic assignment.")
    decisions = []
    for index in range(2):
        ticket = state["tickets"][index]
        overrides = ticket["evidence"]["overrides"]
        action = rng.choice(("apply", "hold"))
        traffic[action] += 1
        payload = {"ticket": ticket["id"], "action": action}
        if action == "apply":
            payload["skills"] = [ROLLOUT]
            decisions.append(not overrides)
        else:
            payload.update(reason="override_precedence", override_id=overrides[0]["id"] if overrides else None)
            decisions.append(bool(overrides))
        state = wait_for_ticket(invitation, index, request(invitation, payload), allow_recheck=True)
        retry = state["tickets"][index]["verification_retry"]
        if retry:
            recheck = {"ticket": ticket["id"], "action": "recheck", "attempt": retry["attempt"]}
            traffic["recheck"] += 1
            request(invitation, recheck)
            traffic["duplicate_recheck"] += 1
            state = wait_for_ticket(invitation, index, request(invitation, recheck), allow_recheck=False)
    if state["status"] != "complete":
        raise RuntimeError("The synthetic drill did not complete both tickets.")
    return all(decisions)


def run(sessions, seed, *, native_sandbox=None):
    rng = random.Random(seed)
    arms = [None] * sessions
    if native_sandbox is None:
        arms = ["manual", "assisted"] * (sessions // 2)
        rng.shuffle(arms)
    expected = {}
    traffic = Counter()
    serve = native_sandbox or sandbox
    with serve(verification_seconds=0.03, recovery_seconds=0.03) as local:
        for arm in arms:
            invitation = local.invite(arm, conflict_first=rng.choice((False, True)),
                                      verification=rng.choice(("verified", "recover_once")))
            expected[invitation.identity] = play(invitation, arm, rng, traffic)
        ledger = local.export()
        events = (Counter((event["identity"], event["event"]) for event in local.native_events())
                  if native_sandbox is None else None)

    expected_events = Counter({(identity, "experiment_exposure"): 1 for identity in expected})
    expected_events.update((identity, "release_drill_passed") for identity, passed in expected.items() if passed)
    observed = {row["identity"]: row["passed"] for row in ledger["participants"]}
    if observed != expected or (events is not None and events != expected_events):
        raise RuntimeError("The scorer and synthetic event receipts disagreed with the scripted decisions.")
    rechecks = 0
    fixture_writes = 0
    for participant in ledger["participants"]:
        for ticket in participant["tickets"]:
            for event in ticket["events"]:
                writes = event["writes"]
                fixture_writes += writes
                rechecks += event["action"] == "recheck"
                if writes and (ticket["kind"] == "conflict" or event["action"] == "recheck"):
                    raise RuntimeError("The local adapter recorded a write for a conflict or read-only recheck.")
    if rechecks != traffic["recheck"]:
        raise RuntimeError("A duplicate recheck was recorded or an original recheck was lost.")
    report = {"source": "synthetic_loopback_http_smoke" if native_sandbox is None else "scripted_native_http_smoke",
              "seed": seed, "sessions": sessions, "actions": dict(sorted(traffic.items())),
              "synthetic_counts": ledger["counts"], "fixture_writes": fixture_writes,
              "scorer_matches_script": True}
    if native_sandbox is None:
        report["scorer_and_receipts_match"] = True
    else:
        report["submitted_receipts"] = {
            arm: {kind: sum(row["arm"] == arm and row[field] == "submitted" for row in ledger["participants"])
                  for kind, field in (("exposures", "exposure"), ("conversions", "conversion"))}
            for arm in ledger["counts"]}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions", type=int, default=8, help="Even count from 2 to 50, split evenly between the arms.")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    if not 2 <= args.sessions <= 50 or args.sessions % 2:
        parser.error("--sessions must be an even number between 2 and 50")
    print(json.dumps(run(args.sessions, args.seed), indent=2))


if __name__ == "__main__":
    main()
