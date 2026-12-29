"""One Claude Code process per turn. Work uses the native login or an explicit API workspace."""
from contextlib import contextmanager, nullcontext
from datetime import datetime
import fcntl
import hashlib
import inspection
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import planning
from pathlib import Path
import pwd
import queue
import re
import secrets
import subprocess
import sys
import threading
import time
import uuid

from codex_local import Blocked, DEMO_ANSWER, RULES, workflow
from providers import SUPPORTED, claude_catalog, validate_choice
from snapshots import matches, valid_uuid

BINARY = Path.home() / ".local/bin/claude"
TIMEOUT = 90
FIXTURE = "Respuesta de prueba de Claude. " + DEMO_ANSWER

# Tool names only, never arguments from an agent, ticket, or permission prompt.
LOOKUPS = {
    "bigquery": "get_bq_dataset_info get_bq_table_info list_bq_datasets list_bq_tables",
    "composer": "dag_link dag_runs failed_tasks_with_logs list_dags list_environments task_instances task_log",
    "gcloud_logs": "gke_pod_logs query_logs query_logs_url recent_errors",
    "pagerduty": "browse_activity browse_change_events browse_incidents browse_services browse_schedules",
    "github": "get_file_contents get_issue get_pull_request get_pull_request_files issue_read pull_request_read "
              "list_commits list_issues list_pull_requests search_code search_issues search_pull_requests",
    "claude_ai_Linear": "RetrieveEntities QueryIssueActivity SearchEntities DescribeEntityTypes",
    "claude_ai_Slack": "slack_search_public_and_private slack_search_public slack_read_thread "
                       "slack_read_channel slack_search_channels slack_search_users slack_read_user_profile",
}
LOOKUPS["composer_staging"] = LOOKUPS["composer"]
READ_TOOLS = [f"mcp__{server}__{tool}" for server, tools in LOOKUPS.items() for tool in tools.split()]


# Only configure exact MCP tools whose connector independently enforces read-only SQL.
# Never add arbitrary SQL executors to --allowedTools.
TRUSTED_SQL = frozenset()


def automatic_read(tool, arguments, repo, github):
    if tool in TRUSTED_SQL:
        sql = arguments.get("sql")
        if not isinstance(sql, str) or not arguments.keys() <= {"sql", "limit", "dry_run"}:
            return False
        # Reject batches and obvious effects here. The connector is the authority.
        sql = sql.rstrip().removesuffix(";")
        return bool(re.match(r"\s*(?:select|with)\b", sql, re.I) and ";" not in sql
                    and not re.search(r"\b(?:insert|update|delete|merge|create|alter|drop|grant|revoke|"
                                      r"truncate|call|execute|copy|export|into|load|set|lock)\b", sql, re.I))
    return tool in READ_TOOLS or inspection.allows(tool, arguments, repo, github)


def investigation_flags():
    # Plan mode rejects MCP calls missing readOnlyHint even with explicit grants.
    eligible = READ_TOOLS + sorted(TRUSTED_SQL) + ["mcp__bigquery__execute_bq_sql", "mcp__bigquery__execute_bq_sql_staging"]
    # The profile may also grant send, clear or other writes. Veto those before use.
    other_mcp = "^mcp__(?!(?:" + "|".join(re.escape(name.removeprefix("mcp__")) for name in eligible) + ")$)"
    hook = {"matcher":other_mcp, "hooks":[{"type":"command",
            "command":"echo 'Solo se permiten consultas en esta etapa.' >&2; exit 2"}]}
    return ["--tools", "Read,Glob,Grep,Bash,ToolSearch", "--allowedTools", ",".join(READ_TOOLS),
            "--settings", json.dumps({"hooks":{"PreToolUse":[hook]}})]


