"""Case summaries and events are also context for native repository agents."""
import json
import time
from urllib.parse import urlsplit

import planning
from snapshots import check_link, display_text, require, timestamp, utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS case_summaries(
    problem TEXT PRIMARY KEY REFERENCES cases(id), version INTEGER NOT NULL, content TEXT NOT NULL
);
"""
FIELDS = {"problem", "status", "blocked", "waiting", "remaining", "result", "parameters"}
LINKS = {"linear":"Linear", "slack":"Slack", "github":"PR", "composer":"DAG", "pagerduty":"PagerDuty"}


def text(value):
    require(display_text(value))
    return value.strip()


def fields(values):
    require(isinstance(values, dict) and values.keys() <= FIELDS)
    result = {k:text(v) for k,v in values.items() if k != "parameters"}
    if "parameters" in values:
        params = values["parameters"]
        require(isinstance(params, list) and params)
        result["parameters"] = []
        for p in params:
            require(isinstance(p, dict) and set(p) == {"name","value"})
            result["parameters"].append(dict(name=text(p["name"]), value=text(p["value"])))
    return result


def investigation(note):
    """Legacy free-form diagnoses and malformed responses remain readable in history."""
    try:
        reply = json.loads(note)
        require(isinstance(reply, dict) and set(reply) == {"diagnosis", "summary"})
        brief = fields(reply["summary"])
        require("problem" in brief and "status" in brief and "result" not in brief)
        return text(reply["diagnosis"]), brief
    except (ValueError, TypeError, RecursionError):
        return note, {}


def read(db, pid):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='case_summaries'").fetchone():
        return 0, dict(manual={}, events=[])
    row = db.execute("SELECT version,content FROM case_summaries WHERE problem=?", (pid,)).fetchone()
    if row:
        return row[0], json.loads(row[1])
    return 0, dict(manual={}, events=[])


def write(db, pid, version, doc):
    db.execute("INSERT OR REPLACE INTO case_summaries VALUES(?,?,?)",
               (pid, version+1, json.dumps(doc, ensure_ascii=False)))


def edit(db, pid, version, doc, values, note):
    overrides = fields(values)
    if not note and doc["manual"] == overrides:
        return
    doc["manual"] = overrides
    if note:
        doc["events"].append(dict(at=utc(time.time()), source="local", text=text(note)))
    write(db, pid, version, doc)


def publish(db, item, coverage):
    """The refresh skill may describe an existing case, even while a plan is protected."""
    require(item.keys() <= {"kind","key","source","observed_at","fields","events"})
    require(isinstance(item["key"], str))
    row = db.execute("SELECT id,observed FROM cases WHERE scope_key=?", (item["key"],)).fetchone()
    require(row)
    parts = item["key"].split("/")
    source = item["source"]
    require(source == {"issue":"linear","thread":"slack","pr":"github","pd":"pagerduty",
                       "dag":"composer","lag":"composer"}[parts[0]])
    stamp = timestamp(item["observed_at"])
    require(0 < stamp <= time.time()+30)
    events = item.get("events", [])
    require(isinstance(events, list) and len(events) <= 30)
    values = fields(item.get("fields", {}))
    require(values or events)
    if coverage[source] not in ("ok","partial"):
        return "unverified"
    version, doc = read(db, row["id"])
    previous = doc.get("imported", {})
    if stamp < max(row["observed"], previous.get("at", 0)):
        return "stale"
    changed = False
    if values:
        changed = (values != previous.get("fields") or source != previous.get("source")
                   or previous.get("at", 0) < row["observed"])
        require(not changed or stamp != previous.get("at"))
        doc["imported"] = dict(fields=values, at=stamp, source=source)
    seen = {(e["source"], timestamp(e["at"]), e["url"]) for e in doc["events"] if "url" in e}
    for event in events:
        require(isinstance(event,dict) and set(event) == {"at","source","text","url"})
        at, origin, url = timestamp(event["at"]), event["source"], event["url"]
        require(origin in LINKS and 0 < at <= stamp)
        if coverage[origin] not in ("ok","partial"):
            return "unverified"
        check_link(LINKS[origin], url)
        if origin == source:
            parsed = urlsplit(url)
            path = parsed.path
            if origin == "linear":
                require(path.split("/")[3] == parts[1])
            elif origin == "github":
                require(path.lower() == f"/{parts[1]}/{parts[2]}/pull/{parts[3]}")
            elif origin == "pagerduty":
                require(path == "/incidents/" + parts[1])
            elif origin == "slack":
                require(parsed.netloc == parts[1] and path.split("/")[2] == parts[3])
        message = text(event["text"])
        key = (origin, at, url)
        if key not in seen:
            seen.add(key)
            doc["events"].append(dict(event, text=message))
            changed = True
    if not changed:
        return "unchanged"
    write(db, row["id"], version, doc)
    return "summarized"


def view(db, card, observed):
    """Combine verified agent output, source context and explicit personal edits at read time."""
    version, doc = read(db, card["id"])
    events = doc["events"]
    values = {}
    flow = card["workflow"]
    author = None
    for attempt in reversed(card["attempts"]):
        state = attempt["state"]
        plan = attempt["action"] == "plan"
        check = attempt["action"].startswith("check_")
        if (not plan and not check and attempt["action"] != "implement" and state == "completed"
                and attempt["verified"] and attempt["turn"]):
            attempt["note"], brief = investigation(attempt["note"])
            if brief and flow and flow["investigation"] == attempt["id"] and flow["state"] != "stale":
                values = brief
                author = attempt["assignment"]["provider"]
        label = {"plan":"El plan", "implement":"El turno de implementación"}.get(attempt["action"], "La investigación")
        if check:
            label = "La comprobación de etapa"
        outcome = {"blocked":"quedó pendiente por un bloqueo", "failed":"terminó con un error",
                   "cancelled":"se canceló", "unknown":"quedó sin confirmar"}.get(state)
        if state == "completed" and attempt["verified"]:
            outcome = "se verificó"
            if plan:
                attempt["plan"] = planning.parse_plan(attempt["note"])
                if not attempt["plan"]:
                    outcome = "llegó incompleto"
        if outcome:
            events.append(dict(at=utc(attempt["updated"]), source=attempt["assignment"]["provider"],
                               text=f"{label} {outcome}."))
    if card["attempts"] and db.execute("SELECT 1 FROM sqlite_master WHERE name='workflows'").fetchone():
        for (at,) in db.execute("""SELECT authorized FROM workflows JOIN attempts ON attempts.id=investigation
                               WHERE problem=? AND authorized IS NOT NULL""", (card["id"],)):
            events.append(dict(at=utc(at), source="decision", text="Se autorizó la implementación en el panel."))
    if card["manual_request"]:
        kind = card["manual_request"]["kind"]
        action = {"implementation":"la implementación", "review":"la revisión", "merge":"el merge",
                  "deploy":"el despliegue", "clear":"el reinicio de la tarea"}[kind]
        events.append(dict(at=utc(card["manual_request"]["requested"]), source="local",
                           text=f"Se solicitó una decisión sobre {action}."))
    imported = doc.get("imported")
    if imported:
        # A new observation can supersede a blocker without changing what a ticket or PR is about.
        if imported["at"] >= observed:
            values.update(imported["fields"])
            author = imported["source"]
        elif "problem" in imported["fields"] and "problem" not in values:
            values["problem"] = imported["fields"]["problem"]
            author = imported["source"]
    values.update(doc["manual"])
    return dict(version=version, fields=values, edited=list(doc["manual"]), source=author,
                events=sorted(events, key=lambda e: timestamp(e["at"])))
