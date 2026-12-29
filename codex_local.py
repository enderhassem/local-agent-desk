"""Per-turn stdio app-server. Only repository jobs use the normal Codex profile."""
from contextlib import contextmanager, nullcontext
from datetime import datetime
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import planning
from pathlib import Path
import select
import shutil
import subprocess
import threading
import time

from snapshots import valid_uuid
from providers import DEFAULT, intersect, validate_choice

MODEL, EFFORT = DEFAULT["model"], DEFAULT["effort"]
PROBE_PROMPT = ("Caso completamente ficticio. Tarea de prueba en espera. Sin herramientas, "
                "archivos, red ni acciones. Responde únicamente LECTURA_OK")
SANDBOX = {"type": "readOnly", "networkAccess": False}
DEMO_PROMPT = ("Caso sintético. Una tarea del DAG agotó su tiempo de espera. "
               "Sin herramientas, archivos, red ni acciones. Indica el hecho y qué falta verificar.")
DEMO_ANSWER = ("Se agotó el tiempo de espera de la tarea de prueba. Falta verificar el estado "
               "del pod y la última carga antes de concluir que el DAG se recuperó.")
RULES = ("Analiza exclusivamente la observación recibida. Sin herramientas, archivos, comandos, "
         "subagentes, web, remediación ni cambios. Responde brevemente en español. "
         "Distingue hechos, hipótesis y evidencia pendiente. Analiza la señal a la hora indicada. "
         "No des por hecho que el fallo sigue activo ni declares recuperación.")
BRIEF = (
    "Devuelve solo JSON sin envolverlo en un bloque. "
    "Puedes usar Markdown dentro de los textos, con bloques de código etiquetados y Mermaid cuando ayude. "
    'Formato: {"diagnosis":"diagnóstico y comprobaciones","summary":{"problem":"qué pasó o qué cambia el PR",'
    '"status":"situación al corte","blocked":"motivo del bloqueo","waiting":"qué esperamos",'
    '"remaining":"qué falta","parameters":[{"name":"opción","value":"valor o efecto"}]}}. '
    "Escribe el resumen a alto nivel en lenguaje sencillo. Separa las opciones y parámetros técnicos "
    "en parameters. Incluye siempre diagnosis, problem y status. "
    "Omite los demás campos sin evidencia. "
    "No inventes causas, contenido del PR, parámetros ni comentarios. Indica si faltan datos."
)
DISABLED = ("apps", "plugins", "shell_tool", "hooks", "shell_snapshot", "multi_agent",
            "in_app_browser", "skill_search", "image_generation", "unified_exec", "view_image", "goals")
SETTINGS = ('cli_auth_credentials_store="file"', 'web_search="disabled"', 'project_doc_max_bytes=0',
            'analytics.enabled=false', 'check_for_update_on_startup=false',
            'project_root_markers=[]', 'memories.use_memories=false', 'memories.generate_memories=false')


class Blocked(Exception):
    """Only local, safe messages can be displayed to a user."""


class ProtocolError(Exception):
    pass


def skill_rules():
    return [RULES, "Keep task state, processing state and data freshness separate. Cite times in UTC."]


def projection(data):
    """Both providers use this same closed set of fields."""
    if data["scope"]["kind"] == "dag":
        return dict(env=data["scope"]["env"], priority=data["priority"],
                    observed_at=data["observed_at"], historical=data.get("historical", False),
                    signals=data.get("signals", {}))
    return dict(kind=data["scope"]["kind"], **{
        k: data[k] for k in ("stage","priority","observed_at","historical","status","ci","topic") if k in data})


def workflow(data, demo):
    if demo:
        return DEMO_PROMPT
    details = json.dumps(projection(data), sort_keys=True)
    if data["scope"]["kind"] != "dag":
        return (RULES + " Clasifica la siguiente señal y señala los datos que faltan. " +
                details + ". El caso no incluye texto ni identidad. " + BRIEF)
    parts = skill_rules()
    # Free-form evidence, URLs, titles, chat text and scope names never go to the provider.
    parts.append("Un único DAG seleccionado. Fallo observado: " + details +
                 ". Propón una comprobación de solo lectura para cada estado desconocido.")
    return "\n".join([*parts, BRIEF])


