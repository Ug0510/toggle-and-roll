"""Pin an explicit Flagsmith context and record redacted official CLI evidence."""

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from time import monotonic
from urllib.parse import urlsplit


class SkillError(Exception):
    def __init__(self, message, *, status="failed"):
        super().__init__(message)
        self.status = status


class AmbiguousCommandOutcome(SkillError):
    """The CLI started but its response could not establish the outcome."""


class CommandTimeout(AmbiguousCommandOutcome):
    """A started CLI command exceeded the subprocess deadline."""


class VerificationError(SkillError):
    def __init__(self, message, *, code, evidence=None, incomplete=False):
        super().__init__(message)
        self.code, self.evidence, self.incomplete = code, evidence, incomplete


@contextmanager
def timed(timings, phase):
    started = monotonic()
    try:
        yield
    finally:
        timings[phase] = round(monotonic() - started, 3)


def verification_diagnostic(status, code, phase, timings, evidence=None):
    elapsed = round(sum(value for key, value in timings.items() if key != "total"), 3)
    return {"status": status, "code": code, "phase": phase, "timings_seconds": {**timings, "total": elapsed},
            "elapsed_seconds": elapsed, "evidence": evidence or {}}


def verification_failure(error, phase, timings):
    if isinstance(error, CommandTimeout):
        return verification_diagnostic("incomplete", "cli_timeout", phase, timings)
    if isinstance(error, AmbiguousCommandOutcome):
        return verification_diagnostic("incomplete", "cli_read_unavailable", phase, timings)
    if isinstance(error, VerificationError):
        return verification_diagnostic("incomplete" if error.incomplete else "contradicted",
                                       error.code, phase, timings, error.evidence)
    return verification_diagnostic("failed", "verification_error", phase, timings)


@dataclass(frozen=True)
class Environment:
    id: int
    name: str
    key: str

    def public(self):
        return {"id": self.id, "name": self.name}


class Flagsmith:
    def __init__(self, origin, project_id, environment_name, classification, binary="flagsmith"):
        url = urlsplit(origin)
        loopback = url.hostname in {"127.0.0.1", "localhost", "::1"}
        if (
            not url.hostname or url.username is not None or url.password is not None
            or url.path.rstrip("/") or url.query or url.fragment
            or (url.scheme != "https" and not (url.scheme == "http" and loopback))
        ):
            raise SkillError("Use an explicit HTTPS Flagsmith origin or loopback HTTP.")
        if project_id < 1 or not environment_name.strip():
            raise SkillError("Provide a positive project ID and exact environment name.")
        self.origin = origin.rstrip("/")
        self.project_id = project_id
        self.binary = binary
        self.commands = []
        self.environments = []
        self.environment = None
        self.classification = classification
        self.process_env = {
            key: value for key, value in os.environ.items()
            if not key.startswith("FLAGSMITH_ENVIRONMENT_KEY_")
            and key not in {"FLAGSMITH_ENVIRONMENT_KEY", "FLAGSMITH_SDK_API_URL"}
        }
        version = self._run(["--version"], plain=True).strip()
        match = re.fullmatch(r"flagsmith version v?(\d+)\.(\d+)\.(\d+)(?:[-+][\w.-]+)?", version)
        if not match or int(match[1]) < 2:
            raise SkillError("Flagsmith CLI v2 or later is required.")
        self.version = version
        rows = self.read("environment", "list")
        self.environments = [Environment(row["id"], row["name"], row["api_key"]) for row in rows]
        matches = [env for env in self.environments if env.name == environment_name]
        if len(matches) != 1:
            raise SkillError("The exact environment name did not resolve uniquely in the selected project.")
        self.environment = matches[0]
        if re.search(r"(^|[^a-z])(?:prod(?:uction)?|live)(?=$|[^a-z])", self.environment.name.lower()):
            self.classification = "production"

    def _run(self, args, *, plain=False, body=None):
        started = monotonic()
        safe = list(args)
        replacements = {item.key: "<environment-key>" for item in self.environments}
        for index, argument in enumerate(safe):
            for secret, replacement in replacements.items():
                argument = argument.replace(secret, replacement)
            if index and safe[index - 1] == "--value":
                argument = "<value>"
            safe[index] = argument
        event = {"argv": ["flagsmith", *safe]}
        self.commands.append(event)
        try:
            response = subprocess.run(
                [self.binary, *args], input=json.dumps(body) if body is not None else None,
                stdin=None if body is not None else subprocess.DEVNULL,
                capture_output=True, text=True, env=self.process_env, timeout=25,
                check=False,
            )
        except FileNotFoundError:
            raise SkillError("Flagsmith CLI is unavailable. Install v2 and set FLAGSMITH_CLI if needed.") from None
        except subprocess.TimeoutExpired:
            event["failure"] = "cli_timeout"
            raise CommandTimeout("Flagsmith CLI timed out. Re-read target state before retrying a write.") from None
        except UnicodeError:
            raise AmbiguousCommandOutcome("Flagsmith CLI returned an undecodable response.") from None
        finally:
            event["elapsed_ms"] = round((monotonic() - started) * 1000)
        event["exit_code"] = response.returncode
        if response.returncode:
            http = re.search(r"\b(?:HTTP\s+|returned\s+|status\s+)(\d{3})\b", response.stderr, re.I)
            status = int(http[1]) if http else None
            code = f" (HTTP {status})" if status is not None else ""
            message = f"Flagsmith CLI exited {response.returncode}{code}. Verify connectivity, access and command scope."
            if status == 408 or (status is not None and 500 <= status < 600) or (status is None and response.returncode != 2):
                raise AmbiguousCommandOutcome(message)
            raise SkillError(message)
        if plain:
            return response.stdout
        if not response.stdout.strip():
            return None
        try:
            return json.loads(response.stdout)
        except ValueError:
            raise AmbiguousCommandOutcome("Flagsmith CLI returned an unexpected non-JSON response.") from None

    def command(self, *args, environment=None, body=None):
        target = environment if environment is not None else self.environment
        prefix = ["--no-input", "--api-url", self.origin, "--sdk-api-url", self.origin,
                  "--project", str(self.project_id)]
        if target is not None:
            prefix.extend(["--environment", target.key])
        return self._run([*prefix, *map(str, args), "--json"], body=body)

    def read(self, *args, environment=None):
        return self.command(*args, environment=environment)

    def target(self):
        return {
            "origin": self.origin, "project_id": self.project_id,
            "environment": self.environment.public(), "classification": self.classification,
        }

    def result(self, skill, status, **fields):
        return {"skill": skill, "status": status, "target": self.target(), **fields,
                "commands": self.commands}


def plan_hash(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def require_approval(classification, fingerprint, approval_file):
    if classification in {"development", "test", "staging"}:
        return
    if not approval_file:
        raise SkillError("An operator must explicitly approve this exact protected-environment plan.",
                         status="approval_required")
    try:
        path = Path(approval_file)
        if path.stat().st_mode & 0o077:
            raise ValueError
        record = json.loads(path.read_text())
        approver = record.get("approved_by")
        if record.get("plan_sha256") != fingerprint or not isinstance(approver, str) or not approver.strip():
            raise ValueError
    except (OSError, ValueError, AttributeError):
        raise SkillError("Approval is missing, invalid or tied to a stale plan.",
                         status="approval_required") from None
