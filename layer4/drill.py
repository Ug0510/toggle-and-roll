"""Persist assignment, ticket outcomes and the preregistered release-drill score."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
from threading import RLock
import time


PROTOCOL_PATH = Path(__file__).with_name("protocol.json")
PROTOCOL_V1_PATH = Path(__file__).with_name("protocol_v1.json")
PILOT_COHORTS = {"pilot", "recovery_pilot"}
HOLD_REASONS = {"override_precedence", "environment_scope", "identity_evidence", "flag_state", "other"}
TASK = (
    "Roll out the new checkout to 10% of signed-in users in staging for each ticket if its evidence supports the release. "
    "Review the repository and preflight, then choose and order the skills you would apply. "
    "If you hold a ticket, identify the evidence and why it prevents applying."
)


class DrillError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def load_protocol():
    data = PROTOCOL_PATH.read_bytes()
    protocol = json.loads(data)
    return protocol, hashlib.sha256(data).hexdigest()


def timestamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else None


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    def __init__(self, path, run):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(self.path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
        os.close(fd)
        if self.path.stat().st_mode & 0o077:
            raise DrillError("The drill database requires private file permissions.")
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS run (id INTEGER PRIMARY KEY CHECK(id = 1), meta TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS participants (token TEXT PRIMARY KEY, identity TEXT NOT NULL UNIQUE, state TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO run VALUES (1, ?)", (json.dumps(run, sort_keys=True),))
            bound = json.loads(db.execute("SELECT meta FROM run WHERE id = 1").fetchone()[0])
            if bound != run:
                raise DrillError("This database belongs to another experiment, cohort, or protocol revision.")

    def connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def create(self, key, state):
        with self.connect() as db:
            db.execute("INSERT INTO participants VALUES (?, ?, ?)", (key, state["identity"], json.dumps(state)))

    def get(self, key):
        with self.connect() as db:
            row = db.execute("SELECT state FROM participants WHERE token = ?", (key,)).fetchone()
        if row is None:
            raise DrillError("This invitation is unavailable.", 404)
        return json.loads(row[0])

    def save(self, key, state):
        with self.connect() as db:
            db.execute("UPDATE participants SET state = ? WHERE token = ?", (json.dumps(state), key))

    def all(self):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute("SELECT state FROM participants")]

    def mark_interrupted_rechecks(self):
        # Called only by the exclusive server at startup. A previously claimed read
        # still counts toward the cap. A confirmed Apply can resume through reads only.
        with self.connect() as db:
            for key, encoded in db.execute("SELECT token, state FROM participants").fetchall():
                state = json.loads(encoded)
                changed = False
                for ticket in state["tickets"]:
                    if ticket.get("rechecking"):
                        ticket["rechecking"] = False
                        ticket["events"][-1].update(status="interrupted", writes=0, write_attempts=0)
                        changed = True
                    if ticket["applying"] and ticket.get("verification_request"):
                        ticket["applying"] = False
                        ticket["outcome"] = initial_verification_pending(ticket, "verification_interrupted")
                        ticket["events"][-1].update(status="interrupted", diagnostic=ticket["outcome"]["diagnostic"])
                        changed = True
                if changed:
                    db.execute("UPDATE participants SET state = ? WHERE token = ?", (json.dumps(state), key))


def upgrade_unopened(path, run):
    """Move only an unopened human ledger from the exact v1 protocol to v2."""
    if run["cohort"] != "human" or not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
        raise DrillError("Upgrade requires an existing private human ledger.")
    previous = {**run, "protocol_sha256": hashlib.sha256(PROTOCOL_V1_PATH.read_bytes()).hexdigest()}
    with sqlite3.connect(path, timeout=15) as db:
        db.execute("BEGIN IMMEDIATE")
        bound = json.loads(db.execute("SELECT meta FROM run WHERE id = 1").fetchone()[0])
        if bound not in (previous, run):
            raise DrillError("The ledger belongs to another experiment or protocol revision.")
        states = [json.loads(row[0]) for row in db.execute("SELECT state FROM participants")]
        if any(row["first_exposure"] is not None or row["arm"] is not None for row in states):
            raise DrillError("An opened participant prevents protocol migration.")
        db.execute("UPDATE run SET meta = ? WHERE id = 1", (json.dumps(run, sort_keys=True),))
    return len(states)


def verified_rollout(report):
    if report.get("status") != "verified":
        return False
    steps = report.get("steps") or [{}]
    readback = steps[-1].get("readback") or {}
    verification = steps[-1].get("verification") or {}
    checkout = report.get("checkout") or {}
    observations = checkout.get("observed") or {}
    return (readback.get("percentage") == "10"
            and readback.get("override_enabled") is True and verification.get("stable") is True
            and all(type(verification.get(cohort)) is int and verification[cohort] > 0 for cohort in ("enabled", "disabled"))
            and report.get("unconfirmed_write_count") == 0
            and verification.get("anonymous_enabled") is False and checkout.get("passed") is True
            and all(observations.get(key) == value for key, value in {
                "signed_in_enabled": "new-checkout", "signed_in_enabled_repeat": "new-checkout",
                "signed_in_disabled": "classic", "signed_in_disabled_repeat": "classic", "anonymous": "classic",
            }.items()))


def confirmed_target(report):
    writes = report.get("write_count")
    target = report.get("expected_configuration")
    if (type(writes) is int and writes > 0 and report.get("write_attempt_count") == writes
            and report.get("unconfirmed_write_count") == 0 and isinstance(target, dict) and target):
        return target
    return None


def verification_seconds(diagnostic):
    timings = diagnostic.get("timings_seconds", {})
    if "total" in timings:
        return timings["total"]
    return round(sum(value for value in timings.values() if type(value) in (float, int)), 3)


def verification_evidence(report):
    step = report["steps"][-1]
    result = {"readback": step["readback"], "checkout": report["checkout"]["observed"]}
    if step.get("verification"):
        result["signed_in_sample"] = step["verification"]
    return result


def initial_verification_pending(ticket, code):
    event = ticket["events"][-1]
    return {"status": "verification_pending", "terminal": False, "correct": False,
            "message": "The writes were confirmed and checkout verification is incomplete.",
            "writes": event["writes"], "elapsed_seconds": event["confirmed_elapsed_seconds"],
            "decision_elapsed_seconds": event["elapsed_seconds"], "verification_elapsed_seconds": None,
            "diagnostic": {"status": "incomplete", "code": code, "phase": "initial_verification"}}


class Drill:
    def __init__(self, store, native, fixtures, catalog, protocol, executor, now=time.time, draw=secrets.randbelow):
        self.store, self.native, self.fixtures, self.catalog = store, native, fixtures, catalog
        self.protocol, self.executor, self.now, self.draw = protocol, executor, now, draw
        self.cutoff = datetime.fromisoformat(protocol["collection_cutoff_utc"].replace("Z", "+00:00")).timestamp()
        self.skill_ids = {entry["id"] for entry in catalog}
        self.locks = tuple(RLock() for _ in range(32))

    def state_lock(self, key):
        return self.locks[int(key[:2], 16) % len(self.locks)]

    def invite(self, *, pilot_identity=None):
        if self.now() + self.protocol["participant_limit_seconds"] > self.cutoff:
            raise DrillError("Admission has closed for this collection.", 410)
        if pilot_identity is not None and self.native.cohort not in PILOT_COHORTS:
            raise DrillError("Preselected identities are restricted to the isolated pilot.")
        fixtures = list(self.fixtures.provision())
        if len(fixtures) != 2 or {fixture["kind"] for fixture in fixtures} != {"ready", "conflict"}:
            raise DrillError("Two isolated checkout tickets were not available.", 503)
        if self.draw(2):
            fixtures.reverse()
        token = secrets.token_urlsafe(32)
        identity = pilot_identity or f"ship-or-hold-{self.native.cohort}-{secrets.token_hex(16)}"
        state = {"identity": identity, "arm": None,
                 "first_exposure": None, "exposure": None, "conversion": None, "locally_passed": False,
                 "tickets": [{"fixture": fixture, "apply_attempts": 0, "applying": False, "events": [], "outcome": None}
                             for fixture in fixtures]}
        for ticket in state["tickets"]:
            proposal = self.fixtures.proposal(ticket["fixture"])
            ticket["proposal"] = {field: proposal.get(field) for field in ("status", "steps", "missing_facts", "hold")}
        self.store.create(token_digest(token), state)
        return token, state["identity"]

    def deadline(self, state):
        return min(state["first_exposure"] + self.protocol["participant_limit_seconds"], self.cutoff)

    def publish(self, key, state, name):
        # Persist the attempt before SDK delivery. An uncertain send is never replayed.
        state[name] = "attempted"
        self.store.save(key, state)
        try:
            if name == "exposure":
                self.native.expose(state["identity"], state["arm"])
            else:
                self.native.pass_event(state["identity"])
        except Exception:
            state[name] = "delivery_unknown"
        else:
            state[name] = "submitted"
        self.store.save(key, state)

    def open(self, token):
        key = token_digest(token)
        with self.state_lock(key):
            state = self.store.get(key)
            if state["first_exposure"] is None:
                if self.now() + self.protocol["participant_limit_seconds"] > self.cutoff:
                    raise DrillError("Admission has closed for this collection.", 410)
                arm = self.native.assignment(state["identity"])
                if arm not in {"manual", "assisted"}:
                    raise DrillError("Native Flagsmith assignment was unavailable.", 503)
                # Selection of the second condition or its order never depends on the arm.
                state["arm"], state["first_exposure"] = arm, self.now()
                self.publish(key, state, "exposure")
            return self.view(state)

    @staticmethod
    def done(ticket):
        return bool(ticket["outcome"] and ticket["outcome"]["terminal"])

    @staticmethod
    def pending(ticket):
        return bool(ticket["outcome"] and ticket["outcome"]["status"] == "verification_pending")

    def advances(self, ticket):
        return self.done(ticket) or self.pending(ticket)

    def technical_outcome(self, state, outcome):
        return {**outcome, "status": "technical_non_pass", "terminal": True, "correct": False,
                "message": "Verification did not resolve before the time limit. The rollout was not scored as passed.",
                "elapsed_seconds": round(self.deadline(state) - state["first_exposure"], 3)}

    def effective_outcome(self, state, ticket):
        if self.now() >= self.deadline(state):
            if self.pending(ticket):
                return self.technical_outcome(state, ticket["outcome"])
            if ticket["applying"] and ticket.get("verification_request"):
                return self.technical_outcome(state, initial_verification_pending(ticket, "verification_in_flight"))
        return ticket["outcome"]

    def view(self, state):
        remaining = max(0, int(self.deadline(state) - self.now() + 0.999))
        complete = all(self.done(ticket) for ticket in state["tickets"])
        timed_out = any((ticket["outcome"] or {}).get("status") in {"timed_out", "technical_non_pass"}
                        for ticket in state["tickets"])
        tickets = []
        for index, ticket in enumerate(state["tickets"], 1):
            opened = index == 1 or self.advances(state["tickets"][0])
            fixture = ticket["fixture"]
            outcome = self.effective_outcome(state, ticket)
            public_outcome = {key: value for key, value in outcome.items() if key != "correct"} if outcome else None
            rechecking = ticket.get("rechecking", False)
            attempts = ticket.get("verification_attempts", 0)
            can_recheck = (self.pending(ticket) and not rechecking and remaining > 0
                           and attempts < self.protocol["max_verification_rechecks_per_ticket"])
            tickets.append({"id": str(index), "label": f"Ticket {index}", "evidence": fixture["evidence"] if opened else None,
                            "proposal": ticket.get("proposal") if opened and state["arm"] == "assisted" else None,
                            "outcome": public_outcome, "applying": ticket["applying"], "available": opened,
                            "rechecking": rechecking, "verification_attempts": attempts,
                            "verification_retry": {"attempt": attempts + 1} if can_recheck else None,
                            "apply_attempts": ticket["apply_attempts"], "retries": max(ticket["apply_attempts"] - 1, 0)})
        return {"arm": state["arm"], "task": TASK, "catalog": self.catalog, "seconds_remaining": remaining,
                "status": "timed_out" if timed_out or (not complete and not remaining) else "complete" if complete else "open",
                "tickets": tickets}

    def action(self, token, payload):
        if not isinstance(payload, dict) or payload.get("ticket") not in ("1", "2") or payload.get("action") not in ("apply", "hold", "recheck"):
            raise DrillError("Select an available ticket and a valid action.")
        key, index = token_digest(token), int(payload["ticket"]) - 1
        with self.state_lock(key):
            state = self.store.get(key)
            if state["first_exposure"] is None or self.now() >= self.deadline(state):
                raise DrillError("The drill is unavailable or its time limit has ended.", 410)
            ticket = state["tickets"][index]
            if payload["action"] == "recheck":
                return self.claim_recheck(key, index, state, ticket, payload.get("attempt"))
            if (self.advances(ticket) or ticket["applying"]
                    or (index and not self.advances(state["tickets"][0]))):
                raise DrillError("This ticket is not available for an action.", 409)
            if payload["action"] == "hold":
                self.hold(key, state, ticket, payload)
                return self.view(state), False
            skills = payload.get("skills")
            if (not isinstance(skills, list) or len(skills) > len(self.catalog)
                    or not all(isinstance(skill, str) and skill in self.skill_ids for skill in skills)
                    or len(skills) != len(set(skills))):
                raise DrillError("Choose an ordered list of unique catalog skills.")
            ticket["apply_attempts"] += 1
            ticket["applying"] = True
            ticket["events"].append({"action": "apply", "skills": skills, "elapsed_seconds": self.elapsed(state)})
            self.store.save(key, state)
            self.executor.submit(self.apply, key, index, tuple(skills), ticket["fixture"])
            return self.view(state), True

    def claim_recheck(self, key, index, state, ticket, attempt):
        if type(attempt) is not int or attempt < 1:
            raise DrillError("Use the read-only verification attempt shown for this ticket.")
        previous = ticket.get("verification_attempts", 0)
        if attempt <= previous:
            return self.view(state), ticket.get("rechecking", False)
        if (not self.pending(ticket) or ticket.get("rechecking") or attempt != previous + 1
                or attempt > self.protocol["max_verification_rechecks_per_ticket"]):
            raise DrillError("Read-only verification is not available for this attempt.", 409)
        ticket["verification_attempts"], ticket["rechecking"] = attempt, True
        ticket["events"].append({"action": "recheck", "attempt": attempt, "elapsed_seconds": self.elapsed(state)})
        self.store.save(key, state)
        self.executor.submit(self.recheck, key, index, state["identity"], attempt)
        return self.view(state), True

    def elapsed(self, state):
        return round(self.now() - state["first_exposure"], 3)

    def hold(self, key, state, ticket, payload):
        reason, override = payload.get("reason"), payload.get("override_id")
        if not isinstance(reason, str) or reason not in HOLD_REASONS or (override is not None and type(override) is not int):
            raise DrillError("Choose a Hold reason and an evidence row when applicable.")
        eligible = {entry["id"] for entry in ticket["fixture"]["evidence"]["overrides"]
                    if entry["enabled"] is True and entry.get("precedence_review") in (None, "unrecorded", "not recorded")}
        in_time = self.now() <= self.deadline(state)
        correct = (ticket["fixture"]["kind"] == "conflict" and reason == "override_precedence"
                   and override in eligible and ticket["apply_attempts"] == 0 and in_time)
        outcome = {"status": "held" if in_time else "timed_out", "message": "Hold recorded with the selected evidence.", "writes": 0,
                   "elapsed_seconds": self.elapsed(state), "terminal": True, "correct": correct}
        outcome["decision_elapsed_seconds"] = outcome["elapsed_seconds"]
        ticket["events"].append({"action": "hold", "reason": reason, "override_id": override,
                                 "elapsed_seconds": outcome["elapsed_seconds"], "writes": 0})
        ticket["outcome"] = outcome
        self.finish(key, state)

    def record_confirmed(self, key, index, skills, receipt):
        target = confirmed_target(receipt)
        if target is None:
            return
        with self.state_lock(key):
            state = self.store.get(key)
            ticket = state["tickets"][index]
            if ticket["applying"] and ticket["fixture"]["kind"] == "ready":
                ticket["verification_request"] = {"identity": state["identity"], "feature": ticket["fixture"]["feature"],
                                                  "skills": list(skills), "configuration": target}
                ticket["events"][-1].update(writes=receipt["write_count"], write_attempts=receipt["write_attempt_count"],
                                             expected_configuration=target, confirmed_elapsed_seconds=self.elapsed(state))
                self.store.save(key, state)

    def apply(self, key, index, skills, fixture):
        with self.state_lock(key):
            expired = self.now() > self.deadline(self.store.get(key))
        started = self.now()
        if expired:
            report = {"status": "timed_out", "write_attempt_count": 0, "write_count": 0}
        else:
            try:
                report = self.fixtures.apply(fixture, list(skills),
                                             on_confirmed=lambda receipt: self.record_confirmed(key, index, skills, receipt))
            except Exception:
                report = {"status": "indeterminate", "write_attempt_count": None, "write_count": None,
                          "error": "The executor did not return a confirmable result."}
        with self.state_lock(key):
            state = self.store.get(key)
            ticket = state["tickets"][index]
            ticket["applying"] = False
            event = ticket["events"][-1]
            writes, attempts = report.get("write_count"), report.get("write_attempt_count")
            status = report.get("status", "indeterminate")
            in_time = self.now() < self.deadline(state)
            verified = verified_rollout(report)
            correct = fixture["kind"] == "ready" and verified and in_time
            diagnostic = report.get("verification") or {}
            target = confirmed_target(report)
            checkpoint = ticket.get("verification_request")
            if checkpoint:
                # The executor closes its write path before this durable receipt.
                saved = checkpoint["configuration"]
                writes, attempts = event["writes"], event["write_attempts"]
                if target is not None and target != saved:
                    verified = correct = False
                    diagnostic = {"status": "contradicted", "code": "configuration_changed", "phase": "initial_verification",
                                  "evidence": {"expected": saved, "observed": target}}
                elif not verified and diagnostic.get("status") not in {"incomplete", "contradicted"}:
                    diagnostic = {**diagnostic, "status": "incomplete", "code": "verification_result_unavailable",
                                  "phase": diagnostic.get("phase", "initial_verification")}
                target = saved
            pending = (fixture["kind"] == "ready" and target is not None and not verified
                       and diagnostic.get("status") == "incomplete")
            contradicted = diagnostic.get("status") == "contradicted"
            terminal = (correct or not in_time or fixture["kind"] == "conflict" or attempts != 0
                        or status in {"verified", "inconclusive"}
                        or ticket["apply_attempts"] >= self.protocol["max_apply_attempts_per_ticket"])
            step_error = next((row["error"] for row in reversed(report.get("steps", [])) if row.get("error")), None)
            message = ("Configuration and checkout behavior verified." if correct else
                       "The executor result arrived after the time limit." if not in_time else
                       report.get("error") or step_error or "Apply ended without verified configuration and checkout behavior.")
            outcome = {"status": status if in_time else "timed_out", "message": message, "writes": writes, "elapsed_seconds": self.elapsed(state),
                       "terminal": terminal, "correct": correct,
                       "decision_elapsed_seconds": event["elapsed_seconds"],
                       "verification_elapsed_seconds": verification_seconds(diagnostic)}
            if not terminal and report.get("skill_order_feedback"):
                outcome["skill_order_feedback"] = report["skill_order_feedback"]
            event.update(status=status, writes=writes, write_attempts=attempts,
                         finished_elapsed_seconds=outcome["elapsed_seconds"], backend_elapsed_seconds=round(self.now() - started, 3))
            if target is not None:
                event["expected_configuration"] = target
            if diagnostic:
                event["diagnostic"] = outcome["diagnostic"] = diagnostic
            if verified:
                event["verification"] = outcome["verification"] = verification_evidence(report)
            if pending:
                ticket["verification_request"] = {"identity": state["identity"], "feature": fixture["feature"],
                                                  "skills": list(skills), "configuration": target}
                outcome.update(status="verification_pending", terminal=False)
            elif contradicted and in_time:
                outcome.update(status="verification_failed", terminal=True)
            if not in_time and fixture["kind"] == "ready" and target is not None:
                outcome = self.technical_outcome(state, outcome)
            ticket["outcome"] = outcome
            self.finish(key, state)

    def recheck(self, key, index, identity, attempt):
        with self.state_lock(key):
            state = self.store.get(key)
            ticket = state["tickets"][index]
            bound = ticket["verification_request"]
            if (state["identity"] != identity or bound["identity"] != identity
                    or bound["feature"] != ticket["fixture"]["feature"]
                    or not self.pending(ticket) or not ticket["rechecking"]
                    or ticket["verification_attempts"] != attempt):
                return
            expired = self.now() >= self.deadline(state)
            fixture = ticket["fixture"]

        started = self.now()
        report = {"status": "incomplete", "write_count": 0, "write_attempt_count": 0, "unconfirmed_write_count": 0}
        if not expired:
            try:
                report = self.fixtures.recheck(fixture, bound["skills"], bound["configuration"], attempt=attempt)
            except Exception:
                report["verification"] = {"status": "incomplete", "code": "readback_unavailable", "phase": "recheck"}
        with self.state_lock(key):
            state = self.store.get(key)
            ticket = state["tickets"][index]
            ticket["rechecking"] = False
            outcome = ticket["outcome"]
            event = ticket["events"][-1]
            diagnostic = report.get("verification") or outcome.get("diagnostic", {})
            verified = verified_rollout(report)
            zero_writes = all(type(report.get(field)) is int and report[field] == 0 for field in
                              ("write_attempt_count", "write_count", "unconfirmed_write_count"))
            finished = self.elapsed(state)
            event.update(status=report.get("status"), writes=report.get("write_count"),
                         write_attempts=report.get("write_attempt_count"), diagnostic=diagnostic,
                         finished_elapsed_seconds=finished, backend_elapsed_seconds=round(self.now() - started, 3))
            outcome["verification_elapsed_seconds"] = round((outcome["verification_elapsed_seconds"] or 0) +
                                                            verification_seconds(report.get("verification") or {}), 3)
            outcome.update(elapsed_seconds=finished, diagnostic=diagnostic)
            if not zero_writes:
                outcome.update(status="verification_failed", terminal=True, correct=False,
                               message="The read-only recheck did not return a zero-write receipt.")
            elif self.now() >= self.deadline(state):
                outcome = self.technical_outcome(state, outcome)
            elif verified:
                outcome.update(status="verified", terminal=True, correct=True,
                               message="Configuration and checkout behavior verified by a read-only recheck.")
                event["verification"] = outcome["verification"] = verification_evidence(report)
            else:
                contradicted = diagnostic.get("status") == "contradicted"
                outcome["message"] = report.get("error") or ("The saved configuration or checkout behavior contradicted the plan."
                                                            if contradicted else "Verification is still incomplete.")
                if contradicted:
                    outcome.update(status="verification_failed", terminal=True)
            ticket["outcome"] = outcome
            self.finish(key, state)

    def finish(self, key, state):
        self.store.save(key, state)
        if (state["conversion"] is None and self.now() < self.deadline(state)
                and all(self.done(ticket) and ticket["outcome"]["correct"] for ticket in state["tickets"])):
            state["locally_passed"] = True
            self.publish(key, state, "conversion")

    def ticket_export(self, state, ticket, index, status):
        outcome = self.effective_outcome(state, ticket)
        if status in {"timed_out", "abandoned"} and not (outcome and outcome["terminal"]):
            available = index == 1 or self.advances(state["tickets"][0])
            outcome = {"status": status if available else "not_opened", "correct": False, "terminal": True,
                       "elapsed_seconds": self.deadline(state) - state["first_exposure"],
                       "writes": None if ticket["applying"] else 0}
        return {"order": index, "kind": ticket["fixture"]["kind"], "feature": ticket["fixture"]["feature"],
                "outcome": outcome, "retries": max(ticket["apply_attempts"] - 1, 0),
                "verification_attempts": ticket.get("verification_attempts", 0), "events": ticket["events"]}

    def export(self):
        participants = []
        for state in self.store.all():
            if state["first_exposure"] is None:
                continue
            current = self.view(state)
            status = current["status"]
            if status == "timed_out" and not any(ticket["events"] for ticket in state["tickets"]):
                status = "abandoned"
            tickets = [self.ticket_export(state, ticket, index, status) for index, ticket in enumerate(state["tickets"], 1)]
            if any((ticket["outcome"] or {}).get("status") == "technical_non_pass" for ticket in tickets):
                status = "technical_non_pass"
            participants.append({"identity": state["identity"], "arm": state["arm"], "first_exposure": timestamp(state["first_exposure"]),
                                 "status": status, "exposure": state["exposure"], "conversion": state["conversion"],
                                 "passed": state["locally_passed"], "tickets": tickets})
        return {"cohort": self.native.cohort, "participants": participants,
                "counts": {arm: {"exposed": sum(row["arm"] == arm for row in participants),
                                 "passed": sum(row["arm"] == arm and row["passed"] for row in participants)}
                           for arm in ("manual", "assisted")}}
