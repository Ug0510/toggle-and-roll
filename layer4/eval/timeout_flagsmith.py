#!/usr/bin/env python3
"""Wrap the real CLI for one isolated recovery-pilot verification fault."""

import os
from pathlib import Path
import sys
import time


real_cli = Path(os.environ["TOGGLE_ROLL_RECOVERY_PILOT_CLI"]).resolve()
if real_cli == Path(__file__).resolve() or not real_cli.is_file():
    sys.exit("Provide the real Flagsmith CLI through TOGGLE_ROLL_RECOVERY_PILOT_CLI.")
args = sys.argv[1:]
if "evaluate" in args and args[-3:] == ["--identity", "toggle-roll-check-0", "--json"]:
    time.sleep(60)  # The actual CLI subprocess watchdog ends this call after 25 seconds.
os.execv(real_cli, [str(real_cli), *args])
