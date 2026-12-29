"""Local, passive input from monitors. No agent or upstream client in this module."""
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import parse_qsl, unquote, urlsplit
from uuid import UUID

ROOT = Path(__file__).resolve().parent / ".control"
STAGES = ("detected", "investigating", "plan", "implementation", "review", "merge", "deploy", "validated")
SOURCES = {"composer", "pagerduty", "github", "linear", "observer", "monitor", "ci", "slack", "claude", "codex", "manual"}
STATES = {"active", "unknown", "completed", "failed", "cancelled", "blocked"}
SIGNALS = {
    "task": ("failed", "upstream_failed", "timed_out", "deferred", "unknown", "success"),
    "pod": ("running", "succeeded", "failed", "missing", "unknown"),
    "checkpoint": ("advanced", "unchanged", "partial", "unknown"),
    "failure": ("timeout", "rate_limit", "auth", "schema", "missing_input", "unknown"),
}
ID = r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,149}"
RUN = r"[A-Za-z0-9_][A-Za-z0-9_.:+-]{0,199}"


class Invalid(ValueError):
    pass


def require(condition, message="Datos no válidos"):
    if not condition:
        raise Invalid(message)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def display_text(value):
    """Allow Markdown whitespace, but not hidden controls or empty fields."""
    return (isinstance(value, str) and bool(value.strip())
            and value.translate({9:32, 10:32, 13:32}).isprintable())