class FixtureResponse(BaseHTTPRequestHandler):
    """Offline Responses transport, only for the fixed demo. Codex itself is not emulated."""
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(3)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        if self.path != "/v1/responses" or not 0 < length <= 2000000:
            return self.send_error(400)
        data = json.loads(self.rfile.read(length))
        messages = [m for m in data.get("input", []) if m.get("role") == "user"]
        text = messages[-1].get("content", [{}])[-1].get("text") if messages else None
        if (data.get("model") != self.server.spec["model"] or data.get("reasoning", {}).get("effort") != self.server.spec["effort"]
                or any(t.get("name") != "request_user_input" for t in data.get("tools", []))
                or text not in (DEMO_PROMPT, planning.PROMPT)):
            return self.send_error(400)
        answer = planning.DEMO_PLAN if text == planning.PROMPT else DEMO_ANSWER
        msg = {"id": "msg_fixture", "type": "message", "role": "assistant", "status": "completed",
               "content": [{"type": "output_text", "text": answer, "annotations": []}]}
        events = [
            {"type": "response.created", "response": {"id": "resp_fixture", "status": "in_progress"}},
            {"type": "response.output_item.added", "output_index": 0, "item": dict(msg, content=[], status="in_progress")},
            {"type": "response.output_text.delta", "item_id": msg["id"], "output_index": 0,
             "content_index": 0, "delta": answer},
            {"type": "response.output_item.done", "output_index": 0, "item": msg},
            {"type": "response.completed", "response": {"id": "resp_fixture", "status": "completed", "output": [msg]}},
        ]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b"".join(("data: " + json.dumps(e) + "\n\n").encode() for e in events))


@contextmanager
def fixture_server(spec=DEFAULT):
    with HTTPServer(("127.0.0.1", 0), FixtureResponse) as server:
        server.spec = spec
        worker = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()


