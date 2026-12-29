from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import time
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import claude_local
from ledger import Ledger, Conflict
from monitor import publish
from server import serve
from snapshots import ingest, utc
from test_center import CHAT, command, local_server, request, sample
from test_codex import dag_case, finished

CLAUDE = dict(provider="claude", model="claude-opus-4-7", effort="max")
CODEX = dict(provider="codex", model="gpt-6.2-astra", effort="high")


def change(http, card, spec):
    return request(http,dict(id=card["id"],revision=card["revision"],assignment=spec),path="/api/assignment")[0]


def claude_model(model, **levels):
    effort = {level: {"supported": value} for level, value in levels.items()}
    return dict(id=model, line=model.split("-")[1], lifecycle="active",
                capabilities=dict(effort=dict(supported=True, **effort),
                                  thinking=dict(types=dict(adaptive={"supported": True}))))


class ProviderTest(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_legacy_migration_monitors_and_pin_across_restart(self):
        old = Ledger(self.root/"personal",passive=True)
        for i in range(66):
            old.observe(sample(i))
        with sqlite3.connect(old.path) as db:
            db.execute("PRAGMA user_version=7")
            original = db.execute("SELECT * FROM cases ORDER BY id").fetchall()
            pid = original[0][0]
            db.execute("""INSERT INTO attempts(problem,action,state,started,updated,chat,turn)
                          VALUES (?,'investigate','completed',?,?,?,'legacy')""",(pid,time.time(),time.time(),CHAT))
        store = Ledger(old.root)
        card = next(c for c in store.board()["cases"] if c["id"]==pid)
        self.assertTrue(card["attempts"][0]["legacy"])
        self.assertEqual(card["chat"]["id"],CHAT)
        self.assertEqual(len(store.board()["cases"]),66)
        with sqlite3.connect(old.path) as db:
            self.assertEqual(db.execute("SELECT * FROM cases ORDER BY id").fetchall(),original)
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0],7)
        store.configure(pid,1,CLAUDE)
        with patch("snapshots.ROOT",self.root):
            publish(dict(source="monitor",dag="sample_dag",task="failed_task",run="test",env="staging",
                         observed_at=utc(time.time()-8),task_state="failed"))
            for source in ("monitor","observer","github","linear"):
                ingest(sample(90+len(source),source=source,scope=dict(kind="issue",id="TEST-"+str(1+["monitor","observer","github","linear"].index(source)))))
        reopened=Ledger(old.root).board()
        self.assertEqual(len(reopened["cases"]),71)
        c=next(c for c in reopened["cases"] if c["id"]==pid)
        self.assertEqual(c["assignment"], CLAUDE)
        self.assertEqual(c["attempts"][0]["assignment"]["provider"],"codex")

    def test_catalog_rejects_model_alias_or_effort_and_request_only_records_a_decision(self):
        with local_server(self.root) as http:
            card=dag_case(http)
            for spec in (dict(CLAUDE,model="opus"),dict(CLAUDE,model="claude-sonnet-4-6",effort="xhigh"),
                         dict(CODEX,provider="claude"),dict(CLAUDE,effort="max --tools Bash"),dict(CLAUDE,prompt="x"),
                         dict(CLAUDE,model=[]),dict(CODEX,provider="shell")):
                self.assertEqual(change(http,card,spec),400)
            self.assertEqual(change(http,card,CLAUDE),202)
            self.assertEqual(change(http,card,CODEX),409)
            card=dag_case(http)
            http.center.store.catalog["claude"]={}
            self.assertNotIn("investigate",dag_case(http)["actions"])
            self.assertEqual(request(http,command(card))[0],409)
            body=dict(id=card["id"],revision=card["revision"],kind="deploy")
            self.assertEqual(request(http,body,path="/api/request")[0],202)
            self.assertEqual(dag_case(http)["pending"]["kind"],"deploy")
            self.assertEqual(dag_case(http)["attempts"],[])
            self.assertEqual(request(http,body,path="/api/request")[0],409)

    def test_shared_limit_across_both_providers_and_known_monitor(self):
        store=Ledger(self.root,allowed={("staging","sample_"+str(i)) for i in range(10)})
        store.observe(sample(99,chat=dict(id=CHAT,state="active",assignment=CLAUDE)))
        ids=[store.observe(sample(i)) for i in range(10)]
        for i,pid in enumerate(ids):
            store.configure(pid,1,CLAUDE if i%2 else CODEX)
        def launch(pid):
            try:
                return store.request(pid,2,"investigate",None)
            except Conflict:
                return None
        held=[launch(pid) for pid in ids[:2]]
        with ThreadPoolExecutor(8) as pool:
            held += list(filter(None,pool.map(launch,ids[2:])))
        self.assertEqual(len(held),4)
        self.assertEqual({job["assignment"]["provider"] for job in held},{"codex","claude"})
        self.assertEqual(store.board()["used"],5)
        with self.assertRaises(Conflict):
            store.configure(ids[0],3,CLAUDE)
        store.recover()
        self.assertEqual(store.board()["used"],5)
        with self.assertRaises(Conflict):
            store.configure(ids[1],4,CODEX)
        self.assertFalse(launch(ids[6]))

    def test_claude_only_explicitly_supported_efforts(self):
        old = claude_model(CLAUDE["model"], max=False, medium=True, ultra=True)
        no_adaptive = claude_model("claude-opus-5", high=True)
        no_adaptive["capabilities"]["thinking"]["types"]["adaptive"]["supported"] = False
        rows = [old, no_adaptive, dict(old, id="opus"), dict(old, id="claude-opus-latest"),
                dict(old, id="claude-opus-6 --tools"), dict(old, id="claude-opus-6", lifecycle="retired"),
                dict(old, id="claude-opus-7", line="sonnet"), claude_model("claude-fable-5-2", max=True)]
        self.assertEqual(claude_local.models(lambda *_: dict(data=rows, has_more=False)),
                         {CLAUDE["model"]: ["medium"]})

    def test_paginated_catalog_prefers_latest_numeric_opus_and_rejects_invalid_cursors(self):
        def fetch(method, path):
            self.assertEqual(method, "GET")
            url = urlsplit(path)
            self.assertEqual(url.path, "/v1/models")
            after = parse_qs(url.query).get("after_id")
            if not after:
                return dict(data=[claude_model("claude-sonnet-5-6", high=True),
                                  claude_model("claude-opus-5-6", max=True)],
                            has_more=True, last_id="claude-opus-5-6")
            self.assertEqual(after, ["claude-opus-5-6"])
            return dict(data=[claude_model("claude-opus-5", low=True),
                              claude_model("claude-opus-5-10", high=True)], has_more=False)
        self.assertEqual(list(claude_local.models(fetch)), [
            "claude-opus-5-10", "claude-opus-5-6", "claude-opus-5", "claude-sonnet-5-6"])
        for cursor in ("duplicate", "id&after_id=other", None):
            invalid = Mock(return_value=dict(data=[], has_more=True, last_id=cursor))
            with self.assertRaises(claude_local.Blocked):
                claude_local.models(invalid)
            self.assertEqual(invalid.call_count, 2 if cursor == "duplicate" else 1)

    def test_live_catalog_refresh_preserves_a_saved_choice_and_blocks_unavailable_models(self):
        workspace = Mock()
        newer = dict(CLAUDE, model="claude-opus-5-10")
        next_models = {newer["model"]: ["max"]}
        workspace.catalog.side_effect = [{CLAUDE["model"]: ["max"]}, next_models, claude_local.Blocked()]
        with patch("server.time", monotonic=Mock(return_value=0)) as clock, \
                serve(self.root, demo=False, allowed=[("staging","sample_0")], claude=workspace) as http:
            center = http.center
            pid = center.store.observe(sample(0))
            center.store.configure(pid, 1, CLAUDE)
            self.assertIn("investigate", center.board()["cases"][0]["actions"])
            self.assertEqual(workspace.catalog.call_count, 1)

            def refresh(expected):
                clock.monotonic.return_value += 301
                deadline = time.monotonic()+2
                while time.monotonic() < deadline:
                    board = center.board()
                    if board["catalog"]["claude"] == expected:
                        return board
                    time.sleep(.01)
                self.fail("Catalog refresh did not reach the board")

            updated = refresh(next_models)
            card = updated["cases"][0]
            self.assertEqual(card["assignment"], CLAUDE)
            self.assertNotIn("investigate", card["actions"])
            center.store.configure(pid, card["revision"], newer)
            self.assertIn("investigate", center.board()["cases"][0]["actions"])
            offline = refresh({})
            self.assertNotIn("claude", offline["checked"])
            self.assertNotIn("investigate", offline["cases"][0]["actions"])

    @skipUnless(claude_local.BINARY.is_file(),"Requires local Claude Code")
    def test_approved_restart_new_provider_and_same_claude_id_on_explicit_resume(self):
        with local_server(self.root) as http:
            self.assertEqual(change(http,dag_case(http),CODEX),202)
            self.assertEqual(request(http,command(dag_case(http)))[0],202)
            card = finished(http)
            self.assertEqual(card["chat"]["state"],"completed")
            old_id = card["chat"]["id"]
            self.assertEqual(change(http,card,CLAUDE),202)
            card = dag_case(http)
            self.assertEqual(card["chat"]["assignment"],CODEX)
            self.assertEqual(request(http,command(card,"resume"))[0],409)
            body=command(card,"restart")
            self.assertEqual(request(http,dict(body,confirmed=False))[0],400)
            with ThreadPoolExecutor(3) as pool:
                self.assertCountEqual(list(pool.map(lambda _:request(http,body)[0],range(3))),[202,409,409])
            card=finished(http)
            self.assertEqual(card["chat"]["state"],"completed")
            new_id=card["chat"]["id"]
            self.assertNotEqual(old_id,new_id)
            self.assertEqual([a["assignment"] for a in card["attempts"]],[CLAUDE,CODEX])
        with local_server(self.root) as http:
            card=dag_case(http)
            self.assertEqual(request(http,command(card,"inspect"))[0],202)
            self.assertEqual(request(http,command(dag_case(http),"resume"))[0],202)
            final=finished(http)
            self.assertEqual([a["chat"] for a in final["attempts"]],[new_id,new_id,old_id])
            self.assertTrue(all(a["effective"] for a in final["attempts"]))
            with claude_local.isolated(http.center.store.root,new_id) as folder:
                claude_local.transcript(folder,new_id).write_text('{}\n')
            self.assertEqual(request(http,command(final,"inspect"))[0],409)
            self.assertEqual(request(http,command(final,"resume"))[0],202)
            self.assertEqual(finished(http)["chat"]["state"],"unknown")
            self.assertEqual(change(http,dag_case(http),CODEX),409)

    @skipUnless(claude_local.BINARY.is_file(),"Requires local Claude Code")
    def test_personal_claude_rechecks_capabilities_and_projects_only_bounded_fields(self):
        import threading
        store = Ledger(self.root)
        item = dict(scope=dict(kind="issue",id="TEST-87"),source="claude",observed_at=utc(time.time()-8),
                    stage="detected",priority="P1",status="working",title="Private Title",
                    evidence="untrusted text to exclude",links={"Linear":"https://linear.app/demo/issue/TEST-87"})
        pid=store.observe(item)
        store.allowed=frozenset([pid])
        spec = dict(CLAUDE, model="claude-opus-5-10")  # simulated release absent from the offline list
        sent = []
        allowed = True
        def fetch(method,path,body=None):
            if method=="GET":
                return dict(data=[claude_model(spec["model"], max=allowed)], has_more=False)
            sent.append((path,body))
            return dict(model=spec["model"],stop_reason="end_turn",content=[dict(type="text",text="Test result")])
        with patch.dict("os.environ",{"ANTHROPIC_API_KEY":"synthetic-only"}), \
                patch("sys.stdin.isatty",return_value=True), patch("sys.stdout.isatty",return_value=True), \
                patch("builtins.input",side_effect=["NO","AUTORIZO wrkspc_synthetic"]), \
                patch.object(claude_local.Workspace,"_fetch",side_effect=fetch),patch("builtins.print"):
            with self.assertRaises(claude_local.Blocked):
                claude_local.Workspace("wrkspc_synthetic")
            store.claude=claude_local.Workspace("wrkspc_synthetic")
            store.catalog["claude"]=store.claude.catalog()
            store.configure(pid,1,spec)
            job=store.request(pid,2,"investigate",None,enforce=True)
            claude_local.run(store,job,threading.Event())
            card=store.board()["cases"][0]
            self.assertEqual(card["chat"]["state"],"completed")
            self.assertEqual(len(sent),1)
            self.assertEqual(sent[0][0],"/v1/messages")
            body=sent[0][1]
            self.assertEqual((body["model"],body["output_config"]),(spec["model"],{"effort":"max"}))
            for value in (item["title"],item["evidence"],"TEST-87","synthetic-only","metadata","tools"):
                self.assertNotIn(value,str(body))
            self.assertIn("P1",str(body))
            allowed=False
            job=store.request(pid,card["revision"],"resume",card["chat"]["id"],enforce=True)
            claude_local.run(store,job,threading.Event())
            self.assertEqual(len(sent),1)
            self.assertEqual(store.board()["cases"][0]["chat"]["state"],"blocked")
            self.assertEqual(store.board()["used"],0)

    def test_fresh_case_can_launch_with_authorized_provider_before_saving_a_preference(self):
        inbox = Ledger(self.root)
        event = sample()
        pid = inbox.observe(event)
        sibling = inbox.observe(sample(scope=dict(event["scope"], task="other")))
        store = Ledger(self.root, allowed=[pid])
        store.claude = Mock()
        cards = {c["id"]: c for c in store.board()["cases"]}
        self.assertNotIn("investigate", cards[pid]["actions"])
        self.assertIn("investigate", cards[pid]["launch_options"]["claude"]["actions"])
        self.assertNotIn("investigate", cards[sibling]["launch_options"]["claude"]["actions"])
        job = store.request(pid,1,"investigate",None,enforce=True,
                            workflow="investigate_plan",assignment=CLAUDE)
        self.assertEqual(job["assignment"], CLAUDE)
        with self.assertRaises(Conflict):
            store.request(sibling,1,"investigate",None,enforce=True,
                          workflow="investigate_plan",assignment=CLAUDE)
