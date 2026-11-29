"""Kaggle-only controller. Run the practice, then at most four fresh pilot sessions."""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from http.server import ThreadingHTTPServer
import json
import multiprocessing
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep, time
from types import SimpleNamespace

from .privacy import PrivacyProjection
from .profiles import DRILL_TASK, PLAN, PRACTICE_PROFILE, PROFILES


BASE = "15e6bc2ee4708340b91bcc0dc790b7eeb7f05480"
V2_DIGEST = "d999fd4accfced3cef50c1aa3c8c1745a5fb5eef68e9e555dd76d29fea970138"
WORKING = Path("/kaggle/working")
EVALUATION_SECRET = "TOGGLE_ROLL_EVALUATION_API_KEY"
PARTICIPANT_SECONDS = 720
PRACTICE_SECONDS = 300


def require_worker(output):
    if (sys.platform != "linux" or not WORKING.is_dir()
            or os.environ.get("KAGGLE_KERNEL_RUN_TYPE", "").lower() not in {"interactive", "batch"}):
        raise RuntimeError("Run this pilot inside a Kaggle worker.")
    destination = output.resolve()
    if (destination.name != "redacted" or destination.parent.parent != Path("/tmp")
            or not destination.parent.name.startswith("toggle-roll-kaggle-")):
        raise RuntimeError("Use the private scratch output prepared by the Kaggle notebook.")


def pilot_protocol(source, source_hash, deadline):
    if source_hash != V2_DIGEST or source.get("schema_version") != 2 or source.get("participant_limit_seconds") != PARTICIPANT_SECONDS:
        raise RuntimeError("The embedded scorer is not the reviewed v2 protocol.")
    # Preserve the scorer and full participant limit. The pilot has its own collection cutoff.
    value = {**source, "collection_cutoff_utc": datetime.fromtimestamp(deadline, timezone.utc).isoformat()}
    digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
    return value, digest


def write_report(destination, data):
    draft = destination.with_suffix(".tmp")
    try:
        draft.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        draft.replace(destination)
    finally:
        draft.unlink(missing_ok=True)


def deadline_reader(db_path, token_digest, cutoff):
    """Read just the assigned exposure timestamp from the isolated worker ledger."""
    def server_deadline():
        path = Path(db_path).as_uri() + "?mode=ro"
        with sqlite3.connect(path, uri=True, timeout=1) as db:
            row = db.execute("SELECT json_extract(state, '$.first_exposure') FROM participants WHERE token = ?",
                             (token_digest,)).fetchone()
        return min(row[0] + PARTICIPANT_SECONDS, cutoff) if row and row[0] is not None else None
    return server_deadline


def actor_main(pipe, source, hosted_key):
    # This process receives the model key only. The staging key stays in the backend controller.
    os.setsid()
    try:
        from .operator import HostedModel, TransformersModel, run_session

        model = HostedModel(hosted_key) if source == "hosted" else TransformersModel()
        with asyncio.Runner() as loop:
            pipe.send(("ready", model.settings))
            try:
                while True:
                    job = pipe.recv()
                    if job is None:
                        return
                    binding = job.pop("binding", None)
                    privacy = PrivacyProjection(fixture_names=job.pop("fixture_names"),
                                                private_strings=(job["invite_url"], job["invite_url"].split("#")[-1], hosted_key or ""))
                    try:
                        result = loop.run(run_session(model=model, privacy=privacy,
                                                      deadline_provider=deadline_reader(*binding) if binding else None,
                                                      **job))
                        pipe.send(("result", privacy.project(result)))
                    except Exception:
                        pipe.send(("result", {"status": "operator_exception", "browser_failures": {"operator_exception": 1}}))
            finally:
                loop.run(model.close())
    except (EOFError, OSError):
        return
    except Exception:
        try:
            pipe.send(("error", "actor_initialization_failed"))
        except OSError:
            pass
    finally:
        pipe.close()


