"""Summarize a redacted, settled Ship or Hold ledger. Reads one local JSON file."""

import argparse
from collections import Counter
import json
from math import hypot, isfinite, sqrt
from pathlib import Path
from statistics import NormalDist, median


ARMS = ("manual", "assisted")
CONDITIONS = ("ready", "conflict")
ROLLOUT = "flagsmith-percentage-rollout"
Z95 = NormalDist().inv_cdf(0.975)
MEASURES = {
    "model_calls": "Model calls",
    "ui_submissions": "Form submissions",
    "invalid_selections": "Invalid model selections",
    "input_tokens": "Reported input tokens",
    "cached_input_tokens": "Cached input tokens (included in input)",
    "output_tokens": "Reported output tokens",
    "reasoning_output_tokens": "Reported reasoning tokens",
    "model_seconds": "Model time, seconds",
    "locked_wait_seconds": "Locked-form wait, seconds",
    "operator_wall_seconds": "Participant time, seconds",
    "provisioning_seconds": "Fixture setup, seconds",
}


def wilson(passes, opened):
    if not opened:
        return None
    p = passes / opened
    denominator = 1 + Z95**2 / opened
    center = (p + Z95**2 / (2 * opened)) / denominator
    radius = Z95 * sqrt(p * (1 - p) / opened + Z95**2 / (4 * opened**2)) / denominator
    return [0.0 if not passes else center - radius, 1.0 if passes == opened else center + radius]


def difference(assisted, manual):
    a, m = assisted["rate"], manual["rate"]
    if a is None or m is None:
        return {"rate": None, "interval": None}
    al, au = assisted["wilson95"]
    ml, mu = manual["wilson95"]
    d = a - m
    # Newcombe's two-sided hybrid score interval (method 10, no continuity correction).
    return {"rate": d, "interval": [d - hypot(a - al, mu - m), d + hypot(au - a, m - ml)]}


def measured(values):
    values = list(values)
    known = [x for x in values if x is not None]
    if any(type(x) not in (int, float) or not isfinite(x) or x < 0 for x in known):
        raise ValueError("Expected a nonnegative finite measurement or null.")
    return {"known": len(known), "missing": len(values) - len(known),
            "known_sum": sum(known) if known or not values else None,
            "median": median(known) if known else None}


def indexed(rows):
    result = {}
    for row in rows:
        if row["id"] in result or row["arm"] not in ARMS:
            raise ValueError("Duplicate session ID or unknown arm.")
        result[row["id"]] = row
    return result


def read_ticket(ticket):
    actions = ticket.get("actions")
    applies = [a for a in actions if a["action"] == "apply"] if actions is not None else None
    extra = None
    choices = ticket.get("operator_choices")
    if ticket["fixture_condition"] == "ready" and choices is not None:
        plans = [c.get("skills") for c in choices if c.get("action") == "apply"]
        if all(isinstance(plan, list) for plan in plans):
            if applies is not None and len(plans) != len(applies):
                raise ValueError("Apply choices and executor receipts disagree.")
            extra = [s for plan in plans for s in plan if s != ROLLOUT]
    return {
        "position": ticket.get("ticket"), "outcome": ticket.get("outcome"), "correct": ticket.get("correct"),
        "decision_seconds": ticket.get("decision_elapsed_seconds"),
        "verification_seconds": ticket.get("verification_elapsed_seconds"),
        "applies": None if applies is None else len(applies),
        "write_attempt_receipts": None if applies is None else [a.get("write_attempts") for a in applies],
        "write_receipts": None if applies is None else [a.get("writes") for a in applies],
        "extra_skills_in_ready_applies": extra,
    }


def summarize_tickets(rows, condition):
    tickets = [row["tickets"].get(condition) for row in rows]
    found = [t for t in tickets if t is not None]
    missing = len(tickets) - len(found)
    result = {
        "expected": len(tickets), "missing_tickets": missing,
        "correct": sum(t["correct"] is True for t in found),
        "incorrect": sum(t["correct"] is False for t in found),
        "correctness_unreported": missing + sum(t["correct"] is None for t in found),
        "outcomes": dict(Counter(t["outcome"] or "unreported" for t in found)),
        "decision_seconds": measured(t.get("decision_seconds") if t else None for t in tickets),
        "verification_seconds": measured(t.get("verification_seconds") if t else None for t in tickets),
        "applies_per_session": measured(t.get("applies") if t else None for t in tickets),
        "sessions_with_apply": sum(bool(t["applies"]) for t in found),
    }
    for key in ("write_attempt_receipts", "write_receipts"):
        per_ticket = [t[key] if t else None for t in tickets]
        result[key] = {**measured(v for receipts in per_ticket if receipts is not None for v in receipts),
                       "tickets_without_action_log": sum(receipts is None for receipts in per_ticket)}
    if condition == "ready":
        selections = [t["extra_skills_in_ready_applies"] if t else None for t in tickets]
        result["additional_skill_selections"] = {
            "by_skill": dict(Counter(s for skills in selections if skills is not None for s in skills)),
            "selections_per_session": measured(len(s) if s is not None else None for s in selections),
        }
    return result


