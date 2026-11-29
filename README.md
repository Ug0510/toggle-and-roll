# Toggle & Roll

“Let 10% of our signed-in customers try the new checkout.” Toggle & Roll turns a request like this into a release plan inside Codex or Claude Code. It reads your project, checks which Flagsmith rules already exist, and shows you the steps. You review the plan before anything changes in staging.

[Try the planner](https://toggleandroll.udit-gupta.com/#planner) · [Watch the demo on YouTube](https://youtu.be/vw-rEBtVTxI) · [Watch on the website](https://toggleandroll.udit-gupta.com/#demo) · [Read the developer guide](https://toggleandroll.udit-gupta.com/docs.html#install)

**Try the conflict ticket from the demo.** Ask for a 10% checkout rollout when a pilot rule already controls the same flag. The planner recommends **Hold**, identifies the rule, and asks which audience should take priority. The plan has zero release steps until someone resolves the conflict. [Open the conflict ticket](https://toggleandroll.udit-gupta.com/?example=conflict#planner)

## Try it in your project

Run these commands from your project folder on macOS or Linux with Python 3.10 or later.

```sh
curl -fsSLO https://toggleandroll.udit-gupta.com/downloads/toggle-roll.pyz
python3 toggle-roll.pyz install
python3 .toggle-roll/cli.py doctor
```

The last command checks that Codex and Claude Code can each find the planner and its twelve specialist skills. Open a fresh assistant session in that folder and try this request.

> Roll out the new checkout to 10% of signed-in users in staging. Show me the plan first.

### Try a complete example from source

This example uses a sample project where the checkout code exists and the flag is missing. It works offline after cloning and needs no Flagsmith account.

```sh
git clone https://github.com/Ug0510/toggle-and-roll.git
cd toggle-and-roll
sample_dir="$(mktemp -d)"
cp -R layer2/eval/fixtures/missing-checkout/. "$sample_dir"
python3 integration/installer.py install --repo "$sample_dir"
cd "$sample_dir"
python3 .toggle-roll/cli.py plan 'Roll out the new checkout to 10% of signed-in users in staging'
```

You should see two steps. **Feature Flags** creates a plan for a flag that starts off. **Percentage Rollout** plans the 10% release. If you leave the percentage out, the planner asks how much traffic should get the new checkout.

## How Flagsmith fits in

A feature flag lets the same app show different checkout versions to different people. Self-hosted Flagsmith stores the flag and its audience rules. The app uses the Flagsmith SDK to decide which checkout to show.

For the supported staging checkout, the release tool previews the change and asks for approval. After applying it, the tool reads the saved rule back, checks both checkout versions with signed-in test accounts, and verifies that guests still get the original checkout. The separate *Ship or Hold?* exercise uses Flagsmith to assign the Manual and Assisted experiences and record experiment events.

## What we tested

We tested whether an editable recommendation helps a coding agent decide when to roll out a feature and when to hold. Every simulated Codex session saw the same two checkout tickets. To pass, its first choices had to be right on both. The ready ticket needed only a percentage rollout. The other needed a Hold that named the conflicting pilot rule and explained why a developer had to decide which audience took priority.

**Experiment #12 ran 400 new simulated sessions in 200 matched pairs.** Self-hosted Flagsmith assigned 200 sessions to each group. Manual agents chose their own steps. Assisted agents could accept or edit the planner’s suggestion.

| Experiment #12 group | Both decisions correct | Pass rate |
| --- | ---: | ---: |
| Assisted | 145 of 200 | **72.5%** |
| Manual | 12 of 200 | **6.0%** |

Flagsmith recorded one exposure per simulated session and one conversion per pass. Its 400 exposures and 157 conversions matched our session records. The completed dashboard reports a greater than 99% win probability for Assisted on these two tickets. [Scoring and Flagsmith screenshot](https://toggleandroll.udit-gupta.com/docs.html#pilot)

**Earlier pilot #11** used 40 simulated sessions. Assisted passed in 16 of 20 (80%) and Manual in 1 of 20 (5%). The benchmark assigned those groups offline, and we later imported the results into Flagsmith. A separate live staging drill (#10) stopped after two sessions with zero full passes. [Planner used in the pilot](https://github.com/Ug0510/toggle-and-roll/commit/16bbd32df35f2dac39508f8bc10b7d344b5cd1f1)

## Find your way around the code

| Folder | What you’ll find |
| --- | --- |
| [integration](integration/) | Installer, project commands, and the skill instructions installed for each assistant |
| [layer0](layer0/) | Setup for self-hosted Flagsmith |
| [layer1](layer1/) | Twelve specialist skills for tasks such as creating flags, choosing an audience, and rolling back a change |
| [layer2](layer2/) | The planner that reads the project, picks skills, and asks for missing details |
| [layer3](layer3/) | The tool that applies and verifies an approved staging checkout rollout |
| [layer4](layer4/) | The two-ticket *Ship or Hold?* exercise and its scoring rules |
| [real_simulater_testing](real_simulater_testing/) | The live pilot runner and local tests for scoring, retries, and event counts. |
| [website](website/) | The public planner interface and its read-only planning API |

## License and credits

Toggle & Roll’s own code uses the MIT license. Flagsmith retains its original license and notices. The bundled DM Sans font uses the SIL Open Font License. Reference films, screen recordings, demo exports, audio, logos, and artwork retain their own terms. [MIT license](LICENSE) · [Flagsmith license](layer0/LICENSE.flagsmith.txt) · [Font license](website/public/assets/dm-sans-license.txt)