@contextmanager
def actor(source, hosted_key):
    # Spawn before setting the scoped Flagsmith key in this process. Keep one loaded model and run one browser at a time.
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    process = context.Process(target=actor_main, args=(child, source, hosted_key))
    process.start()
    child.close()

    def stop_process():
        if process.is_alive():
            try:
                if os.getpgid(process.pid) == process.pid:
                    os.killpg(process.pid, signal.SIGTERM)
                else:
                    process.terminate()
            except ProcessLookupError:
                pass

    def interrupt(_signum, _frame):
        stop_process()
        raise InterruptedError("The notebook stopped the pilot worker.")

    previous_handler = signal.signal(signal.SIGTERM, interrupt)
    try:
        if not parent.poll(1200):
            raise RuntimeError("The model did not initialize on the worker.")
        state, settings = parent.recv()
        if state != "ready":
            raise RuntimeError("The model could not initialize on the worker.")
        yield parent, settings
    finally:
        signal.signal(signal.SIGTERM, previous_handler)
        try:
            parent.send(None)
        except (OSError, EOFError):
            pass
        parent.close()
        process.join(4)
        if process.is_alive():
            # On a bridge hang the controller stops the batch. No later Chromium session is opened.
            stop_process()
            process.join(4)
        if process.is_alive():
            process.kill()
            process.join()


def operate(pipe, *, binding=None, opening_seconds=45, **job):
    lookup = deadline_reader(*binding) if binding else None
    start = monotonic()
    pipe.send({**job, "binding": binding})
    while True:
        if pipe.poll(0.3):
            try:
                tag, result = pipe.recv()
            except EOFError:
                return {"status": "actor_lost", "browser_failures": {"actor_lost": 1}}
            if tag == "result":
                return result
            return {"status": "actor_lost", "browser_failures": {"actor_lost": 1}}
        try:
            deadline = lookup() if lookup else None
        except sqlite3.OperationalError:
            continue
        if binding:
            expired = time() > deadline + 12 if deadline is not None else monotonic() > start + opening_seconds
        else:
            expired = monotonic() > start + job["deadline_seconds"] + 12
        if expired:
            return {"status": "controller_watchdog", "browser_failures": {"controller_watchdog": 1},
                    "wall_seconds": round(monotonic() - start, 3)}


def practice_passed(server_result, session):
    return (server_result.get("qualified") is True and (session.get("wait_transitions") or 0) > 0
            and not session.get("leakage_detected") and session.get("status") not in {"controller_watchdog", "actor_lost"})


def workload_estimates(report):
    """Use completed pilot timings. Keep the serial slot reserve separate from the observed projection."""
    sessions = report["sessions"]
    complete = (report["status"] == "pilot_complete" and len(sessions) == 4
                and all(all(key in row for key in ("wall_seconds", "fixture_provision_seconds",
                                                   "backend_settle_after_browser_seconds")) for row in sessions))
    practice = report.get("practice", {}).get("browser", {})
    usage = [practice, *sessions] if practice else sessions
    tally = {key: sum(row.get(key, 0) for row in usage) for key in (
        "input_tokens", "cached_input_tokens", "output_tokens", "usage_missing_calls")}
    provider = report.get("model", {}).get("provider")

    def spend(input_tokens, cached, output_tokens):
        if provider == "openai":
            return round(((input_tokens - cached) * 0.75 + cached * 0.075 + output_tokens * 4.50) / 1_000_000, 6)
        return 0 if provider == "transformers_cuda" else None

    tally["reported_model_api_cost_usd"] = spend(tally["input_tokens"], tally["cached_input_tokens"], tally["output_tokens"])
    tally["billing_basis"] = "Returned usage only. Excludes unreturned calls, worker resources and staging infrastructure."
    scenarios = []
    for n in (20, 50):
        row = {"sessions": n, "serial_participant_slot_hours": n * PARTICIPANT_SECONDS / 3600,
               "observed_projection_available": complete}
        if complete:
            work = sum(row["wall_seconds"] + row["fixture_provision_seconds"] + row["backend_settle_after_browser_seconds"]
                       for row in sessions) * n / len(sessions)
            tokens = {key: round(sum(session.get(key, 0) for session in sessions) * n / len(sessions))
                      for key in ("input_tokens", "cached_input_tokens", "output_tokens")}
            row.update(observed_serial_work_hours=round(work / 3600, 3), **tokens,
                       observed_model_api_cost_usd=spend(tokens["input_tokens"], tokens["cached_input_tokens"], tokens["output_tokens"]))
        scenarios.append(row)
    return {"model_usage_including_practice": tally, "batch_projections": scenarios,
            "projection_scope": "Pilot mean includes observed fixture preparation and verification settling. Add one-time worker setup, practice, any pending scorer window, and reconciliation. Four sessions give no stable tail estimate."}


