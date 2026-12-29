"""Observe monitor-owned Codex reviews without resuming a thread or issuing a turn."""
import re
import threading
import time

import codex_local
from providers import validate_choice
from snapshots import Invalid, timestamp, valid_uuid


def matches_review(turn, scope):
    # Match the current user task, never a tool result mentioning the PR or an older preview.
    task = " ".join(part["text"] for item in turn["items"] if item["type"] == "userMessage"
                    for part in item["content"] if part["type"] == "text")
    target = r"(?<![\w.-])" + re.escape(scope["repo"]) + r"(?:/pull/|\s+(?:PR\s*)?#)" + str(scope["number"]) + r"\b"
    head = r"\b(?:head|sha)[:=\s`]*" + re.escape(scope["sha"]) + r"\b"
    return re.search(r"\breview\b", task, re.I) and re.search(target, task, re.I) and re.search(head, task, re.I)


def activity(records, turn):
    events = []
    labels = {"commandExecution":"Comando", "mcpToolCall":"Herramienta", "webSearch":"Búsqueda"}
    for record in reversed(records):
        if record["turnId"] != turn:
            continue
        item = record["item"]
        kind = item["type"]
        if kind == "agentMessage":
            label, text = "Codex", item["text"]
        elif kind in labels:
            label = labels[kind]
            text = {"completed":"Completado", "failed":"Falló", "declined":"Denegado"}.get(
                item.get("status"), "En curso")
        else:
            continue
        at = record.get("completedAtMs") or record.get("startedAtMs")
        events.append(dict(label=label, text=text[:16000], at=at / 1000 if at else None))
    return events


def read(store, chat, scope):
    with codex_local.connect(store.root, False, repo=store.root.absolute()) as rpc:
        rpc.deadline = time.monotonic() + 12
        route = codex_local.route_identity(rpc.call("account/read", refreshToken=False))
        if route != store.codex_route:
            return None
        thread = rpc.call("thread/read", threadId=chat)["thread"]
        if (thread["id"] != chat or thread.get("modelProvider") != "openai"
                or thread.get("ephemeral") or thread.get("parentThreadId") or thread.get("attachedToThreadId")):
            return None
        turn = rpc.call("thread/turns/list", threadId=chat, limit=1, sortDirection="desc",
                        itemsView="summary")["data"][0]
        if not valid_uuid(turn["id"]):
            return None
        if not matches_review(turn, scope):
            # A requested repeat can pin a newer HEAD than the original monitor snapshot.
            with store.db() as db:
                known = db.execute("""SELECT r.head FROM pr_reviews r JOIN attempts a ON a.id=r.attempt
                    WHERE a.chat=? AND a.turn=? AND a.verified IS NOT NULL""", (chat,turn["id"])).fetchone()
            if not known or not known["head"] or not matches_review(turn, dict(scope,sha=known["head"])):
                return None
        updated = thread["updatedAt"]
        status = thread["status"]["type"]
        # Another app-server can see an ongoing exec as interrupted/notLoaded, with no end time.
        if status == "active" or turn["status"] == "inProgress":
            state = "active"
        elif status in ("idle", "notLoaded") and turn.get("completedAt"):
            state = codex_local.terminal(turn)
        elif turn["status"] == "interrupted" and time.time() - updated < 120:
            state = "active"
        else:
            state = "unknown"
        spec = dict(provider="codex", model=thread.get("model"), effort=thread.get("reasoningEffort"))
        try:
            validate_choice(spec, store.catalog)
        except Invalid:
            spec = None
        reuse = bool(state == "completed" and spec and thread.get("canAcceptDirectInput") is not False)
        records = rpc.call("thread/items/list", threadId=chat, turnId=turn["id"],
                           limit=32, sortDirection="desc")["data"]
        return dict(chat=chat, state=state, assignment=spec, turn=turn["id"], reusable=reuse,
                    reason="" if reuse else "Falta confirmar el cierre, el modelo o el acceso a esta sesión.",
                    updated=turn.get("completedAt") or updated, events=activity(records, turn["id"]))


def observe(store, chat, scope):
    try:
        return read(store, chat, scope)
    except Exception:
        # The CLI may be offline or the ID may belong to another provider.
        return None


class Watcher:
    """Bound concurrent readers. The board never waits for the CLI."""
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.pending = set()
        self.cache = {}

    def attach(self, cards):
        by_id = {c["id"]:c for c in cards}
        with self.lock:
            self.cache = {k:v for k,v in self.cache.items() if k[0] in by_id and by_id[k[0]]["revision"] == k[2]}
            linked = [c for c in cards if (c.get("review") or {}).get("monitor")]
            linked.sort(key=lambda c: by_id[c["review"]["monitor"]]["chat"]["state"] not in ("active","unknown"))
            for card in linked:
                review = card["review"]
                source = by_id[review["monitor"]]
                chat = source["chat"]
                if source["scope"]["repo"].lower() not in self.store.github:
                    continue
                if (chat.get("assignment") or {}).get("provider","codex") != "codex":
                    continue
                if any(a["chat"] == chat["id"] and a["state"] in ("starting","running","unknown")
                       for a in review["history"]):
                    continue
                key = (source["id"], chat["id"], source["revision"])
                due, result = self.cache.get(key, (0, None))
                if result:
                    review["external"] = result
                elif chat["state"] in ("active","unknown") or (not due and chat["state"] == "completed"):
                    review["external"] = dict(chat=chat["id"], state=chat["state"], assignment=chat["assignment"],
                                              turn=None, reusable=False, reason="", updated=None, events=[])
                if time.monotonic() >= due and key not in self.pending and len(self.pending) < 2:
                    self.pending.add(key)
                    threading.Thread(target=self.refresh, args=(key,source), daemon=True).start()

    def refresh(self, key, card):
        pid, chat, revision = key
        result = None
        try:
            result = observe(self.store, chat, card["scope"])
            if not result:
                return
            state = result["state"]
            if state != card["chat"]["state"] or state == "unknown":
                if state in ("completed","failed","cancelled") and result["updated"] < timestamp(card["observed_at"]):
                    result = None
                    return
                # Update the local reservation only. Keep the original snapshot and PR stage intact.
                with self.store.db(True) as db:
                    changed = db.execute("""UPDATE cases SET monitor_state=?,revision=revision+1
                        WHERE id=? AND monitor_id=? AND revision=? AND monitor_state<>?
                        AND NOT EXISTS (SELECT 1 FROM attempts WHERE chat=? AND state IN ('starting','running','unknown'))""",
                        (state,pid,chat,revision,state,chat))
                    if changed.rowcount:
                        revision += 1
        finally:
            busy = result and result["state"] in ("active","unknown")
            with self.lock:
                self.pending.discard(key)
                interval = 2 if busy else 300 if result or card["chat"]["state"] == "completed" else 15
                self.cache[(pid,chat,revision)] = (time.monotonic() + interval, result)
