"""Exercise the two-turn boundary, never an upstream service or an existing profile."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
import json
import tempfile
import threading
import time
from unittest import TestCase, skipUnless
from unittest.mock import patch

import claude_local
import codex_local
import planning
from demo import fixtures
from ledger import Conflict, Ledger
from snapshots import utc
from test_center import CHAT, command, local_server, request
from test_codex import dag_case, finished
from test_providers import CODEX, change


def launch(card, spec=CODEX):
    return dict(command(card), workflow="investigate_plan", assignment=spec)


def decision(card):
    return dict(id=card["id"], revision=card["revision"], planning=card["workflow"]["planning"], confirmed=True)


class FlowIntegration(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def test_codex_one_click_two_verified_turns_one_local_decision(self):
        with local_server(self.root) as http:
            body = launch(dag_case(http))
            with ThreadPoolExecutor(4) as pool:
                self.assertCountEqual(list(pool.map(lambda _: request(http, body)[0], range(4))),
                                      [202,409,409,409])
            card = finished(http)
            self.assertEqual(card["workflow"]["state"], "decision", card["attempts"])
            plan, investigation = card["attempts"]
            self.assertEqual(plan["chat"], investigation["chat"])
            self.assertTrue(all(a["verified"] and a["assignment"] == CODEX for a in card["attempts"]))
            self.assertEqual(card["assignment"], CODEX)
            self.assertEqual(card["pending"]["kind"], "implementation")
            self.assertEqual(card["status"], "failed")
            self.assertEqual(card["stage"], "detected")
            self.assertEqual(card["workflow"]["plan"], json.loads(planning.DEMO_PLAN))
            self.assertIn("pod", investigation["note"])
            self.assertEqual(request(http)[1]["used"], 1)  # the synthetic monitor only
            with codex_local.connect(http.center.store.root, True, CODEX) as rpc:
                turns = rpc.call("thread/turns/list", threadId=plan["chat"], itemsView="full",
                                 sortDirection="desc")["data"]
                self.assertEqual([t["id"] for t in turns], [plan["turn"], investigation["turn"]])
                self.assertNotEqual(plan["turn"], investigation["turn"])
                self.assertEqual([t["items"][0]["content"][0]["text"] for t in turns],
                                 [planning.PROMPT, codex_local.DEMO_PROMPT])
        with local_server(self.root) as http:
            self.assertEqual(dag_case(http)["workflow"], card["workflow"])
            self.assertEqual(request(http, command(card,"resume"))[0],409)
            body = decision(card)
            def record(payload):
                return request(http,payload,path="/api/decision")[0]
            self.assertEqual(record(dict(body,confirmed=False)),400)
            self.assertEqual(record(dict(body,action="implement")),400)
            self.assertEqual(record(dict(body,planning=investigation["id"])),409)
            self.assertEqual(record(dict(body,revision=1)),409)
            with ThreadPoolExecutor(2) as pool:
                self.assertCountEqual(list(pool.map(record, [body,body])), [202,409])
        with local_server(self.root) as http:
            final = dag_case(http)
            self.assertIsNone(final["pending"])
            self.assertEqual(final["workflow"]["state"], "authorized")
            self.assertTrue(final["workflow"]["authorized"])
            self.assertEqual(final["attempts"], card["attempts"])
            self.assertEqual(final["actions"], ["inspect"])

    def test_plan_decision_preserves_an_independent_manual_request(self):
        with local_server(self.root) as http:
            card = dag_case(http)
            body = dict(id=card["id"], revision=card["revision"], kind="deploy")
            self.assertEqual(request(http, body, path="/api/request")[0], 202)
            card = dag_case(http)
            manual = card["pending"]
            self.assertEqual(manual["kind"], "deploy")
            self.assertEqual(request(http, launch(card))[0], 202)
            ready = finished(http)
            self.assertEqual(ready["pending"]["kind"], "implementation")
            self.assertEqual(ready["manual_request"], manual)
            self.assertEqual(request(http, decision(ready), path="/api/decision")[0], 202)
            final = dag_case(http)
            self.assertEqual(final["pending"], manual)
            self.assertEqual(final["workflow"]["state"], "authorized")

    @skipUnless(claude_local.BINARY.is_file(), "Requires local Claude Code")
    def test_claude_model_and_effort_apply_to_both_turns_in_the_same_transcript(self):
        spec = dict(provider="claude", model="claude-sonnet-4-6", effort="medium")
        brief = dict(problem="El archivo no llegó.",status="En espera del archivo.")
        answer = json.dumps(dict(diagnosis="Falta el archivo",summary=brief))
        with patch.object(claude_local,"FIXTURE",answer), local_server(self.root) as http:
            self.assertEqual(request(http, launch(dag_case(http), spec))[0],202)
            card = finished(http)
            self.assertEqual(card["workflow"]["state"],"decision",card["attempts"])
            self.assertEqual(card["summary"]["fields"],brief)
            self.assertEqual(card["summary"]["source"],"claude")
            self.assertEqual([a["assignment"] for a in card["attempts"]],[spec,spec])
            self.assertEqual(request(http,command(card,"inspect"))[0],202)
            chat = card["chat"]["id"]
            with claude_local.isolated(http.center.store.root,chat) as directory:
                rows = [json.loads(line) for line in claude_local.transcript(directory,chat).read_text().splitlines()]
                replies = [r for r in rows if r["type"] == "assistant"]
                self.assertEqual([r["uuid"] for r in replies], [a["turn"] for a in reversed(card["attempts"])])
                self.assertEqual([r["sessionId"] for r in replies],[chat,chat])

    def test_second_turn_keeps_reservation_and_cancellation_cannot_open_decision(self):
        entered = threading.Event()
        original = codex_local.FixtureResponse.do_POST
        calls = []
        def transport(handler):
            calls.append(True)
            if len(calls)==1:
                return original(handler)
            entered.set()
            handler.rfile.read()  # wait until the owned request is interrupted
        with local_server(self.root) as http, patch.object(codex_local.FixtureResponse,"do_POST",transport):
            before = request(http)[1]["used"]
            self.assertEqual(request(http, launch(dag_case(http)))[0],202)
            self.assertTrue(entered.wait(12))
            card = dag_case(http)
            self.assertEqual(card["workflow"]["stage"], "plan")
            self.assertEqual(request(http)[1]["used"],before+1)
            self.assertEqual(card["attempts"][1]["state"],"completed")
            self.assertEqual(request(http,command(card,"resume"))[0],409)
            self.assertEqual(change(http,card,dict(CODEX,effort="low")),409)
            self.assertEqual(request(http,dict(id=card["id"], revision=card["revision"], kind="deploy"),
                                     path="/api/request")[0],409)
            self.assertEqual(request(http,command(card,"cancel"))[0],202)
            end=finished(http)
            self.assertEqual(end["chat"]["state"],"cancelled")
            self.assertIsNone(end["pending"])
            self.assertEqual(request(http)[1]["used"],before)

    def test_only_the_fixed_flow_can_set_a_model_at_launch(self):
        with local_server(self.root) as http:
            card = dag_case(http)
            body = launch(card)
            for bad in (dict(body,workflow="implement"), dict(body,action="plan"), dict(body,prompt="x"),
                        dict(command(card),assignment=CODEX), dict(body,assignment=dict(CODEX,provider="openai")),
                        dict(body,assignment=dict(CODEX,model="other")),dict(body,assignment=dict(CODEX,effort="xx")),
                        dict(body,assignment=dict(CODEX,prompt="x"))):
                self.assertEqual(request(http,bad)[0],400)
            self.assertEqual(dag_case(http)["attempts"],[])
            self.assertEqual(dag_case(http)["assignment"],card["assignment"])

    def test_trial_clicks_share_a_single_new_synthetic_incident_across_restarts(self):
        body = {"provider": "codex", "count": 0}
        with local_server(self.root) as http:
            for invalid in (dict(body, prompt="x"), dict(body, id=dag_case(http)["id"]),
                            dict(body, provider="shell"), dict(body, count=False)):
                self.assertEqual(request(http, invalid, "/api/trial")[0], 400)
            with ThreadPoolExecutor(3) as pool:
                replies = list(pool.map(lambda _: request(http, body, "/api/trial"), range(3)))
            self.assertCountEqual([status for status,_ in replies], [202,409,409])
            pid = next(result["id"] for status,result in replies if status==202)
            deadline = time.monotonic()+25
            while time.monotonic() < deadline:
                board = request(http)[1]
                if not board["trials"]["codex"]["busy"]:
                    break
                time.sleep(.05)
            card = next(c for c in board["cases"] if c["id"]==pid)
            self.assertEqual(card["scope"]["env"], "demo")
            self.assertEqual(card["workflow"]["state"], "decision")
            self.assertEqual(len(card["attempts"]), 2)
            self.assertTrue(all(t["verified"] and t["chat"]==card["chat"]["id"] for t in card["attempts"]))
            self.assertFalse(dag_case(http)["attempts"])
        with local_server(self.root) as http:
            self.assertEqual(request(http, body, "/api/trial")[0], 409)
            self.assertEqual(request(http)[1]["trials"]["codex"]["count"], 1)


class FlowGuards(TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store=Ledger(Path(directory.name),demo=True)
        self.item=next(fixtures())
        self.pid=self.store.observe(self.item)
        self.job=self.store.request(self.pid,1,"investigate",None,workflow="investigate_plan")
        self.store.update(self.job,"running",chat=CHAT,turn="first")

    def card(self):
        return self.store.board()["cases"][0]

    def next_turn(self):
        return self.store.update(self.job,"completed",note="Diagnosis",verified=True)

    def test_changed_cutoff_blocks_handoff(self):
        self.store.observe(dict(self.item,observed_at=utc(time.time())))
        self.assertIsNone(self.next_turn())
        self.assertEqual(len(self.card()["attempts"]),1)
        self.assertIsNone(self.card()["pending"])

    def test_cancel_after_last_message_but_before_readback_wins(self):
        self.store.request(self.pid,self.card()["revision"],"cancel",CHAT)
        self.assertIsNone(self.next_turn())
        self.assertIsNone(self.card()["pending"])
        self.assertEqual(self.store.board()["used"],0)

    def test_recover_never_chains_an_old_investigation(self):
        self.store.recover()
        current=self.card()
        self.assertEqual(current["actions"],["inspect"])
        inspection=self.store.request(self.pid,current["revision"],"inspect",CHAT)
        self.assertIsNone(self.store.update(inspection,"completed",verified=True,note="Verified late"))
        self.assertEqual(len(self.card()["attempts"]),1)
        self.assertIsNone(self.card()["pending"])

    def test_recovered_plan_requires_exact_readback_then_expires_on_new_observation(self):
        plan=self.next_turn()
        self.store.update(plan,"running",turn="second")
        self.store.recover()
        self.assertEqual(self.store.board()["used"],1)
        self.assertIsNone(self.card()["pending"])
        inspection=self.store.request(self.pid,self.card()["revision"],"inspect",CHAT)
        self.store.update(inspection,"completed",verified=True,note=planning.DEMO_PLAN)
        self.assertEqual(self.card()["workflow"]["state"],"decision")
        self.store.observe(dict(self.item,observed_at=utc(time.time()),stage="validated",
                                status="validated",validation="Verified data and task"))
        card=self.card()
        self.assertIsNone(card["pending"])
        self.assertEqual(card["stage"],"validated")
        with self.assertRaises(Conflict):
            self.store.authorize(self.pid,card["revision"],plan["id"])

    def test_malformed_plan_cannot_open_a_decision(self):
        plan=self.next_turn()
        self.store.update(plan,"running",turn="second")
        bad = dict(json.loads(planning.DEMO_PLAN),pasos=[" "])
        self.store.update(plan,"completed",verified=True,note=json.dumps(bad))
        self.assertEqual(self.card()["workflow"]["state"],"incomplete")
        self.assertIsNone(self.card()["pending"])
        with self.assertRaises(Conflict):
            self.store.authorize(self.pid,self.card()["revision"],plan["id"])

    def test_new_activity_after_resume_prevents_sending_the_plan_prompt(self):
        plan = self.next_turn()
        calls = []

        class BusyAfterResume:
            def call(self, method, **kwargs):
                calls.append(method)
                busy = method == "thread/read" and "thread/resume" in calls
                thread = dict(id=CHAT, status=dict(type="active" if busy else "idle"))
                if method == "thread/turns/list":
                    return {"data": [dict(id="first", status="completed")]}
                return dict(thread=thread, model=plan["assignment"]["model"], modelProvider="fixture",
                            reasoningEffort=plan["assignment"]["effort"], sandbox=codex_local.SANDBOX,
                            approvalPolicy="never")

        codex_local.run(self.store, plan, threading.Event(), lambda *_: nullcontext(BusyAfterResume()))
        self.assertIn("thread/resume", calls)
        self.assertNotIn("thread/start", calls)
        self.assertNotIn("turn/start", calls)
        self.assertEqual(self.card()["chat"]["state"], "unknown")
        self.assertIsNone(self.card()["pending"])
        self.assertEqual(self.store.board()["used"], 1)
