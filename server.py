"""Personal loopback server. One owner, direct local access, no CORS."""
import argparse
from contextlib import contextmanager, ExitStack
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
from pathlib import Path
import threading
import time
import webbrowser

from activity import Activity
import codex_local
import claude_local
import planning
import reviews
import external_reviews
import workspace
import comments
from demo import fixtures, inbox, trial
from ledger import Conflict, Ledger
from snapshots import ID, ROOT, Invalid, matches, origin_key, require, valid_uuid, utc

WEB = Path(__file__).resolve().parent / "web"
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/viewer.html": ("viewer.html", "text/html"),
          "/style.css": ("style.css", "text/css"), "/desk.svg": ("desk.svg", "image/svg+xml")}
for asset in ("markdown.js", "diagram-worker.js", "markdown.css", "vendor/markdown-it.min.js",
              "vendor/mermaid.min.js", "vendor/highlight.min.js", "vendor/github-dark.min.css"):
    ASSETS["/" + asset] = (asset, "text/css" if asset.endswith(".css") else "text/javascript")


class Center:
    def __init__(self, store):
        self.store = store
        self.external = external_reviews.Watcher(store)
        self.stops = {}
        self.feeds = {}
        self.lock = threading.RLock()
        self.next_catalog = 0
        self.checked_probe = None
        if store.interactive or store.allowed:
            self.refresh_codex()
        if store.claude and not isinstance(store.claude, claude_local.ClaudeCode):
            self.refresh_claude()

    def refresh_codex(self):
        store = self.store
        binding = store.verified_binding()
        if not store.repo and (not binding or (not store.interactive and not binding["workspace"])):
            return
        self.checked_probe = True
        try:
            opts = {"repo":str(store.root)} if store.repo else {}
            with codex_local.connect(store.root, False, **opts) as rpc:
                info = rpc.call("account/read", refreshToken=False)
                if not store.repo and codex_local.account_binding(info) != binding:
                    return
                route = codex_local.route_identity(info) if store.interactive else None
                models = codex_local.list_models(rpc)[0]
            if not models:
                return
        except Exception:
            return
        with self.lock:
            store.codex_route = route
            store.catalog = dict(store.catalog, codex=models)
            store.checked.add("codex")

    def refresh_claude(self):
        try:
            models = self.store.claude.catalog()
        except Exception:
            models = {}
        with self.lock:
            self.store.catalog = dict(self.store.catalog, claude=models)
            if models:
                self.store.checked.add("claude")
            else:
                self.store.checked.discard("claude")
            self.next_catalog = time.monotonic() + (300 if models else 60)

    def board(self):
        # Poll only while the authorized panel is in use. Never delay the board on a provider.
        with self.lock:
            native = isinstance(self.store.claude, claude_local.ClaudeCode)
            if self.store.claude and not native and time.monotonic() >= self.next_catalog:
                self.next_catalog = time.monotonic() + 300
                threading.Thread(target=self.refresh_claude, daemon=True).start()
            data = self.store.board()
            if self.store.demo:
                data["trials"] = {}
                for provider in ("codex", "claude"):
                    cases = [c for c in data["cases"] if c["scope"].get("dag") == "local_" + provider]
                    data["trials"][provider] = dict(count=len(cases), busy=any(c["locked"] for c in cases))
            else:
                data["interactive"] = self.store.interactive
                data["native"] = bool(self.store.repo)
                if self.store.interactive:
                    if self.store.repo:
                        self.external.attach(data["cases"])
                    pending = self.store.permissions.snapshot()
                    for card in data["cases"]:
                        feed = self.feeds.get(card["id"])
                        if feed:
                            card["live"] = feed.snapshot()
                        if card["id"] in pending:
                            card["permission"] = pending[card["id"]]
                        card["destinations"] = comments.destinations(card)
                data["claudeCode"] = native
                data["passive"] = not (self.store.allowed or self.store.interactive)
                data["connecting"] = in_use(self.store.root / "setup.lock")
                if (self.store.interactive and not self.checked_probe and not data["connecting"]
                        and (data["check"] or {}).get("state") == "completed"):
                    self.checked_probe = True
                    threading.Thread(target=self.refresh_codex, daemon=True).start()
            return data

    def desktop(self, body):
        require(self.store.repo and isinstance(body,dict) and set(body)=={"id","chat"})
        pid, chat = body["id"], body["chat"]
        require(matches("[0-9a-f]{32}",pid) and valid_uuid(chat))
        with self.lock, self.store.db() as db:
            case = self.store._visible_case(db,pid)
            job = self.store._attempt(db,db.execute("""SELECT * FROM attempts
                WHERE problem=? AND chat=? ORDER BY id DESC LIMIT 1""",(pid,chat)).fetchone())
            review = job and job["action"] == "pr_review"
            if (not job or not job["desktop"] or (case["monitor_id"] and not review) or pid in self.stops
                    or self.store._locked(case, self.store.latest(db,pid))):
                raise Conflict("Abre un chat local verificado cuando el agente haya terminado.")
            subdir = Path("reviews")/str(job["id"]) if review else Path("repos")/pid
            cwd = self.store.root / subdir
            if not cwd.is_dir() or cwd.resolve() != self.store.root.resolve()/subdir:
                raise Conflict("No se encuentra la copia local del caso.")
            if job["assignment"]["provider"] == "claude":
                args = [str(claude_local.BINARY),"--desktop","--resume",chat]
                env = claude_local.project_environment()
            else:
                args = ["/usr/bin/open","codex://threads/"+chat]
                env = None
            try:
                subprocess.run(args,cwd=cwd,env=env,timeout=12,check=True,
                               stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            except (OSError,subprocess.SubprocessError):
                raise Conflict("No se confirmó la apertura. Comprueba la aplicación y tu cuenta local.") from None
        return {"requested":True}

    def report_dag(self, body):
        """A new observation by the operator cannot replace or refresh an imported case."""
        require(self.store.interactive and isinstance(body, dict)
                and set(body) == {"scope","signals","confirmed"} and body["confirmed"] is True)
        scope, signals = body["scope"], body["signals"]
        require(isinstance(scope,dict) and scope.get("kind") == "dag" and isinstance(signals,dict)
                and signals.get("task") in ("failed","upstream_failed","timed_out"))
        event = dict(source="manual", observed_at=utc(time.time()), priority="unknown",
                     scope=scope, signals=signals, stage="detected", status="failed",
                     title=f'{scope.get("dag","")} · {scope.get("task","")}'[:100],
                     evidence="Fallo confirmado manualmente en la fuente. Recuperación pendiente.")
        return {"id": self.store.observe(event, new_only=True)}

    def start_trial(self, body):
        require(self.store.demo and isinstance(body, dict) and set(body) == {"provider", "count"})
        provider = body["provider"]
        require(provider in ("codex", "claude") and type(body["count"]) is int)
        with self.lock:
            board = self.board()
            previous = board["trials"][provider]
            if previous["busy"] or previous["count"] != body["count"]:
                raise Conflict("Ya existe otra prueba. Revisa su estado antes de continuar.")
            if board["used"] >= board["capacity"]:
                raise Conflict("No hay plazas libres para la prueba.")
            spec = board["default"]
            if provider == "claude":
                spec = dict(provider=provider, model=next(iter(board["catalog"][provider])), effort="max")
            pid = self.store.observe(trial(provider, previous["count"] + 1))
            self.action(dict(action="investigate", id=pid, revision=1, chat=None, confirmed=False,
                             workflow=planning.WORKFLOW, assignment=spec))
            return {"id": pid}

    def work(self, job, stop):
        try:
            if job.get("repo"):
                try:
                    if job["action"] == "pr_review":
                        reviews.prepare(self.store,job)
                        if stop.is_set() or not self.store.still_current(job):
                            self.store.update(job,"cancelled",note="El review se detuvo antes del turno.")
                            return
                    else:
                        head = workspace.prepare(self.store, job)
                    if job["action"] == "implement":
                        self.store.record_base(job, head)
                except Invalid as exc:
                    self.store.update(job, "blocked", note=str(exc))
                    return
                except (OSError, subprocess.SubprocessError):
                    self.store.update(job, "blocked", note="No se pudo preparar la copia de Git. Revisa la ruta, la revisión y el acceso al repositorio.")
                    return
            if job.get("predecessor"):
                try:
                    previous = job["predecessor"]
                    self.provider(previous).verify(self.store, previous)
                except Exception:
                    self.store.update(job,"unknown",note="No se confirmó el chat previo. No se creó otro.")
                    return
            provider = self.provider(job)
            if job.get("repo"):
                with self.lock:
                    self.feeds[job["problem"]] = job["activity"] = Activity()
            followup = provider.run(self.store, job, stop)
            if followup:
                if stop.is_set():
                    self.store.update(followup, "cancelled", note="Se canceló antes de preparar el plan.")
                else:
                    if job.get("activity"):
                        followup["activity"] = job["activity"]
                        job["activity"].add("Preparando el plan")
                    provider.run(self.store, followup, stop)
        finally:
            with self.lock:
                if self.stops.get(job["problem"]) is stop:
                    self.stops.pop(job["problem"])
                    self.feeds.pop(job["problem"], None)

    def start(self, job):
        pid = job["problem"]
        stop = threading.Event()
        self.stops[pid] = stop
        try:
            threading.Thread(target=self.work, args=(job, stop), daemon=True).start()
        except RuntimeError:
            del self.stops[pid]
            self.store.update(job, "failed", note="No se pudo iniciar el proceso local.")
            raise Conflict("No se pudo iniciar el agente.") from None

    def check_monitor(self, pid, rev, assignment, reuse):
        # Do provider I/O outside the write transaction and the board lock.
        with self.store.db() as db:
            row = self.store._case(db,pid,rev)
            require(row["scope_key"].startswith("pr/") and self.store.interactive and self.store.repo
                    and json.loads(row["snapshot"])["scope"]["repo"].lower() in self.store.github)
            source = reviews.monitor(db, origin_key(row["scope_key"]))
        if not source or source["monitor_state"] != "completed":
            if reuse:
                raise Conflict("No hay un review externo finalizado para este PR.")
            return None
        chat = source["monitor_id"]
        if reuse and chat != reuse["chat"]:
            raise Conflict("El chat ya no corresponde al PR.")
        route = self.store.codex_route
        snapshot = json.loads(source["snapshot"])
        current = external_reviews.observe(self.store,chat,snapshot["scope"])
        if not current and snapshot.get("chat",{}).get("state") in ("active","unknown"):
            raise Conflict("No se pudo volver a comprobar el cierre del review externo.")
        if current and current["state"] in ("active","unknown"):
            raise Conflict("El review externo sigue activo o sin confirmar.")
        if reuse:
            if (not current or not current["reusable"] or current["state"] != "completed"
                    or current["turn"] != reuse["turn"] or current["assignment"] != assignment):
                raise Conflict("El turno o el modelo cambió. Actualiza antes de repetir el review.")
            return dict(reuse, revision=source["revision"], route=route)

    def review(self, body, cancel):
        fields = {"id","revision","confirmed","attempt" if cancel else "assignment"}
        if not cancel and isinstance(body,dict) and "reuse" in body:
            fields.add("reuse")
            reuse = body["reuse"]
            require(isinstance(reuse,dict) and set(reuse)=={"chat","turn"}
                    and valid_uuid(reuse["chat"]) and valid_uuid(reuse["turn"]))
        require(isinstance(body,dict) and set(body)==fields and body["confirmed"] is True)
        pid, rev = body["id"], body["revision"]
        require(matches("[0-9a-f]{32}",pid) and type(rev) is int and 0 < rev < 2**63)
        checked = None if cancel else self.check_monitor(pid,rev,body["assignment"],body.get("reuse"))
        with self.lock:
            if cancel:
                aid = body["attempt"]
                require(type(aid) is int and 0 < aid < 2**63)
                with self.store.db() as db:
                    self.store._case(db,pid,rev)
                    current = db.execute("""SELECT 1 FROM attempts WHERE id=? AND problem=?
                            AND action='pr_review' AND state IN ('starting','running')""", (aid,pid)).fetchone()
                    if not current or pid not in self.stops:
                        raise Conflict("No hay un review activo para cancelar.")
                    self.stops[pid].set()
                return {"attempt":aid}
            job = self.store.start_review(pid,rev,body["assignment"],checked)
            self.start(job)
            return {"attempt":job["id"]}

    def decision(self, body):
        fields = {"id", "revision", "planning", "confirmed"}
        if self.store.repo:
            fields |= {"chat","execute"}
        require(isinstance(body, dict) and set(body) == fields)
        require(matches("[0-9a-f]{32}", body["id"]) and body["confirmed"] is True)
        require(all(type(body[k]) is int and body[k] > 0 for k in ("revision", "planning")))
        if self.store.repo:
            require(body["execute"] is True and valid_uuid(body["chat"]))
            with self.lock:
                job = self.store.implement(body["id"],body["revision"],body["planning"],body["chat"])
                self.start(job)
            return {"attempt":job["id"]}
        self.store.authorize(body["id"], body["revision"], body["planning"])
        return {"recorded": True}

    def following(self, body):
        require(isinstance(body, dict) and set(body) == {"id", "following"})
        require(matches("[0-9a-f]{32}", body["id"]))
        self.store.set_following(body["id"], body["following"])
        return {"following": body["following"]}

    def summary(self, body):
        require(isinstance(body, dict) and set(body) == {"id","revision","version","fields","note"})
        require(matches("[0-9a-f]{32}", body["id"]) and isinstance(body["note"], str))
        require(all(type(body[k]) is int and 0 <= body[k] < 2**63 for k in ("revision","version")))
        self.store.edit_summary(body["id"], body["revision"], body["version"], body["fields"], body["note"])
        return {"saved": True}

    @staticmethod
    def provider(job):
        return {"codex":codex_local, "claude":claude_local}[job["assignment"]["provider"]]

    def plan(self, body, field):
        require(isinstance(body, dict) and set(body) == {"id","revision",field})
        require(matches("[0-9a-f]{32}",body["id"]) and type(body["revision"]) is int and body["revision"]>0)
        apply = self.store.configure if field == "assignment" else self.store.propose
        apply(body["id"],body["revision"],body[field])
        return {"saved":True}

    def action(self, body):
        fields = {"action","id","revision","chat","confirmed"}
        require(isinstance(body, dict) and fields <= body.keys() <= fields | {"steps","workflow","assignment","check","evidence_only"})
        if "evidence_only" in body:
            require(body["evidence_only"] is True and body["action"] == "resume" and "check" not in body)
        if "check" in body:
            require(isinstance(body["check"], str))
        if "workflow" in body:
            require(body["workflow"] == planning.WORKFLOW and body["action"] in planning.LAUNCHES)
        if "assignment" in body:
            require("workflow" in body and isinstance(body["assignment"], dict))
        steps = body.get("steps",[])
        require(isinstance(steps,list) and len(steps)<=2 and all(s in ("Slack","Linear") for s in steps))
        if "steps" in body:
            require(body["action"] in ("take","take_investigate","prepare_claim") and body["confirmed"] is True)
        pid, revision, action, chat = (body[k] for k in ("id", "revision", "action", "chat"))
        require(matches("[0-9a-f]{32}", pid) and type(revision) is int and revision > 0)
        require(action in ("investigate", "resume", "inspect", "cancel", "take", "take_investigate","restart","prepare_claim"))
        if action in ("take","take_investigate","prepare_claim"):
            require(chat is None or valid_uuid(chat))
        else:
            require(valid_uuid(chat) if action != "investigate" else chat is None)
        require(type(body["confirmed"]) is bool)
        if action in ("resume","cancel","restart","take","take_investigate","prepare_claim") or (action == "investigate" and not self.store.demo):
            require(body["confirmed"], "Se requiere confirmación explícita.")
        with self.lock:
            job = self.store.request(pid, revision, action, chat, enforce=True, steps=steps,
                                     workflow=body.get("workflow"), assignment=body.get("assignment"),
                                     check=body.get("check"), evidence_only=body.get("evidence_only",False))
            if action in ("take","prepare_claim"):
                return {"taken":True}
            if action == "cancel":
                if pid not in self.stops:
                    raise Conflict("No hay un turno local cancelable.")
                self.stops[pid].set()
            elif action != "inspect":
                self.start(job)
        if action == "inspect":
            self.provider(job).inspect(self.store, job)
        return {"attempt": job["id"]}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def respond(self, status, obj, mime="application/json"):
        raw = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        policy = ("default-src 'self'; img-src 'self' blob: https:; worker-src 'self'; base-uri 'none'; "
                  "frame-ancestors 'none'; object-src 'none'; form-action 'none'; "
                  f"frame-src http://127.0.0.1:{self.server.server_port}/viewer.html")
        if self.path == "/viewer.html":
            policy = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
                      "img-src data:; sandbox allow-scripts; frame-ancestors 'self'; "
                      "form-action 'none'; base-uri 'none'")
        if self.path == "/diagram-worker.js":
            policy = "default-src 'none'; script-src 'self'"
        self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        self.wfile.write(raw)

    def authorized(self, post=False):
        host = f"127.0.0.1:{self.server.server_port}"
        if self.headers.get_all("Host") != [host]:
            return False
        origins = self.headers.get_all("Origin")
        if (post or origins) and origins != ["http://" + host]:
            return False
        if self.path in ASSETS and not post:
            return True
        # Browsers may omit Origin on GET. Reject API reads initiated by other sites
        # or ports when the browser supplies fetch metadata.
        sites = self.headers.get_all("Sec-Fetch-Site")
        return sites is None or sites == ["same-origin"] or (not post and sites == ["none"])

    def do_GET(self):
        if not self.authorized():
            return self.respond(403, {"error": "Acceso denegado."})
        if self.path in ASSETS:
            name, mime = ASSETS[self.path]
            return self.respond(200, (WEB / name).read_bytes(), mime)
        if self.path == "/api/skills" and self.server.center.store.repo:
            return self.respond(200, self.server.center.store.skills())
        if self.path == "/api/board":
            return self.respond(200, self.server.center.board())
        self.respond(404, {"error": "Ruta desconocida"})

    def do_POST(self):
        if not self.authorized(post=True):
            return self.respond(403, {"error": "Acceso denegado."})
        if self.path not in ("/api/action","/api/assignment","/api/request","/api/decision",
                             "/api/trial","/api/report-dag","/api/summary","/api/comment","/api/review","/api/review/cancel",
                             "/api/following","/api/skills","/api/desktop","/api/permission"):
            return self.respond(404, {"error": "Ruta desconocida"})
        try:
            require(self.headers.get_all("Content-Type") == ["application/json"])
            require(not self.headers.get("Transfer-Encoding") and len(self.headers.get_all("Content-Length", [])) == 1)
            length = int(self.headers["Content-Length"])
            require(0 < length <= {"/api/report-dag":1024, "/api/comment":32768,
                                   "/api/summary":8*1024*1024, "/api/skills":8*1024*1024}.get(self.path, 512))
            body = json.loads(self.rfile.read(length))
            if self.path == "/api/desktop":
                result = self.server.center.desktop(body)
            elif self.path == "/api/permission":
                store = self.server.center.store
                require(store.interactive and store.repo)
                if not store.permissions.answer(store,body):
                    raise Conflict("La solicitud ya no está activa. Actualiza el panel.")
                result = {"answered":True}
            elif self.path == "/api/skills":
                require(isinstance(body, dict) and set(body) == {"stage","version","body"})
                result = self.server.center.store.edit_skill(**body)
            elif self.path in ("/api/review","/api/review/cancel"):
                result = self.server.center.review(body, self.path == "/api/review/cancel")
            elif self.path == "/api/comment":
                require(self.server.center.store.interactive)
                result = comments.submit(self.server.center.store,body)
            elif self.path == "/api/following":
                result = self.server.center.following(body)
            elif self.path == "/api/summary":
                result = self.server.center.summary(body)
            elif self.path == "/api/action":
                result = self.server.center.action(body)
            elif self.path == "/api/trial":
                result = self.server.center.start_trial(body)
            elif self.path == "/api/report-dag":
                result = self.server.center.report_dag(body)
            elif self.path == "/api/decision":
                result = self.server.center.decision(body)
            else:
                result = self.server.center.plan(body, "assignment" if self.path=="/api/assignment" else "kind")
        except (Conflict, codex_local.Blocked) as exc:
            return self.respond(409, {"error": str(exc)})
        except (ValueError, TypeError, RecursionError, OverflowError):
            return self.respond(400, {"error": "Solicitud no válida."})
        self.respond(202, result)