def analyze(summary):
    if not isinstance(summary.get("ledger"), list) or "ledger_counts" not in summary:
        raise ValueError("A settled redacted ledger and its official counts are required.")
    sessions = indexed(summary.get("sessions", []))
    ledger = indexed(summary["ledger"])
    if sessions.keys() - ledger.keys():
        raise ValueError("A session is absent from the settled ledger.")
    rows = []
    for sid, row in sorted(ledger.items()):
        run = sessions.get(sid, {})
        if run and run["arm"] != row["arm"]:
            raise ValueError("Session arm differs from the scorer ledger.")
        tickets = {}
        for ticket in row.get("tickets") or []:
            condition = ticket["fixture_condition"]
            if condition not in CONDITIONS or condition in tickets:
                raise ValueError("Unexpected or duplicate ticket condition.")
            if ticket.get("correct") is not None and type(ticket["correct"]) is not bool:
                raise ValueError("Invalid scorer correctness value.")
            tickets[condition] = read_ticket(ticket)
        rows.append({
            "id": sid, "arm": row["arm"], "pass": row.get("pass"), "status": row.get("status"),
            "profile": run.get("profile"), "operator_stop": run.get("operator_stop"),
            "tickets": tickets, **{k: run.get(k) for k in MEASURES},
            "observed_usage_on_interruption": run.get("observed_usage"),
        })
    arms = {}
    for arm in ARMS:
        grouped = [r for r in rows if r["arm"] == arm]
        counts = summary["ledger_counts"][arm]
        n, x = counts["exposed"], counts["passed"]
        if (type(n) is not int or type(x) is not int or not 0 <= x <= n or n != len(grouped)
                or any(type(r["pass"]) is not bool for r in grouped) or x != sum(r["pass"] for r in grouped)):
            raise ValueError("Composite counts and individual frozen scorer records disagree.")
        arms[arm] = {
            "opened": n, "passed": x, "rate": x / n if n else None, "wilson95": wilson(x, n),
            "tickets": {c: summarize_tickets(grouped, c) for c in CONDITIONS},
            "resources": {k: measured(r[k] for r in grouped) for k in MEASURES},
            "statuses": dict(Counter(r["status"] or "unreported" for r in grouped)),
            "operator_stops": dict(Counter(r["operator_stop"] or "unreported" for r in grouped)),
        }
    return {
        "experiment_id": summary.get("experiment_id"), "status": summary.get("status"),
        "stop_reason": summary.get("stop_reason"), "model": summary.get("model"),
        "protocol_sha256": summary.get("protocol_sha256"), "arms": arms,
        "assisted_minus_manual": difference(arms["assisted"], arms["manual"]),
        "native": summary.get("native"),
        "human_interventions": summary.get("human_interventions"),
        "infrastructure_interventions": summary.get("infrastructure_interventions",
            (summary.get("admission_recovery") or {}).get("infrastructure_interventions")),
        "infrastructure_failures": summary.get("infrastructure_failures", [] if "scoring_settled_utc" in summary else None),
        "sessions": rows,
    }


def value(x):
    if type(x) is int:
        return f"{x:,}"
    if isinstance(x, float):
        return f"{x:,.2f}".rstrip("0").rstrip(".")
    return "—" if x is None else str(x)


def observed(metric):
    return f"{value(metric['known_sum'])} ({metric['missing']} missing)" if metric["missing"] else value(metric["known_sum"])


def rate_span(bounds, signed=False):
    if bounds is None:
        return "unavailable"
    spec = "+.1f" if signed else ".1f"
    return " to ".join(format(x * 100, spec) for x in bounds)


