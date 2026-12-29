"""Offline choices and validation for the account-specific model lists."""
import re

from snapshots import require

DEFAULT = {"provider": "codex", "model": "gpt-6.3-astra", "effort": "max"}
LEVELS = ("low", "medium", "high", "xhigh", "max")
CLAUDE_ID = re.compile(r"claude-(opus|sonnet)-([1-9][0-9]?)(?:-([1-9][0-9]?))?")


def claude_catalog(offered):
    """Only pinned Opus/Sonnet versions supporting adaptive thinking, newest Opus first."""
    ranked = {}
    for model, levels in offered.items():
        match = CLAUDE_ID.fullmatch(model)
        if not match:
            continue
        family, major, minor = match.groups()
        version = int(major), int(minor or 0)
        if version < (4, 6):
            continue
        allowed = [v for v in LEVELS if v in levels and (v != "xhigh" or version > (4, 6))]
        if allowed:
            ranked[(family, -version[0], -version[1])] = (model, allowed)
    return dict(ranked[k] for k in sorted(ranked))


# Public reference for demo and unverified preferences only. Live catalogs replace it.
SUPPORTED = {
    "codex": {"gpt-6.3-astra": LEVELS, "gpt-6.2-astra": LEVELS, "gpt-6.2-sol": LEVELS},
    "claude": claude_catalog(dict.fromkeys((
        "claude-opus-5-6", "claude-opus-5-5", "claude-opus-5", "claude-opus-4-8",
        "claude-opus-4-7", "claude-opus-4-6", "claude-sonnet-5-6", "claude-sonnet-5-5",
        "claude-sonnet-5", "claude-sonnet-4-6",
    ), LEVELS)),
}


def validate_choice(choice, catalog=SUPPORTED):
    require(isinstance(choice, dict) and choice.keys() == DEFAULT.keys())
    require(all(isinstance(v, str) for v in choice.values()))
    provider, model, effort = (choice[k] for k in DEFAULT)
    if provider == "claude":
        require(CLAUDE_ID.fullmatch(model) and effort in LEVELS)
    else:
        require(effort in SUPPORTED.get(provider, {}).get(model, ()))
    require(effort in catalog.get(provider, {}).get(model, ()), "La cuenta no ofrece esta combinación.")
    return choice


def intersect(provider, offered):
    return {model: [level for level in allowed if level in offered[model]]
            for model, allowed in SUPPORTED[provider].items()
            if model in offered and set(allowed).intersection(offered[model])}
