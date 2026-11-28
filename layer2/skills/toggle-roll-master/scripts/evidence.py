"""Collect bounded, local evidence for the Toggle & Roll router."""

import ast
from contextlib import contextmanager
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from itertools import islice
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

try:
    import tomllib
except ImportError:  # Python 3.10 can still use source and requirements files.
    tomllib = None


SNAPSHOT = Path(".toggle-roll/flagsmith-state.json")
SKIP_DIRS = {"build", "dist", "docs", "eval", "examples", "fixtures", "node_modules",
             "test", "tests", "vendor", "venv", "__pycache__"}
MANIFESTS = {"pyproject.toml", "requirements.txt", "package.json"}
FEATURE_KEY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
CONFIG_TYPES = {"str": "string", "int": "integer", "float": "number", "bool": "boolean",
                "dict": "object", "list": "array"}
MAX_FILE_BYTES = 65_536
MAX_ENTRIES_PER_DIR = 256
MAX_DIRECTORIES = 48
MAX_FILES = 80
MAX_DEPTH = 5
DIRECTORY_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
FILE_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)


def item(path, observation, line=None):
    source = path.as_posix()
    return {"source": f"{source}:{line}" if line else source, "observation": observation}


def fact(state="unknown", evidence=None):
    return {"state": state, "evidence": evidence or []}


