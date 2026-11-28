"""Repository-local pins and executable Python checkout contract for the installed workflow."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit

from checkout_verification import SDK_VERSION, _sample_ids, _verified_scope
from toggle_roll.core import SkillError, VerificationError


CONFIG = Path(".toggle-roll/checkout.json")
KEY_VAR = "TOGGLE_ROLL_MANAGEMENT_KEY"
ORIGIN_VAR = "TOGGLE_ROLL_TRUSTED_ORIGIN"


@dataclass(frozen=True)
class ProjectCheckout:
    root: Path
    origin: str
    organisation_id: int
    project_id: int
    project_name: str
    environment: str
    environment_id: int
    feature: str
    checkout_file: str
    source: bytes

    @classmethod
    def load(cls, root):
        root = Path(root).resolve(strict=True)
        config = root / CONFIG
        if config.resolve() != config:
            raise SkillError("The checkout configuration must be a regular file inside the project.")
        try:
            record = json.loads(config.read_text())
            fields = {"origin", "organisation_id", "project_id", "project_name", "environment",
                      "environment_id", "feature", "checkout_file"}
            if not isinstance(record, dict) or set(record) != fields:
                raise ValueError
            for name in ("organisation_id", "project_id", "environment_id"):
                if type(record[name]) is not int or record[name] < 1:
                    raise ValueError
            for name in ("origin", "project_name", "feature", "environment", "checkout_file"):
                if not isinstance(record[name], str) or not record[name] or record[name] != record[name].strip():
                    raise ValueError
            origin = record["origin"]
            url = urlsplit(origin)
            if (not url.hostname or url.username is not None or url.password is not None or url.query or url.fragment
                    or url.path or origin != f"{url.scheme}://{url.netloc}" or not (
                        url.scheme == "https" or url.scheme == "http" and url.hostname in {"localhost", "127.0.0.1"})):
                raise ValueError
            if record["environment"] != "staging":
                raise SkillError("The installed checkout workflow only runs in an environment named staging.")
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,99}", record["feature"]):
                raise ValueError
            # Run only a reviewed, single-file application entry point, not installed or linked code.
            relative = Path(record["checkout_file"])
            if (relative.is_absolute() or ".." in relative.parts or relative.suffix != ".py"
                    or any(part.startswith(".") for part in relative.parts)):
                raise ValueError
            entry = root / relative
            if entry.resolve() != entry or not entry.is_file() or entry.stat().st_size > 256 * 1024:
                raise ValueError
            return cls(root, **record, source=entry.read_bytes())
        except (KeyError, TypeError, OSError, ValueError) as exc:
            raise SkillError("Read .toggle-roll/checkout.json and check its scope, IDs and repository-relative checkout_file.") from exc

    def public(self):
        return {"checkout_file": self.checkout_file, "sha256": hashlib.sha256(self.source).hexdigest(),
                "function": "render_checkout(current_user)", "sdk": f"flagsmith=={SDK_VERSION}"}

    def credential(self):
        if os.getenv(ORIGIN_VAR) != self.origin or not os.getenv(KEY_VAR):
            raise SkillError(f"Export {ORIGIN_VAR} for the exact trusted origin and {KEY_VAR} before preview.")
        netloc = urlsplit(self.origin).netloc.replace("-", "__").replace(".", "_").replace(":", "_")
        return "FLAGSMITH_API_KEY" if self.origin == "https://api.flagsmith.com" else f"FLAGSMITH_API_KEY_{netloc}"

    def probe(self, mode, key, enabled_id, disabled_id, hidden=False):
        # Pass the approved source bytes via stdin. Only the SDK key reaches the app process.
        with tempfile.TemporaryDirectory(prefix="toggle-roll-checkout-") as directory:
            request = {"mode": mode, "origin": self.origin, "environment_key": key, "feature": self.feature,
                       "source": self.source.decode("utf-8"), "enabled_id": enabled_id, "disabled_id": disabled_id,
                       "hide_disabled_flags": hidden}
            environment = {"PATH": os.defpath, "HOME": directory, "TMPDIR": directory}
            for name in ("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE"):
                if os.getenv(name):
                    environment[name] = os.environ[name]
            try:
                command = [sys.executable, "-I", "-B", str(Path(__file__).with_name("project_probe.py"))]
                raw = subprocess.run(command, input=json.dumps(request), text=True, encoding="utf-8",
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=80,
                                     cwd=directory, env=environment, check=True)
                result = json.loads(raw.stdout)
                if result.get("status") == "verified":
                    return {"passed": True, "sdk": f"flagsmith=={SDK_VERSION}", "application": self.public(),
                            "observed": result["observed"], "evaluation_sources": result["sources"],
                            "evaluation_seconds": result["timings"]}
                if result.get("code") == "sdk_unavailable":
                    raise VerificationError("The checkout's SDK could not reach staging.", code="sdk_unavailable",
                                            incomplete=True, evidence={"scenario": result["scenario"]})
                raise VerificationError("The application checkout did not satisfy the supported contract.",
                                        code="checkout_mismatch", evidence={"scenario": result.get("scenario"), "mode": mode})
            except subprocess.TimeoutExpired:
                raise VerificationError("The checkout probe exceeded its bounded deadline.", code="sdk_unavailable",
                                        incomplete=True, evidence={"mode": mode}) from None
            except (OSError, ValueError, KeyError, subprocess.CalledProcessError):
                raise SkillError(f"Application probe failed to load. Verify the app contract and flagsmith=={SDK_VERSION}.") from None

    def verify(self, key, result):
        hidden = _verified_scope(self.origin, self.feature, result)
        enabled_id, disabled_id = _sample_ids(result.get("verification"))
        return self.probe("live", key, enabled_id, disabled_id, hidden)
