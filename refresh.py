"""On-demand local reconciliation. The invoking agent reads authorized sources."""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from urllib.parse import urlsplit

import monitor
import snapshots
import support
import summaries
from ledger import Ledger, PROBE
from snapshots import check_link, origin_key, require, timestamp, validate, validate_origin

SOURCES = ("linear", "github", "slack", "composer", "pagerduty")
COVERAGE = ("ok", "partial", "stale", "unavailable", "not_checked", "not_applicable")
ISSUES = {"triage": "Triage", "backlog": "Backlog", "open": "Abierto", "in_progress": "En curso",
          "review": "En revisión", "done": "Completado", "blocked":"Bloqueado",
          "stakeholder_review":"En revisión de interesados", "ready_to_start":"Listo para iniciar"}
PRS = {"draft": "Borrador", "open": "Abierto", "review": "En revisión",
       "changes_requested": "Cambios solicitados", "approved": "Aprobación observada",
       "merged": "Merge confirmado", "closed": "Cerrado sin merge"}
INCIDENTS = {"triggered": "Activado", "acknowledged": "Reconocido", "resolved": "Resuelto"}
REVIEWS = {"requested": "Revisión solicitada", "in_progress": "Revisión en curso",
           "withdrawn": "Solicitud retirada", "reviewed": "Revisión realizada"}


def linear_link(issue, url):
    check_link("Linear", url)
    require(urlsplit(url).path.split("/")[3:] == [issue])


def normalize(event, coverage):
    """Accept only typed evidence. Free text, user-supplied decisions and chat IDs have no route."""
    require(isinstance(event, dict))
    item = dict(event)
    kind = item.pop("kind")
    source = item["source"]
    require(not item.keys() & {"chat", "type", "stage", "evidence", "title", "validation"})
    require(source in SOURCES)
    needed = {source}
    if "slack" in item:
        needed.add("slack")
    if "linear" in item:
        needed.add("linear")
        linear_link(item["issue"], item["linear"])
    if kind in ("pr", "review"):
        needed.add("github")
        if "ci" in item:
            require(item.pop("ci_sha").lower() == item["sha"].lower() and item["ci"] is not None)
    if any(coverage[s] not in ("ok", "partial") for s in needed):
        return None, None
    observed = timestamp(item["observed_at"])
    if kind == "dag":
        require(source == "composer" and item["task_state"] != "unknown")
        require(set(item["links"]) == {"DAG"})
        if item.get("result") in ("validated", "data_recovered"):
            require(datetime.fromisoformat(item["publication"]["at"][:-1] + "+00:00").timestamp() <= observed)
        return monitor.observation(item), None
    if kind in ("support", "review"):
        if kind == "review":
            require(source in ("github", "slack"))
            item["type"] = "review"
        else:
            require(source in ("linear", "slack") and item["assignee"] is not None)
            require("linear" not in item or source == "linear")
        # Capture the exact data and metadata produced by the support SDK.
        data, extra = support.publish(item, store=Normalized())
        if kind == "review":
            data["evidence"] = REVIEWS[item["status"]] + " · HEAD " + item["sha"][:12]
        return data, extra

    common = {"source", "observed_at", "state", "priority", "url"}
    state, link = item["state"], item["url"]
    data = dict(source=source, observed_at=item["observed_at"], priority=item.get("priority","unknown"),
                status="working", stage="detected")
    if kind == "pr":
        require(source == "github" and item.keys() <= common | {"repo","number","sha","ci","ci_url"})
        repo, number = item["repo"], item["number"]
        require(link == f"https://github.com/{repo}/pull/{number}")
        data.update(scope=dict(kind=kind, repo=repo, number=number, sha=item["sha"]),
                    title=f"{repo} #{number}"[:100], links={"PR": link},
                    evidence="GitHub · " + PRS[state] + " · " + item["sha"][:12],
                    stage="merge" if state=="merged" else "implementation" if state=="draft" else "review")
        if "ci" in item:
            data["ci"] = item["ci"]
        if "ci_url" in item:
            require("ci" in item and item["ci_url"].startswith(f"https://github.com/{repo}/actions/runs/"))
            data["links"]["CI"] = item["ci_url"]
    elif kind == "issue":
        require(source == "linear" and item.keys() <= common | {"id","assignee","closed_at","linear_status"})
        issue = item["id"]
        linear_link(issue, link)
        owner = {"operator":"Usuario", "unassigned":"Sin asignar", "other":"Otro responsable"}[item["assignee"]]
        name = {"review":"In Review", "ready_to_start":"Ready to start"}.get(state,state.replace("_", " ").title())
        data.update(scope=dict(kind=kind, id=issue), title=issue + " · " + ISSUES[state],
                    linear_status=item.get("linear_status",name),
                    evidence="Linear · " + ISSUES[state] + " · " + owner, links={"Linear":link})
        if state in ("review","stakeholder_review"):
            data["stage"] = "review"
    elif kind == "pd":
        require(source=="pagerduty" and item.keys() <= common | {"id","closed_at"})
        require(urlsplit(link).path == "/incidents/" + item["id"])
        data.update(scope=dict(kind=kind, id=item["id"]), title="PagerDuty · " + item["id"],
                    status="alert", evidence="PagerDuty · " + INCIDENTS[state], links={"PagerDuty":link})
    else:
        raise ValueError()
    if state in ("done", "resolved"):
        require(0 < timestamp(item["closed_at"]) <= observed)
        data.update(status="validated", stage="validated",
                    validation=data["evidence"] + " · " + item["closed_at"] + " · Solo este registro.")
    else:
        require("closed_at" not in item)
    return data, None