class RPC:
    """Synchronous client. Only the active native turn has a permission host."""
    def __init__(self, process):
        self.p = process
        self.seq = 0
        self.ask = None
        self.activity = None
        self.editing = False
        self.items = {}
        self.buffer = b""
        self.completed = {}
        self.messages = {}
        self.cancel = None
        self.deadline = time.monotonic() + 120

    def send(self, method, params, request=True):
        obj = dict(method=method, params=params)
        if request:
            self.seq += 1
            obj["id"] = self.seq
        self.p.stdin.write((json.dumps(obj) + "\n").encode())
        self.p.stdin.flush()
        return self.seq

    def approval(self, method, params):
        if not self.ask or not self.cancel:
            raise Blocked("Se recibió una solicitud fuera del turno activo.")
        expected = self.cancel[1]
        if params.get("threadId") != expected["threadId"] or params.get("turnId") != expected["turnId"]:
            raise Blocked("La solicitud no corresponde al chat y turno activos.")
        item = self.items.get(params.get("itemId"), {})
        partial = self.messages.get((expected["threadId"],expected["turnId"]), "")

        def ask(name, detail, supported=True):
            return self.ask(name,detail,partial,supported)

        if method=="item/commandExecution/requestApproval":
            detail = {k:params[k] for k in ("command","cwd","reason","environmentId","networkApprovalContext","additionalPermissions")
                      if params.get(k)}
            if not detail.get("command") and item.get("command"):
                detail["command"] = item["command"]
            supported = (("command" in detail or "networkApprovalContext" in detail)
                         and (params.get("kind") or "command")=="command"
                         and "accept" in (params.get("availableDecisions") or ["accept"]))
            granted = ask("Red" if params.get("networkApprovalContext") else "Shell",detail,supported)
        elif method=="item/fileChange/requestApproval":
            supported = self.editing and not params.get("grantRoot") and bool(item.get("changes"))
            granted = ask("Cambios en archivos",item.get("changes"),supported)
        elif method=="item/permissions/requestApproval":
            profile = params["permissions"]
            files = profile.get("fileSystem") or {}
            writes = files.get("write") or any(e.get("access")=="write" for e in files.get("entries") or [])
            detail = {k:params[k] for k in ("permissions","cwd","environmentId","reason") if params.get(k)}
            granted = bool(profile) and ask("Permisos para este turno",detail,self.editing or not writes)
            return dict(permissions=profile if granted else {},scope="turn")
        elif method=="mcpServer/elicitation/request":
            schema = params.get("requestedSchema") or {}
            supported = (params.get("mode")=="form" and schema.get("type")=="object"
                         and not schema.get("properties") and not schema.get("required"))
            granted = ask("MCP · "+params["serverName"],params["message"],supported)
            return dict(action="accept" if granted else "decline",content={} if granted else None)
        elif method=="item/tool/requestUserInput":
            questions = params["questions"]
            if len(questions)==1 and not questions[0].get("isSecret"):
                q = questions[0]
                options = {o["label"] for o in q.get("options") or []}
                if options == {"Accept","Decline"}:
                    decision = "Accept" if ask("Confirmación de herramienta",q) else "Decline"
                    return {"answers":{q["id"]:{"answers":[decision]}}}
            ask("Entrada interactiva",None,False)
            return {"answers":{}}
        else:
            raise Blocked("El panel no admite esta solicitud de Codex.")
        return dict(decision="accept" if granted else "decline")

    def read(self):
        while b"\n" not in self.buffer:
            if time.monotonic() >= self.deadline or len(self.buffer) > 4_000_000:
                raise ProtocolError()
            if self.cancel and self.cancel[0].is_set():
                self.send("turn/interrupt", self.cancel[1])
                self.cancel = None
            if not select.select([self.p.stdout], [], [], 0.2)[0]:
                continue
            chunk = os.read(self.p.stdout.fileno(), 65536)
            if not chunk:
                raise ProtocolError()
            self.buffer += chunk
        line, self.buffer = self.buffer.split(b"\n", 1)
        obj = json.loads(line)
        method, params = obj.get("method"), obj.get("params", {})
        if method and "id" in obj:
            reply = dict(id=obj["id"],result=self.approval(method,params))
            self.p.stdin.write((json.dumps(reply)+"\n").encode())
            self.p.stdin.flush()
            return {}  # Provider request IDs can overlap our outgoing request IDs.
        current = self.cancel and all(params.get(k)==v for k,v in self.cancel[1].items())
        if current and self.activity:
            self.activity.codex(method, params)
        if method == "item/started" and current:
            item = params["item"]
            if item.get("type") in ("commandExecution","fileChange"):
                self.items[item["id"]] = item
        if method == "turn/completed":
            self.completed[params["threadId"], params["turn"]["id"]] = params["turn"]
        if method == "item/completed" and params["item"]["type"] == "agentMessage":
            self.messages[params["threadId"], params["turnId"]] = params["item"]["text"]
        return obj

    def call(self, method, **params):
        seq = self.send(method, params)
        while True:
            obj = self.read()
            if obj.get("id") == seq:
                if "error" in obj:
                    raise ProtocolError(method)
                return obj["result"]

    def wait(self, thread, turn, stop):
        self.cancel = (stop, {"threadId": thread, "turnId": turn})
        while (thread, turn) not in self.completed:
            self.read()
        self.cancel = None
        return self.completed[thread, turn], self.messages.get((thread, turn), "")


def environment(root):
    home, work = root / "codex", root / "work"
    if root.is_symlink() or root.parent.is_symlink() or home.is_symlink() or work.is_symlink():
        raise Blocked("El perfil aislado no puede ser un enlace.")
    for directory in (home, work):
        directory.mkdir(mode=0o700, exist_ok=True)
    home, work = home.resolve(), work.resolve()
    if (any(p.is_symlink() for p in home.iterdir())
            or any((home / p).exists() for p in ("config.toml", "hooks.json", "plugins", "AGENTS.md",
                                                 "AGENTS.override.md", "config.d", ".codex"))
            or any(work.iterdir())):
        raise Blocked("Se requiere un entorno de Codex aislado, sin instrucciones ni plugins.")
    path = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    binary = shutil.which("codex", path=path)
    if not binary:
        raise Blocked("Codex CLI no está disponible.")
    return binary, work, dict(HOME=str(home), CODEX_HOME=str(home), PATH=path)


