"""SQLite is the sole authority for reservations, including across concurrent clients."""
from contextlib import contextmanager
from datetime import datetime, timedelta
import fcntl
import approvals
import claims
import json
import planning
import reviews
import sqlite3
import subprocess
import stage_skills
import summaries
import time
import workspace
from zoneinfo import ZoneInfo

from providers import DEFAULT, SUPPORTED, validate_choice
from snapshots import STAGES, Invalid, display_text, origin_key, problem_id, require, timestamp, utc, validate, valid_uuid

CAPACITY = 5
UNCERTAIN = ("starting", "running", "unknown")
FINAL = ("completed", "cancelled", "failed", "blocked")
FRESH = 30 * 60
PROBE = problem_id("internal/codex-check")
CALENDAR_ZONE = ZoneInfo("Etc/GMT+6")


def creation_group(origin_at, today):
    if not origin_at:
        return "unknown"
    day = datetime.fromtimestamp(timestamp(origin_at), CALENDAR_ZONE).date()
    if day == today:
        return "today"
    if day == today - timedelta(days=1):
        return "yesterday"
    monday = today - timedelta(days=today.weekday())
    if day >= monday:
        return "week"
    return "last_week" if day >= monday - timedelta(days=7) else "older"


class Conflict(Invalid):
    pass