def models(fetch):
    offered = {}
    seen = set()
    path = "/v1/models?limit=100"
    while True:
        page = fetch("GET", path)
        if not isinstance(page.get("data"), list):
            raise Blocked("No se pudo leer el catálogo de Claude.")
        for item in page["data"]:
            model = item.get("id")
            if not isinstance(model, str) or item.get("lifecycle", "active") not in ("active", "deprecated"):
                continue
            if "line" in item and (item["line"] not in ("opus", "sonnet")
                                   or not model.startswith("claude-" + item["line"] + "-")):
                continue
            capabilities = item.get("capabilities") or {}
            levels = capabilities.get("effort") or {}
            adaptive = (capabilities.get("thinking") or {}).get("types", {}).get("adaptive", {})
            if levels.get("supported") is True and adaptive.get("supported", True) is True:
                offered[model] = [k for k,v in levels.items() if isinstance(v,dict) and v.get("supported") is True]
        if page.get("has_more") is False:
            return claude_catalog(offered)
        cursor = page.get("last_id")
        if (page.get("has_more") is not True or not matches(r"[A-Za-z0-9_.-]{1,128}", cursor)
                or cursor in seen or len(seen) >= 20):
            raise Blocked("Paginación inválida del catálogo de Claude.")
        seen.add(cursor)
        path = "/v1/models?limit=100&after_id=" + cursor


class Workspace:
    """Opt-in, foreground only. The operator must verify the existing key's workspace in Console."""
    def __init__(self, workspace):
        if not (matches(r"wrkspc_[A-Za-z0-9]{6,80}", workspace) and sys.stdin.isatty() and sys.stdout.isatty()
                and os.environ.get("ANTHROPIC_API_KEY")):
            raise Blocked("Claude requiere Terminal, un espacio aprobado y una credencial de API dedicada.")
        print("Confirma en Claude Console que la clave de este proceso pertenece solo al espacio aprobado.")
        print("Solo si verificaste su alcance y la autorización de datos, escribe AUTORIZO seguido del ID del espacio.")
        if input().strip() != "AUTORIZO " + workspace:
            raise Blocked("Claude sigue bloqueado.")
        self.identity = hashlib.sha256(workspace.encode()).hexdigest()

    def _fetch(self, method, path, body=None):
        conn = HTTPSConnection("api.anthropic.com", timeout=35)
        try:
            conn.request(method, path, json.dumps(body).encode() if body else None,
                         {"anthropic-version":"2023-06-01","content-type":"application/json",
                          "x-api-key":os.environ["ANTHROPIC_API_KEY"]})
            response = conn.getresponse()
            if response.status != 200:
                raise Blocked("Anthropic no confirmó el acceso. Sin sustitución de modelo.")
            return json.loads(response.read(1000000))
        finally:
            conn.close()

    def catalog(self):
        return models(self._fetch)

    def answer(self, spec, prompt, previous):
        # Rebuild the body. No CLI headers, local paths, transcript, raw case or tools are forwarded.
        messages = []
        if previous:
            messages.extend([dict(role="user",content="Evaluación previa de la misma señal."),
                             dict(role="assistant",content=previous)])
        messages.append(dict(role="user",content=prompt))
        result = self._fetch("POST", "/v1/messages", dict(model=spec["model"], max_tokens=1800,
                             system=RULES, messages=messages, output_config={"effort":spec["effort"]},
                             thinking={"type":"adaptive"}))
        if (result.get("model") != spec["model"] or result.get("stop_reason") != "end_turn"
                or any(i["type"] not in ("text","thinking","redacted_thinking") for i in result["content"])):
            raise Blocked("Anthropic no confirmó el modelo o el resultado.")
        return "\n".join(i["text"] for i in result["content"] if i["type"] == "text")


def ensure_local_cli(project=False):
    managed = Path("/Library/Application Support/ClaudeCode")
    if not BINARY.is_file():
        raise Blocked("Claude Code no está instalado en la ruta local.")
    if not project and any((managed / p).exists() for p in ("managed-settings.json","managed-settings.d","managed-mcp.json")):
        raise Blocked("Hace falta revisar las políticas administradas de Claude.")