@contextmanager
def serve(root, port=0, demo=False, allowed=(), claude=None, *, interactive=False, repo=None):
    require(not interactive or (not demo and not allowed))
    require(not demo or root.resolve() != ROOT.resolve())
    launch_root = root if demo else root / "personal"
    if root.is_symlink() or launch_root.is_symlink():
        raise Invalid("Se requiere un directorio local privado.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    launch_root.mkdir(mode=0o700, exist_ok=True)
    with ExitStack() as locks:
        try:
            # One server per ledger. Only the passive personal view may coexist
            # with the demo. Never run two servers capable of starting agents.
            for directory in ([launch_root, root] if (allowed or interactive) and not demo else [launch_root]):
                owner = locks.enter_context((directory / "server.lock").open("a"))
                fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Conflict("Ya hay un panel en este modo o un lanzador activo.") from None
        link = launch_root / "abrir.html"
        link.unlink(missing_ok=True)  # A previous process may have ended without cleanup.
        with ThreadingHTTPServer(("127.0.0.1", port), Handler) as http:
            store = Ledger(root / ("demo" if demo else "personal"), demo, allowed)
            store.interactive = interactive
            if interactive:
                store.repo, store.github = workspace.settings(launch_root, repo)
                require(not (store.repo and claude), "Para trabajar en el repositorio usa Claude Code local.")
            if interactive and claude is None and claude_local.BINARY.is_file():
                # Installation only. Do not start the CLI or touch its login when opening the panel.
                store.claude = claude_local.ClaudeCode()
            elif not demo and (allowed or interactive):
                store.claude = claude
            store.recover()
            if demo and not store.board()["cases"]:
                for item in fixtures():
                    store.observe(item)
                inbox(store)
            http.center = Center(store)
            url = f"http://127.0.0.1:{http.server_port}/"
            tmp = launch_root / "abrir.tmp"
            tmp.write_text('<!doctype html><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
                           f'<meta http-equiv="refresh" content="0;url={url}"><a href="{url}">Abrir panel privado</a>')
            tmp.chmod(0o600)
            tmp.replace(link)
            try:
                yield http
            finally:
                link.unlink(missing_ok=True)


def in_use(path):
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
    return False


def open_panel(root):
    link = root / "abrir.html"
    # A double click can arrive while the owner is still preparing the database.
    for _ in range(40):
        if link.is_file():
            return webbrowser.open(link.as_uri())
        time.sleep(.05)
    return False


def main():
    parser = argparse.ArgumentParser(description="Centro de control privado")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--repo", type=Path, help="Repositorio local de origen para las copias por caso")
    parser.add_argument("--open", action="store_true", help="Abrir en el navegador predeterminado")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--personal", action="store_true", help="Panel de trabajo, con lista de casos opcional")
    mode.add_argument("--work", action="store_true", help="Iniciar investigaciones desde el panel personal")
    parser.add_argument("--allow-dag", action="append", default=[], metavar="staging/ID")
    parser.add_argument("--allow-case", action="append", default=[], metavar="ID")
    parser.add_argument("--claude-workspace", metavar="ID", help="Solo con autorización de datos y espacio verificado")
    args = parser.parse_args()
    allowed = []
    for pair in args.allow_dag:
        if not args.personal or not matches("(?:staging|prod)/" + ID, pair):
            parser.error("--allow-dag requiere --personal y un entorno e ID concretos")
        allowed.append(tuple(pair.split("/")))
    for pid in args.allow_case:
        if not args.personal or not matches("[0-9a-f]{32}",pid):
            parser.error("--allow-case requiere --personal y el ID local exacto")
        allowed.append(pid)
    if args.claude_workspace and not (allowed or args.work):
        parser.error("--claude-workspace requiere --work o casos específicos")
    os.umask(0o077)
    launch_root = ROOT / "personal"
    try:
        claude = claude_local.Workspace(args.claude_workspace) if args.claude_workspace else None
        with serve(ROOT, args.port, False, allowed, claude, interactive=not allowed, repo=args.repo) as http:
            print(f"Panel local en http://127.0.0.1:{http.server_port}/", flush=True)
            print("Mantén esta ventana abierta mientras usas el panel. Ctrl+C para detenerlo.", flush=True)
            if args.open:
                open_panel(launch_root)
            http.serve_forever()
    except Conflict as exc:
        if args.open and not allowed and not args.claude_workspace and open_panel(launch_root):
            print("Se abrió el panel existente sin cambiar su configuración.")
            return
        parser.exit(1, str(exc) + "\n")
    except (Invalid, OSError, codex_local.Blocked) as exc:
        parser.exit(1, str(exc) + "\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
