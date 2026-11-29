"""Project browser-visible evidence and trace values without raw fixture names."""

from collections import Counter
import hashlib
import re
import secrets


# The current drill issues l4d_<hex> fixtures and appends _pilot to one segment.
# Include the rollout readback label and obvious legacy fixture names as well.
_NAMES = r"\b(?:l4d_[a-z0-9_-]+|rollout-f\d+-e\d+|checkout_v2|pilot|" \
         r"(?:ready|conflict|blocked|safe)[_-](?:checkout|fixture|ticket)(?:[_-][a-z0-9]+)*|" \
         r"(?:checkout|fixture|ticket)[_-](?:ready|conflict|blocked|safe)(?:[_-][a-z0-9]+)*)\b"
_URL = re.compile(r"\b(?:https?|file)://[^\s<>\"'\\]+", re.IGNORECASE)
_SECRET = re.compile(
    r"\bBearer\s+[a-z0-9_-]{16,}\b|"
    r"\b(?:sk-[a-z0-9_-]{16,}|(?:ser|env)\.[a-z0-9_-]{12,})\b|"
    r"(?<![a-z0-9_-])[a-z0-9_-]{43}(?![a-z0-9_-])|"
    r"\b(?:api[_ -]?key|access[_ -]?token|password|secret)[\"']?\s*[:=]\s*[\"']?[^\s,;\"'}]+",
    re.IGNORECASE,
)


def _literals(values):
    return "|".join(re.escape(item) for item in sorted(set(filter(None, values)), key=len, reverse=True))


class PrivacyProjection:
    """Alias references consistently within one session and drop credentials and links."""

    def __init__(self, *, fixture_names=(), private_strings=()):
        names = _literals(fixture_names)
        if names:
            names = rf"(?<![a-z0-9_-])(?:{names})(?![a-z0-9_-])|"
        self._fixture = re.compile(names + _NAMES, re.IGNORECASE)
        private = _literals(private_strings)
        self._private = re.compile(private) if private else None
        self._key = secrets.token_bytes(32)
        self._counts = Counter()

    def _alias(self, match):
        self._counts["fixture_replacements"] += 1
        digest = hashlib.blake2s(match[0].casefold().encode(), digest_size=8, key=self._key).hexdigest()
        return f"ref_{digest}"

    def text(self, value):
        if self._private is not None:
            value, count = self._private.subn("[redacted]", value)
            self._counts["private_replacements"] += count
        value, count = _URL.subn("[redacted URL]", value)
        self._counts["links_replaced"] += count
        value, count = _SECRET.subn("[redacted]", value)
        self._counts["private_replacements"] += count
        value = self._fixture.sub(self._alias, value)
        if (self._fixture.search(value) or _URL.search(value) or _SECRET.search(value)
                or (self._private is not None and self._private.search(value))):
            raise ValueError("The sanitized browser projection still contains a protected value.")
        return value

    def project(self, value):
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.project(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.project(item) for item in value)
        if isinstance(value, dict):
            return {self.project(key): self.project(item) for key, item in value.items()}
        if value is None or isinstance(value, (int, float)):
            return value
        raise TypeError("The privacy projection accepts only JSON-compatible values.")

    def audit(self):
        return dict(self._counts)
