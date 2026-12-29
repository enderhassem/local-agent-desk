"""Local input for actionable support requests. Never reads Slack or Linear."""
import json
import sys
from urllib.parse import urlsplit

from snapshots import ROOT, check_link, matches, require, validate

TOPICS = {"readiness_timeout": "Timeout de readiness", "pipeline_failure": "Fallo de Pipeline",
          "delayed_data": "Atraso de datos", "support": "Solicitud de soporte"}
QUEUES = {"pipeline": "Pipeline", "oncall": "Guardia"}


def normalize(event):
    required = {"source","observed_at","queue","actionable","assignee","topic"}
    optional = {"channel","slack","issue","linear","chat","priority","system","eyes_by_operator","linear_state"}
    require(isinstance(event, dict) and required <= event.keys() <= required | optional)
    require(event["actionable"] is True and event["queue"] in QUEUES and event["topic"] in TOPICS)
    require(event["assignee"] in (None,"unassigned", "operator", "other"))
    require(event["source"] in ("slack","linear","observer","monitor"))
    require(("channel" in event) == ("slack" in event) and ("issue" in event) == ("linear" in event))
    require("slack" in event or "issue" in event)
    require(event["source"] != "slack" or "slack" in event)
    require(event["source"] != "linear" or "issue" in event)
    links, thread = {}, None
    if "slack" in event:
        require(event["channel"] == "support")
        check_link("Slack", event["slack"])
        url = urlsplit(event["slack"])
        require(not url.query and matches(r"/archives/C[A-Z0-9]+/p[0-9]{16}", url.path))
        thread = url.netloc + url.path
        links["Slack"] = event["slack"]
    issue = event.get("issue")
    if "issue" in event:
        require(matches(r"SUP-[1-9][0-9]{0,9}", issue))
        check_link("Linear", event["linear"])
        require(urlsplit(event["linear"]).path.split("/")[3] == issue)
        links["Linear"] = event["linear"]
    if "linear_state" in event:
        require(issue and event["linear_state"] in ("triage","backlog","open","in_progress","closed"))
    if "system" in event:
        require(event["system"] in ("ERP","Store","Pipeline"))
    subject = TOPICS[event["topic"]] + (" · " + event["system"] if event.get("system") else "")
    data = dict(scope={"kind":"issue","id":issue} if issue else {"kind":"support","id":thread},
                title=(issue or "#support") + " · " + subject,
                source=event["source"], observed_at=event["observed_at"], priority=event.get("priority","unknown"),
                evidence="Solicitud dirigida a " + QUEUES[event["queue"]] + ". " + subject + ".",
                links=links, stage="detected", status="working")
    if "chat" in event:
        data["chat"] = event["chat"]
    validate(data)
    return data, thread


def review(event):
    required = {"type","source","observed_at","repo","number","sha","pr","target","status"}
    optional = {"channel","slack","pr_count","chat","priority","ci","eyes_by_operator"}
    require(required <= event.keys() <= required | optional)
    require(event["target"] in ("operator","pipeline","support_team","backend"))
    require(event["source"] in ("github","slack","dm"))
    require(event["status"] in ("requested","in_progress","withdrawn","reviewed"))
    scope = dict(kind="pr",repo=event["repo"],number=event["number"],sha=event["sha"])
    check_link("PR",event["pr"])
    require(event["pr"] == f'https://github.com/{event["repo"]}/pull/{event["number"]}')
    links = {"PR":event["pr"]}
    if event["source"] == "slack":
        require(event.get("channel") in ("pipeline","support-team","backend"))
        require(type(event.get("pr_count")) is int and 1 <= event["pr_count"] <= 100)
        check_link("Slack",event.get("slack"))
        require(matches(r"https://[a-z0-9-]+\.slack\.com/archives/C[A-Z0-9]+/p[0-9]{16}",event["slack"]))
        links["Slack"] = event["slack"]
    else:
        require(not (event.keys() & {"channel","slack","pr_count","eyes_by_operator"}))
        if event["source"] == "dm":
            require(event["target"] == "operator")
    state = event["status"]
    item = dict(scope=scope,source="slack" if event["source"]=="dm" else event["source"],
                observed_at=event["observed_at"],priority=event.get("priority","unknown"),
                stage="review",status="working",title=f'Review · {event["repo"]} #{event["number"]}',
                evidence="Revisión solicitada para este HEAD. No implica aprobación.",links=links)
    for k in ("chat","ci"):
        if k in event:
            item[k]=event[k]
    validate(item)
    return item, dict(thread=None,assignee="operator" if state=="in_progress" else "unassigned",
                      queue=event["target"],group="review",origin=event["source"],status=state,
                      channel=event.get("channel"),count=event.get("pr_count"))


def publish(event, store=None):
    from ledger import Ledger
    if isinstance(event,dict) and event.get("type") == "review":
        data, extra = review(event)
    else:
        data, thread = normalize(event)
        extra = dict(thread=thread, assignee=event["assignee"] or "unassigned", queue=event["queue"],topic=event["topic"],
                     linear_state=event.get("linear_state"),
                     channel=event.get("channel"), group="support", count=1)
    if "eyes_by_operator" in event:
        require(event["source"] in ("slack","monitor","observer"))
        require(type(event["eyes_by_operator"]) is bool and "slack" in event and extra["count"] == 1)
        extra["eyes"] = event["eyes_by_operator"]
    if store is None:
        store = Ledger(ROOT / "personal")
    return store.observe(data, support=extra)


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["--pending"]:
            from claims import pending
            from ledger import Ledger
            store=Ledger(ROOT/"personal",read_only=True)
            if not store.path.is_file():
                print("[]")
                sys.exit()
            with store.db() as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name='claims'").fetchone():
                    print("[]")
                    sys.exit()
            print(json.dumps(list(pending(store))))
            sys.exit()
        require(len(sys.argv)==1)
        raw = sys.stdin.buffer.read(16385)
        require(len(raw) <= 16384)
        print(publish(json.loads(raw)))
    except (ValueError, TypeError, RecursionError, OverflowError):
        sys.exit("Solicitud rechazada. Comprueba origen, ámbito, hilo raíz, ticket, asignación y fecha.")
