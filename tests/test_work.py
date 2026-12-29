"""Exercise the real HTTP/SQLite authorization path using disposable data only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
import json
import os
import pwd
import tempfile
import time
from unittest import TestCase
from unittest.mock import patch

import claude_local
import codex_local
import planning
from ledger import Ledger
from providers import DEFAULT
from test_center import command, local_server, request, sample
from test_codex import FakeProvider


class Account(FakeProvider):
    """Only the app-server transport is replaced. There is no named workspace."""
    route = "first"
    diagnosis = "Timeout"
    def client(self, root, demo, spec=None):
        if demo:
            raise AssertionError("Wrong transport")
        return nullcontext(self)

    def call(self, method, **params):
        if method == "account/read":
            return dict(account=dict(self.account,workspaceName=None),userId="owner",
                        workspaceRouting=dict(chatgptAccountId=self.route,backendOrigin="https://chatgpt.com"))
        if method == "thread/resume":
            return super().call("thread/start")
        if method == "turn/start":
            self.inputs.append(params)
            self.answer = self.diagnosis if len(self.inputs)==1 else planning.DEMO_PLAN
            return dict(turn=dict(id=str(len(self.inputs))))
        if method == "thread/turns/list":
            return dict(data=[dict(id=str(len(self.inputs)), status="completed",
                                   items=[dict(type="agentMessage", text=self.answer)])])
        return super().call(method,**params)


def work_request(card):
    return dict(command(card), workflow="investigate_plan", assignment=DEFAULT)


def wait_for_agent(http):
    deadline = time.monotonic() + 5
    while request(http)[1]["used"] and time.monotonic() < deadline:
        time.sleep(.02)


class WorkTest(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.inbox = Ledger(self.root/"personal")

    def connected(self):
        rpc = Account()
        job = self.inbox.reserve_probe(codex_local.account_binding(rpc.call("account/read")))
        self.inbox.update(job,"completed",verified=True,note="LECTURA_OK",turn="probe",
                          chat="00000000-0000-4000-8000-000000000002")
        transport = patch("codex_local.connect",rpc.client)
        transport.start()
        self.addCleanup(transport.stop)
        return rpc

    def test_manual_historical_case_uses_original_observation_and_one_chat_through_decision(self):
        rpc = self.connected()
        brief = dict(problem="La tarea excedió el plazo.", status="Publicación por confirmar.",
                     parameters=[dict(name="task",value="timed_out")])
        rpc.diagnosis = json.dumps(dict(diagnosis="Timeout",summary=brief))
        item = sample(age=7200, historical=True, evidence="not allowed in the request",signals={"task":"timed_out"})
        self.inbox.observe(item)
        with local_server(self.root,False,interactive=True) as http:
            card = request(http)[1]["cases"][0]
            self.assertIn("investigate", card["actions"])
            self.assertEqual(card["attempts"], [])
            body = dict(id=card["id"],revision=card["revision"],version=0,
                        fields=dict(waiting="Señal privada"),note="No reenviar este comentario")
            self.assertEqual(request(http,body,"/api/summary")[0],202)
            with patch.object(codex_local, "skill_rules",return_value=[codex_local.RULES]):
                self.assertEqual(request(http, work_request(card))[0], 202)
                wait_for_agent(http)
            card=request(http)[1]["cases"][0]
            self.assertEqual(card["workflow"]["state"],"decision")
            self.assertEqual(card["summary"]["fields"],dict(brief,waiting=body["fields"]["waiting"]))
            self.assertEqual(card["attempts"][1]["note"],"Timeout")
            self.assertNotIn(body["fields"]["waiting"],str(rpc.inputs))
            self.assertNotIn(body["note"],str(rpc.inputs))
            self.assertEqual([p["threadId"] for p in rpc.inputs],[card["chat"]["id"]]*2)
            prompt = rpc.inputs[0]["input"][0]["text"]
            self.assertIn("timed_out", prompt)
            self.assertIn(item["observed_at"], prompt)
            self.assertNotIn(item["evidence"],str(rpc.inputs))
            self.assertNotIn(item["scope"]["dag"],str(rpc.inputs))
        with local_server(self.root, False, interactive=True) as http:
            saved = request(http)[1]["cases"][0]
            self.assertEqual(saved["workflow"], card["workflow"])
            self.assertEqual(saved["summary"], card["summary"])
            self.assertEqual((saved["observed_at"], saved["historical"], saved["status"]),
                             (item["observed_at"], True, "failed"))
            self.assertEqual(saved["pending"]["kind"], "implementation")
            self.assertEqual(len(rpc.inputs), 2)

    def test_summary_prevents_lost_edits_and_has_no_action_authority(self):
        self.inbox.observe(sample())
        with local_server(self.root,False,interactive=True) as http:
            card = request(http)[1]["cases"][0]
            body = dict(id=card["id"],revision=card["revision"],version=0,
                        fields=dict(problem="Un lote\npendiente",status="Revisar "*200+"fin"),note="Decisión local")
            def save(data):
                return request(http,data,"/api/summary")[0]
            for extra in (dict(prompt="run"),dict(fields={"action":"investigate"}),
                          dict(fields={"parameters":[{"name":"size","value":True}]}),
                          dict(fields={"status":123}),dict(note="bad\0note")):
                self.assertEqual(save(dict(body,**extra)),400)
            with ThreadPoolExecutor(2) as pool:
                self.assertCountEqual(pool.map(save,[body,body]),[202,409])
            after = request(http)[1]["cases"][0]
            self.assertEqual(after["summary"]["fields"],body["fields"])
            self.assertEqual([e["text"] for e in after["summary"]["events"]],[body["note"]])
            self.assertEqual((after["revision"],after["attempts"],after["pending"]),(card["revision"],[],None))
        with local_server(self.root,False) as passive:
            self.assertEqual(request(passive,dict(body,version=1),"/api/summary")[0],400)

    def test_real_inbox_accepts_new_observations_but_never_relabels_or_reopens_old_ones(self):
        old = sample(age=3601)
        self.inbox.observe(old)
        with local_server(self.root, False, interactive=True) as http:
            initial = request(http)[1]
            self.assertFalse(initial["demo"])
            self.assertEqual(request(http, {"provider":"codex","count":0}, "/api/trial")[0],400)
            self.assertEqual(request(http, work_request(initial["cases"][0]))[0],409)
            body = dict(scope=sample(1)["scope"],signals=dict(task="failed",pod="missing"),confirmed=True)
            for bad in (dict(body,prompt="shell"),dict(body,confirmed=1),
                        dict(body,signals=dict(task="failed",text="free")),
                        dict(body,scope=dict(body["scope"],task="invalid;run")),
                        dict(body,scope=dict(body["scope"],env="demo"))):
                self.assertEqual(request(http,bad,"/api/report-dag")[0],400)
            self.assertEqual(request(http,dict(body,scope=old["scope"]),"/api/report-dag")[0],409)
            self.assertEqual(request(http,body,"/api/report-dag")[0],202)
            self.assertEqual(request(http,body,"/api/report-dag")[0],409)
            new, original = request(http)[1]["cases"]
            self.assertEqual((new["source"],new["attempts"],new["actions"]),("manual",[],[]))
            self.assertEqual(original, initial["cases"][0])

    def test_direct_launch_rechecks_revision_assignment_account_and_concurrent_clicks(self):
        rpc = self.connected()
        self.inbox.observe(sample(1,signals={"task":"failed"}))
        with local_server(self.root, False, interactive=True) as http:
            card = request(http)[1]["cases"][0]
            body = work_request(card)
            for bad in (command(card), dict(body,confirmed=False), dict(body,workflow="plan"),
                        dict(body,assignment=dict(DEFAULT,model="unknown")), dict(body,prompt="free text")):
                self.assertEqual(request(http,bad)[0],400)
            self.inbox.observe(sample(1,age=2,signals={"task":"failed"}))
            self.assertEqual(request(http,body)[0],409)
            card = request(http)[1]["cases"][0]
            self.assertEqual(card["attempts"], [])
            launch = work_request(card)
            rpc.route = "switched"
            with ThreadPoolExecutor(3) as pool:
                replies = list(pool.map(lambda _:request(http,launch)[0],range(3)))
            self.assertCountEqual(replies,[202,409,409])
            wait_for_agent(http)
            card = request(http)[1]["cases"][0]
            self.assertEqual([a["state"] for a in card["attempts"]],["blocked"])
            self.assertEqual(rpc.inputs,[])

    def test_claude_runs_on_selection_without_org_and_a_login_refusal_frees_the_slot(self):
        spec = dict(provider="claude",model="claude-opus-5-6",effort="max")
        rpc = self.connected()
        self.inbox.observe(sample(age=7200))
        with patch.object(claude_local,"BINARY",Path("/usr/bin/false")), \
             patch.dict("os.environ", ANTHROPIC_API_KEY="fixture", ANTHROPIC_BASE_URL="https://example.invalid"), \
             patch("claude_local.subprocess.Popen") as start, \
             patch.object(codex_local, "skill_rules", return_value=[codex_local.RULES]), \
             local_server(self.root,False,interactive=True) as http:
            board = request(http)[1]
            card = board["cases"][0]
            self.assertTrue(board["claudeCode"])
            self.assertNotIn("claude", board["checked"])
            self.assertIn("investigate",card["launch_options"]["claude"]["actions"])
            start.assert_not_called()
            proc = start.return_value.__enter__.return_value
            proc.returncode = 1
            error = dict(type="result", is_error=True, result="Not logged in · synthetic-private")
            proc.communicate.return_value = (json.dumps(error).encode(), b"synthetic-private")
            body = dict(work_request(card),assignment=spec)
            self.assertEqual(request(http,dict(body,token="untrusted"))[0],400)
            self.assertEqual(request(http,body)[0],202)
            wait_for_agent(http)
            start.assert_called_once()
            self.assertEqual(start.call_args.kwargs["env"]["USER"],pwd.getpwuid(os.getuid()).pw_name)
            self.assertNotIn("ANTHROPIC_API_KEY",start.call_args.kwargs["env"])
            self.assertNotIn("ANTHROPIC_BASE_URL",start.call_args.kwargs["env"])
            prompt = proc.communicate.call_args.args[0].decode()
            self.assertIn(card["observed_at"],prompt)
            self.assertNotIn(card["scope"]["dag"],prompt)
            board = request(http)[1]
            blocked = board["cases"][0]
            self.assertEqual(board["used"],0)
            self.assertEqual(blocked["chat"]["state"],"blocked")
            self.assertIsNone(blocked["chat"]["id"])
            self.assertIn("investigate",blocked["actions"])
            self.assertNotIn("synthetic-private",str(board))
            self.assertEqual(request(http,body)[0],409)
            self.assertEqual(rpc.inputs, [])
            self.assertEqual(request(http,work_request(blocked))[0],202)
            wait_for_agent(http)
            ready = request(http)[1]["cases"][0]
            self.assertEqual(ready["workflow"]["state"], "decision")
            self.assertEqual([a["state"] for a in ready["attempts"]], ["completed","completed","blocked"])
            self.assertEqual([p["threadId"] for p in rpc.inputs], [ready["chat"]["id"]]*2)