def valid_uuid(value):
    return (matches(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", value)
            and UUID(value).int != 0)


def identity(scope, demo=False):
    require(isinstance(scope, dict))
    kind = scope.get("kind")
    if kind == "support":
        require(set(scope) == {"kind","id"} and matches(r"[a-z0-9-]+\.slack\.com/archives/C[A-Z0-9]+/p[0-9]{16}", scope["id"]))
        return "thread/" + scope["id"]
    if kind in ("dag", "lag"):
        env = scope.get("env")
        require(env in (("demo",) if demo else ("staging", "prod")))
        require(matches(ID, scope.get("dag")))
        base = [kind, env, scope["dag"]]
        if kind == "dag":
            require(set(scope) == {"kind", "env", "dag", "run", "task"})
            require(matches(RUN, scope["run"]) and matches(ID, scope["task"]))
            base.extend([scope["run"], scope["task"]])
        else:
            require(set(scope) == {"kind", "env", "dag", "window"})
            require(matches(RUN, scope["window"]))
            base.append(scope["window"])
        return "/".join(base)
    if kind == "pr":
        require(set(scope) == {"kind", "repo", "number", "sha"})
        require(matches(ID + "/" + ID, scope["repo"]) and matches(r"[a-fA-F0-9]{40}", scope["sha"]))
        require(type(scope["number"]) is int and 0 < scope["number"] <= 999999999)
        return f"pr/{scope['repo'].lower()}/{scope['number']}/{scope['sha'].lower()}"
    require(kind in ("issue", "pd") and set(scope) == {"kind", "id"})
    require(matches(r"[A-Z][A-Z0-9]{0,14}-[1-9][0-9]{0,9}" if kind == "issue"
                    else r"[A-Z0-9]{5,32}", scope["id"]))
    return kind + "/" + scope["id"]


def check_link(key, value):
    require(isinstance(value, str) and len(value) <= 1200 and matches(r"https://[!-~]+", value))
    require("\\" not in value and "#" not in value)
    url = urlsplit(value)
    host, path = url.netloc, url.path
    require(not any(c in unquote(path) for c in ("\\", "?", "#", "\r", "\n", "%")))
    require(".." not in unquote(path) and "//" not in unquote(path))
    if key == "DAG":
        require(matches(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.composer\.googleusercontent\.com", host))
        require(matches(r"/(?:dags|dagrun|taskinstance|log|grid)(?:/[A-Za-z0-9_.:+/-]+)?", unquote(path)))
        for k, v in parse_qsl(url.query, strict_parsing=True, max_num_fields=10) if url.query else ():
            require(k in ("dag_id", "task_id", "dag_run_id", "run_id", "execution_date", "tab", "map_index"))
            require(matches(RUN, v))
        return
    if key == "Slack":
        require(matches(r"[a-z0-9-]+\.slack\.com", host)
                and matches(r"/archives/[A-Z0-9]+/p[0-9]{10,20}", path))
        for k, v in parse_qsl(url.query, strict_parsing=True, max_num_fields=2) if url.query else ():
            require(k in ("thread_ts", "cid") and matches(ID, v))
        return
    routes = {
        "Linear": ("linear.app", r"/[A-Za-z0-9_-]+/issue/[A-Z0-9]+-\d+(?:/[\w-]+)?"),
        "PR": ("github.com", "/" + ID + "/" + ID + r"/pull/[1-9]\d*"),
        "CI": ("github.com", "/" + ID + "/" + ID + r"/actions/runs/\d+(?:/job/\d+)?"),
        "PagerDuty": (r"[a-z0-9-]+\.pagerduty\.com", r"/incidents/[A-Z0-9]+"),
    }
    require(key in routes and not url.query)
    domain, pattern = routes[key]
    require((matches(domain, host) if key == "PagerDuty" else host == domain) and matches(pattern, path))


def timestamp(value):
    require(matches(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{3}|\.\d{6})?Z", value))
    return datetime.fromisoformat(value[:-1] + "+00:00").timestamp()


def origin_key(key):
    # A PR keeps its creation instant across all of its independently tracked HEADs.
    return key.rsplit("/", 1)[0] if key.startswith("pr/") else key


def validate_origin(key, value, observed):
    require(key.split("/")[0] in ("issue", "pr", "thread", "dag", "pd"))
    stamp = timestamp(value)
    require(0 < stamp <= observed)
    if key.startswith("thread/"):
        require(round(stamp * 1000000) == int(key.rsplit("/p", 1)[1]))


def check_linear_status(name):
    require(isinstance(name, str) and 0 < len(name) <= 80 and name.isprintable()
            and name == name.strip() and not any(c in name for c in "<>"))


def validate(data, demo=False):
    fields = {"source", "observed_at", "scope", "title", "evidence", "stage", "priority", "status"}
    require(isinstance(data, dict) and fields <= data.keys() <= fields | {"chat", "links", "validation", "ci", "signals", "historical", "origin_at", "linear_status"})
    require(type(data.get("historical", False)) is bool)
    require(isinstance(data["source"], str) and data["source"] in SOURCES)
    key = identity(data["scope"], demo)
    if "linear_status" in data:
        require(data["scope"]["kind"] == "issue")
        check_linear_status(data["linear_status"])
    require(data["stage"] in STAGES and data["priority"] in ("P1", "P2", "P3", "unknown"))
    require(data["status"] in ("failed", "late", "alert", "decision", "working", "validated"))
    require(data.get("ci") in (None, "passed", "failed", "running"))
    if "signals" in data:
        require(data["scope"]["kind"] == "dag" and isinstance(data["signals"], dict))
        for name, value in data["signals"].items():
            require(name in SIGNALS and value in SIGNALS[name])
        if data["status"] == "failed":
            require(data["signals"].get("task", "failed") in ("failed", "upstream_failed", "timed_out"))
    for field, limit in (("title", 100), ("evidence", 600), ("validation", 500)):
        if field in data:
            value = data[field]
            require(display_text(value) and len(value) <= limit)
            if field == "title":
                require(value.isprintable())
    done = data["stage"] == "validated"
    require(done == (data["status"] == "validated") == ("validation" in data),
            "Validado requiere evidencia explícita de recuperación")
    stamp = timestamp(data["observed_at"])
    require(0 < stamp <= time.time() + 30, "La observación está en el futuro")
    if data.get("origin_at") is not None:
        validate_origin(key, data["origin_at"], stamp)
    links = data.get("links", {})
    require(isinstance(links, dict))
    for name, url in links.items():
        check_link(name, url)
    if "chat" in data:
        chat = data["chat"]
        require(isinstance(chat, dict) and set(chat) in ({"id", "state"}, {"id", "state", "assignment"}))
        require(valid_uuid(chat["id"]) and isinstance(chat["state"], str) and chat["state"] in STATES)
        if "assignment" in chat:
            from providers import validate_choice
            validate_choice(chat["assignment"])
    return key, stamp


def utc(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def problem_id(key):
    return sha256(key.encode()).hexdigest()[:32]


def ingest(snapshot):
    """Python SDK. Only writes a validated observation into the local personal ledger."""
    from ledger import Ledger
    ROOT.mkdir(mode=0o700, exist_ok=True)
    return Ledger(ROOT / "personal", passive=True).observe(snapshot)


if __name__ == "__main__":
    try:
        raw = sys.stdin.buffer.read(16385)
        require(len(raw) <= 16384)
        print(ingest(json.loads(raw)))
    except (ValueError, TypeError, RecursionError):
        sys.exit("Observación rechazada. Revisa el esquema, la fecha y el chat asociado.")
