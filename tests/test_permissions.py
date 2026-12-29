"""Run the real HTTP host and protocol readers against synthetic provider messages."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import codex_local
from test_center import CHAT, command, local_server, request
from test_codex import RepositoryProvider
from test_implementation import setup
from test_work import wait_for_agent, work_request


class AskingProvider(RepositoryProvider):
    def wait(self, chat, tid, stop):
        if len(self.inputs) > 1:
            return super().wait(chat,tid,stop)
        pipe = BytesIO()
        host = codex_local.RPC(SimpleNamespace(stdin=pipe))
        host.ask = self.ask
        host.activity = self.activity
        ids = dict(threadId=chat,turnId=tid)
        events = [
            dict(method="item/agentMessage/delta",params=dict(ids,turnId="unrelated",delta="other turn")),
            dict(method="item/started",params=dict(ids,item=dict(type="mcpToolCall", server="fixture",
                 tool="lookup",arguments={"value":"private input"}))),
            dict(method="item/completed",params=dict(ids,item=dict(type="mcpToolCall", server="fixture",
                 tool="lookup",result="private output"))),
            dict(method="item/completed",params=dict(ids,item=dict(type="agentMessage",text="Checking input"))),
            dict(method="item/agentMessage/delta",params=dict(ids,delta="Validating <input>")),
            dict(method="item/commandExecution/requestApproval",id=17,
                 params=dict(ids,itemId="i1",command="printf example",cwd=self.repo)),
            dict(method="turn/completed",params=dict(threadId=chat,turn=self.previous))
        ]
        host.buffer = b"".join(json.dumps(e).encode()+b"\n" for e in events)
        result = host.wait(chat,tid,stop)
        self.response = json.loads(pipe.getvalue().splitlines()[0])
        return result


class ApprovalScopeTest(TestCase):
    def test_only_exact_turn_can_request_permission_and_read_turn_cannot_grant_writes(self):
        host = codex_local.RPC(SimpleNamespace(stdin=BytesIO()))
        ids = dict(threadId=CHAT,turnId="first")
        host.cancel = (Event(), ids)
        # An operator accepts every prompt the adapter is allowed to show.
        host.ask = lambda tool, detail, partial, supported: supported
        method = "item/permissions/requestApproval"
        profile = dict(network=dict(enabled=True))
        with self.assertRaises(codex_local.Blocked):
            host.approval(method, dict(ids,turnId="second",permissions=profile))
        self.assertEqual(host.approval(method,dict(ids,permissions=profile)),
                         dict(permissions=profile,scope="turn"))
        write = dict(fileSystem=dict(write=["/tmp/example"]))
        self.assertEqual(host.approval(method,dict(ids,permissions=write))["permissions"],{})
        host.editing = True
        self.assertEqual(host.approval(method,dict(ids,permissions=write)),
                         dict(permissions=write,scope="turn"))


class PermissionTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        setup(self.root)
        self.rpc = AskingProvider()
        refresh = patch("server.Center.refresh_codex",lambda center: self.profile(center))
        refresh.start()
        self.addCleanup(refresh.stop)
        connect = patch("codex_local.connect",self.rpc.client)
        connect.start()
        self.addCleanup(connect.stop)

    def profile(self, center):
        center.store.checked.add("codex")
        center.store.codex_route = codex_local.route_identity(self.rpc.call("account/read"))

    def wait(self, http):
        card = request(http)[1]["cases"][0]
        self.assertEqual(request(http,work_request(card))[0],202)
        end = time.monotonic()+6
        while time.monotonic()<end:
            card = request(http)[1]["cases"][0]
            if card.get("permission"):
                return {k:card["permission"][k] for k in ("id","attempt","chat","token")}
            time.sleep(.025)
        self.fail("No permission request arrived")

    def test_exact_one_time_grant_continues_the_same_turn_then_plan(self):
        with local_server(self.root,False,interactive=True) as http:
            prompt = self.wait(http)
            self.assertEqual(request(http,dict(id=prompt["id"],chat=CHAT),"/api/desktop")[0],409)
            live = request(http)[1]["cases"][0]["live"]
            self.assertEqual(live["draft"],"Validating <input>")
            self.assertNotIn("private",json.dumps(live))
            body = dict(prompt,allow=True)
            def reply(data):
                return request(http,data,"/api/permission")[0]
            self.assertEqual(reply(dict(body,attempt=999)),409)
            self.assertEqual(reply(dict(body,arguments={"command":"edited"})),400)
            with ThreadPoolExecutor(2) as pool:
                self.assertCountEqual(pool.map(reply,[body,body]),[202,409])
            wait_for_agent(http)
            self.assertEqual(self.rpc.response,dict(id=17,result=dict(decision="accept")))
            card = request(http)[1]["cases"][0]
            self.assertEqual(card["workflow"]["state"],"decision")
            self.assertEqual([a["chat"] for a in card["attempts"]],[CHAT,CHAT])
            self.assertNotIn("permission",card)
            self.assertNotIn("live",card)

    def test_cancel_retires_unanswered_request(self):
        with local_server(self.root,False,interactive=True) as http:
            prompt = self.wait(http)
            card = request(http)[1]["cases"][0]
            self.assertEqual(request(http,command(card,"cancel"))[0],202)
            self.assertEqual(request(http,dict(prompt,allow=True),"/api/permission")[0],409)
            wait_for_agent(http)
            self.assertEqual(self.rpc.response["result"]["decision"],"decline")
            self.assertEqual(len(self.rpc.inputs),1)

    def test_denial_persists_partial_and_only_opens_verified_desktop_id(self):
        with local_server(self.root,False,interactive=True) as http:
            prompt = self.wait(http)
            self.assertEqual(request(http,dict(prompt,allow=False),"/api/permission")[0],202)
            wait_for_agent(http)
            self.assertEqual(self.rpc.response["result"]["decision"],"decline")
        with local_server(self.root,False,interactive=True) as http:
            card = request(http)[1]["cases"][0]
            self.assertEqual(card["attempts"][0]["partial_answer"],self.rpc.diagnosis)
            self.assertEqual(card["workflow"]["state"],"blocked")
            self.assertIn("resume",card["actions"])
            body = dict(id=card["id"],chat=CHAT)
            with patch("server.subprocess.run") as run:
                self.assertEqual(request(http,dict(body,chat=CHAT[:-1]+"2"),"/api/desktop")[0],409)
                self.assertEqual(request(http,dict(body,command="open"),"/api/desktop")[0],400)
                self.assertEqual(request(http,body,"/api/desktop")[0],202)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0],["/usr/bin/open","codex://threads/"+CHAT])