def stage_native(directory, key, binary, run_id):
    import native
    import provision_native as provision

    cohort = "kaggle_pilot_" + run_id
    native.COHORT_FLAGS[cohort] = "ship_or_hold_kp_" + run_id
    provision.CONFIG[cohort] = "native"
    provision.HYPOTHESES[cohort] = "Isolated four-session Kaggle operator pilot. Exclude from human and measured cohorts."
    provision.PRIVATE = directory
    os.environ[native.ADMIN_KEY_ENV] = key
    args = SimpleNamespace(origin=native.ORIGIN, project=native.PROJECT_ID, flagsmith_bin=binary)
    env = {**os.environ, "FLAGSMITH_NO_INPUT": "1", "FLAGSMITH_ORGANISATION": str(provision.ORGANISATION)}
    instance = provision.BootstrapInstance(args, env, key)
    staging, production = provision.scope(instance)
    flag_name = native.COHORT_FLAGS[cohort]
    prefix = f"/api/v1/environments/{staging['api_key']}/"
    # Reuse and verify existing warehouse and metric. Writes are confined to this run's fresh experiment and fixtures.
    warehouse = instance.request(prefix + "warehouse-connections/")
    provision.require(len(warehouse) == 1 and warehouse[0].get("status") == "connected"
                      and warehouse[0].get("warehouse_type") == "postgres"
                      and warehouse[0].get("config", {}).get("source") == "flagsmith_database",
                      "Expected the pre-existing built-in evaluation warehouse.")
    metric = instance.named(prefix + "experiment-metrics/", native.CONVERSION)
    provision.require(metric and all(metric.get(k) == v for k, v in provision.METRIC.items()),
                      "Expected the existing release drill occurrence metric.")
    provision.require(instance.named(prefix + "experiments/", flag_name) is None,
                      "This pilot cohort already exists.")
    provision.require(provision.disabled(instance.flag(production, flag_name)), "The production fallback must be disabled.")
    release = provision.provision_experiment(instance, staging, prefix, cohort, metric["id"], start=True)
    provision.require(provision.disabled(instance.flag(production, flag_name)), "The production fallback must remain disabled.")
    return native.NativeExperiment.from_file(directory / "native" / "native.json"), {"experiment_id": release["experiment_id"]}


def paired_identities(native, run_id):
    selected = {"manual": [], "assisted": []}
    for _ in range(64):
        identity = f"ship-or-hold-kp-{run_id}-{secrets.token_hex(12)}"
        arm = native.assignment(identity)
        if len(selected[arm]) < 2:
            selected[arm].append(identity)
        if all(len(group) == 2 for group in selected.values()):
            return selected
    raise RuntimeError("Could not enroll both native pilot arms without opening a participant.")


class QuietServer(ThreadingHTTPServer):
    def handle_error(self, *_args):
        # Trace only typed browser/controller failures; don't expose request targets or exception strings.
        pass


def safe_backend(event):
    # Don't persist command output, environment IDs, raw labels, fixture keys or invitation material.
    diagnostic = event.get("diagnostic") or {}
    return {**{key: event.get(key) for key in ("action", "attempt", "status", "writes", "write_attempts",
                "elapsed_seconds", "finished_elapsed_seconds", "backend_elapsed_seconds") if key in event},
            **({"verification": {key: diagnostic.get(key) for key in ("status", "code", "phase", "timings_seconds")}}
               if diagnostic else {})}


def safe_ticket(ticket):
    outcome = ticket.get("outcome") or {}
    return {"ticket": ticket["order"], "outcome": outcome.get("status"),
            "decision_elapsed_seconds": outcome.get("decision_elapsed_seconds"),
            "verification_elapsed_seconds": outcome.get("verification_elapsed_seconds"),
            "writes": outcome.get("writes"), "actions": [safe_backend(row) for row in ticket["events"]]}