def object_without_duplicates(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def parse_json(contents):
    try:
        return json.loads(contents, object_pairs_hook=object_without_duplicates)
    except (TypeError, ValueError, RecursionError):
        return None


@contextmanager
def open_directory(root_fd, parts):
    fd = os.dup(root_fd)
    try:
        for part in parts:
            child = os.open(part, DIRECTORY_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def read_text(root_fd, path):
    try:
        with open_directory(root_fd, path.parts[:-1]) as parent:
            fd = os.open(path.name, FILE_FLAGS, dir_fd=parent)
            with os.fdopen(fd, "rb") as stream:
                details = os.fstat(stream.fileno())
                if not stat.S_ISREG(details.st_mode) or details.st_size > MAX_FILE_BYTES:
                    return None
                contents = stream.read(MAX_FILE_BYTES + 1)
    except OSError:
        return None
    try:
        return contents.decode("utf-8") if len(contents) <= MAX_FILE_BYTES else None
    except UnicodeError:
        return None


def source_paths(root_fd):
    found = []
    pending = [Path(".")]
    complete = True
    for _ in range(MAX_DIRECTORIES):
        if not pending or len(found) >= MAX_FILES:
            break
        directory = pending.pop()
        try:
            with open_directory(root_fd, directory.parts) as fd, os.scandir(fd) as entries:
                listing = list(islice(entries, MAX_ENTRIES_PER_DIR + 1))
                if len(listing) > MAX_ENTRIES_PER_DIR:
                    complete = False
                    continue
                for entry in sorted(listing, key=lambda value: value.name):
                    if entry.name.startswith(".") or not entry.name.isprintable():
                        continue
                    path = directory / entry.name
                    if entry.is_dir(follow_symlinks=False) and entry.name not in SKIP_DIRS:
                        if len(path.parts) <= MAX_DEPTH:
                            pending.append(path)
                        else:
                            complete = False
                    elif entry.is_file(follow_symlinks=False) and (path.suffix == ".py" or path.name in MANIFESTS):
                        if (path.name.startswith("test_") or path.stem.endswith("_test")) and path.suffix == ".py":
                            continue
                        if len(found) >= MAX_FILES:
                            complete = False
                            break
                        found.append(path)
        except OSError:
            complete = False
    return sorted(found), complete and not pending


def feature_key(value):
    return value if isinstance(value, str) and FEATURE_KEY.fullmatch(value) else None


def key_label(value):
    return " ".join(re.split(r"[\s_.-]+", value.casefold())).strip()


def name_path(node):
    if isinstance(node, ast.Name):
        return (node.id,)
    if isinstance(node, ast.Attribute):
        return (*base, node.attr) if (base := name_path(node.value)) else ()
    return ()


def argument(call, index, *names):
    if index < len(call.args):
        return call.args[index]
    return next((keyword.value for keyword in call.keywords if keyword.arg in names), None)


def literal_string(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def constant_boolean(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, bool) else None


def authenticated_principals(test):
    """Recognize affirmative framework-style authentication checks."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And):
        return set().union(*(authenticated_principals(value) for value in test.values))
    candidate = test.func if isinstance(test, ast.Call) and not test.args and not test.keywords else test
    path = name_path(candidate)
    if path and path[-1] == "is_authenticated" and path[:-1] in {
        ("current_user",), ("user",), ("request", "user"),
    }:
        return {path[:-1]}
    return set()


@dataclass(frozen=True)
class Binding:
    kind: str
    feature: str | None = None
    stable: bool = False
    principal: tuple[str, ...] = ()
    traits: tuple["TraitBinding", ...] = ()
    value_type: str | None = None


@dataclass(frozen=True)
class TraitBinding:
    key: str
    value_type: str | None
    labels: tuple[str, ...]


def audience_label(value):
    label = key_label(value)
    first, _, rest = label.partition(" ")
    return rest if first in {"is", "has", "can"} and rest else label


def account_trait(key, value, principal, bindings):
    value_type = None
    labels = None
    if isinstance(value, ast.Call) and len(value.args) == 1 and not value.keywords:
        cast = name_path(value.func)
        if cast in {("bool",), ("str",), ("int",)} and cast[0] not in bindings:
            value_type, value = CONFIG_TYPES[cast[0]], value.args[0]
    elif isinstance(value, ast.Compare) and len(value.ops) == 1:
        comparison = value.comparators[0]
        if not isinstance(comparison, ast.Constant):
            return None
        if isinstance(value.ops[0], ast.Eq) and isinstance(comparison.value, str):
            labels = (key_label(comparison.value),)
        elif not (isinstance(value.ops[0], (ast.Eq, ast.Is)) and comparison.value is True):
            return None
        value_type, value = "boolean", value.left
    path = name_path(value)
    if not path or path[:-1] not in {principal, (*principal, "account")}:
        return None
    field = path[-1]
    field_label, key_audience = audience_label(field), audience_label(key)
    if value_type is None and (
        key_label(field) != field_label or (field_label == key_audience and field_label in {"beta", "internal", "vip", "enterprise"})
    ):
        value_type = "boolean"
    # The value source establishes the audience. A misleading trait key alone cannot do so.
    if labels is None:
        labels = tuple(sorted({key_label(field), field_label}))
    return TraitBinding(key, value_type, labels)


def trusted_traits(expression, principal, authenticated, bindings):
    if principal not in authenticated or not isinstance(expression, ast.Dict):
        return ()
    keys = [literal_string(node) for node in expression.keys]
    if None in keys or len(keys) != len(set(keys)):
        return ()
    trusted = []
    for key, value in zip(keys, expression.values):
        key = feature_key(key)
        if key and (trait := account_trait(key, value, principal, bindings)):
            trusted.append(trait)
    return tuple(trusted)


class PythonEvidence:
    def __init__(self, path, tree):
        self.path = path
        self.sdk = []
        self.sdk_gates = {}
        self.gates = {}
        self.identities = {}
        self.configs = {}
        self.traits = {}
        self.scan(tree.body, {}, set())

    def binding(self, expression, bindings, authenticated):
        if isinstance(expression, ast.Name):
            return bindings.get(expression.id)
        if key := feature_key(literal_string(expression)):
            return Binding("key", feature=key)
        if isinstance(expression, ast.Attribute):
            path = name_path(expression)
            if path and path[-1] in {"id", "pk", "account_id", "customer_id"} and path[:-1] in authenticated:
                return Binding("identity", stable=True, principal=path[:-1])
            receiver = self.binding(expression.value, bindings, authenticated)
            if receiver == Binding("module") and expression.attr == "Flagsmith":
                return Binding("constructor")
        if (isinstance(expression, ast.BoolOp) and isinstance(expression.op, ast.Or)
                and len(expression.values) == 2 and isinstance(expression.values[1], ast.Constant)):
            primary = self.binding(expression.values[0], bindings, authenticated)
            return primary if primary and primary.kind == "config" else None
        if not isinstance(expression, ast.Call):
            return None
        cast_type = self.declared_type(expression.func, bindings)
        if cast_type and len(expression.args) == 1 and not expression.keywords:
            operand = self.binding(expression.args[0], bindings, authenticated)
            if operand and operand.kind == "config":
                return Binding("config", operand.feature, value_type=cast_type)
        called = self.binding(expression.func, bindings, authenticated)
        if called in {Binding("constructor"), Binding("factory")}:
            return Binding("client")
        if not isinstance(expression.func, ast.Attribute):
            return None
        owner = self.binding(expression.func.value, bindings, authenticated)
        method = expression.func.attr
        if owner == Binding("client") and method in {"get_identity_flags", "get_environment_flags"}:
            identifier = argument(expression, 0, "identifier", "identity") if method == "get_identity_flags" else None
            identity = self.binding(identifier, bindings, authenticated)
            if identity and identity.kind == "identity":
                traits = trusted_traits(argument(expression, 1, "traits"), identity.principal, authenticated, bindings)
                return Binding("flags", stable=True, traits=traits)
            return Binding("flags")
        key_binding = self.binding(argument(expression, 0, "feature", "feature_name"), bindings, authenticated)
        key = key_binding.feature if key_binding and key_binding.kind == "key" else None
        if key and owner and owner.kind == "flags" and method == "is_feature_enabled":
            return Binding("sdk_gate", key, owner.stable, traits=owner.traits)
        if key and owner and owner.kind == "flags" and method == "get_feature_value":
            return Binding("config", key)
        fallback = next((keyword.value for keyword in expression.keywords if keyword.arg == "fallback"), None)
        if key and method == "enabled" and isinstance(fallback, ast.Constant) and fallback.value is False:
            identity = self.binding(argument(expression, 1, "identity", "identifier", "customer_id"), bindings, authenticated)
            return Binding("gate", key, bool(identity and identity.kind == "identity"))
        return None

    def record(self, records, row, observation):
        entry = item(self.path, observation, row.lineno)
        if entry not in records and len(records) < 4:
            records.append(entry)

    def record_gate(self, expression, binding, observation):
        if not binding or binding.kind not in {"gate", "sdk_gate"}:
            return
        key = binding.feature
        self.record(self.gates.setdefault(key, []), expression, observation)
        if binding.kind == "sdk_gate":
            self.record(self.sdk_gates.setdefault(key, []), expression,
                        "This feature gate reads flags from the initialized Flagsmith Python client.")
            if binding.stable:
                self.record(self.identities.setdefault(key, []), expression,
                            "The SDK evaluation uses an authenticated account ID or a documented stable account identifier.")
            for trait in binding.traits:
                self.record(self.traits.setdefault(key, {}).setdefault(trait, []), expression,
                            "This feature's SDK evaluation receives a trait from the same authenticated principal's account data.")

    def record_config(self, expression, key, value_type, observation):
        types = self.configs.setdefault(key, {})
        self.record(types.setdefault(value_type, []), expression, observation)

    def declared_type(self, expression, bindings):
        if isinstance(expression, ast.Name) and expression.id not in bindings:
            return CONFIG_TYPES.get(expression.id)
        return None

    def typed_config(self, expression, bindings, authenticated):
        if (isinstance(expression, ast.Call) and name_path(expression.func) == ("isinstance",)
                and "isinstance" not in bindings and len(expression.args) == 2):
            value, expected = expression.args
        elif (isinstance(expression, ast.Compare) and len(expression.ops) == 1
              and isinstance(expression.ops[0], (ast.Is, ast.IsNot, ast.Eq, ast.NotEq))
              and isinstance(expression.left, ast.Call) and name_path(expression.left.func) == ("type",)
              and "type" not in bindings and len(expression.left.args) == 1):
            value, expected = expression.left.args[0], expression.comparators[0]
        else:
            return
        if not (value_type := self.declared_type(expected, bindings)):
            return
        config = self.binding(value, bindings, authenticated)
        if config and config.kind == "config":
            self.record_config(expression, config.feature, value_type,
                               "Application code checks the type of the value returned by this exact Flagsmith configuration key.")

    def returned(self, expression, bindings, authenticated, return_type):
        binding = self.binding(expression, bindings, authenticated)
        self.record_gate(expression, binding, "An application function returns the evaluation of this exact feature gate.")
        if binding and binding.kind == "config":
            types = {value for value in (return_type, binding.value_type) if value}
            for value_type in sorted(types) or [None]:
                observation = ("An application function declares the type returned from this exact Flagsmith configuration key."
                               if value_type else "An application function returns the value of this exact Flagsmith configuration key.")
                self.record_config(expression, binding.feature, value_type, observation)

    def gate(self, expression, bindings, authenticated):
        if isinstance(expression, ast.BoolOp):
            for value in expression.values:
                self.gate(value, bindings, authenticated)
                if isinstance(expression.op, ast.And):
                    if constant_boolean(value) is False:
                        break
                    authenticated = authenticated | authenticated_principals(value)
                elif constant_boolean(value) is True:
                    break
        elif isinstance(expression, ast.UnaryOp) and isinstance(expression.op, ast.Not):
            self.gate(expression.operand, bindings, authenticated)
        else:
            self.typed_config(expression, bindings, authenticated)
            self.record_gate(expression, self.binding(expression, bindings, authenticated),
                             "An application branch evaluates this exact feature flag.")

    def expression(self, expression, bindings, authenticated):
        if isinstance(expression, ast.IfExp):
            self.gate(expression.test, bindings, authenticated)
            self.expression(expression.test, bindings, authenticated)
            condition = constant_boolean(expression.test)
            if condition is not False:
                self.expression(expression.body, bindings, authenticated | authenticated_principals(expression.test))
            if condition is not True:
                self.expression(expression.orelse, bindings, authenticated)
        elif isinstance(expression, ast.expr):
            if isinstance(expression, ast.Call):
                binding = self.binding(expression, bindings, authenticated)
                if binding and binding.kind == "flags":
                    self.record(self.sdk, expression, "Application source calls the initialized Flagsmith Python client to obtain flags.")
            for child in ast.iter_child_nodes(expression):
                self.expression(child, bindings, authenticated)
        elif isinstance(expression, ast.keyword):
            self.expression(expression.value, bindings, authenticated)

    def scan(self, statements, bindings, authenticated, return_type=None):
        for statement in statements:
            if isinstance(statement, ast.Import):
                for imported in statement.names:
                    exposed = imported.asname or imported.name.split(".")[0]
                    bindings[exposed] = Binding("module") if imported.name == "flagsmith" else None
            elif isinstance(statement, ast.ImportFrom):
                for imported in statement.names:
                    bindings[imported.asname or imported.name] = (
                        Binding("constructor") if statement.level == 0 and statement.module in {"flagsmith", "flagsmith.flagsmith"}
                        and imported.name == "Flagsmith" else None
                    )
            elif isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
                local = bindings.copy()
                doc = (ast.get_docstring(statement) or "").lower()
                stable = all(re.search(pattern, doc) for pattern in (r"\bstable\b", r"\b(?:account|customer|user)\b", r"\b(?:id|identifier)s?\b"))
                args = statement.args
                parameters = [*args.posonlyargs, *args.args, *args.kwonlyargs]
                parameters.extend(arg for arg in (args.vararg, args.kwarg) if arg is not None)
                for arg in parameters:
                    local[arg.arg] = Binding("identity", stable=True) if stable and arg.arg in {
                        "account_id", "customer_id", "user_id", "identity_id",
                    } else None
                self.scan(statement.body, local, set(), self.declared_type(statement.returns, bindings))
                body = statement.body[1:] if ast.get_docstring(statement) is not None else statement.body
                direct_factory = (isinstance(statement, ast.FunctionDef) and len(body) == 1
                                  and isinstance(body[0], ast.Return)
                                  and self.binding(body[0].value, local, set()) == Binding("client"))
                bindings[statement.name] = Binding("factory") if direct_factory else None
            elif isinstance(statement, ast.ClassDef):
                self.scan(statement.body, bindings.copy(), set())
                bindings[statement.name] = None
            elif isinstance(statement, ast.If):
                condition = constant_boolean(statement.test)
                if condition is not None:
                    authenticated = self.scan(statement.body if condition else statement.orelse, bindings, authenticated, return_type)
                    continue
                self.gate(statement.test, bindings, authenticated)
                self.expression(statement.test, bindings, authenticated)
                yes = bindings.copy()
                no = bindings.copy()
                negated_auth = (authenticated_principals(statement.test.operand)
                                if isinstance(statement.test, ast.UnaryOp) and isinstance(statement.test.op, ast.Not)
                                else set())
                yes_auth = self.scan(statement.body, yes, authenticated | authenticated_principals(statement.test), return_type)
                no_auth = self.scan(statement.orelse, no, authenticated | negated_auth, return_type)
                guard_exits = negated_auth and isinstance(statement.body[-1], (ast.Return, ast.Raise))
                authenticated = no_auth if guard_exits else yes_auth & no_auth
                for key in yes.keys() | no.keys():
                    bindings[key] = yes.get(key) if yes.get(key) == no.get(key) else None
            elif isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                self.expression(statement.value, bindings, authenticated)
                binding = (None if isinstance(statement, ast.AugAssign)
                           else self.binding(statement.value, bindings, authenticated))
                if isinstance(statement, ast.AnnAssign) and binding and binding.kind == "config":
                    value_type = self.declared_type(statement.annotation, bindings)
                    binding = Binding("config", binding.feature, value_type=value_type or binding.value_type)
                targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
                for target in targets:
                    if isinstance(target, ast.Name):
                        bindings[target.id] = binding
                    if path := name_path(target):
                        authenticated = {principal for principal in authenticated
                                         if principal[:len(path)] != path and path[:len(principal)] != principal}
            elif isinstance(statement, (ast.Try, ast.With, ast.AsyncWith)):
                authenticated = authenticated & self.scan(statement.body, bindings.copy(), authenticated, return_type)
                if isinstance(statement, ast.Try):
                    for handler in statement.handlers:
                        authenticated = authenticated & self.scan(handler.body, bindings.copy(), authenticated, return_type)
                    authenticated = authenticated & self.scan(statement.orelse, bindings.copy(), authenticated, return_type)
                    authenticated = authenticated & self.scan(statement.finalbody, bindings.copy(), authenticated, return_type)
            elif isinstance(statement, (ast.Return, ast.Expr)):
                self.expression(statement.value, bindings, authenticated)
                if isinstance(statement, ast.Return):
                    self.returned(statement.value, bindings, authenticated, return_type)
                    break
        return authenticated


def manifest_evidence(path, text):
    declared = False
    if path.name == "requirements.txt":
        declared = bool(re.search(r"^\s*flagsmith(?:\[[^\n]+\])?\s*(?:[<>=!~;#]|$)", text, re.I | re.M))
    elif path.name == "pyproject.toml" and tomllib is not None:
        try:
            project = tomllib.loads(text).get("project", {})
            declared = any(re.match(r"^flagsmith\s*(?:[<>=!~;\[]|$)", value, re.I)
                           for value in project.get("dependencies", []))
        except (ValueError, AttributeError, TypeError, RecursionError):
            pass
    elif path.name == "package.json":
        manifest = parse_json(text)
        dependencies = manifest.get("dependencies") if isinstance(manifest, dict) else None
        declared = isinstance(dependencies, dict) and bool({"flagsmith", "flagsmith-nodejs"} & dependencies.keys())
    if declared:
        return item(path, "The manifest declares a Flagsmith runtime dependency. Application use requires source evidence.")
    return None


def origin_value(origin):
    if not isinstance(origin, str) or not origin.isprintable() or any(char.isspace() for char in origin):
        return None
    try:
        parsed = urlsplit(origin)
        port = parsed.port
        allowed = parsed.scheme == "https" or (parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"})
        if (allowed and parsed.hostname and parsed.username is None and parsed.password is None
                and parsed.path in {"", "/"} and not parsed.query and not parsed.fragment
                and (port is None or port > 0)):
            return origin.rstrip("/")
    except ValueError:
        pass
    return None


def snapshot_scope(snapshot, environment):
    scope = {}
    if origin := origin_value(snapshot.get("origin")):
        scope["origin"] = origin
    project = snapshot.get("project_id")
    if type(project) is int and project > 0:
        scope["project_id"] = project
    environments = snapshot.get("environments")
    target = environments.get(environment) if isinstance(environments, dict) and environment else None
    if (isinstance(target, dict) and isinstance(target.get("flags"), dict)
            and isinstance(target.get("complete"), bool) and environment.isprintable()):
        scope["environment"] = environment
        return scope, target
    return scope, None


def flag_fact(target, key):
    if not target or not key:
        return fact()
    inventory = target["flags"]
    if key not in inventory and target["complete"] and all(
        feature_key(name) and isinstance(value, dict) and isinstance(value.get("type"), str)
        and isinstance(value.get("enabled"), bool) for name, value in inventory.items()
    ):
        return fact("missing", [item(SNAPSHOT, "The complete target environment inventory excludes this exact feature key.")])
    flag = inventory.get(key)
    if isinstance(flag, dict) and flag.get("type") == "standard" and isinstance(flag.get("enabled"), bool):
        state = "enabled" if flag["enabled"] else "disabled"
        return fact(state, [item(SNAPSHOT, f"The target environment lists this standard flag as {state}.")])
    return fact(evidence=[item(SNAPSHOT, "The target environment snapshot does not establish this standard flag's state.")])


def own_rollout(row, feature_id, environment_id):
    """Recognize only the environment-owned segment that the executor would update."""
    if (type(feature_id) is not int or feature_id < 1 or type(environment_id) is not int or environment_id < 1
            or type(row.get("feature_id")) is not int or row["feature_id"] != feature_id
            or row.get("name") != f"rollout-f{feature_id}-e{environment_id}"):
        return False
    rule = row.get("rule")
    conditions = rule.get("conditions") if isinstance(rule, dict) else None
    if not (isinstance(rule, dict) and rule.get("type") == "ALL" and not rule.get("rules")
            and isinstance(conditions, list) and len(conditions) == 1 and isinstance(conditions[0], dict)
            and conditions[0].get("property") == "$.identity.identifier"
            and conditions[0].get("operator") == "PERCENTAGE_SPLIT"):
        return False
    try:
        percent = Decimal(str(conditions[0].get("value")))
        return percent.is_finite() and 0 <= percent <= 100
    except InvalidOperation:
        return False


def override_fact(target, key):
    """Enabled segment or identity overrides that already serve this flag and would outrank or compete with a rollout."""
    flag = target["flags"].get(key) if target and key else None
    result = {"competing": [], "reviewed": [], "evidence": []}
    if not isinstance(flag, dict):
        return result
    segments = flag.get("segment_overrides", [])
    identities = flag.get("identity_overrides", [])
    identity_count = flag.get("identity_override_count", len(identities) if isinstance(identities, list) else None)
    if (not isinstance(segments, list) or not isinstance(identities, list) or type(identity_count) is not int
            or identity_count < len(identities) or any(not isinstance(row, dict) or type(row.get("enabled")) is not bool
            or type(row.get("id")) is not int or row["id"] < 1 for row in segments)):
        result["invalid"] = True
        return result
    for row in segments:
        if not row["enabled"] or own_rollout(row, flag.get("id"), target.get("id")):
            continue
        summary = {"id": row.get("id"), "name": row.get("name"), "priority": row.get("priority"), "rule": row.get("rule")}
        label = f"segment override {row.get('id')} ({row.get('name') or 'unnamed'}) at priority {row.get('priority')}"
        review = row.get("precedence_review")
        if not isinstance(review, str) or review.strip().casefold() in {"", "unrecorded", "not recorded", "unreviewed", "pending"}:
            result["competing"].append(summary)
            result["evidence"].append(item(SNAPSHOT, f"An enabled {label} already serves this flag and its precedence against a new rollout is unreviewed."))
        else:
            result["reviewed"].append(summary)
            result["evidence"].append(item(SNAPSHOT, f"The {label} has a recorded precedence review: {row['precedence_review']}."))
    if identity_count:
        result["competing"].append({"id": None, "name": "identity overrides", "count": identity_count})
        result["evidence"].append(item(SNAPSHOT, f"{identity_count} identity override(s) already pin this flag for specific accounts and always take priority over segments."))
    return result


def application_fact(name, observed, target, key):
    recorded = target.get("application") if target else None
    values = recorded.get(key) if isinstance(recorded, dict) and key else None
    missing = isinstance(values, dict) and values.get(name) == "missing"
    if missing:
        declaration = item(SNAPSHOT, f"The snapshot explicitly marks this feature's {name} prerequisite missing for the target environment.")
        if observed:
            return fact(evidence=[declaration, *observed])
        return fact("missing", [declaration])
    return fact("satisfied", observed) if observed else fact()


def configuration_fact(target, key, types):
    evidence = [notice for notices in types.values() for notice in notices][:6]
    known = types.keys() - {None}
    value_type = next(iter(known)) if len(known) == 1 else None
    if types and not known and target:
        flag = target["flags"].get(key)
        if isinstance(flag, dict) and flag.get("type") == "standard" and isinstance(flag.get("enabled"), bool):
            value = flag.get("value")
            declared = value.get("type") if isinstance(value, dict) else None
            stored = value.get("value") if isinstance(value, dict) else value
            stored_type = CONFIG_TYPES.get(type(stored).__name__)
            if stored_type and (not isinstance(value, dict) or stored_type == declared):
                value_type = stored_type
                evidence.append(item(SNAPSHOT, "The snapshot records the existing value type for this exact configuration key."))
    status = "satisfied" if types and len(known) <= 1 else "unknown"
    return {**fact(status, evidence), "key": key if types else None, "value_type": value_type}


def trait_facts(candidates):
    grouped = {}
    for candidate, evidence in candidates.items():
        key = candidate.key
        if key not in grouped:
            grouped[key] = {**fact("satisfied", evidence[:6]), "key": key,
                            "value_type": candidate.value_type, "labels": list(candidate.labels)}
        else:
            prior = grouped[key]
            prior.update(state="unknown", value_type=None,
                         labels=sorted(set(prior["labels"]) & set(candidate.labels)),
                         evidence=[*prior["evidence"], *evidence][:6])
    return grouped


def inspect_repository(root: Path, feature: str | None, environment: str | None) -> dict:
    result = {"feature": None, "scope": {}, "repository": [],
              "sdk": fact(), "identity": fact(), "gate": fact(), "flag": fact(),
              "config": {**fact(), "key": None, "value_type": None}, "traits": {},
              "overrides": {"competing": [], "reviewed": [], "evidence": []}}
    if not getattr(os, "O_NOFOLLOW", 0) or os.open not in os.supports_dir_fd or os.scandir not in os.supports_fd:
        result["repository"].append(item(Path("."), "This platform cannot perform the no-symlink repository scan."))
        return result
    try:
        root_fd = os.open(root, DIRECTORY_FLAGS)
    except OSError:
        result["repository"].append(item(Path("."), "The selected repository is unavailable for a regular directory scan."))
        return result
    try:
        return _inspect(root_fd, feature, environment, result)
    finally:
        os.close(root_fd)


def _inspect(root_fd, requested, environment, result):
    repository = result["repository"]
    contents = read_text(root_fd, SNAPSHOT)
    snapshot = parse_json(contents)
    if isinstance(snapshot, dict):
        repository.append(item(SNAPSHOT, "Read the local Flagsmith snapshot with no live verification."))
    else:
        snapshot = {}
        repository.append(item(SNAPSHOT, "No readable, well-formed local Flagsmith snapshot was available."))
    scope, target = snapshot_scope(snapshot, environment)
    result["scope"] = scope
    sdk, sdk_gates, gates, identities = [], {}, {}, {}
    configs, traits = {}, {}
    paths, complete = source_paths(root_fd)
    for path in paths:
        text = read_text(root_fd, path)
        if text is None:
            complete = False
            continue
        if path.suffix == ".py":
            try:
                observed = PythonEvidence(path, ast.parse(text))
            except (SyntaxError, ValueError, RecursionError):
                complete = False
                continue
            sdk.extend(observed.sdk)
            for observed_facts, merged in ((observed.sdk_gates, sdk_gates), (observed.gates, gates),
                                           (observed.identities, identities)):
                for name, notices in observed_facts.items():
                    merged.setdefault(name, []).extend(notices)
            for observed_facts, merged in ((observed.configs, configs), (observed.traits, traits)):
                for name, candidates in observed_facts.items():
                    for candidate, notices in candidates.items():
                        merged.setdefault(name, {}).setdefault(candidate, []).extend(notices)
        elif (note := manifest_evidence(path, text)) and len(repository) < 8:
            repository.append(note)
    if not complete:
        repository.append(item(Path("."), "The source scan reached a limit or skipped unreadable application files."))
    elif not sdk and not gates:
        repository.append(item(Path("."), "Supported application patterns did not establish SDK or feature-gate integration."))
    repository.extend(sdk[:2])
    for notices in islice(gates.values(), 2):
        repository.extend(notices[:1])

    aliases = snapshot.get("aliases")
    key = feature_key(aliases.get(requested)) if isinstance(aliases, dict) and requested else None
    if key:
        repository.append(item(SNAPSHOT, "An exact local alias maps the request to a feature key."))
    elif feature_key(requested) and (requested in gates or requested in configs or (target and requested in target["flags"])):
        key = requested
    elif requested:
        matches = [candidate for candidate in gates.keys() | configs.keys() if key_label(candidate) == key_label(requested)]
        if len(matches) == 1:
            key = matches[0]
    elif not requested and complete and len(gates) == 1:
        key = next(iter(gates))
    sdk_observations = sdk_gates.get(key, []) if key else sdk
    result.update(feature=key, sdk=application_fact("sdk", sdk_observations[:6], target, key),
                  identity=application_fact("identity", identities.get(key, [])[:6], target, key),
                  gate=application_fact("gate", gates.get(key, [])[:6], target, key), flag=flag_fact(target, key))
    result["config"] = configuration_fact(target, key, configs.get(key, {}))
    result["traits"] = trait_facts(traits.get(key, {}))
    result["overrides"] = override_fact(target, key)
    return result
