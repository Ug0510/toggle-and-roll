# Toggle & Roll

**You call the shots. We handle the rollout.**

Toggle & Roll gives your coding assistant (Codex or Claude Code) twelve Flagsmith skills and a master router. You describe a release in plain English. The router reads your repository and your Flagsmith state, picks only the skills you need, orders them, and tells you when **not** to touch something. An approval-gated executor then applies the supported checkout rollout to Flagsmith and verifies what real users get.

[Live planner](https://toggleandroll.udit-gupta.com/) · [Developer guide](https://toggleandroll.udit-gupta.com/docs.html#start) · [Release playground](https://flagsmith.udit-gupta.com/try/) · Built on self-hosted, open-source [Flagsmith](https://github.com/Flagsmith/flagsmith)

## Quick start

macOS or Linux, Python 3.10 or later, from your project folder:

```sh
curl -fsSLO https://toggleandroll.udit-gupta.com/downloads/toggle-roll.pyz
python3 toggle-roll.pyz install
python3 .toggle-roll/cli.py doctor
```

`doctor` reports 13 skills (12 Flagsmith skills plus the master router) for each assistant. The installer writes them to `.agents/skills/` (Codex) and `.claude/skills/` (Claude Code). Planning runs locally and needs no credentials.

Then ask your assistant:

> `$toggle-roll-master` Roll out the new checkout to 10% of signed-in users in staging. Show me the plan first.

From a source checkout, use `python3 integration/installer.py install --repo /path/to/your/project`.

## What it does

| You ask | Toggle & Roll |
| --- | --- |
| Roll out the new checkout to 10% of signed-in users in staging | If the flag is missing: Feature Flags → Percentage Rollout. If it exists and is off: Percentage Rollout only. Discovery and SDK steps are skipped, citing evidence from your code |
| Same request, but a pilot override already serves that flag | **Hold recommended.** Cites the override and asks the owner which audience takes priority, before any write |
| Same request, with no environment named | Asks: *"Which exact Flagsmith environment should receive the rollout?"* |
| Change the search page size to 20 in staging | Remote Configuration, after checking the setting's type in your code |
| Show checkout only to beta users in staging | Segmentation, after finding the trusted account trait in your code. It asks if the trait isn't trustworthy |

The twelve skills are Project Discovery, SDK Integration, Feature Flags, Remote Configuration, Segmentation, Percentage Rollout, A/B Experimentation, Safe Rollback, Flag Cleanup, Migration, Security Audit and Environment Management. Each is a native [Agent Skills](https://agentskills.io) `SKILL.md` with a machine-readable `skill.json` execution contract: [`layer1/skills/`](layer1/skills) and [`layer2/skills/toggle-roll-master/`](layer2/skills/toggle-roll-master).

## How Flagsmith is used

Flagsmith is the system of record. Toggle & Roll adds planning, approval and verification on top of it.

- **Self-hosted Flagsmith OSS:** Docker on a VM, HTTPS, PostgreSQL, backups ([`layer0/`](layer0)).
- **Official Flagsmith CLI:** used by the skills for every management read and write: features, feature-specific segments, segment overrides.
- **Flagsmith Python SDK:** the app evaluates flags per signed-in identity. The executor verifies real behavior: both signed-in outcomes, repeat identities and anonymous fallback.
- **Percentage rollout:** a `PERCENTAGE_SPLIT` rule on `$.identity.identifier` in a feature-specific segment, enabled only in staging.
- **Native Experimentation:** a multivariate flag assigns each Ship or Hold participant 50/50, and the native Results page reports exposures and conversions that we reconcile against our own ledger.

## Architecture

1. **Layer 1, Skills:** twelve Flagsmith playbooks with instructions, inputs, completion criteria and safe-execution rules.
2. **Layer 2, Master router:** a read-only planner that reads code and a redacted Flagsmith snapshot, selects and orders skills, skips satisfied steps with evidence, asks for missing facts, and recommends Hold on competing overrides.
3. **Layer 3, Executor:** previews the exact writes and a plan digest, applies only with `--apply --expected-plan DIGEST`, reads the rule back, verifies app behavior, and replays with zero writes.
4. **Layer 4, Ship or Hold:** a native Flagsmith A/B experiment that measures whether Toggle & Roll's suggestion helps developers decide better.

## Measured results

- **Codex end to end:** Codex CLI 0.158.0 (gpt-6-luna) ran the installed skills in a fresh project.
  - The approved 10% staging rollout made **3 writes**.
  - 4 of 48 stable test accounts got the new checkout, 44 and every guest stayed on classic.
  - The replay verified in 98.77 s with **0 writes**.
  - Tokens for the session: 303,131 input (251,904 cached) and 1,208 output.
- **Claude Code:** discovered all 13 skills. A model-controlled Claude Code execution is being recorded for the demo.
- **Matched planning benchmark** (Percentage Rollout, same model):
  - Checks passed rose from **1/5 to 5/5**.
  - Commands fell from **10 to 3**.
  - Time fell from 36.5 s to 32.5 s.
  - Tokens went from 65,913 to 66,676 (+1.2%). We favour a correct plan over a slightly cheaper wrong one.
- **Ship or Hold experiment:**
  - Twenty scripted sessions confirmed that Flagsmith's native counts match our ledger. That run used random actions, so it is a reporting check, not a performance result.
  - The first four-session simulated pilot (v2) ended 0/2 vs 0/2 full passes. Root cause: the v2 router ignored existing overrides, so Assisted was told to ship the conflicting ticket.
  - The router now recommends Hold in that case. Protocol v3 ([`protocol_v3.json`](real_simulater_testing/launch_pilot/protocol_v3.json)) reruns the experiment with 40 simulated developers, 20 per arm, and is frozen before running. Results will be published here whichever arm wins.

## Run the tests

```sh
python3 -B -m unittest discover -s layer1/eval -p 'test_*.py'
python3 -B -m unittest discover -s layer2/eval -p 'test_router.py'
python3 -B -m unittest discover -s layer3/eval -p 'test_*.py'
python3 -B -m unittest discover -s layer4 -p 'test_*.py'
python3 -B -m unittest discover -s integration -p 'test_*.py'
```

## Hackathon tracks

- **Test Something Real:** the Ship or Hold native Flagsmith A/B experiment.
- **AI Agents and Feature Flags:** Codex and Claude Code skills, the CLI and API, and human approval of the exact plan digest.
- **Build on Open Source Flagsmith:** a self-hosted deployment plus a reusable installer and planner.
- **Flagsmith Agent Skills:** twelve Agent Skills plus a router, with recorded token counts.

## License

The code is MIT ([LICENSE](LICENSE)). Flagsmith is used under its own license ([layer0/LICENSE.flagsmith.txt](layer0/LICENSE.flagsmith.txt)).
