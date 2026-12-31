"""Read only the manager mapping from the installed routing file."""
import json
from pathlib import Path
import re
import unicodedata

import mgr_hc as hc

CONFIG = Path(__file__).resolve().parents[1] / "skills/mgr/references/persona-llm-map.yaml"


def invalid(key, reason):
    raise hc.Failure("rejected", 1, cause="bad_llm_config", key=key, reason=reason)


def scalar(key, value):
    if key == "inheritFromRuntime":
        if value not in ("true", "false"):
            invalid(key, "expected boolean")
        return value == "true"
    if value.startswith(("'", '"')):
        if len(value) < 2 or value[0] != value[-1] or "\\" in value:
            invalid(key, "invalid quoted string")
        value = value[1:-1]
    elif (value.lower() in ("true", "false", "null", "~", "yes", "no", "on", "off")
          or not re.fullmatch(r"[A-Za-z][A-Za-z0-9._/@:\[\]-]*", value)
          or value.endswith(":")):
        invalid(key, "expected string")
    if not value or value.startswith("-") or any(
            c.isspace() or c in "'\"" or unicodedata.category(c) == "Cc" for c in value):
        invalid(key, "invalid argument")
    return value


def mapping(raw):
    fields = {}
    role = indent = None
    found = empty = False
    for line in raw.removeprefix("\ufeff").split("\n"):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace() and not line.startswith("- "):
            match = re.fullmatch(r"""([\w.-]+|"[^"\\]*"|'[^'\\]*') *:( .*)?""", line)
            if not match:
                invalid("manager", "expected top-level role mapping")
            role = match[1][1:-1] if match[1].startswith(("'", '"')) else match[1]
            if role == "<<":
                invalid("manager", "merge keys are unsupported")
            if role != "manager":
                continue
            if found:
                invalid("manager", "duplicate key")
            found = True
            value = (match[2] or "").split(" #", 1)[0].strip()
            if value not in ("", "{}"):
                invalid("manager", "expected indented mapping or {}")
            empty = value == "{}"
            continue
        if role is None:
            invalid("manager", "unexpected indentation or sequence")
        if role != "manager":
            continue
        match = re.fullmatch(r"""( +)([\w-]+) *: +("[^"]*"|'[^']*'|\S+)(?: +#.*)? *""", line)
        if empty or not match or (indent and indent != match[1]):
            invalid(line.strip().split(":")[0] or "manager", "invalid mapping entry")
        indent, key, value = match.groups()
        if key not in ("model", "inheritFromRuntime", "concreteModel", "effort"):
            invalid(key, "unsupported key")
        if key in fields:
            invalid(key, "duplicate key")
        fields[key] = scalar(key, value)
    return fields


def manager(runtime):
    try:
        fields = mapping(CONFIG.read_text(encoding="utf-8"))
    except (OSError, UnicodeError) as exc:
        invalid("manager", type(exc).__name__)
    model = fields.get("model")
    if fields.get("inheritFromRuntime", model is None) != (model is None):
        invalid("inheritFromRuntime", "inconsistent with model")
    if model == "agy":
        raise hc.Failure("rejected", 1, cause="unsupported_cli", key="model", reason="agy")
    if model not in (None, "claude-code", "codex"):
        invalid("model", "unknown model")
    cli = {"claude-code": "claude", "codex": "codex", None: runtime}[model]
    if cli not in ("codex", "claude"):
        raise hc.Failure("rejected", 1, cause="unknown_cli")
    return dict(cli=cli, concreteModel=fields.get("concreteModel"), effort=fields.get("effort"))


def command(skill, cli, concreteModel=None, effort=None, *, prompt=""):
    if cli == "claude":
        args = ["claude"]
        if concreteModel:
            args.extend(["--model", concreteModel])
        if effort:
            args.extend(["--effort", effort])
        return args + [("/" + skill + " " + prompt).rstrip()]
    if cli != "codex":
        raise hc.Failure("rejected", 1, cause="unknown_cli")
    args = ["codex", "--no-daemon", "-c", "check_for_update_on_startup=false"]
    if concreteModel:
        args.extend(["-m", concreteModel])
    if effort:
        args.extend(["-c", "model_reasoning_effort=" + json.dumps(effort, ensure_ascii=False)])
    return args + ["$" + skill]