def markdown(report):
    arms = report["arms"]
    a, m = arms["assisted"], arms["manual"]
    d = report["assisted_minus_manual"]
    lines = ["# Ship or Hold simulated developer results", "",
             f"Experiment {value(report['experiment_id'])} used {value(report['model'])}. "
             f"The run status is {value(report['status'])}.", ""]
    if report["stop_reason"]:
        lines += [f"Enrollment stopped for {report['stop_reason']}.", ""]
    lines += [
        f"{a['passed']} of {a['opened']} Assisted participants and {m['passed']} of {m['opened']} Manual "
        "participants passed both tickets within the scorer’s time limit.", "",
        "| Group | Opened | Passed | Pass rate | Wilson 95% interval |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, arm in arms.items():
        rate = "unavailable" if arm["rate"] is None else f"{arm['rate']:.1%}"
        interval = rate_span(arm["wilson95"]) + ("%" if arm["wilson95"] is not None else "")
        lines.append(f"| {name.title()} | {arm['opened']} | {arm['passed']} | {rate} | {interval} |")
    if d["rate"] is not None:
        change = d["rate"] * 100
        if change == 0:
            comparison = "The two groups had the same observed pass rate."
        else:
            direction = "higher" if change > 0 else "lower"
            comparison = f"The observed pass rate was **{abs(change):.1f} percentage points {direction}** with assistance."
        lines += ["", comparison + f" The Newcombe 95% interval for Assisted minus Manual was "
                  f"{rate_span(d['interval'], True)} percentage points."]
    lines += ["", "The intervals describe uncertainty across simulated sessions under the same model and protocol. "
              "Human developer outcomes require separate measurement.", "",
              "## Ticket decisions", "",
              "| Group | Ticket | Recorded correct / opened | Correctness unreported | Median decision time from exposure (s) | Timed decisions | Median verification time (s) | Timed verifications |",
              "|---|---|---:|---:|---:|---:|---:|---:|"]
    for name, arm in arms.items():
        for condition, ticket in arm["tickets"].items():
            time = ticket["decision_seconds"]
            lines.append(f"| {name.title()} | {condition.title()} | {ticket['correct']} / {ticket['expected']} | "
                         f"{ticket['correctness_unreported']} | {value(time['median'])} | {time['known']} | "
                         f"{value(ticket['verification_seconds']['median'])} | {ticket['verification_seconds']['known']} |")
    for name, arm in arms.items():
        conflict = arm["tickets"]["conflict"]
        ready = arm["tickets"]["ready"]
        extras = ready["additional_skill_selections"]
        counts = ", ".join(f"{skill} × {n}" for skill, n in sorted(extras["by_skill"].items()))
        receipts = conflict["write_receipts"]
        lines += ["", f"{name.title()} participants submitted Apply on the conflicting ticket "
                  f"{observed(conflict['applies_per_session'])} times across {conflict['sessions_with_apply']} "
                  f"sessions with a recorded Apply. Executor receipts recorded "
                  f"{observed(conflict['write_attempt_receipts'])} write attempts and {observed(receipts)} confirmed writes. "
                  f"{receipts['tickets_without_action_log']} conflict tickets lack action logs. "
                  f"Ready-ticket Apply plans contained {observed(extras['selections_per_session'])} selections beyond "
                  f"Percentage Rollout" + (f" ({counts})." if counts else ".")]
    lines += ["", "## Time and model usage", "",
              "| Recorded measure | Manual total | Assisted total | Manual median | Assisted median |",
              "|---|---:|---:|---:|---:|"]
    for k, label in MEASURES.items():
        x, y = m["resources"][k], a["resources"][k]
        lines.append(f"| {label} | {observed(x)} | {observed(y)} | {value(x['median'])} | {value(y['median'])} |")
    failures = report["infrastructure_failures"]
    lines += ["", f"Human interventions recorded by the controller numbered {value(report['human_interventions'])}."]
    if failures is not None:
        lines += [f"The infrastructure failure log contained {len(failures)} entries."]
    lines += [""]
    if report["infrastructure_interventions"] is not None:
        interventions = report["infrastructure_interventions"]
        label = "intervention" if interventions == 1 else "interventions"
        lines += [f"The run recorded {interventions} infrastructure {label}.", ""]
    if failures:
        lines += [", ".join(f"{r['id']} ({r['stage']})" for r in failures), ""]
    native = report["native"] or {}
    lines += [f"Native reconciliation status was {value(native.get('status'))}."]
    if native.get("fresh_after_scoring") is True:
        lines += ["Both native views refreshed after scoring and agreed with the ledger."]
    elif native.get("fresh_after_scoring") is False:
        lines += ["Fresh agreement with the ledger remains unconfirmed."]
    if native.get("counts"):
        for name, group in native["counts"].items():
            lines += [f"The {name.title()} native result counted {value(group.get('exposures'))} exposures "
                      f"and {value(group.get('conversions'))} conversions."]
    lines += ["",
              "## Opened sessions", "",
              "| Session | Group | Profile | Passed both | Ready outcome | Conflict outcome | Wall time (s) | Calls | Input / cached / output tokens |",
              "|---|---|---:|---|---|---|---:|---:|---:|"]
    for row in report["sessions"]:
        result = "Yes" if row["pass"] else "No"
        tickets = row["tickets"]
        outcomes = [value(tickets.get(c, {}).get("outcome")) for c in CONDITIONS]
        tokens = " / ".join(value(row[k]) for k in ("input_tokens", "cached_input_tokens", "output_tokens"))
        lines.append(f"| {row['id']} | {row['arm'].title()} | {value(row['profile'])} | {result} | "
                     f"{outcomes[0]} | {outcomes[1]} | {value(row['operator_wall_seconds'])} | "
                     f"{value(row['model_calls'])} | {tokens} |")
    lines += ["", "A dash marks an unreported value. Totals with missing observations include only the recorded values. "
              "Token counts include only usage returned by the model provider."]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("summary", type=Path)
    parser.add_argument("--format", choices=("markdown", "json"), default="markdown")
    args = parser.parse_args()
    try:
        report = analyze(json.loads(args.summary.read_bytes()))
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.exit(2, f"Could not analyze the summary: {error}\n")
    print(json.dumps(report, indent=2, allow_nan=False) if args.format == "json" else markdown(report))


if __name__ == "__main__":
    main()