def cli_environment():
    # Never inherit API keys, gateways, SDK auth overrides or editor integration variables.
    return dict(HOME=str(Path.home()), PATH="/usr/bin:/bin", CLAUDE_CODE_SAFE_MODE="1",
                CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1",
                ANTHROPIC_MAX_RETRIES="0")


class ClaudeCode:
    """The CLI authenticates the selected turn. No account or organization lookup."""
    identity = "cli-local"

    @staticmethod
    def catalog():
        # Installation does not prove access. Check the actual model in the result.
        return SUPPORTED["claude"]


def refusal(events, stderr):
    """Map explicit CLI refusals to safe messages. Never persist raw provider errors."""
    if any(e.get("type") == "result" and e.get("is_error") is False for e in events):
        return None
    reasons = [stderr.decode(errors="replace")[:4096]]
    for e in events:
        if e.get("type") == "result" and e.get("is_error"):
            reasons.append(str(e.get("result", "")))
        if e.get("type") == "assistant" and e.get("error"):
            reasons.append(str(e["error"]))
    error = " ".join(reasons).lower()
    if any(s in error for s in ("not logged in","authentication_failed","authentication_error",
                                "invalid api key","please run /login","oauth token has expired")):
        return "Claude Code rechazó el inicio de sesión. Abre Claude Code en el Mac y usa /login."
    if any(s in error for s in ("model_not_found","model not found","issue with the selected model",
                                "do not have access to the model","invalid model","unsupported model")):
        return "Claude Code no admite ese modelo en tu cuenta. Selecciona otro modelo."
    if any(s in error for s in ("rate_limit","rate limit","usage limit","hit your limit")):
        return "Claude Code alcanzó el límite de uso de tu cuenta."
    if "unknown option" in error or "invalid option" in error:
        return "La versión de Claude Code instalada no acepta las opciones del panel."


class Turn(BaseHTTPRequestHandler):
    """Single-use Messages transport. Nothing supplied to this endpoint becomes provider input."""
    def log_message(self, *args):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(3)

    def do_POST(self):
        s = self.server
        if (self.path.split("?")[0] != "/v1/messages" or s.used or
                self.headers.get("x-api-key") != s.secret or self.headers.get("Origin")):
            return self.send_error(403)
        s.used = True
        try:
            length = int(self.headers["Content-Length"])
            if not 0 < length < 1000000:
                return self.send_error(400)
            data = json.loads(self.rfile.read(length))
            if (data.get("model") != s.spec["model"] or data.get("output_config",{}).get("effort") != s.spec["effort"]
                    or data.get("tools") or not s.current()):
                return self.send_error(409)
            s.text = s.answer()
            if not s.text:
                return self.send_error(409)
        except Exception:
            return self.send_error(409)
        msg = dict(id="msg_"+uuid.uuid4().hex, type="message", role="assistant", model=s.spec["model"],
                   content=[],stop_reason=None,stop_sequence=None,usage=dict(input_tokens=0,output_tokens=0))
        events = [
            ("message_start",dict(message=msg)),
            ("content_block_start",dict(index=0,content_block=dict(type="text",text=""))),
            ("content_block_delta",dict(index=0,delta=dict(type="text_delta",text=s.text))),
            ("content_block_stop",dict(index=0)),
            ("message_delta",dict(delta=dict(stop_reason="end_turn",stop_sequence=None),usage=dict(output_tokens=1))),
            ("message_stop",{})]
        self.send_response(200)
        self.send_header("Content-Type","text/event-stream")
        self.end_headers()
        for name,obj in events:
            self.wfile.write(("event: "+name+"\ndata: "+json.dumps(dict(type=name,**obj))+"\n\n").encode())