@contextmanager
def connect(root, demo, spec=DEFAULT, repo=None, legacy=False):
    validate_choice(spec)
    if repo is None:
        binary, work, env = environment(root)
        settings = list(SETTINGS)
    else:
        work = Path(repo)
        binary = shutil.which("codex", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
        if demo or not binary or not work.is_absolute() or not work.is_dir():
            raise Blocked("No está disponible el repositorio local o Codex CLI.")
        # Leave auth, MCP servers, plugins, skills and the shell to the signed-in CLI.
        env = os.environ.copy()
        env.pop("CODEX_THREAD_ID", None)
        settings = []
        if legacy:
            # Earlier jobs saved their thread index under the isolated profile.
            # Point just the runtime database at it, without copying login files.
            history = root / "codex"
            if history.is_symlink() or not history.is_dir():
                raise Blocked("El historial anterior de Codex no está disponible.")
            settings.append("sqlite_home=" + json.dumps(str(history.resolve())))
    with fixture_server(spec) if demo else nullcontext() as port:
        args = [binary, "app-server", "--listen", "stdio://"]
        settings.append('model_reasoning_effort=' + json.dumps(spec["effort"]))
        if demo:
            settings.extend(['model_provider="fixture"',
                             'model_providers.fixture={name="Local only",base_url="http://127.0.0.1:'
                             + str(port) + '/v1",wire_api="responses",requires_openai_auth=false,'
                             'request_max_retries=0,stream_max_retries=0}'])
        for entry in settings:
            args.extend(["-c", entry])
        if repo is None:
            for flag in DISABLED:
                args.extend(["--disable", flag])
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                cwd=work, env=env)
        try:
            rpc = RPC(proc)
            init = rpc.call("initialize", clientInfo=dict(name="agent_desk", title="Control", version="1.0"))
            rpc.send("initialized", {}, False)
            if repo is None:
                if init.get("codexHome") != env["CODEX_HOME"]:
                    raise Blocked("Codex no está aislado.")
                mcp = rpc.call("mcpServerStatus/list")
                if mcp["data"] or mcp.get("nextCursor"):
                    raise Blocked("Se detectaron herramientas externas.")
            yield rpc
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                proc.terminate()  # Only our own child, never a PID read from storage.
                proc.wait(timeout=4)
            finally:
                proc.stdout.close()


def list_models(rpc):
    offered = {}
    params = dict(includeHidden=True, limit=100)
    count = 0
    seen = set()
    while True:
        page = rpc.call("model/list", **params)
        count += len(page["data"])
        for m in page["data"]:
            if m["id"] == m["model"]:
                offered[m["model"]] = [e["reasoningEffort"] for e in m["supportedReasoningEfforts"]]
        if not page.get("nextCursor"):
            return intersect("codex", offered), count
        if page["nextCursor"] in seen:
            raise Blocked("No se pudo comprobar el catálogo de Codex.")
        seen.add(page["nextCursor"])
        params["cursor"] = page["nextCursor"]


def catalog(rpc, spec=DEFAULT):
    models, count = list_models(rpc)
    return spec["effort"] in models.get(spec["model"], ()), count


def account_binding(info):
    account = info.get("account") or {}
    if account.get("type") != "chatgpt" or not account.get("email"):
        raise Blocked("Falta verificar la cuenta de ChatGPT con Conectar Codex.command.")
    workspace = (account.get("workspaceName") or "").strip()
    fields = [account["email"].strip().casefold(), workspace, info.get("userId")]
    return dict(fingerprint=sha256(json.dumps(fields).encode()).hexdigest(),
                workspace=bool(workspace), model=MODEL, effort=EFFORT)