class Normalized:
    @staticmethod
    def observe(data, support):
        return data, support


def protected(db):
    # Also check collateral revisions, e.g. a new review HEAD superseding an earlier one.
    return dict(db.execute("""
        SELECT id,revision FROM cases WHERE monitor_id IS NOT NULL
          OR id IN (SELECT problem FROM requests)
          OR id IN (SELECT problem FROM attempts WHERE state IN ('starting','running','unknown')
                   OR id IN (SELECT planning FROM workflows WHERE planning IS NOT NULL AND stopped=0
                             AND (authorized IS NOT NULL OR planning IN
                             (SELECT id FROM attempts WHERE state='completed' AND verified IS NOT NULL))))
    """))


def inventory(root):
    """Routing information only. Do not expose chat IDs, attempts, prose or provider settings."""
    with preview(root) as store:
        db = store.connection
        held = protected(db)
        dates = store.origin_dates(db)
        result = []
        for row in db.execute("""SELECT cases.*,origins.details FROM cases
                LEFT JOIN origins ON cases.id=origins.problem
                WHERE cases.id<>? AND scope_key NOT LIKE 'alias/%' ORDER BY scope_key""",(PROBE,)):
            data = json.loads(row["snapshot"])
            result.append(dict(key=row["scope_key"], observed_at=data["observed_at"],
                               origin_at=dates.get(origin_key(row["scope_key"])), source=data["source"],
                               protected=row["id"] in held or data["status"] == "decision",
                               group=json.loads(row["details"] or "{}").get("group")))
        return result


class Batch(Ledger):
    """Run the unmodified SDK under one writer lock, or against an in-memory preview."""
    def __init__(self, db, root, *, initialize=False):
        self.connection = db
        super().__init__(root, read_only=not initialize)

    @contextmanager
    def db(self, write=False):
        yield self.connection

    def material(self, row):
        if not row:
            return None
        data = json.loads(row["snapshot"])
        data.pop("observed_at")
        extra = self._support(self.connection, row["id"]) or {}
        for k in ("observed", "linear_at", "eyes_at"):
            extra.pop(k, None)
        return data, extra

    def reconcile(self, data, extra):
        key, stamp = validate(data)
        db = self.connection
        row = db.execute("SELECT * FROM cases WHERE scope_key=?", (key,)).fetchone()
        if extra and extra["thread"] and not row:
            row = db.execute("""SELECT cases.* FROM cases JOIN support ON support.problem=cases.id
                                 WHERE support.thread=?""", (extra["thread"],)).fetchone()
        if row and stamp < row["observed"]:
            return "stale"
        before = self.material(row)
        if row:
            old, info = before
            if old["status"] == "decision" or (info and not extra):
                return "protected"
            if old["stage"] == "validated" and data["stage"] != "validated":
                return "protected"
            if info.get("group") == "review" and data["source"] == "slack" and "github" in info["sources"]:
                require(info["status"] == extra["status"])
            if "priority" in old and data["priority"] == "unknown":
                data["priority"] = old["priority"]
            if "ci" in old and "ci" not in data:
                data["ci"] = old["ci"]
            if "links" in old:
                prior = dict(old["links"])
                if "ci" in data and data["ci"] != old.get("ci"):
                    prior.pop("CI", None)
                data["links"] = {**prior, **data.get("links", {})}
        held = protected(db)
        pid = self.observe(data, support=extra)
        saved = db.execute("SELECT * FROM cases WHERE id=?", (pid,)).fetchone()
        if held != protected(db):
            return "protected"
        if before == self.material(saved):
            return "unchanged"
        return "updated" if row else "created"


def linear_status(db, event, coverage):
    """Refresh only the display status of an existing ticket, including protected plans."""
    require(set(event) == {"kind","source","id","status","observed_at"} and event["source"]=="linear")
    key = snapshots.identity(dict(kind="issue",id=event["id"]))
    name = event["status"]
    snapshots.check_linear_status(name)
    stamp = timestamp(event["observed_at"])
    require(0 < stamp <= datetime.now().timestamp() + 30)
    if coverage["linear"] not in ("ok","partial"):
        return "unverified"
    case = db.execute("SELECT observed FROM cases WHERE scope_key=?", (key,)).fetchone()
    require(case)
    prior = db.execute("SELECT * FROM linear_statuses WHERE scope_key=?", (key,)).fetchone()
    if stamp < max(case["observed"], prior["observed"] if prior else 0):
        return "stale"
    if prior and prior["observed"] == stamp:
        require(prior["name"] == name)
        return "unchanged"
    db.execute("INSERT OR REPLACE INTO linear_statuses VALUES(?,?,?)", (key,name,stamp))
    return "status_updated"


