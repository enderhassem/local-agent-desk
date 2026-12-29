"""One confirmed comment, bound to a case link, account and exact text."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
from urllib.parse import parse_qs, urlsplit

from codex_local import RPC
from ledger import Conflict
from snapshots import check_link, display_text, matches, require, valid_uuid


def slack_target(url):
    parsed = urlsplit(url)
    _, _, channel, ts = parsed.path.split("/")
    require(matches("C[A-Z0-9]+", channel) and matches("p[0-9]{16}", ts))
    query = parse_qs(parsed.query)
    require(query.get("cid", [channel]) == [channel])
    roots = query.get("thread_ts", [ts[1:11] + "." + ts[11:]])
    require(len(roots) == 1 and matches(r"[0-9]{10}\.[0-9]{6}", roots[0]))
    return channel, roots[0]


def destinations(card):
    result = {}
    scope = card["scope"]
    links = dict(card.get("links", {}))
    if scope["kind"] == "pr":
        links["PR"] = f'https://github.com/{scope["repo"]}/pull/{scope["number"]}'
    for key, service in (("PR","GitHub"), ("Linear","Linear"), ("Slack","Slack")):
        if key not in links:
            continue
        url = links[key]
        try:
            check_link(key, url)
            if service == "Slack":
                slack_target(url)
            if service == "Linear" and scope["kind"] == "issue":
                require(urlsplit(url).path.split("/")[3] == scope["id"])
        except ValueError:
            continue
        result[service] = url
    return result


def binary(name):
    return shutil.which(name, path="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin") or str(Path.home()/".local/bin"/name)


def gh(path, data=None):
    args = [binary("gh"), "api", "--hostname", "github.com", path]
    if data is not None:
        args += ["--method", "POST", "--input", "-"]
    process = subprocess.run(args, input=json.dumps(data).encode() if data is not None else b"",
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=25, check=True)
    return json.loads(process.stdout)


def github(url, review=None):
    _, owner, repo, _, number = urlsplit(url).path.split("/")
    base = f"repos/{owner}/{repo}"
    user = gh("user")
    pr = gh(f"{base}/pulls/{number}")
    require(pr["html_url"].lower() == url.lower())
    if review is not None:
        if pr["state"] != "open":
            raise Conflict("El PR ya no está abierto. No se envió el comentario.")
        if any(pr[key]["sha"] != review[key] for key in ("head", "base")):
            raise Conflict("El PR o su base cambió. Repite el review antes de publicar.")

    def send(text):
        comment = gh(f"{base}/issues/{number}/comments", {"body":text})
        require(comment["user"]["id"] == user["id"] and comment["body"] == text)
        require(type(comment["id"]) is int)
        return f'{url}#issuecomment-{comment["id"]}'

    return "@" + user["login"], user["id"], pr["id"], send


@contextmanager
def mcp(server):
    """Use the normal Codex profile without a model turn, agent, or shared daemon."""
    cwd = str(Path(__file__).resolve().parent)
    args = [binary("codex"), "app-server", "--listen", "stdio://", "--disable", "apps",
            "--disable", "plugins", "--disable", "hooks", "-c", "check_for_update_on_startup=false"]
    env = os.environ.copy()
    env.pop("CODEX_THREAD_ID", None)
    proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL)
    try:
        rpc = RPC(proc)
        rpc.call("initialize", clientInfo={"name":"case_comments","version":"1.0"})
        rpc.send("initialized", {}, False)
        thread = rpc.call("thread/start", cwd=cwd, ephemeral=True, sandbox="read-only")["thread"]["id"]
        providers = rpc.call("mcpServerStatus/list", serverName=server, threadId=thread)["data"]
        provider, = [p for p in providers if p["name"] == server and not p.get("pluginId")]
        require(provider["httpOrigin"] == (None if server == "slack" else "https://mcp.linear.app"))
        tools = provider["tools"]

        def call(tool, **arguments):
            require(tool in tools)
            result = rpc.call("mcpServer/tool/call", threadId=thread, server=server,
                              tool=tool, arguments=arguments)
            require(not result.get("isError"))
            data = result.get("structuredContent") or json.loads(result["content"][0]["text"])
            if isinstance(data,dict) and isinstance(data.get("result"),dict):
                data = data["result"]
            require(isinstance(data,dict) and data.get("ok") is not False and not data.get("error"))
            return data

        yield call, tools
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=4)
        finally:
            proc.stdout.close()


def linear(url, call, tools):
    tool = "save_comment" if "save_comment" in tools else "create_comment"
    require(tool in tools)
    user = call("get_user", query="me")
    key = urlsplit(url).path.split("/")[3]
    issue = call("get_issue", id=key)
    require(issue["identifier"] == key and issue["url"].split("/")[:6] == url.split("/")[:6])
    require(valid_uuid(issue["id"]))

    def send(text):
        comment = call(tool, issueId=issue["id"], body=text)
        require(valid_uuid(comment["id"]))
        return f'{url}#comment-{comment["id"]}'

    return user.get("displayName") or user["name"], user["id"], issue["id"], send


def slack(url, call, tools):
    require("slack_send_message" in tools)
    channel, root = slack_target(url)
    user = call("slack_auth_test")
    host = urlsplit(url).netloc
    require(urlsplit(user["url"]).netloc == host)

    def read(ts, **params):
        result = call("slack_read_message", channel_id=channel, ts=ts, resolve_users=False, **params)
        message = result.get("message", result)
        require(message["ts"] == ts and message.get("thread_ts", ts) == root)
        return message

    read(root)

    def send(text):
        reply = call("slack_send_message", channel_id=channel, thread_ts=root, text=text)
        ts = reply.get("ts") or reply.get("message_ts") or reply.get("message", {}).get("ts")
        if not ts and reply.get("permalink"):
            link = reply["permalink"]
            check_link("Slack", link)
            require(urlsplit(link).netloc == host and slack_target(link)[0] == channel)
            ts = slack_target(link.split("?")[0])[1]
        require(matches(r"[0-9]{10}\.[0-9]{6}", ts) and ts != root)
        require(read(ts, thread_ts=root)["user"] == user["user_id"])
        return f'https://{host}/archives/{channel}/p{ts.replace(".", "")}?thread_ts={root}&cid={channel}'

    return user.get("user") or user["user_id"], user["user_id"], (user["team_id"], channel, root), send


@contextmanager
def connection(service, url, review=None):
    if service == "GitHub":
        yield github(url, review)
    else:
        with mcp(service.lower()) as (call, tools):
            yield (slack if service == "Slack" else linear)(url, call, tools)


def submit(store, body):
    require(store.interactive and not store.demo and not store.read_only and isinstance(body,dict))
    keys = {"id", "revision", "service", "text"}
    attempt = body.get("review_attempt")
    if "review_attempt" in body:
        require(body.get("service") == "GitHub" and type(attempt) is int and 0 < attempt < 2**63)
        keys.add("review_attempt")
    preview = set(body) == keys
    require(preview or (set(body) == keys | {"token", "confirmed"} and body["confirmed"] is True
                        and matches("[a-f0-9]{64}", body["token"])))
    pid, rev, service, text = (body[k] for k in ("id","revision","service","text"))
    require(matches("[a-f0-9]{32}", pid) and type(rev) is int and 0 < rev < 2**63)
    require(service in ("GitHub","Slack","Linear") and display_text(text) and len(text) <= 4000)
    with store.db() as db:
        card = json.loads(store._case(db, pid, rev)["snapshot"])
        url = destinations(card).get(service)
        require(url)
        require(attempt is None or card["scope"]["kind"] == "pr")
    review = store.review_target(pid, attempt) if attempt is not None else None

    # Never hold a transaction across a network call. The claimed row also
    # prevents an automatic repeat after a timeout or a panel restart.
    claimed = False
    try:
        with connection(service, url, review) as (account, identity, destination, send):
            # Revisions, aliases and other cases may point at the same external thread.
            fingerprint = sha256(json.dumps([service, destination, text]).encode()).hexdigest()
            context = [pid, rev, url, account, identity]
            if review is not None:
                context.extend([attempt, review["head"], review["base"]])
            binding = sha256(json.dumps(context).encode()).hexdigest()
            with store.db(True) as db:
                store._case(db, pid, rev)
                db.execute("""CREATE TABLE IF NOT EXISTS comments(
                    fingerprint TEXT PRIMARY KEY, binding TEXT NOT NULL, token TEXT NOT NULL,
                    state TEXT NOT NULL, receipt TEXT)""")
                item = db.execute("SELECT * FROM comments WHERE fingerprint=?", (fingerprint,)).fetchone()
                if item and item["state"] != "draft":
                    raise Conflict("Este comentario ya se envió o está sin confirmar. Revisa el destino.")
                if preview:
                    token = secrets.token_hex(32)
                    db.execute("INSERT OR REPLACE INTO comments VALUES (?,?,?,'draft',NULL)",
                               (fingerprint,binding,token))
                    return dict(service=service, url=url, account=account, text=text, token=token)
                if not item or item["binding"] != binding or not secrets.compare_digest(item["token"], body["token"]):
                    raise Conflict("La cuenta, el comentario o el destino cambió. Revisa la vista previa.")
                db.execute("UPDATE comments SET state='pending' WHERE fingerprint=?", (fingerprint,))
            claimed = True
            receipt = send(text)
            with store.db(True) as db:
                db.execute("UPDATE comments SET state='sent',receipt=? WHERE fingerprint=?", (receipt,fingerprint))
            return dict(sent=True, url=receipt)
    except Conflict:
        raise
    except Exception:
        if claimed:
            raise Conflict("Envío sin confirmar. Verifica el destino antes de hacer nada más.") from None
        raise Conflict(f"No se verificó la cuenta o el destino en {service}. No se envió el comentario.") from None