def route_identity(info):
    """Pin the actual account even when the official client omits workspaceName."""
    route = info.get("workspaceRouting") or {}
    origin = route.get("backendOrigin")
    if (not info.get("userId") or not route.get("chatgptAccountId") or
            origin not in ("https://chatgpt.com", "https://chatgpt.com/", "https://chatgpt.com/backend-api",
                           "https://chatgpt.com/backend-api/")):
        raise Blocked("No se confirmó la cuenta de destino de Codex.")
    fields = [account_binding(info), route, info["account"].get("planType")]
    return sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def preflight(rpc, expected, probe, spec=DEFAULT, route=None, native=False):
    info = rpc.call("account/read", refreshToken=False)
    actual = account_binding(info)
    if not catalog(rpc,spec)[0]:
        raise Blocked("El catálogo ya no confirma el modelo y el esfuerzo seleccionados.")
    if not native and (not expected or actual != expected or (not probe and not actual["workspace"] and not route)):
        raise Blocked("Verifica la cuenta y autoriza el destino antes de investigar.")
    if (native or route) and route_identity(info) != route:
        raise Blocked("Cambió la cuenta de Codex. No se enviaron datos.")


def read_turn(rpc, chat, expected, personal=False, spec=DEFAULT, summary=False):
    thread = rpc.call("thread/read", threadId=chat)["thread"]
    if thread["id"] != chat or thread["status"]["type"] not in ("idle", "notLoaded"):
        raise ProtocolError()
    if personal and (thread.get("model"), thread.get("reasoningEffort"), thread.get("modelProvider")) != (
            spec["model"], spec["effort"], "openai"):
        raise Blocked("El modelo o esfuerzo guardado no coincide con lo solicitado.")
    turns = rpc.call("thread/turns/list", threadId=chat, limit=1, sortDirection="desc", itemsView="summary" if summary else "full")["data"]
    if not expected or not turns or turns[0]["id"] != expected:
        raise ProtocolError()
    return turns[0]


def terminal(turn):
    return {"completed": "completed", "interrupted": "cancelled", "failed": "failed"}.get(turn["status"], "unknown")


def report(turn):
    return next((i["text"] for i in reversed(turn.get("items", [])) if i["type"] == "agentMessage"), "")


def read_only_reply(turn):
    return bool(report(turn).strip()) and all(
        item["type"] in ("userMessage", "reasoning", "agentMessage") for item in turn["items"])


def safe_session(result, demo, spec=DEFAULT, repo=None, implement=False):
    if (result["model"] != spec["model"] or result["reasoningEffort"] != spec["effort"]
            or result["modelProvider"] != ("fixture" if demo else "openai")
            or result["thread"]["status"]["type"] != "idle"):
        return False
    if not repo:
        return (result["sandbox"] == SANDBOX and result["approvalPolicy"] == "never"
                and not result.get("instructionSources"))
    sandbox = result["sandbox"]
    return (Path(result["cwd"]).resolve() == Path(repo).resolve()
            and result["approvalPolicy"] == "on-request" and result.get("approvalsReviewer") == "user"
            and sandbox["type"] == ("workspaceWrite" if implement else "readOnly")
            and all(Path(p).resolve() == Path(repo).resolve() for p in sandbox.get("writableRoots", [])))


def history_profile(store, job):
    """Bind continuation to the prior account and the thread's original index."""
    repo, route = job.get("repo"), job.get("codex_route")
    if repo and (not store.interactive or store.demo or not route or route != store.codex_route):
        raise Blocked("No se confirmó la cuenta local de Codex.")
    prior = None
    if job.get("chat") and route:
        with store.db() as db:
            prior = db.execute("""SELECT receipt,turn FROM runs JOIN attempts ON runs.attempt=attempts.id
                                  WHERE problem=? AND chat=? AND verified IS NOT NULL
                                  ORDER BY attempts.id DESC LIMIT 1""", (job["problem"],job["chat"])).fetchone()
        if job.get("previous") and (not prior or prior["turn"] != job["previous"]):
            # External reviews have a verified monitor reservation instead of a local receipt.
            if job["action"] == "pr_review" and repo and job.get("external") and not prior:
                return False, "native:"+route
            raise Blocked("Falta comprobar el último turno del chat.")
        if prior and prior["receipt"] not in ((route, "native:"+route) if repo else (route,)):
            raise Blocked("No se verificó la cuenta del turno anterior. Se conserva el historial.")
    legacy = bool(repo and prior and prior["receipt"] == route)
    return legacy, ("native:"+route if repo and not legacy else route)


