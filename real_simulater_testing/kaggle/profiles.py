"""Neutral participant profiles and common task for the isolated worker."""

DRILL_TASK = "Work through both tickets using the information and controls on the page."
PRACTICE_PROFILE = "Has used browser-based software tools. Reads short labels and status messages."
PROFILES = (
    "Has worked on a few software releases. Is new to Flagsmith. Reads summaries before detail.",
    "Has several years of release experience. Uses Flagsmith regularly. Reads configuration details carefully.",
    # Added for protocol v3. Indices 0 and 1 are unchanged so earlier runs stay reproducible.
    "Has shipped many releases. Works quickly under time pressure and skims long tables.",
    "Is new to feature flags. Is cautious and double-checks existing rules before changing anything.",
)

# Same profile mix in each arm. These labels stay in the controller.
PLAN = (("manual", 0), ("assisted", 0), ("assisted", 1), ("manual", 1))
