# Toggle & Roll

Toggle & Roll helps developers manage feature flags in plain English from Codex or Claude Code. Give beta testers early access, change a setting without redeploying, roll out a feature gradually, or plan how to retire an old flag.

Tell your assistant what you want to change. Toggle & Roll reads your code and your project’s Flagsmith inventory, finds what’s already in place, and suggests the steps you still need. You can edit the plan. If two rules disagree about who should see a feature, the planner recommends **Hold**, points to the conflict, and leaves the decision with you.

[Try the planner](https://toggleandroll.udit-gupta.com/#planner) · [Watch the demo on YouTube](https://youtu.be/vw-rEBtVTxI) · [Watch on the website](https://toggleandroll.udit-gupta.com/#demo) · [Read the developer guide](https://toggleandroll.udit-gupta.com/docs.html#install)

## What you can do with it

The planner draws on twelve Flagsmith playbooks. Here are a few ways to use them.

| When you want to… | How Toggle & Roll helps |
| --- | --- |
| Add flags to an app | Find where the app reads flags, connect the Flagsmith SDK, and plan a new feature switch. |
| Give a group early access | Check how the app identifies beta testers or customers on a particular plan, then target that audience. [Try the beta example](https://toggleandroll.udit-gupta.com/?example=beta#planner) |
| Tune a setting | Find the value the app reads from Flagsmith and plan a change, such as showing 20 search results per page. [Try the search example](https://toggleandroll.udit-gupta.com/?example=search#planner) |
| Release or test a change | Plan a gradual rollout, or set up an A/B test with two variants and a metric for success. |
| Maintain existing flags | Plan a rollback, remove obsolete flags, compare environments, review how SDK keys are used, or migrate flags between providers. |

## Try it in your project

Run these commands from your project folder on macOS or Linux with Python 3.10 or later.

```sh
curl -fsSLO https://toggleandroll.udit-gupta.com/downloads/toggle-roll.pyz
python3 toggle-roll.pyz install
python3 .toggle-roll/cli.py doctor
```

The last command checks that Codex and Claude Code can each find the planner and its twelve specialist skills. Open a fresh session in that folder, describe the change you want, and ask to see the plan first.

### Try it offline with a search setting

This sample app reads its search page size from Flagsmith. Its staging inventory lists the current value as 10. After cloning, you can plan a change to 20 locally without a Flagsmith account.

```sh
git clone https://github.com/Ug0510/toggle-and-roll.git
cd toggle-and-roll
sample_dir="$(mktemp -d)"
cp -R layer2/eval/fixtures/checkout-and-search/. "$sample_dir"
python3 integration/installer.py install --repo "$sample_dir"
cd "$sample_dir"
python3 .toggle-roll/cli.py plan 'Change the search page size to 20 in staging'
```

You should see one step, **Remote Configuration**, for the existing `search_page_size` setting. The command only prints a plan.

## How Flagsmith fits in

Self-hosted Flagsmith stores the flags, audience rules, and configuration values. Your app reads them through the Flagsmith SDK to decide which features a person sees and which values to use.

The checkout demo shows one workflow from plan to verified change. The release tool previews a staging rollout and asks for approval. After applying it, it reads back the saved rule, checks both checkout versions with signed-in test accounts, and verifies that guests still see the original. You can also try the same request with an overlapping pilot rule to see why the planner recommends **Hold**. [Try the conflict from the demo](https://toggleandroll.udit-gupta.com/?example=conflict#planner)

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