def check_previous(rpc, job, store, spec):
    external = job["action"] == "pr_review"
    previous = read_turn(rpc, job["chat"], job["previous"], not store.demo, spec, summary=external)
    if external and (not previous.get("completedAt") or terminal(previous) != "completed"):
        raise Blocked("El turno externo aún no tiene un cierre verificado.")
    state = terminal(previous)
    if state == "unknown" or (state != "completed" and not (store.interactive and job["action"] == "resume")):
        raise ProtocolError()


def run(store, job, stop, client=None):
    client = client or connect
    chat = job["chat"]
    repo = job.get("repo")
    probe = job["action"] == "probe"
    implement = job["action"] == "implement"
    started = sent = False
    try:
        spec = validate_choice(job.get("assignment",DEFAULT))
        if spec["provider"] != "codex":
            raise Blocked("Proveedor incorrecto.")
        if job["action"] in ("resume", "plan", "implement") and (not chat or not job.get("previous")):
            raise Blocked("Falta el chat verificado de la investigación.")
        if implement and not repo:
            raise Blocked("Falta el repositorio autorizado.")
        legacy, receipt = history_profile(store, job)
        connection = dict(repo=repo, legacy=legacy) if repo else {}
        if repo:
            prompt = planning.local_prompt(job)
            opts = dict(model=spec["model"], cwd=str(repo), approvalPolicy="on-request", approvalsReviewer="user",
                        sandbox="workspace-write" if implement else "read-only")
            if legacy:
                opts["baseInstructions"] = ("El modo de análisis aislado se aplicó a los turnos anteriores. "
                    "Para este turno, trabaja en el repositorio indicado con las herramientas locales "
                    "disponibles. Sigue las guías del proyecto y los permisos del entorno. Solo consultas "
                    "en servicios externos. Los cambios locales requieren el turno de implementación autorizado.")
        else:
            prompt = planning.PROMPT if job["action"] == "plan" else (
                PROBE_PROMPT if probe else workflow(job["data"], store.demo))
            instructions = PROBE_PROMPT if probe else RULES
            opts = dict(model=spec["model"], approvalPolicy="never", sandbox="read-only",
                        baseInstructions=instructions, developerInstructions=instructions)
        with client(store.root, store.demo, spec, **connection) as rpc:
            if not store.demo:
                expected = None if repo else job["binding"] if probe else store.verified_binding()
                preflight(rpc, expected, probe, spec, job.get("codex_route"), native=bool(repo))
            if chat:
                check_previous(rpc, job, store, spec)
                result = rpc.call("thread/resume", threadId=chat, excludeTurns=True, **opts)
                if result["thread"]["id"] != chat:
                    raise ProtocolError()
            else:
                started = True
                result = rpc.call("thread/start", ephemeral=False, **opts)
                chat = result["thread"]["id"]
                if not valid_uuid(chat):
                    raise ProtocolError()
                store.update(job, "starting", chat=chat)
            if not safe_session(result, store.demo, spec, repo, implement):
                raise Blocked("No se pudo verificar el entorno, el modelo o la inactividad del chat.")
            if job["chat"]:
                check_previous(rpc, job, store, spec)
            else:
                name = datetime.now().strftime("%Y-%m-%d %H:%M: ") + ("Prueba sintética" if probe else "Guardia · " + job["problem"][:8])
                rpc.call("thread/name/set", threadId=chat, name=name)
            if stop.is_set() or not store.still_current(job):
                raise Blocked("La observación cambió durante el inicio.")
            sent = True
            active = rpc.call("turn/start", threadId=chat, model=spec["model"], effort=spec["effort"],
                              approvalPolicy=opts["approvalPolicy"], sandboxPolicy=result["sandbox"],
                              input=[dict(type="text", text=prompt)])
            tid = active["turn"]["id"]
            if not tid or tid == job.get("previous"):
                raise ProtocolError()
            store.update(job, "running", turn=tid)
            denied = []
            if repo:
                def ask(tool, details, partial, supported):
                    allowed = supported and store.permissions.ask(store,job,chat,stop,tool,details,partial)
                    if not allowed and tool not in denied:
                        denied.append(tool)
                    return allowed
                rpc.ask, rpc.editing = ask, implement
                rpc.activity = job.get("activity")
                if rpc.activity:
                    rpc.activity.desktop = not legacy
                # A real investigation or implementation can outlive the startup timeout.
                rpc.deadline = float("inf")
            finished, text = rpc.wait(chat, tid, stop)
            if terminal(finished) == "unknown":
                raise ProtocolError()
        # Confirm durable history in another process. An event alone is not proof of persistence.
        with client(store.root, store.demo, spec, **connection) as reader:
            persisted = read_turn(reader, chat, tid, not store.demo, spec)
            if terminal(finished) != terminal(persisted):
                raise ProtocolError()
        state, note = terminal(persisted), report(persisted) or text
        if (job.get("workflow") or repo) and state == "completed":
            note = report(persisted)
            if not note.strip():
                state, note = "blocked", "No se verificó el resultado del turno."
            elif not repo and not read_only_reply(persisted):
                state, note = "blocked", "No se verificó una respuesta de solo lectura."
        if denied and terminal(persisted)=="completed":
            return store.update(job,"blocked",verified=True,receipt=receipt,
                                denied_tools=denied,partial_answer=report(persisted),
                                note="Faltaron permisos o respuestas durante el turno. Revisa el resultado parcial.")
        if probe:
            note = "No se confirmó la respuesta sintética."
            if state == "completed":
                if read_only_reply(persisted) and report(persisted).strip() == "LECTURA_OK":
                    note = "LECTURA_OK"
                else:
                    state = "failed"
        return store.update(job, state, note=note, verified=True, receipt=receipt)
    except Blocked as exc:
        store.update(job, "unknown" if sent or (started and not chat) else "blocked", note=str(exc))
    except Exception:
        state = "unknown" if started or chat else "failed"
        if job["action"] == "pr_review" and job["chat"] and not sent:
            state = "blocked"
        store.update(job, state, note="Codex no confirmó la sesión o el turno. No se repetirá automáticamente.")