class Ledger:
    def __init__(self, root, demo=False, allowed=(), passive=False, read_only=False):
        self.root, self.demo, self.allowed = root, demo, frozenset(allowed)
        self.catalog = dict(SUPPORTED)
        self.checked = set()
        self.interactive = False
        self.permissions = approvals.Inbox()
        self.repo, self.github = None, set()
        self.codex_route = None
        self.claude = None
        self.path = root / "board.sqlite3"
        self.read_only = read_only
        if read_only:
            return
        root.mkdir(mode=0o700, exist_ok=True, parents=True)
        with self.db(True) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS cases (
                    id TEXT PRIMARY KEY, scope_key TEXT UNIQUE NOT NULL, snapshot TEXT NOT NULL,
                    first_seen REAL NOT NULL, observed REAL NOT NULL, revision INTEGER NOT NULL,
                    monitor_id TEXT UNIQUE, monitor_state TEXT
                );
                CREATE TABLE IF NOT EXISTS attempts (
                    id INTEGER PRIMARY KEY, problem TEXT NOT NULL REFERENCES cases(id),
                    action TEXT NOT NULL, state TEXT NOT NULL, started REAL NOT NULL, updated REAL NOT NULL,
                    chat TEXT, turn TEXT, note TEXT NOT NULL DEFAULT '', verified REAL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_agent ON attempts(problem)
                    WHERE state IN ('starting','running','unknown');
                CREATE INDEX IF NOT EXISTS by_problem ON attempts(problem,id);
            """)

            # The four ingestion clients can continue using the v1 tables. No ALTER,
            # rewrite, user_version bump, or recovery during passive ingestion.
            if not passive:
                db.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS follows(scope TEXT PRIMARY KEY);
                    CREATE TABLE IF NOT EXISTS choices(problem TEXT PRIMARY KEY, spec TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS runs(attempt INTEGER PRIMARY KEY, spec TEXT NOT NULL,
                        effective INTEGER NOT NULL DEFAULT 0, receipt TEXT);
                    CREATE TABLE IF NOT EXISTS partial_results(
                        attempt INTEGER PRIMARY KEY REFERENCES attempts(id),
                        denied_tools TEXT NOT NULL, partial_answer TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS requests(problem TEXT PRIMARY KEY, kind TEXT NOT NULL,
                        requested REAL NOT NULL, scope TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS support(problem TEXT PRIMARY KEY, thread TEXT UNIQUE,
                        assignee TEXT NOT NULL, queue TEXT NOT NULL, taken REAL, observed REAL NOT NULL);
                    CREATE TABLE IF NOT EXISTS monitor_specs(chat TEXT PRIMARY KEY, spec TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS linear_statuses(
                        scope_key TEXT PRIMARY KEY, name TEXT NOT NULL, observed REAL NOT NULL
                    );
                    CREATE TABLE IF NOT EXISTS implementations(
                        attempt INTEGER PRIMARY KEY REFERENCES attempts(id),
                        planning INTEGER NOT NULL REFERENCES attempts(id), base TEXT, changed INTEGER
                    );
                    """ + claims.SCHEMA + reviews.SCHEMA + planning.SCHEMA + summaries.SCHEMA + stage_skills.SCHEMA + """
                    COMMIT;
                """)

    @contextmanager
    def db(self, write=False):
        target = self.path.resolve().as_uri() + "?mode=ro" if self.read_only else self.path
        db = sqlite3.connect(target, timeout=8, isolation_level=None, uri=self.read_only)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    @staticmethod
    def origin_dates(db):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='source_dates'").fetchone():
            return {}
        return dict(db.execute("SELECT scope,origin_at FROM source_dates"))

    @staticmethod
    def record_origin(db, key, value):
        """Immutable source metadata, independent of agent revisions and observation freshness."""
        if value is None:
            return False
        db.execute("CREATE TABLE IF NOT EXISTS source_dates(scope TEXT PRIMARY KEY, origin_at TEXT NOT NULL)")
        scope = origin_key(key)
        old = db.execute("SELECT origin_at FROM source_dates WHERE scope=?", (scope,)).fetchone()
        if old:
            require(timestamp(old[0]) == timestamp(value), "Fechas de origen contradictorias")
            return False
        db.execute("INSERT INTO source_dates VALUES (?,?)", (scope, value))
        return True

    def observe(self, data, support=None, *, new_only=False):
        key, stamp = validate(data, self.demo)
        require(data["scope"]["kind"] != "support" or support is not None)
        with self.db(True) as db:
            row = db.execute("SELECT * FROM cases WHERE scope_key=?", (key,)).fetchone()
            if new_only and row:
                raise Conflict("El caso ya existe. Revisa su estado. No se cambió la observación.")
            if "origin_at" in data:
                data = data.copy()
                self.record_origin(db, key, data.pop("origin_at"))
            has_support = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='support'").fetchone()
            if support and support["thread"]:
                linked = db.execute("""SELECT cases.* FROM cases JOIN support ON cases.id=support.problem
                                       WHERE thread=?""", (support["thread"],)).fetchone()
                if linked:
                    if linked["scope_key"].startswith("thread/") and key.startswith("issue/"):
                        # Keep one star even if both the thread and the issue were followed.
                        db.execute("UPDATE OR REPLACE follows SET scope=? WHERE scope=?", (key, linked["scope_key"]))
                    if row and row["id"] != linked["id"]:
                        require(linked["scope_key"].startswith("thread/"), "Hilo ya vinculado")
                        # Independent Slack and Linear snapshots may arrive before a producer
                        # knows their relation. Keep both rows. Fold only an untouched copy.
                        def unused(case):
                            args = (case["id"],)
                            return (not case["monitor_id"] and not self.latest(db,*args)
                                    and not db.execute("SELECT 1 FROM choices WHERE problem=?",args).fetchone()
                                    and not db.execute("SELECT 1 FROM requests WHERE problem=?",args).fetchone()
                                    and not db.execute("SELECT 1 FROM claims WHERE problem=?",args).fetchone()
                                    and not db.execute("SELECT 1 FROM case_summaries WHERE problem=?",args).fetchone()
                                    and not db.execute("SELECT 1 FROM support WHERE problem=? AND taken IS NOT NULL",args).fetchone())
                        require(stamp > max(row["observed"],linked["observed"]))
                        owner = self._support(db,row["id"])
                        require(not owner or not owner["thread"])
                        if owner and data["source"]=="slack":
                            support["assignee"] = owner["assignee"]
                        if unused(row):
                            duplicate = row
                        elif unused(linked):
                            duplicate,linked = linked,row
                            db.execute("UPDATE support SET thread=NULL WHERE problem=?", (duplicate["id"],))
                        else:
                            raise Conflict("Ambos registros tienen trabajo propio. Se requiere revisión local.")
                        db.execute("UPDATE cases SET scope_key='alias/'||id,revision=revision+1 WHERE id=?",
                                   (duplicate["id"],))
                    row = linked
                    if linked["scope_key"].startswith("issue/"):
                        require(key == linked["scope_key"] or key.startswith("thread/"), "Hilo ya vinculado")
                        if key.startswith("thread/"):
                            old = json.loads(linked["snapshot"])
                            key = linked["scope_key"]
                            data = dict(data, scope=old["scope"], title=old["title"])
            pid = row["id"] if row else problem_id(key)
            prior = db.execute("SELECT * FROM support WHERE problem=?", (pid,)).fetchone() if has_support else None
            if prior:
                old = json.loads(row["snapshot"])
                data = dict(data, links={**old.get("links",{}), **data.get("links",{})})
                if "ci" in old and "ci" not in data:
                    data["ci"] = old["ci"]
            if support:
                require(not prior or not support["thread"] or prior["thread"] in (None,support["thread"]),
                        "Otro hilo ya está vinculado")
                if prior and data["source"]=="slack" and "Linear" in old.get("links",{}):
                    support["assignee"] = prior["assignee"]
                if prior and stamp <= prior["observed"]:
                    require(stamp == prior["observed"] and prior["assignee"] == support["assignee"]
                            and prior["queue"] == support["queue"])
                old_meta = claims.metadata(db,pid)
                claims.record(db,pid,data,support,stamp)
                if prior and stamp == prior["observed"]:
                    require(old_meta == claims.metadata(db,pid), "Conflicto en el mismo corte")
                db.execute("""INSERT INTO support VALUES (?,?,?,?,NULL,?) ON CONFLICT(problem) DO UPDATE SET
                          thread=coalesce(excluded.thread,thread),assignee=excluded.assignee,
                          queue=excluded.queue,observed=excluded.observed""",
                          (pid,support["thread"],support["assignee"],support["queue"],stamp))
            chat = data.get("chat", {})
            payload = json.dumps(data, ensure_ascii=False, sort_keys=True)
            if row:
                if row["observed"] == stamp and row["snapshot"] == payload:
                    if support and (not prior or old_meta != claims.metadata(db,pid)):
                        db.execute("UPDATE cases SET revision=revision+1 WHERE id=?", (pid,))
                    return pid
                require(stamp > row["observed"], "Observación anterior o en conflicto")
            if chat:
                attempt = self.latest(db, pid)
                if attempt:
                    require(not attempt["chat"] and attempt["state"] in ("blocked", "failed"),
                            "Ya existe una investigación local")
                require(not row or row["monitor_id"] in (None, chat["id"]), "Cambio de chat no autorizado")
                require(not db.execute("SELECT 1 FROM cases WHERE monitor_id=? AND id<>?", (chat["id"], pid)).fetchone())
                if not row or row["monitor_id"] != chat["id"]:
                    require(not db.execute("SELECT 1 FROM attempts WHERE chat=?", (chat["id"],)).fetchone())
                if "assignment" in chat:
                    db.execute("CREATE TABLE IF NOT EXISTS monitor_specs(chat TEXT PRIMARY KEY,spec TEXT NOT NULL)")
                    spec = json.dumps(chat["assignment"], sort_keys=True)
                    db.execute("INSERT OR IGNORE INTO monitor_specs VALUES (?,?)", (chat["id"],spec))
                    require(db.execute("SELECT spec FROM monitor_specs WHERE chat=?", (chat["id"],)).fetchone()[0] == spec)
            db.execute("""
                INSERT INTO cases VALUES (?,?,?,?,?,1,?,?)
                ON CONFLICT(id) DO UPDATE SET scope_key=excluded.scope_key,snapshot=excluded.snapshot,
                    observed=excluded.observed,revision=revision+1,monitor_id=coalesce(excluded.monitor_id,monitor_id),
                    monitor_state=CASE WHEN excluded.monitor_id IS NULL AND monitor_state='active'
                                       THEN 'unknown' ELSE coalesce(excluded.monitor_state,monitor_state) END
            """, (pid, key, payload, stamp, stamp, chat.get("id"), chat.get("state")))
        return pid

    def recover(self):
        """Only the exclusive server owner may call this, never an ingest client."""
        with (self.root / "setup.lock").open("a") as setup, self.db(True) as db:
            # An interactive check can outlive a restart of the HTTP server.
            live = ""
            try:
                fcntl.flock(setup, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                live = PROBE
            db.execute("""UPDATE cases SET revision=revision+1 WHERE id IN
                        (SELECT problem FROM attempts WHERE state IN ('starting','running') AND problem<>?)""", (live,))
            db.execute("""UPDATE attempts SET state='unknown',updated=?,
                        note='Se perdió la conexión. Verifica el turno antes de continuar.'
                        WHERE state IN ('starting','running') AND problem<>?""", (time.time(), live))

    @staticmethod
    def latest(db, pid):
        return db.execute("SELECT * FROM attempts WHERE problem=? AND action!='pr_review' ORDER BY id DESC LIMIT 1", (pid,)).fetchone()

    @staticmethod
    def used(db):
        return db.execute("""
            SELECT count(*) FROM cases WHERE monitor_state IN ('active','unknown') OR id IN
                (SELECT problem FROM attempts WHERE state IN ('starting','running','unknown'))
        """).fetchone()[0]

    def reserve_probe(self, binding):
        """Local setup only. Use the same atomic capacity reservation as DAG jobs."""
        require(not self.demo)
        with self.db(True) as db:
            prior = self.latest(db, PROBE)
            if prior and (prior["state"] in UNCERTAIN or prior["chat"]):
                raise Conflict("Ya existe una prueba de Codex. Se conserva el hilo existente.")
            if self.used(db) >= CAPACITY:
                raise Conflict("No hay plazas libres para la prueba.")
            now = time.time()
            db.execute("""INSERT INTO cases VALUES (?, 'internal/codex-check', ?, ?, ?, 1, NULL, NULL)
                          ON CONFLICT(id) DO UPDATE SET snapshot=excluded.snapshot,observed=excluded.observed""",
                       (PROBE, json.dumps(binding), now, now))
            entry = db.execute("""INSERT INTO attempts(problem,action,state,started,updated)
                                  VALUES (?,'probe','starting',?,?)""", (PROBE, now, now))
            return dict(id=entry.lastrowid, action="probe", problem=PROBE, binding=binding,
                        chat=None, observed=now)

    def verified_binding(self):
        with self.db() as db:
            last = self.latest(db, PROBE)
            if last and last["state"] == "completed" and last["verified"] and last["chat"] and last["turn"]:
                return json.loads(db.execute("SELECT snapshot FROM cases WHERE id=?", (PROBE,)).fetchone()[0])
        return None

    @staticmethod
    def _visible_case(db, pid):
        require(pid != PROBE)
        row = db.execute("SELECT * FROM cases WHERE id=?", (pid,)).fetchone()
        if not row or row["scope_key"].startswith("alias/"):
            raise Conflict("El caso cambió. Actualiza antes de continuar.")
        return row

    @classmethod
    def _case(cls, db, pid, revision):
        row = cls._visible_case(db, pid)
        if row["revision"] != revision:
            raise Conflict("El caso cambió. Actualiza antes de continuar.")
        return row

    @staticmethod
    def _spec(db, pid):
        entry = db.execute("SELECT spec FROM choices WHERE problem=?", (pid,)).fetchone()
        return json.loads(entry[0]) if entry else dict(DEFAULT)

    @staticmethod
    def _attempt(db, row):
        if not row:
            return None
        run = db.execute("SELECT * FROM runs WHERE attempt=?", (row["id"],)).fetchone()
        # Before selections existed the only launcher was Codex Astra max.
        desktop = bool(row["chat"] and row["verified"] and run
                       and (run["receipt"] or "").startswith(("native:", "cli-local:")))
        return dict(row, desktop=desktop, **Ledger._partial(db, row),
                    assignment=json.loads(run["spec"]) if run else dict(DEFAULT),
                    effective=bool(run and run["effective"]), legacy=not run)

    @staticmethod
    def _partial(db, row):
        if row["state"] != "blocked" or not row["verified"]:
            return {}
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='partial_results'").fetchone():
            return {}
        result = db.execute("SELECT denied_tools,partial_answer FROM partial_results WHERE attempt=?",
                            (row["id"],)).fetchone()
        return dict(denied_tools=json.loads(result[0]), partial_answer=result[1]) if result else {}

    @staticmethod
    def _save_partial(db, attempt, denied_tools, partial_answer):
        require(isinstance(denied_tools, list) and all(isinstance(t, str) for t in denied_tools))
        require(isinstance(partial_answer, str))
        return db.execute("INSERT OR IGNORE INTO partial_results VALUES (?,?,?)",
                          (attempt, json.dumps(denied_tools), partial_answer)).rowcount == 1

    def backfill_partial(self, attempt, chat, turn, receipt, denied_tools, partial_answer):
        """Attach recovered evidence once, without changing the attempt or its workflow."""
        with self.db(True) as db:
            row = db.execute("""SELECT r.spec FROM attempts a JOIN runs r ON r.attempt=a.id
                WHERE a.id=? AND a.chat=? AND a.turn=? AND r.receipt=?
                AND a.state='blocked' AND a.verified IS NOT NULL""", (attempt, chat, turn, receipt)).fetchone()
            if not row or not receipt or json.loads(row["spec"])["provider"] != "claude":
                return False
            return self._save_partial(db, attempt, denied_tools, partial_answer)

    @staticmethod
    def _support(db, pid):
        info = db.execute("SELECT * FROM support WHERE problem=?", (pid,)).fetchone()
        if info:
            owner = "other" if info["assignee"] == "other" else "operator" if info["taken"] else info["assignee"]
            details = claims.metadata(db,pid)
            return dict(info, owner=owner,notice=details.get("sources")==["dm"],
                        closed=bool(details.get("superseded") or details.get("linear_state")=="closed"
                                    or details.get("status") in ("withdrawn","reviewed")),
                        **details)

    @staticmethod
    def _locked(row, last):
        return row["monitor_state"] in ("active","unknown") or bool(last and last["state"] in UNCERTAIN)

    @staticmethod
    def _chat_id(last):
        # Claude gets a proposed UUID before it starts. A definite refusal on the
        # first turn leaves that UUID in the attempt log, not a resumable chat.
        if (last and last["action"] == "investigate" and last["state"] == "blocked"
                and not last["turn"] and last["assignment"]["provider"] == "claude"):
            return None
        return last["chat"] if last else None

    def _expired(self, observed):
        # In the work panel a click selects a specific snapshot, regardless of its age.
        return not (self.interactive or self.demo) and time.time() - observed > FRESH

    def _flow(self, db, row, last, support):
        if last and last["action"].startswith("check_"):
            # A report does not supersede the last workflow or advance its stage.
            last = db.execute("""SELECT * FROM attempts WHERE problem=? AND action NOT GLOB 'check_*' AND action!='pr_review'
                               ORDER BY id DESC LIMIT 1""", (row["id"],)).fetchone()
        if not last:
            return None
        if self.read_only and not db.execute("SELECT 1 FROM sqlite_master WHERE name='workflows'").fetchone():
            return None
        execution = None
        if last["action"] == "implement":
            execution = db.execute("SELECT * FROM implementations WHERE attempt=?", (last["id"],)).fetchone()
        plan_id = execution["planning"] if execution else last["id"]
        link = db.execute("SELECT * FROM workflows WHERE investigation=? OR planning=?",
                          (last["id"], plan_id)).fetchone()
        if not link:
            return None
        stale = (row["scope_key"] != link["scope"] or row["observed"] != link["observed"]
                 or row["monitor_id"] or self._expired(link["observed"])
                 or (support and (support["closed"] or support["notice"] or support["owner"] == "other")))
        stage = "plan" if link["planning"] else "investigating"
        plan = None
        turn = db.execute("SELECT * FROM attempts WHERE id=?", (plan_id,)).fetchone() if execution else last
        if stage == "plan" and turn["state"] == "completed" and turn["verified"] and turn["turn"]:
            plan = planning.parse_plan(turn["note"])
        if execution:
            stage = "implementation"
        if stale:
            state = "stale"
        elif link["stopped"]:
            state = "stopped"
        elif execution:
            state = last["state"]
            if state in ("blocked","failed") and not last["turn"]:
                # No new provider turn. A fresh explicit authorization can retry after setup.
                state = "decision"
            elif state == "completed":
                if last["verified"] and execution["changed"]:
                    state, stage = "review", "review"
                else:
                    state = "incomplete"
        elif plan:
            state = "authorized" if link["authorized"] else "decision"
            stage = "implementation"
        elif last["state"] == "completed":
            state = "incomplete"
        else:
            state = last["state"]
        return dict(investigation=link["investigation"], planning=link["planning"], stage=stage,
                    state=state, plan=plan, authorized=link["authorized"],
                    implementation=last["id"] if execution else None)

    def skills(self):
        require(self.interactive and self.repo)
        with self.db() as db:
            return [stage_skills.read(db, stage) for stage in STAGES]

    def edit_skill(self, stage, version, body):
        require(self.interactive and self.repo and stage in STAGES)
        require(type(version) is int and version >= 0)
        require(body is None or display_text(body))
        with self.db(True) as db:
            if stage_skills.read(db, stage)["version"] != version:
                raise Conflict("La skill cambió en otra ventana. Conserva tu texto y vuelve a abrir el editor.")
            db.execute("INSERT OR REPLACE INTO stage_skills VALUES (?,?,?)", (stage,version+1,body))
            return stage_skills.read(db, stage)

    def _job(self, db, row, **job):
        """Freeze the skill and this case's evidence in the turn reservation transaction."""
        if not job.get("repo"):
            return job
        pid = row["id"]
        stage = job.get("check") or {"plan":"plan", "implement":"implementation"}.get(
            job["action"], "investigating")
        job["skill"] = stage_skills.read(db, stage)
        support = self._support(db, pid)
        dates = self.origin_dates(db)
        origin = dates.get(origin_key(row["scope_key"]))
        if not origin and support and support["thread"]:
            origin = dates.get("thread/" + support["thread"])
        case = dict(job["data"], key=row["scope_key"], origin_at=origin, first_seen=utc(row["first_seen"]),
                    support=support, claims=claims.steps(db, pid, job["data"], support),
                    summary=summaries.read(db, pid)[1])
        case.pop("chat", None)
        case["requested_stage"] = stage
        case["historical"] = case.get("historical", False) or time.time() - row["observed"] > FRESH
        status = db.execute("SELECT name,observed FROM linear_statuses WHERE scope_key=?",
                            (row["scope_key"],)).fetchone()
        if status and (status["observed"] >= row["observed"] or "linear_status" not in case):
            case.update(linear_status=status["name"], linear_status_at=utc(status["observed"]))
        request = db.execute("SELECT kind,requested,scope FROM requests WHERE problem=?", (pid,)).fetchone()
        case["manual_request"] = dict(request) if request else None
        case["workflows"] = [dict(w) for w in db.execute("""SELECT w.* FROM workflows w
            JOIN attempts a ON a.id=w.investigation WHERE a.problem=? ORDER BY a.id""", (pid,))]
        # Include prior reports in full, including generated summaries and earlier plan versions.
        # Do not forward provider receipts, chat IDs, or other cases.
        case["attempts"] = []
        for attempt in db.execute("""SELECT a.id,action,state,started,updated,verified,note,r.spec,
                i.planning,i.base,i.changed FROM attempts a LEFT JOIN runs r ON r.attempt=a.id
                LEFT JOIN implementations i ON i.attempt=a.id WHERE problem=? AND a.id<? AND a.action!='pr_review' ORDER BY a.id""",
                (pid,job["id"])):
            report = dict(attempt, **self._partial(db, attempt))
            if report["spec"]:
                report["spec"] = json.loads(report["spec"])
            if report["id"] == job.get("approved_attempt"):
                # The approved plan already has its own section in the implementation prompt.
                report.pop("note")
            case["attempts"].append(report)
        job["context"] = case
        return job

    def _checkout(self, pid):
        if self.repo and self.interactive:
            return str(workspace.path(self.root, pid))

    def implement(self, pid, revision, attempt, chat):
        """One explicit decision consumes one exact plan and reserves its chat atomically."""
        require(self.interactive and self.repo and valid_uuid(chat))
        with self.db(True) as db:
            row = self._case(db, pid, revision)
            last = self.latest(db, pid)
            flow = self._flow(db, row, last, self._support(db, pid))
            if not flow or flow["planning"] != attempt or flow["state"] not in ("decision","authorized"):
                raise Conflict("El plan cambió o ya se inició la implementación.")
            plan = self._attempt(db, db.execute("SELECT * FROM attempts WHERE id=?", (attempt,)).fetchone())
            data = json.loads(row["snapshot"])
            if (self._locked(row,last) or reviews.active(db,row["scope_key"]) or plan["chat"] != chat or not flow["plan"]
                    or data["stage"] == "validated" or self.used(db) >= CAPACITY):
                raise Conflict("Comprueba el chat, la observación y las plazas disponibles.")
            spec = validate_choice(plan["assignment"], self.catalog)
            if spec["provider"] == "codex" and not self.codex_route:
                raise Conflict("Falta verificar el perfil de Codex.")
            if spec["provider"] == "claude" and not self.claude:
                raise Conflict("Falta Claude Code.")
            now = time.time()
            aid = self._reserve(db,pid,"implement",now,chat,spec)
            db.execute("INSERT INTO implementations(attempt,planning) VALUES (?,?)",(aid,attempt))
            db.execute("UPDATE workflows SET authorized=? WHERE planning=?", (now,attempt))
            db.execute("UPDATE cases SET revision=revision+1 WHERE id=?", (pid,))
            return self._job(db, row, id=aid, problem=pid, action="implement", chat=chat, assignment=spec,
                        previous=plan["turn"], data=data, observed=row["observed"], repo=self._checkout(pid),
                        plan=flow["plan"], approved_attempt=attempt, codex_route=self.codex_route, workflow=None)

    def record_base(self, job, base):
        with self.db(True) as db:
            db.execute("UPDATE implementations SET base=? WHERE attempt=?", (base,job["id"]))

    def authorize(self, pid, revision, attempt):
        """A local decision on one exact verified plan. Nothing consumes this as a job."""
        with self.db(True) as db:
            row = self._case(db, pid, revision)
            last = self.latest(db, pid)
            flow = self._flow(db, row, last, self._support(db, pid))
            if not flow or flow["state"] != "decision" or flow["planning"] != attempt:
                raise Conflict("El plan ya no está pendiente o cambió la observación.")
            db.execute("UPDATE workflows SET authorized=? WHERE planning=?", (time.time(), attempt))
            db.execute("UPDATE cases SET revision=revision+1 WHERE id=?", (pid,))

    def configure(self, pid, revision, spec):
        validate_choice(spec, self.catalog)
        with self.db(True) as db:
            row = self._case(db, pid, revision)
            info = self._support(db,pid)
            require(not info or not (info["notice"] or info["closed"]))
            last = self.latest(db, pid)
            if self._locked(row, last):
                raise Conflict("El chat está activo o tiene estado desconocido.")
            flow = self._flow(db, row, last, info)
            if flow and flow["state"] in ("decision", "authorized"):
                raise Conflict("La selección de este plan ya está confirmada.")
            self._save_choice(db, pid, spec)
            db.execute("UPDATE cases SET revision=revision+1 WHERE id=?", (pid,))

    @staticmethod
    def _save_choice(db, pid, spec):
        db.execute("INSERT INTO choices VALUES (?,?) ON CONFLICT(problem) DO UPDATE SET spec=excluded.spec",
                   (pid, json.dumps(spec)))

    def propose(self, pid, revision, kind):
        require(kind in ("implementation", "review", "merge", "deploy", "clear"))
        with self.db(True) as db:
            row = self._case(db, pid, revision)
            data = json.loads(row["snapshot"])
            info = self._support(db,pid)
            require(not info or not (info["notice"] or info["closed"] or info["owner"]=="other"))
            require(data["stage"] != "validated" and not data.get("historical"))
            flow = self._flow(db, row, self.latest(db, pid), info)
            if flow and flow["state"] in (*UNCERTAIN, "decision", "authorized"):
                raise Conflict("El flujo ya tiene una investigación o una decisión vinculada.")
            require(kind != "clear" or data["scope"]["kind"] == "dag")
            if db.execute("SELECT 1 FROM requests WHERE problem=?", (pid,)).fetchone():
                raise Conflict("Ya hay una decisión pendiente.")
            db.execute("INSERT INTO requests VALUES (?,?,?,?)", (pid,kind,time.time(),row["scope_key"]))
            db.execute("UPDATE cases SET revision=revision+1 WHERE id=?", (pid,))

    def _actions(self, db, row, data, last, used, spec, support, enforce, flow):
        if reviews.active(db, row["scope_key"]):
            return [], "El PR tiene un review en curso o sin confirmar."
        restricted = support and (support["notice"] or support["closed"])
        take = bool(support and not restricted and support["owner"] == "unassigned" and data["stage"] != "validated"
                    and (self.interactive or not data.get("historical")))
        actions = ["take"] if take else []
        if support and support["owner"] == "operator" and any(
                s["state"]=="available" for s in claims.steps(db,row["id"],data,support)):
            actions.append("prepare_claim")
        if row["monitor_id"]:
            return actions, "El monitor ya vinculó un chat. Solo se muestra su última observación."
        if last and last["state"] in UNCERTAIN:
            if last["action"].startswith("check_") and last["state"] == "running":
                return actions + ["cancel"], "Comprobando la etapa"
            if last["state"] == "running" or (last["state"] == "starting" and flow and last["chat"]):
                return actions + ["cancel"], {"plan":"Preparando el plan","implement":"Implementación en curso"}.get(last["action"],"Investigación en curso")
            if last["state"] == "unknown":
                return actions + (["inspect"] if last["chat"] and last["turn"] else []), "Estado desconocido. Reserva conservada."
            return actions, "Iniciando sesión…"
        if last and last["chat"] and last["turn"]:
            actions.append("inspect")
        if flow and flow["state"] in ("decision", "authorized"):
            if not self.repo:
                return actions, ""
            if spec != last["assignment"]:
                return actions, "Para continuar el plan usa el modelo del chat."
        scope = data["scope"]
        if self.repo and scope["kind"] == "pr" and scope["repo"].lower() not in self.github:
            return actions, "Falta configurar el repositorio del PR."
        if restricted:
            return actions, "Solo aviso. Solicitud finalizada, privada o de otro HEAD."
        if data["stage"] == "validated" or (data.get("historical") and not self.interactive):
            return actions, "Observación histórica o validada."
        if support and support["owner"] == "other":
            return actions, "Ya tiene otro responsable en la fuente."
        if scope["kind"] == "dag":
            if data["status"] != "failed" or data["stage"] not in ("detected", "investigating"):
                return actions, "Solo se investigan fallos de DAG sin resolver."
            permitted = row["id"] in self.allowed or (scope["env"], scope["dag"]) in self.allowed
        elif scope["kind"] in ("issue","pr","support"):
            permitted = row["id"] in self.allowed or problem_id(row["scope_key"]) in self.allowed
        else:
            return actions, "Solo observación."
        if not self.demo:
            if self._expired(row["observed"]):
                return actions, "Hace falta una observación de los últimos 30 minutos."
            if not permitted and not self.interactive:
                return actions, "Este caso no está autorizado para análisis."
            if enforce:
                if spec["provider"] == "codex":
                    if self.interactive and ("codex" not in self.checked or not self.codex_route):
                        return actions, "Falta comprobar la cuenta de Codex."
                    if not self.interactive and not (self.verified_binding() or {}).get("workspace"):
                        return actions, "Primero verifica Codex y el espacio autorizado en el Mac."
                elif not self.claude:
                    return actions, "Claude Code no está instalado en este Mac." if self.interactive else "Falta conectar Claude."
        if spec["effort"] not in self.catalog.get(spec["provider"],{}).get(spec["model"],()):
            return actions, "La selección guardada ya no está en el catálogo."
        if used >= CAPACITY:
            return actions, "Las cinco plazas están ocupadas o reservadas."
        if last and last["action"] == "restart" and not last["chat"]:
            return actions, "No se confirmó el nuevo chat. Se conserva el historial previo."
        prior = self._continuation(db, last)
        if not last or (not self._chat_id(last) and last["state"] in ("failed", "blocked")):
            launch = "investigate"
        elif prior and prior["verified"] and prior["turn"]:
            if prior["assignment"] != spec:
                launch = "restart"
            elif prior["state"] == "completed" or self.interactive:
                launch = "resume"
            else:
                return actions, "El último turno no se completó. Historial conservado."
        else:
            return actions, "Historial conservado. No se iniciará otra sesión."
        if take and launch != "restart":
            return actions + ["take_investigate"], ""
        return actions + [launch], ""

    def _continuation(self, db, last):
        # A failed setup did not create a turn. Re-check the last verified ID at the provider.
        if (self.repo and last and last["chat"] and not last["turn"]
                and last["state"] in ("blocked","failed")):
            prior = db.execute("""SELECT * FROM attempts WHERE problem=? AND chat=? AND turn IS NOT NULL AND action!='pr_review'
                                ORDER BY id DESC LIMIT 1""",(last["problem"],last["chat"])).fetchone()
            return self._attempt(db, prior)
        return last

    def board(self):
        with self.db() as db:
            used = self.used(db)
            dates = self.origin_dates(db)
            followed = set()
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='follows'").fetchone():
                followed = {r[0] for r in db.execute("SELECT scope FROM follows")}
            statuses = {}
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='linear_statuses'").fetchone():
                statuses = {r["scope_key"]:r for r in db.execute("SELECT * FROM linear_statuses")}
            today = datetime.now(CALENDAR_ZONE).date()
            cards = []
            probe = self.latest(db, PROBE)
            check = {k: probe[k] for k in ("state", "chat", "turn", "verified", "note")} if probe else None
            if check:
                check["workspace"] = json.loads(db.execute(
                    "SELECT snapshot FROM cases WHERE id=?", (PROBE,)).fetchone()[0])["workspace"]
            for row in db.execute("SELECT * FROM cases WHERE id<>? AND scope_key NOT LIKE 'alias/%' ORDER BY observed DESC", (PROBE,)):
                pid = row["id"]
                card = json.loads(row["snapshot"])
                if not self.demo and card["scope"]["kind"] == "dag" and card["status"] != "validated":
                    card["historical"] = card.get("historical", False) or time.time() - row["observed"] > FRESH
                history = [self._attempt(db, a) for a in db.execute(
                    "SELECT * FROM attempts WHERE problem=? AND action!='pr_review' ORDER BY id DESC", (pid,))]
                last = history[0] if history else None
                card.pop("chat", None)
                if row["monitor_id"]:
                    state = row["monitor_state"]
                    if state == "active" and not self.demo and time.time() - row["observed"] > FRESH:
                        state = "unknown"
                    reported = db.execute("SELECT spec FROM monitor_specs WHERE chat=?", (row["monitor_id"],)).fetchone()
                    card["chat"] = dict(id=row["monitor_id"], state=state, owner="monitor",
                                        assignment=json.loads(reported[0]) if reported else None)
                elif last:
                    card["chat"] = dict(id=self._chat_id(last), state=last["state"], owner="local", assignment=last["assignment"])
                spec, support = self._spec(db, pid), self._support(db, pid)
                if card["scope"]["kind"] == "issue":
                    external = statuses.get(row["scope_key"])
                    if external and (external["observed"] >= row["observed"] or "linear_status" not in card):
                        card.update(linear_status=external["name"], linear_status_at=utc(external["observed"]))
                    elif "linear_status" in card:
                        card["linear_status_at"] = card["observed_at"]
                scope = origin_key(row["scope_key"])
                card["following"] = scope in followed
                card["origin_at"] = dates.get(scope)
                if not card["origin_at"] and support and support["thread"]:
                    card["origin_at"] = dates.get("thread/" + support["thread"])
                    if card["origin_at"]:
                        card["origin_source"] = "slack"
                card["origin_group"] = creation_group(card["origin_at"], today)
                manual = db.execute("SELECT kind,requested,scope FROM requests WHERE problem=?", (pid,)).fetchone()
                if self.repo:
                    card["repo"] = self._checkout(pid)
                    card["project"] = card["scope"].get("repo", self.repo.name)
                manual = dict(manual) if manual else None
                pending = manual
                flow = self._flow(db, row, last, support)
                if flow and flow["state"] == "decision":
                    pending = dict(kind="implementation", requested=last["verified"], scope=row["scope_key"])
                actions, reason = self._actions(db,row,card,last,used,spec,support,True,flow)
                # A new case may be launchable through a different provider before saving it.
                options = {}
                if not self._chat_id(last) and not row["monitor_id"] and not self.demo and (self.allowed or self.interactive):
                    for provider, models in self.catalog.items():
                        if not models:
                            continue
                        model = next(iter(models))
                        candidate = dict(provider=provider, model=model, effort=models[model][0])
                        available, why = self._actions(db,row,card,last,used,candidate,support,True,flow)
                        options[provider] = dict(actions=available, reason=why)
                card.update(id=pid, key=row["scope_key"], revision=row["revision"], actions=actions,
                            workflow=flow, launch_options=options,
                            assignment=spec, locked=self._locked(row,last), support=support,
                            pending=pending, manual_request=manual,
                            claims=claims.steps(db,pid,card,support),
                            reason=reason, attempts=history, first_seen=row["first_seen"])
                card["summary"] = summaries.view(db, card, row["observed"])
                cards.append(card)
            if self.interactive and self.repo:
                reviews.attach(self, db, cards, used >= CAPACITY)
        return dict(demo=self.demo, used=used, capacity=CAPACITY, cases=cards, check=check, workflow=planning.WORKFLOW,
                    catalog=self.catalog, checked=sorted(self.checked), default=DEFAULT)

    def start_review(self, pid, revision, assignment, reuse=None):
        """Only a verified, explicit continuation may reserve a monitor thread."""
        require(self.interactive and self.repo and not self.demo and not self.read_only)
        spec = validate_choice(assignment, self.catalog)
        with self.db(True) as db:
            row = self._case(db, pid, revision)
            data = json.loads(row["snapshot"])
            require(data["scope"]["kind"] == "pr")
            pr = origin_key(row["scope_key"])
            if reviews.current(db, pr)["id"] != pid:
                raise Conflict("Hay una versión más reciente del PR.")
            info = self._support(db, pid)
            if reviews.unavailable(info):
                raise Conflict("La solicitud ya no está disponible.")
            why = reviews.reason(self, db, row, data, self.used(db) >= CAPACITY)
            if why:
                raise Conflict(why)
            if spec["provider"] == "codex" and not self.codex_route:
                raise Conflict("Falta verificar el perfil de Codex.")
            if spec["provider"] == "claude" and not self.claude:
                raise Conflict("Falta Claude Code.")
            chat = None
            if reuse:
                source = reviews.monitor(db, pr)
                if (not source or source["monitor_id"] != reuse["chat"] or source["revision"] != reuse["revision"]
                        or source["monitor_state"] != "completed" or spec["provider"] != "codex"
                        or reuse["route"] != self.codex_route):
                    raise Conflict("El chat del monitor cambió. Actualiza el review.")
                chat = source["monitor_id"]
            aid = self._reserve(db, pid, "pr_review", time.time(), chat, spec)
            db.execute("INSERT INTO pr_reviews(attempt,pr) VALUES (?,?)", (aid,pr))
            db.execute("UPDATE cases SET revision=revision+1 WHERE id=?", (pid,))
            return dict(id=aid, action="pr_review", problem=pid, chat=chat, assignment=spec,
                        previous=reuse["turn"] if reuse else None, external=bool(reuse),
                        data=data, repo=str((self.root/"reviews"/str(aid)).absolute()),
                        codex_route=self.codex_route if spec["provider"] == "codex" else None)

    def review_target(self, pid, attempt):
        with self.db() as db:
            row = self._visible_case(db,pid)
            require(row["scope_key"].startswith("pr/"))
            pr = origin_key(row["scope_key"])
            reports = reviews.history(self,db,pr)
            if (reviews.current(db,pr)["id"] != pid or not reports or reports[0]["id"] != attempt
                    or reports[0]["stale"] or not reports[0]["report"]):
                raise Conflict("Elige un hallazgo del último review verificado.")
            return {key:reports[0][key] for key in ("head","base")}

    def set_following(self, pid, following):
        require(self.interactive and type(following) is bool)
        with self.db(True) as db:
            scope = origin_key(self._visible_case(db, pid)["scope_key"])
            if following:
                db.execute("INSERT OR IGNORE INTO follows VALUES (?)", (scope,))
            else:
                db.execute("DELETE FROM follows WHERE scope=?", (scope,))

    def edit_summary(self, pid, revision, version, fields, note):
        require(self.interactive)
        with self.db(True) as db:
            self._case(db, pid, revision)
            current, doc = summaries.read(db, pid)
            if current != version:
                raise Conflict("El resumen cambió. Vuelve a abrirlo para revisar la última versión.")
            summaries.edit(db, pid, version, doc, fields, note)

    def request(self, pid, revision, action, chat, enforce=False, steps=(), workflow=None, assignment=None, check=None,
                evidence_only=False):
        """Check the revision, local ownership, provider and capacity in the same transaction."""
        require(workflow is None or (workflow == planning.WORKFLOW and action in planning.LAUNCHES))
        if check is not None:
            require(self.repo and self.interactive and check in stage_skills.CHECKS
                    and action in ("investigate","resume"))
        if assignment is not None:
            require(workflow == planning.WORKFLOW)
            validate_choice(assignment, self.catalog)
        if self.interactive and action in planning.LAUNCHES:
            require(enforce and workflow == planning.WORKFLOW and assignment is not None and not steps)
        with self.db(True) as db:
            row = self._case(db, pid, revision)
            data, last = json.loads(row["snapshot"]), self._attempt(db,self.latest(db,pid))
            spec, support = assignment or self._spec(db,pid), self._support(db,pid)
            if self.interactive and time.time() - row["observed"] > FRESH:
                data["historical"] = True
            if support and support.get("topic"):
                data["topic"] = support["topic"]
            flow = self._flow(db, row, last, support)
            allowed, reason = self._actions(db,row,data,last,self.used(db),spec,support,enforce,flow)
            if check and flow and flow["state"] in ("decision","authorized"):
                raise Conflict("Hay un plan pendiente de decisión en este chat.")
            if action not in allowed or chat != (row["monitor_id"] or self._chat_id(last)):
                raise Conflict(reason or "Acción o chat no disponible")
            if evidence_only:
                require(self.repo and self.interactive and action == "resume" and not check and
                        spec["provider"] == "claude" and last and last.get("partial_answer") and
                        last["action"] in planning.LAUNCHES + ("plan",))
            if assignment is not None:
                self._save_choice(db, pid, spec)
            if action in ("inspect", "cancel"):
                if action == "cancel" and flow and not last["action"].startswith("check_"):
                    db.execute("UPDATE workflows SET stopped=1 WHERE investigation=?", (flow["investigation"],))
                    db.execute("UPDATE cases SET revision=revision+1 WHERE id=?", (pid,))
                if self.repo:
                    last.update(repo=self._checkout(pid), codex_route=self.codex_route)
                return last
            now = time.time()
            db.execute("UPDATE cases SET revision=revision+1 WHERE id=?", (pid,))
            if action in ("take","take_investigate","prepare_claim"):
                eligible = {s["step"]:s["url"] for s in claims.steps(db,pid,data,support) if s["state"]=="available"}
                require(all(step in eligible for step in steps) and len(set(steps)) == len(steps))
                for step in steps:
                    db.execute("INSERT INTO claims VALUES (?,?,?,?)",(pid,step,eligible[step],now))
                if action == "prepare_claim":
                    require(steps)
                    return {"id":None}
                db.execute("UPDATE support SET taken=? WHERE problem=?", (now,pid))
                if action == "take":
                    return {"id":None}
                action = "resume" if chat else "investigate"
            last = self._continuation(db,last)
            if action == "restart":
                chat = None
                if self.repo:
                    last.update(repo=self._checkout(pid), codex_route=self.codex_route)
            if check:
                workflow = None  # One consultation, never a new investigation/plan pair.
            aid = self._reserve(db, pid, "check_" + check if check else action, now, chat, spec)
            if workflow:
                db.execute("INSERT INTO workflows(investigation,observed,scope) VALUES (?,?,?)",
                           (aid, row["observed"], row["scope_key"]))
            return self._job(db, row, id=aid, problem=pid, action=action, chat=chat, assignment=spec,
                        workflow=workflow, check=check, evidence_only=evidence_only,
                        codex_route=self.codex_route if spec["provider"] == "codex" else None,
                        predecessor=last if action=="restart" else None,
                        previous=last["turn"] if last else None, data=data, observed=row["observed"],
                        repo=self._checkout(pid))

    @staticmethod
    def _reserve(db, pid, action, now, chat, spec):
        entry = db.execute("""INSERT INTO attempts(problem,action,state,started,updated,chat)
                              VALUES (?,?,'starting',?,?,?)""", (pid, action, now, now, chat))
        db.execute("INSERT INTO runs(attempt,spec) VALUES (?,?)", (entry.lastrowid, json.dumps(spec)))
        return entry.lastrowid

    def update(self, job, state, *, chat=None, turn=None, note="", verified=False, receipt=None,
               denied_tools=None, partial_answer=None):
        require(state in UNCERTAIN + FINAL)
        require(chat is None or valid_uuid(chat))
        now = time.time()
        is_review = job["action"] == "pr_review"
        if is_review and state == "completed":
            require(verified and receipt)
            status_note = reviews.recheck(job)
        changed = None
        if job["action"] == "implement" and state == "completed" and verified:
            with self.db() as reader:
                base = reader.execute("SELECT base FROM implementations WHERE attempt=?", (job["id"],)).fetchone()[0]
            try:
                changed = bool(base and workspace.changed(job["repo"],base))
            except (OSError, subprocess.SubprocessError):
                changed = None
        with self.db(True) as db:
            last = (db.execute("SELECT * FROM attempts WHERE id=? AND problem=? AND action='pr_review'",
                               (job["id"], job["problem"])).fetchone() if is_review else self.latest(db, job["problem"]))
            require(last and last["id"] == job["id"], "Intento anterior")
            require(last["state"] in UNCERTAIN or job.get("state") == last["state"])
            if last["action"] == "plan" and last["verified"] and last["state"] == "completed":
                if note != last["note"]:
                    raise Conflict("El contenido verificado del plan cambió.")
                return
            if chat:
                require(last["chat"] in (None, chat))
                if not last["chat"]:
                    require(not db.execute("SELECT 1 FROM attempts WHERE chat=?", (chat,)).fetchone())
                require(not db.execute("SELECT 1 FROM attempts WHERE chat=? AND problem<>?",
                                       (chat, job["problem"])).fetchone())
                require(not db.execute("SELECT 1 FROM cases WHERE monitor_id=?", (chat,)).fetchone())
            if (job.get("check") and job["action"] == "investigate" and state == "blocked"
                    and job["assignment"]["provider"] == "claude" and not (turn or last["turn"])):
                # A proposed UUID without a first turn is not resumable.
                db.execute("UPDATE attempts SET chat=NULL WHERE id=?", (job["id"],))
            if verified:
                if last["action"] == "implement":
                    db.execute("UPDATE implementations SET changed=coalesce(changed,?) WHERE attempt=?",
                               (changed,job["id"]))
                db.execute("UPDATE runs SET effective=1,receipt=coalesce(?,receipt) WHERE attempt=?",
                           (receipt,job["id"]))
            previous = turn or last["turn"]
            if denied_tools is not None or partial_answer is not None:
                require(state == "blocked" and verified and previous and job["assignment"]["provider"] in ("claude","codex"))
                self._save_partial(db, job["id"], denied_tools, partial_answer)
            if is_review and state == "completed":
                require(last["chat"] and previous)
                db.execute("UPDATE pr_reviews SET status_note=? WHERE attempt=?", (status_note,job["id"]))
                target = job["target"]
                if (not status_note and target["head"] == job["data"]["scope"]["sha"].lower()
                        and reviews.parse(note, target["head"], target["base"])):
                    db.execute("DELETE FROM requests WHERE problem=? AND kind='review' AND requested<=?",
                               (job["problem"],last["started"]))
            follow = False
            if (job.get("workflow") == planning.WORKFLOW and job["action"] in planning.LAUNCHES
                    and state == "completed" and verified and note.strip() and last["chat"] and previous):
                row = db.execute("SELECT * FROM cases WHERE id=?", (job["problem"],)).fetchone()
                flow = self._flow(db, row, last, self._support(db, job["problem"]))
                follow = flow is not None and flow["state"] == "running"
            db.execute("""UPDATE attempts SET state=?, chat=coalesce(?,chat), turn=coalesce(?,turn),
                        updated=?,note=?,verified=? WHERE id=?""",
                       (state, chat, turn, now, note, now if verified else None, job["id"]))
            db.execute("UPDATE cases SET revision=revision+1 WHERE id=?", (job["problem"],))
            # Hand over the same slot atomically. A readback after a restart cannot start work.
            if follow:
                aid = self._reserve(db, job["problem"], "plan", now, last["chat"], job["assignment"])
                db.execute("UPDATE workflows SET planning=? WHERE investigation=?", (aid, job["id"]))
                return self._job(db, row, id=aid, problem=job["problem"], action="plan", chat=last["chat"],
                            assignment=job["assignment"], previous=previous, workflow=planning.WORKFLOW,
                            evidence_only=job.get("evidence_only",False),
                            observed=job["observed"], codex_route=job.get("codex_route"),
                            data=job.get("data"), repo=job.get("repo"))

    def still_current(self, job):
        with self.db() as db:
            row = db.execute("SELECT * FROM cases WHERE id=?", (job["problem"],)).fetchone()
            if job["action"] == "pr_review":
                return bool(not db.execute("""SELECT 1 FROM cases WHERE scope_key GLOB ?
                    AND monitor_state IN ('active','unknown')""", (origin_key(row["scope_key"])+"/*",)).fetchone()
                    and db.execute(
                    """SELECT 1 FROM attempts WHERE id=? AND problem=? AND action='pr_review'
                       AND state IN ('starting','running')""", (job["id"],job["problem"])).fetchone())
            latest = self.latest(db, job["problem"])
            support = self._support(db,job["problem"])
            flow = None if job.get("check") else self._flow(db, row, latest, support)
            return (not (flow and flow["state"] in ("stopped","stale"))
                    and not (support and (support["closed"] or support["owner"]=="other" or support["notice"]))
                    and latest["id"] == job["id"] and latest["state"] in ("starting","running")
                    and not row["monitor_id"] and row["observed"] == job["observed"]
                    and not self._expired(row["observed"]))