def pending_worker(state):
    return any(ticket["applying"] or ticket.get("rechecking") for ticket in state["tickets"])


def run_drill(pipe, report, output, directory, backend, staging_key, binary, run_id):
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "layer4"))
    from drill import Drill, Store, PILOT_COHORTS, load_protocol, token_digest
    from fixtures import FixtureService
    from ship_or_hold import catalog, handler

    setup_started = monotonic()
    if backend == "staging":
        native, details = stage_native(directory, staging_key, binary, run_id)
        identities = paired_identities(native, run_id)
        fixtures = FixtureService(binary)
        report["native"] = {**details, "assignment_method": "Pilot-only paired transient native evaluations. Exposure at first open."}
    else:
        from real_simulater_testing.sandbox import LocalExperiment, LocalFixtures

        native, identities = LocalExperiment(time), None
        fixtures = LocalFixtures(85, 35)

    base_protocol, source_hash = load_protocol()
    cutoff = time() + 3 * 3600
    protocol, derived = pilot_protocol(base_protocol, source_hash, cutoff)
    report["scoring"] = {"reviewed_v2_sha256": source_hash, "pilot_v2_sha256": derived,
                         "seconds_per_exposure": PARTICIPANT_SECONDS, "pilot_cutoff_utc": protocol["collection_cutoff_utc"]}
    db = directory / "private.sqlite"
    store = Store(db, {"cohort": native.cohort, "protocol_sha256": derived})
    report["pilot_backend_setup_seconds"] = round(monotonic() - setup_started, 3)
    PILOT_COHORTS.add(native.cohort)
    session_for_identity = {}
    with ThreadPoolExecutor(max_workers=1) as jobs:
        drill = Drill(store, native, fixtures, catalog(), protocol, jobs)
        with QuietServer(("127.0.0.1", 0), handler(drill)) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for index, (arm, profile) in enumerate(PLAN, start=1):
                    session = f"K{index:02d}"
                    provision_started = monotonic()
                    if identities is not None:
                        token, identity = drill.invite(pilot_identity=identities[arm].pop())
                    else:
                        fixtures.verification = "recover_once" if profile else "verified"
                        token, identity = drill.invite()
                        native.register(identity, arm)
                    session_for_identity[identity] = session
                    key = token_digest(token)
                    state = store.get(key)
                    names = tuple(name for ticket in state["tickets"] for name in (
                        ticket["fixture"]["feature"], *(row["name"] for row in ticket["fixture"]["evidence"]["overrides"])))
                    provision_seconds = round(monotonic() - provision_started, 3)
                    result = operate(pipe, invite_url=f"http://127.0.0.1:{server.server_port}/#{token}",
                                     binding=(str(db), key, cutoff), task=DRILL_TASK, persona=PROFILES[profile],
                                     trace_path=output / f"{session}.jsonl", fixture_names=names,
                                     deadline_seconds=PARTICIPANT_SECONDS, max_actions=None)
                    row = {"id": session, "planned_arm": arm, "profile": profile + 1,
                           "fixture_provision_seconds": provision_seconds, **result}
                    report["sessions"].append(row)
                    write_report(output / "summary.json", report)
                    if (result.get("status") in {"actor_lost", "controller_watchdog", "operator_exception"}
                            or (result.get("browser_failures") or {}).get("browser_close_error")
                            or result.get("leakage_detected")):
                        report["status"] = "stopped_to_protect_pilot"
                        break
                    # Let in-flight checks settle before admitting the next browser. Scoring keeps its original deadline.
                    state = store.get(key)
                    settle_started = monotonic()
                    while state["first_exposure"] is not None and pending_worker(state) and time() < drill.deadline(state):
                        sleep(1)
                        state = store.get(key)
                    row["backend_settle_after_browser_seconds"] = round(monotonic() - settle_started, 3)
                    if pending_worker(state):
                        report["status"] = "stopped_with_outstanding_verification"
                        break
                # Early model stops remain exposed. Let their scorer windows close before exporting final results.
                open_rows = [row for row in store.all() if row["first_exposure"] is not None
                             and drill.view(row)["status"] == "open"]
                if open_rows and report["status"] == "running":
                    sleep(max(0, max(drill.deadline(row) for row in open_rows) - time()) + 0.1)
                ledger = drill.export()
                report["ledger_counts"] = ledger["counts"]
                report["ledger"] = [{"id": session_for_identity[row["identity"]], "arm": row["arm"],
                                     "passed": row["passed"], "status": row["status"], "exposure": row["exposure"],
                                     "conversion": row["conversion"], "tickets": [safe_ticket(t) for t in row["tickets"]]}
                                    for row in ledger["participants"]]
                if report["status"] == "running":
                    report["status"] = "pilot_complete"
                write_report(output / "summary.json", report)
                if identities is not None:
                    expected = {arm: {"exposures": counts["exposed"], "conversions": counts["passed"]}
                                for arm, counts in ledger["counts"].items()}
                    try:
                        reconciliation = native.reconcile(expected, refresh=True, admin_key=staging_key)
                        report["native"]["reconciliation"] = {k: reconciliation[k] for k in (
                            "status", "counts", "exposure_chart", "exact_match", "refresh")}
                    except Exception:
                        report["native"]["reconciliation"] = {"status": "unavailable"}
                else:
                    report["synthetic_receipts"] = {
                        name: sum(event["event"] == name for event in native.events())
                        for name in ("experiment_exposure", "release_drill_passed")}
            finally:
                server.shutdown()
                thread.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=("staging", "simulated"), required=True)
    parser.add_argument("--model-source", choices=("gpu", "hosted"), required=True)
    parser.add_argument("--flagsmith-bin")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    require_worker(args.output)
    args.output.mkdir(mode=0o700, exist_ok=False)
    model_key = os.environ.pop("OPENAI_API_KEY", None)
    stage_key = os.environ.pop(EVALUATION_SECRET, None)
    run_id = secrets.token_hex(6)
    report = {"status": "initializing", "scope": "pilot_only", "backend": args.backend,
              "reviewed_product_commit": BASE, "run": run_id, "sessions": []}
    start = monotonic()
    try:
        if args.model_source == "hosted" and not model_key:
            report["status"] = "missing_authorized_model_key"
            return 2
        if args.backend == "staging" and (not stage_key or not args.flagsmith_bin):
            report["status"] = "missing_scoped_staging_key_or_cli"
            return 2
        with TemporaryDirectory(prefix="controller-", dir=args.output.parent) as scratch, actor(args.model_source, model_key) as (pipe, settings):
            from .practice import PRACTICE_TEXT, serve_practice

            report["model"] = settings
            report["model_initialization_seconds"] = round(monotonic() - start, 3)
            report["status"] = "practice_running"
            write_report(args.output / "summary.json", report)
            with serve_practice(initial_seconds=25, recovery_seconds=25, limit_seconds=PRACTICE_SECONDS) as practice:
                outcome = operate(pipe, invite_url=practice.url, task=PRACTICE_TEXT, persona=PRACTICE_PROFILE,
                                  trace_path=args.output / "practice.jsonl", fixture_names=(),
                                  deadline_seconds=PRACTICE_SECONDS, max_actions=None)
                assessed = practice.result()
            report["practice"] = {"browser": outcome, "qualified": practice_passed(assessed, outcome),
                                  "observed_events": assessed.get("events", [])}
            if not report["practice"]["qualified"]:
                report["status"] = "practice_not_qualified"
                return 1
            report["status"] = "running"
            write_report(args.output / "summary.json", report)
            run_drill(pipe, report, args.output, Path(scratch), args.backend, stage_key, args.flagsmith_bin, run_id)
        return 0 if report["status"] == "pilot_complete" else 1
    except Exception as error:
        report.update(status="pilot_error", error_type=type(error).__name__)
        return 1
    finally:
        report["wall_seconds"] = round(monotonic() - start, 3)
        report["capacity"] = workload_estimates(report)
        write_report(args.output / "summary.json", report)


if __name__ == "__main__":
    sys.exit(main())