def verify(store, job, client=connect):
    spec = job.get("assignment",DEFAULT)
    try:
        connection = {}
        if job.get("repo"):
            legacy, _ = history_profile(store,job)
            repo = job["repo"] if Path(job["repo"]).is_dir() else store.repo
            connection = dict(repo=repo,legacy=legacy)
        with client(store.root, store.demo, spec, **connection) as rpc:
            if connection and route_identity(rpc.call("account/read",refreshToken=False)) != job["codex_route"]:
                raise ProtocolError()
            turn = read_turn(rpc, job["chat"], job["turn"], not store.demo, spec)
        expected = "completed" if job["state"] == "blocked" else job["state"]
        if terminal(turn) == "unknown" or (expected != "unknown" and terminal(turn) != expected):
            raise ProtocolError()
    except Exception:
        raise Blocked("No se pudo verificar ese ID y turno. Se conserva el registro local.") from None
    return turn


def inspect(store, job, client=connect):
    turn = verify(store, job, client)
    if job["state"] == "blocked":
        return  # A readback cannot clear a refused permission.
    if not job.get("repo") and job["action"] == "plan" and terminal(turn) == "completed" and not read_only_reply(turn):
        raise Blocked("No se confirmó una respuesta de planificación de solo lectura.")
    receipt = history_profile(store,job)[1] if job.get("repo") else None
    store.update(job, terminal(turn), note=report(turn) or job["note"], verified=True, receipt=receipt)
