"""Local claim records only. No credentials, connectors or action queue consumers."""
import json
from snapshots import require

SCHEMA = """
CREATE TABLE IF NOT EXISTS origins(problem TEXT PRIMARY KEY, details TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS claims(problem TEXT NOT NULL, step TEXT NOT NULL, target TEXT NOT NULL,
    requested REAL NOT NULL, PRIMARY KEY(problem,step,target));
"""


def metadata(db,pid):
    row = db.execute("SELECT details FROM origins WHERE problem=?",(pid,)).fetchone()
    return json.loads(row[0]) if row else {}


def record(db,pid,data,info,stamp):
    details = metadata(db,pid)
    require(not details or info["group"] == details["group"])
    source = info.get("origin",data["source"])
    origins = set(details.get("sources",[]))
    origins.add(source)
    details.update(group=info["group"],sources=sorted(origins))
    if info.get("topic"):
        details["topic"] = info["topic"]
    if info.get("channel"):
        require(not details.get("message") or details["message"] == data["links"]["Slack"],
                "El origen del mensaje cambió. Se requiere revisión manual.")
        details.update(channel=info["channel"],message=data["links"]["Slack"],
                       count=max(details.get("count",1),info["count"]))
        if info["group"] == "review":
            for other in db.execute("SELECT problem,details FROM origins WHERE problem<>?", (pid,)):
                previous = json.loads(other["details"])
                if previous.get("message") != details["message"]:
                    continue
                old = db.execute("SELECT scope_key FROM cases WHERE id=?", (other["problem"],)).fetchone()
                scope = data["scope"]
                if old and old[0].rsplit("/",1)[0] == f'pr/{scope["repo"].lower()}/{scope["number"]}':
                    continue
                details["count"] = max(2,details["count"])
                if previous.get("count")==1:
                    previous["count"] = 2
                    db.execute("UPDATE origins SET details=? WHERE problem=?", (json.dumps(previous),other["problem"]))
                    db.execute("UPDATE cases SET revision=revision+1 WHERE id=?", (other["problem"],))
    if "eyes" in info:
        details.update(eyes=info["eyes"],eyes_at=stamp)
    if info["group"]=="review":
        details.update(status=info["status"])
        # Superseded HEADs stay in the ledger but cannot be taken or restarted.
        for row in db.execute("SELECT id,scope_key,observed FROM cases WHERE id<>? AND scope_key LIKE 'pr/%'",(pid,)):
            scope = data["scope"]
            if row["scope_key"].rsplit("/",1)[0] != f'pr/{scope["repo"].lower()}/{scope["number"]}':
                continue
            older = metadata(db,row["id"])
            if older.get("group") != "review" or older.get("superseded"):
                continue
            if row["observed"] >= stamp:
                details["superseded"] = True
            else:
                older["superseded"] = True
                db.execute("UPDATE origins SET details=? WHERE problem=?",(json.dumps(older),row["id"]))
                db.execute("UPDATE cases SET revision=revision+1 WHERE id=?",(row["id"],))
    if info["group"]=="support" and "Linear" in data["links"] and source in ("linear","observer","monitor"):
        details.update(linear_owner=info["assignee"],linear_at=stamp)
        if info.get("linear_state"):
            details["linear_state"] = info["linear_state"]
    db.execute("INSERT INTO origins VALUES (?,?) ON CONFLICT(problem) DO UPDATE SET details=excluded.details",
               (pid,json.dumps(details)))


def steps(db,pid,data,info):
    """Only receipts reported by the trusted producer count as observed."""
    result = []
    if not info or info.get("notice") or info.get("closed"):
        return result
    for name,url in data.get("links",{}).items():
        if not (name=="Linear" and info.get("group")=="support" or
                name=="Slack" and info.get("message")==url):
            continue
        requested = db.execute("SELECT requested FROM claims WHERE problem=? AND step=? AND target=?",
                               (pid,name,url)).fetchone()
        if name=="Slack" and info.get("count") != 1:
            state = "multiple"
        elif info["owner"] == "other":
            state = "other"
        elif (name=="Linear" and info.get("linear_owner")=="operator") or (name=="Slack" and info.get("eyes")):
            state = "observed"
        elif requested:
            state = "blocked"
        else:
            state = "available"
        result.append(dict(step=name,url=url,state=state,requested=requested[0] if requested else None,
                           observed=info.get("eyes_at" if name=="Slack" else "linear_at")))
    return result


def pending(store):
    """Human handoff only. Never return chat content, raw summaries or credentials."""
    for case in store.board()["cases"]:
        info = case["support"]
        if not info or info["owner"]!="operator" or info["notice"] or info["closed"]:
            continue
        for step in case["claims"]:
            if step["state"]=="blocked":
                yield dict(problem=case["id"], scope=case["key"], revision=case["revision"],
                           target=step["url"], requested=step["requested"], user="Usuario local",
                           action="assign_self" if step["step"]=="Linear" else "eyes",
                           status="blocked", requires_live_confirmation=True)