@contextmanager
def isolated(root, chat, project=False):
    ensure_local_cli(project)
    if not valid_uuid(chat):
        raise Blocked("El ID de Claude no es válido.")
    directory = root/"claude"/chat
    work = directory/"work"
    if any(p.is_symlink() for p in (root,root/"claude",directory,work,directory/"profile",directory/"lock")):
        raise Blocked("Se requiere un perfil aislado de Claude.")
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    work.mkdir(mode=0o700,exist_ok=True)
    if any(work.iterdir()):
        raise Blocked("El directorio de trabajo debe estar vacío.")
    with (directory/"lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield directory


def transcript(directory, chat, native=False, repo=None):
    if not valid_uuid(chat):
        raise Blocked("El ID de Claude no es válido.")
    if native:
        # A chat created before project access keeps its original transcript on resume.
        profile = Path.home()/".claude"
        paths = []
        for cwd in ([Path(repo), directory/"work"] if repo else [directory/"work"]):
            project = re.sub(r"[^a-zA-Z0-9]", "-", str(cwd.resolve()))
            if len(project) > 200:
                project = project[:200]+"*"
            paths.extend((profile/"projects").glob(project+"/"+chat+".jsonl"))
    else:
        profile = directory/"profile"
        paths = list((profile/"projects").glob("*/"+chat+".jsonl"))
    if (len(paths) != 1 or not paths[0].is_file() or paths[0].is_symlink()
            or paths[0].parent.is_symlink() or profile.is_symlink() or profile.resolve() not in paths[0].resolve().parents):
        raise Blocked("Claude no confirmó el ID.")
    return paths[0]


def tool_names(names):
    return list(dict.fromkeys(name for name in names if matches(r"[\w.:-]{1,256}", name)))


def _collect_denials(event, calls, denied):
    blocks = event["message"].get("content", [])
    if event["type"] == "user" and (isinstance(blocks, str) or any(b.get("type") == "text" for b in blocks)):
        calls.clear()
        denied.clear()
    for block in blocks if isinstance(blocks, list) else []:
        if block.get("type") == "tool_use" and block.get("id"):
            calls[block["id"]] = block.get("name")
        elif (block.get("type") == "tool_result" and block.get("is_error")
              and str(block.get("content")).startswith("Permission for this tool use was denied")):
            denied.append(calls.get(block.get("tool_use_id")))


def readback(directory, chat, turn, spec, receipt=None, native=False, repo=None, recover=None, resume=False):
    path = transcript(directory,chat,native,repo)
    # Keep only the final message and tool names. Never save arguments or tool outputs.
    digest, last = hashlib.sha256(), None
    calls, denied = {}, []
    owner = None
    matched = False
    bookkeeping_only = True
    with path.open("rb") as lines:
        for line in lines:
            digest.update(line)
            if not line.strip():
                continue
            obj = json.loads(line)
            # The CLI may append accounting records after a completed print turn.
            # Accept only a known suffix for this session after the exact saved bytes.
            if matched and (obj.get("sessionId") != chat or "message" in obj or
                            obj.get("type") not in ("tools-used","api-request-route","permission-mode","cost-state")):
                bookkeeping_only = False
            if obj.get("type") == "session-owner":
                current = (obj.get("accountUuid"), obj.get("organizationUuid"))
                if matched and (obj.get("sessionId") != chat or current != owner):
                    raise Blocked("Cambió la cuenta del chat.")
                owner = current
            if obj.get("type") in ("assistant","user"):
                if matched and (obj.get("sessionId") != chat or obj.get("isSidechain")):
                    raise Blocked("El historial contiene otra sesión.")
                last = obj
                if recover and not matched and obj.get("sessionId") == chat:
                    _collect_denials(obj, calls, denied)
            # The user may have continued a blocked investigation in the native CLI.
            # Match the original bytes before reading any later activity.
            if native and receipt and not matched and digest.hexdigest() == receipt:
                matched = True
                if (not last or last.get("sessionId") != chat or last.get("uuid") != turn
                        or last["type"] != "assistant" or last["message"].get("model") != spec["model"]):
                    raise Blocked("No coincide el turno guardado.")
                if recover:
                    blocks = last["message"].get("content", [])
                    answer = "\n".join(b["text"] for b in blocks if b.get("type") == "text")
                    if answer.strip():
                        recover(tool_names(denied), answer)
                    return receipt
    checksum = digest.hexdigest()
    if matched and bookkeeping_only:
        return receipt
    if matched and resume and checksum != receipt:
        if (not owner or not owner[0] or last["type"] != "assistant" or last.get("uuid") == turn
                or not valid_uuid(last.get("uuid")) or last["message"].get("stop_reason") != "end_turn"):
            raise Blocked("El chat cambió y no se pudo confirmar que haya terminado.")
        return checksum
    if (not turn or not last or last.get("sessionId") != chat
            or last.get("uuid") != turn or last["type"] != "assistant"
            or last["message"].get("model") != spec["model"] or (receipt and receipt != checksum)):
        raise Blocked("No coincide el último turno de Claude.")
    return checksum


def require_closed_chat(chat, directory, env):
    """An interactive CLI can hold the same ID even when it is waiting for input."""
    try:
        result = subprocess.run([str(BINARY), "agents", "--json"], cwd=directory, env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=True)
        sessions = json.loads(result.stdout)
        if not isinstance(sessions, list) or not all(isinstance(item, dict) for item in sessions):
            raise ValueError()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise Blocked("No se pudo comprobar si Claude ya está usando el chat.") from exc
    if any(item.get("sessionId") == chat for item in sessions):
        raise Blocked("El chat está abierto en Claude Code. Cuando termine, ciérralo antes de continuar aquí.")


def previous_turn(store, job):
    with store.db() as db:
        return db.execute("""SELECT runs.receipt,attempts.note,attempts.state FROM runs JOIN attempts ON runs.attempt=attempts.id
                             WHERE problem=? AND chat=? AND turn=? AND verified IS NOT NULL""",
                          (job["problem"],job["chat"],job.get("previous") or job.get("turn"))).fetchone()


def workspace(store):
    if store.demo:
        return "demo"
    if not store.claude:
        raise Blocked("No hay un espacio autorizado.")
    return store.claude.identity


def verify(store, job, *, recover=False):
    try:
        repo = job.get("repo")
        with isolated(store.root,job["chat"],bool(repo)) as directory:
            row = previous_turn(store,job)
            if not row or not row["receipt"]:
                raise Blocked()
            identity, checksum = row["receipt"].split(":")
            # Older launchers kept the receipt but dropped the answer on denial.
            def save_partial(names, answer):
                store.backfill_partial(job["id"], job["chat"], job["turn"], row["receipt"], names, answer)
            legacy = (recover and identity == ClaudeCode.identity and job.get("state") == "blocked"
                      and "partial_answer" not in job)
            readback(directory,job["chat"],job["turn"],job["assignment"],checksum,identity.startswith("cli-"),
                     repo, recover=save_partial if legacy else None)
            return legacy
    except Exception:
        raise Blocked("No se pudo confirmar el hilo de Claude. No se envió un mensaje.") from None

def inspect(store, job):
    if verify(store,job,recover=True):
        return  # Verified the historical turn only. Leave its original timestamp intact.
    store.update(job,job["state"],note=job["note"],verified=True)


def command(directory, spec, chat, resume, service):
    env = cli_environment()
    flags = ["--restricted","--no-chrome","--disable-slash-commands","--prompt-suggestions","false"]
    if service is not None:
        env.update(HOME=str(directory),CLAUDE_CONFIG_DIR=str(directory/"profile"),
                   ANTHROPIC_BASE_URL=f"http://127.0.0.1:{service.server_port}", ANTHROPIC_API_KEY=service.secret)
        flags = ["--bare"]
    else:
        # Native Claude Code uses USER to find its macOS login, even in safe mode.
        env["USER"] = pwd.getpwuid(os.getuid()).pw_name
    args = [str(BINARY),*flags,"--safe-mode","--print","--tools","","--strict-mcp-config",
            "--mcp-config",'{"mcpServers":{}}',"--permission-mode","dontAsk","--permission-prompts","none",
            "--setting-sources","","--model",spec["model"],"--effort",spec["effort"],
            "--output-format","stream-json","--verbose","--max-turns","1","--system-prompt",RULES,
            "--resume" if resume else "--session-id",chat]
    if not resume:
        args += ["--name",datetime.now().strftime("%Y-%m-%d %H:%M: Guardia")]
    return args, env


def project_command(directory, repo, spec, chat, resume, implement, evidence_only=False):
    # Use the local CLI's profile, settings, skills, MCP servers and permission rules.
    # --print otherwise auto-starts project .mcp.json, even from an untrusted PR.
    mode = "acceptEdits" if implement else "default"
    args = [str(BINARY), "--print", "--output-format","stream-json", "--verbose",
            "--setting-sources","user",
            "--model",spec["model"], "--effort",spec["effort"], "--permission-mode",mode,
            "--input-format","stream-json","--include-partial-messages","--permission-prompts","host",
            "--permission-prompt-tool","stdio","--prompt-suggestions","false",
            "--system-prompt-snapshot","off"]
    if evidence_only:
        args.extend(["--safe-mode", "--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                     "--disable-slash-commands", "--max-turns", "1"])
    elif not implement:
        args.extend(investigation_flags())
    if resume:
        args += ["--resume",str(transcript(directory,chat,True,repo))]
    else:
        args += ["--session-id",chat, "--name",datetime.now().strftime("%Y-%m-%d %H:%M: Guardia")]
    return args, project_environment()


def project_environment():
    # Let Claude authenticate itself. Do not inherit a server API key or endpoint override.
    env = {key:os.environ[key] for key in ("HOME","LANG","TMPDIR","SSH_AUTH_SOCK") if key in os.environ}
    env["USER"] = pwd.getpwuid(os.getuid()).pw_name
    env["PATH"] = os.pathsep.join([os.environ.get("PATH",os.defpath), str(BINARY.parent),
                                   "/opt/homebrew/bin","/usr/local/bin"])
    env["DISABLE_AUTOUPDATER"] = "1"
    return env


def stream_turn(proc, prompt, chat, stop, ask, activity=None):
    """Keep stdin open to answer Claude Code's can_use_tool requests on the same turn."""
    lines = queue.Queue()
    errors = bytearray()

    def drain():
        try:
            for line in proc.stdout:
                lines.put(line)
        finally:
            lines.put(None)

    def stderr():
        for line in proc.stderr:
            errors.extend(line[:max(0,4096-len(errors))])

    def send(obj):
        proc.stdin.write((json.dumps(obj)+"\n").encode())
        proc.stdin.flush()

    readers = [threading.Thread(target=fn,daemon=True) for fn in (drain,stderr)]
    for thread in readers:
        thread.start()
    events, answered, latest = [], set(), ""
    try:
        send(dict(type="user",session_id=chat,parent_tool_use_id=None,
                  message=dict(role="user",content=prompt)))
        while not stop.is_set():
            try:
                line = lines.get(timeout=.2)
            except queue.Empty:
                continue
            if line is None:
                break
            event = json.loads(line)
            kind = event.get("type")
            if activity:
                activity.claude(event, chat)
            if kind == "control_request":
                request = event["request"]
                key = event["request_id"]
                tool, args = request.get("tool_name"), request.get("input")
                valid = (request.get("subtype")=="can_use_tool" and key not in answered
                         and isinstance(tool,str) and tool not in ("AskUserQuestion","ExitPlanMode")
                         and isinstance(args,dict) and event.get("session_id",chat)==chat
                         and any(e.get("subtype")=="init" and e.get("session_id")==chat for e in events))
                answered.add(key)
                allow = valid and ask(tool,args,latest)
                reply = (dict(behavior="allow",updatedInput=args) if allow else
                         dict(behavior="deny",message="No se concedió permiso para esta operación."))
                if not stop.is_set():
                    send(dict(type="control_response",response=dict(subtype="success",request_id=key,response=reply)))
            elif kind in ("system","assistant","result"):
                events.append(event)
                if kind=="assistant" and not event.get("parent_tool_use_id"):
                    for part in event.get("message",{}).get("content",[]):
                        if part.get("type")=="text":
                            latest = part["text"]
                if kind=="result":
                    proc.stdin.close()
        if not stop.is_set():
            proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        for thread in readers:
            thread.join(timeout=1)
    return events,bytes(errors)


def run(store, job, stop):
    started = False
    checking_history = False
    try:
        spec = validate_choice(job["assignment"], store.catalog)
        if spec["provider"] != "claude":
            raise Blocked("Proveedor incorrecto.")
        if not store.demo:
            if not store.claude:
                raise Blocked("Falta autorizar Claude.")
            validate_choice(spec, {"claude":store.claude.catalog()})
        is_plan, implement = job["action"] == "plan", job["action"] == "implement"
        evidence_only = job.get("evidence_only", False)
        if (is_plan or implement) and (not job["chat"] or not job.get("previous")):
            raise Blocked("Falta el chat verificado de la investigación.")
        chat = job["chat"] or str(uuid.uuid4())
        native = isinstance(store.claude, ClaudeCode) and not store.demo
        repo = Path(job["repo"]) if native and store.interactive and job.get("repo") else None
        if repo and (not repo.is_absolute() or not repo.is_dir() or repo.is_symlink()):
            raise Blocked("El repositorio local no está disponible.")
        if implement and (not repo or not isinstance(job.get("plan"),dict)):
            raise Blocked("Falta el repositorio o el plan autorizado para Claude Code.")
        transport = nullcontext() if native else HTTPServer(("127.0.0.1",0),Turn)
        with isolated(store.root,chat,bool(repo)) as directory, transport as service:
            previous = None
            if repo:
                args, env = project_command(directory,repo,spec,chat,bool(job["chat"]),implement,evidence_only)
                if job["chat"]:
                    require_closed_chat(chat, directory, env)
            if job["chat"]:
                checking_history = True
                prior = previous_turn(store,job)
                if not prior or not prior["receipt"]:
                    raise Blocked("No se puede acreditar el turno anterior.")
                identity, checksum = prior["receipt"].split(":")
                if identity != workspace(store):
                    raise Blocked("Cambió el espacio de Claude.")
                handoff = bool(repo and job["action"] == "resume" and prior["state"] == "blocked")
                readback(directory,chat,job["previous"],spec,checksum,native,repo,resume=handoff)
                checking_history = False
                previous = prior["note"]
            if repo:
                prompt = planning.local_prompt(job)
                if not implement and not evidence_only:
                    prompt = ("Tu directorio inicial es la raíz del repositorio. Para consultar, prefiere "
                              "Read, Glob, Grep y los MCP de lectura. Usa comandos simples con rutas "
                              "relativas. Evita programas auxiliares o variables para leer archivos. "
                              "En este turno nuevo, verifica "
                              "la evidencia pendiente de turnos anteriores con las herramientas disponibles. "
                              "Si una operación es denegada en este turno, no la repitas ni busques otra vía. "
                              "Entrega también los hallazgos parciales.\n" + prompt)
            else:
                prompt = planning.PROMPT if is_plan else workflow(job["data"],store.demo)
            def current():
                return not stop.is_set() and store.still_current(job)
            if service:
                service.secret = secrets.token_urlsafe(32)
                service.spec, service.text, service.used = spec, None, False
                service.current = current
                fixture = planning.DEMO_PLAN if is_plan else FIXTURE
                service.answer = lambda: fixture if store.demo else store.claude.answer(spec,prompt,previous)
            if not repo:
                args, env = command(directory,spec,chat,bool(job["chat"]),service)
            if not current():
                raise Blocked("La observación cambió.")
            if not job["chat"]:
                store.update(job,"starting",chat=chat)
            if service:
                worker = threading.Thread(target=service.serve_forever,args=(.05,),daemon=True)
                worker.start()
            try:
                with subprocess.Popen(args,cwd=repo or directory/"work",env=env,stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE,stderr=subprocess.PIPE) as proc:
                    started = True
                    store.update(job,"running")
                    if repo:
                        def ask(tool, args, partial):
                            if evidence_only or not current():
                                return False
                            if automatic_read(tool, args, repo, job["data"]["scope"].get("repo")):
                                if job.get("activity"):
                                    job["activity"].add("Lectura automática", tool)
                                return current()
                            return store.permissions.ask(store,job,chat,stop,tool,args,partial)
                        events,err = stream_turn(proc,prompt,chat,stop,ask,job.get("activity"))
                        if stop.is_set():
                            store.update(job,"cancelled",note="Se detuvo el proceso local de Claude.")
                            return
                    else:
                        deadline = time.monotonic() + TIMEOUT
                        payload = prompt.encode() if native or store.demo or is_plan else b"Evaluar la senal autorizada de este turno."
                        while True:
                            try:
                                out,err = proc.communicate(payload, timeout=.2)
                                break
                            except subprocess.TimeoutExpired:
                                payload = None
                                if stop.is_set() or (time.monotonic() >= deadline):
                                    proc.terminate()  # Only the exact child owned by this turn.
                                    proc.communicate(timeout=5)
                                    if stop.is_set():
                                        store.update(job,"cancelled",note="Se detuvo el proceso local de Claude.")
                                        return
                                    raise TimeoutError()
                        events = [json.loads(line) for line in out.splitlines() if line.strip()]
            finally:
                if service:
                    service.shutdown()
                    worker.join()
            if native and (proc.returncode or (events and events[-1].get("is_error"))):
                message = refusal(events, err)
                if message:
                    store.update(job, "blocked", note=message)
                    return
            init = next((e for e in events if e.get("type")=="system" and e.get("subtype")=="init"), {})
            assistant = next((e for e in reversed(events) if e.get("type")=="assistant"
                              and not e.get("parent_tool_use_id")), {})
            result = next((e for e in reversed(events) if e.get("type")=="result"), {})
            answer = result.get("result") if native else service.text
            if (not repo or evidence_only) and (init.get("tools") != [] or init.get("mcp_servers") != []
                             or any(p.get("path") != "builtin" for p in init.get("plugins",[]))):
                raise Blocked("Claude no confirmó el aislamiento del turno.")
            if (proc.returncode or not isinstance(answer,str) or not answer.strip()
                    or init.get("model") != spec["model"]
                    or any(item.get("session_id") != chat for item in (init,assistant,result))
                    or assistant.get("message",{}).get("model") != spec["model"]
                    or result.get("type") != "result" or result.get("is_error") is not False
                    or result.get("result") != answer or (not repo and result.get("permission_denials"))):
                raise Blocked("Claude no confirmó la configuración o el resultado.")
            if native and (not repo or evidence_only) and any(x.get("type") not in ("thinking","redacted_thinking","text")
                              for e in events if e.get("type")=="assistant"
                              for x in e["message"]["content"]):
                raise Blocked("No se confirmó un turno de solo lectura en Claude Code.")
            turn = assistant["uuid"]
            if turn == job.get("previous"):
                raise Blocked("Se esperaba un turno nuevo.")
            receipt = workspace(store) + ":" + readback(directory,chat,turn,spec,native=native,repo=repo)
            if repo and result.get("permission_denials"):
                tools = [d.get("tool_name") for d in result["permission_denials"] if isinstance(d, dict)]
                return store.update(job,"blocked",turn=turn,verified=True,receipt=receipt,
                                    denied_tools=tool_names(tools),partial_answer=answer,
                                    note="Claude Code denegó permisos de herramientas. Revisa el chat antes de continuar.")
            return store.update(job,"completed",turn=turn,note=answer,verified=True,receipt=receipt)
    except Blocked as exc:
        store.update(job, "unknown" if started or checking_history else "blocked", note=str(exc))
    except TimeoutError:
        store.update(job, "unknown", note="Claude Code no confirmó el turno a tiempo. Se conserva el ID.")
    except Exception:
        store.update(job,"unknown" if started or checking_history else "blocked",
                     note="Claude no confirmó el turno o el catálogo. No se repetirá automáticamente.")