def backfill(db, event, coverage):
    """A direct source lookup can fill a missing date without re-observing the case."""
    require(set(event)=={"kind","source","key","origin_at","observed_at"})
    key = event["key"]
    source = {"thread":"slack","pr":"github","issue":"linear","pd":"pagerduty","dag":"composer"}[key.split("/")[0]]
    require(event["source"] == source)
    if coverage[source] not in ("ok","partial"):
        return "unverified"
    stamp = timestamp(event["observed_at"])
    require(stamp <= datetime.now().timestamp() + 30)
    row = db.execute("SELECT observed FROM cases WHERE scope_key=?", (key,)).fetchone()
    require(row is not None)
    if stamp < row["observed"]:
        return "stale"
    validate_origin(key, event["origin_at"], row["observed"])
    return "dated" if Ledger.record_origin(db, key, event["origin_at"]) else "unchanged"


@contextmanager
def preview(root):
    # Older passive producers may have created only the v1 tables.
    # Initialize the remaining schema on the in-memory copy, never on the source.
    with closing(sqlite3.connect(":memory:")) as db, tempfile.TemporaryDirectory() as tmp:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA temp_store=MEMORY")
        origin = Ledger(root, read_only=True)
        if origin.path.exists():
            with origin.db() as src:
                src.backup(db)
        yield Batch(db, Path(tmp), initialize=True)


def run(store, events, coverage):
    db = store.connection
    results = []
    for index, event in enumerate(events):
        db.execute("SAVEPOINT observation")
        dated = False
        try:
            require(isinstance(event,dict))
            if event.get("kind") == "origin":
                status = backfill(db, event, coverage)
            elif event.get("kind") == "summary":
                status = summaries.publish(db, event, coverage)
            elif event.get("kind") == "linear_status":
                status = linear_status(db, event, coverage)
            else:
                item = event.copy()
                origin = item.pop("origin_at", None)
                data, extra = normalize(item, coverage)
                if data and "closed_at" in item:
                    key = snapshots.identity(data["scope"])
                    created = origin or store.origin_dates(db).get(origin_key(key))
                    if created:
                        require(timestamp(created) <= timestamp(item["closed_at"]))
                if data and origin is not None:
                    data["origin_at"] = origin
                status = store.reconcile(data, extra) if data else "unverified"
                if status not in ("created","updated"):
                    db.execute("ROLLBACK TO observation")
                    if origin is not None and status in ("unchanged", "protected"):
                        key, _ = validate(data)
                        if db.execute("SELECT 1 FROM cases WHERE scope_key=?", (key,)).fetchone():
                            dated = store.record_origin(db, key, origin)
                            if dated and status == "unchanged":
                                status = "dated"
        except (ValueError, TypeError, AttributeError, KeyError, OverflowError, sqlite3.IntegrityError):
            status = "conflict_or_invalid"
            db.execute("ROLLBACK TO observation")
        db.execute("RELEASE observation")
        result = dict(index=index, status=status)
        if dated and status == "protected":
            result["date_added"] = True
        results.append(result)
    return results


def reconcile(payload, root, *, apply=False):
    require(isinstance(payload,dict) and set(payload)=={"sources","events"})
    sources, events = payload["sources"], payload["events"]
    require(isinstance(events,list) and len(events) <= 500)
    require(isinstance(sources,dict) and sources.keys() <= set(SOURCES) and all(v in COVERAGE for v in sources.values()))
    coverage = {k:sources.get(k,"not_checked") for k in SOURCES}
    if apply:
        with Ledger(root).db(True) as db:
            rows = run(Batch(db, root), events, coverage)
    else:
        with preview(root) as store:
            rows = run(store, events, coverage)
    return dict(mode="apply" if apply else "dry-run", sources=coverage, results=rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--inventory", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--example", action="store_true")
    args = parser.parse_args()
    root = snapshots.ROOT / "personal"
    if args.inventory:
        return inventory(root)
    if args.example:
        example = Path(__file__).parent/"example.json"
        with tempfile.TemporaryDirectory() as tmp:
            return reconcile(json.loads(example.read_text()), Path(tmp))
    raw = sys.stdin.buffer.read(1048577)
    require(len(raw) <= 1048576)
    return reconcile(json.loads(raw), root, apply=args.apply)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(json.dumps(main(), ensure_ascii=False))
    except (OSError, ValueError, sqlite3.Error, RecursionError):
        sys.exit("No se pudo conciliar el lote. Comprueba el formato y el registro local.")
