"""Native Claude workflow with the CLI and its transcript in a disposable profile."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch
import uuid

from activity import Activity
import claude_local
from ledger import Ledger
from server import Center
import planning
from test_center import sample


SPEC = dict(provider="claude", model="claude-sonnet-5-6", effort="high")


class ClaudeWork(TestCase):
    def setUp(self):
        fixtures = ExitStack()
        self.addCleanup(fixtures.close)
        self.root = Path(fixtures.enter_context(TemporaryDirectory())).resolve()
        fixtures.enter_context(patch.dict(os.environ, HOME=str(self.root), ANTHROPIC_API_KEY="fixture"))
        fixtures.enter_context(patch.object(claude_local,"BINARY",Path("/usr/bin/false")))
        self.agents = fixtures.enter_context(patch("claude_local.subprocess.run"))
        self.agents.return_value.stdout = b"[]"
        self.start = fixtures.enter_context(patch("claude_local.subprocess.Popen"))
        proc = self.start.return_value.__enter__.return_value
        proc.returncode = 0
        proc.stdout.__iter__.side_effect = self.respond
        self.store = Ledger(self.root/"board")
        self.store.interactive = True
        self.store.claude = claude_local.ClaudeCode()
        self.store.repo = self.root
        self.pid = self.store.observe(sample())
        self.job = self.store.request(self.pid,1,"investigate",None,True,
                                      workflow=planning.WORKFLOW,assignment=SPEC)
        self.repo = Path(self.job["repo"])
        self.repo.mkdir(parents=True)
        self.denied = False
        self.plan_call = 2
        self.permission = None

    def transcript_path(self, cwd, chat):
        project = re.sub("[^A-Za-z0-9]","-",str(cwd.resolve()))
        path = self.root/".claude"/"projects"/project/(chat+".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def respond(self):
        args, options = self.start.call_args.args[0], self.start.call_args.kwargs
        if "--resume" in args:
            path = Path(args[args.index("--resume")+1])
        else:
            chat = args[args.index("--session-id")+1]
            path = self.transcript_path(options["cwd"],chat)
        self.transcript = path
        chat, turn = path.stem, str(uuid.uuid4())
        mode = args[args.index("--permission-mode")+1]
        answer = planning.DEMO_PLAN if self.start.call_count == self.plan_call else "Resultado de prueba."
        message = dict(model=SPEC["model"],content=[dict(type="text",text=answer)])
        with path.open("a") as out:
            out.write(json.dumps(dict(type="assistant",uuid=turn,sessionId=chat,message=message))+"\n")
        stream = [
            dict(type="system",subtype="init",model=SPEC["model"],permissionMode=mode,
                 tools=["Bash","Read"],mcp_servers=[{"name":"fixture"}]),
            dict(type="assistant",message=dict(content=[dict(type="tool_use",name="Bash")])),
            dict(type="assistant",uuid=turn,message=message),
            dict(type="result",subtype="success",result=answer,is_error=False,
                 permission_denials=[{"tool_name":"mcp__demo__details","tool_input":{"sql":"internal"}},
                                     {"tool_name":"mcp__demo__details"},{"tool_name":"Bash"}] if self.denied else []),
        ]
        if "--tools" in args and not args[args.index("--tools")+1] and "--strict-mcp-config" in args:
            stream[0].update(tools=[],mcp_servers=[])
            del stream[1]
        if self.permission:
            stream[1]["message"]["content"].extend([
                dict(type="thinking",thinking="private reasoning"),
                dict(type="text",text="Checking sample"),
                dict(type="tool_use",name="Read",input={"file_path":"private file"})])
            stream[2:2] = [
                dict(type="stream_event",event=dict(delta=dict(type="text_delta",text="Next step"))),
                dict(type="stream_event",event=dict(delta=dict(type="input_json_delta",text="private"))),
                dict(type="control_request",request_id="fixture",request=self.permission)]
        return iter(json.dumps(dict(e,session_id=chat)).encode() for e in stream)

    def test_known_reads_continue_without_a_prompt_during_investigation_and_plan(self):
        self.job["activity"] = Activity()
        job = self.job
        for tool, args in (("Bash", {"command":"git diff --stat"}),
                           ("mcp__claude_ai_Linear__SearchEntities", {"queries":["fixture"]})):
            self.permission = dict(subtype="can_use_tool",tool_name=tool,input=args)
            with patch("approvals.WAIT_SECONDS", 0):
                job = claude_local.run(self.store,job,Event())
            proc = self.start.return_value.__enter__.return_value
            reply = json.loads(proc.stdin.write.call_args.args[0])["response"]["response"]
            self.assertEqual(reply,dict(behavior="allow",updatedInput=args))
        self.assertIn("Lectura automática", [e["label"] for e in self.job["activity"].snapshot()["events"]])

    def test_sql_requires_a_trusted_read_only_connector_and_a_single_read(self):
        tool = "mcp__demo__query"
        def check(sql):
            return claude_local.automatic_read(tool, {"sql":sql}, self.repo, None)
        self.assertFalse(check("SELECT 1"))
        with patch.object(claude_local, "TRUSTED_SQL", {tool}):
            self.assertTrue(check("WITH example AS (SELECT 1 n) SELECT n FROM example;"))
            self.assertFalse(check("SELECT 1; DELETE FROM example"))
            self.assertFalse(check("WITH example AS (DELETE FROM items RETURNING *) SELECT * FROM example"))
            self.assertFalse(check("SELECT 1 INTO example"))

    def test_mixed_command_requires_a_decision(self):
        self.permission = dict(subtype="can_use_tool",tool_name="Bash",
                               input={"command":"git status && git add example.py"})
        with patch("approvals.WAIT_SECONDS", 0):
            claude_local.run(self.store,self.job,Event())
        proc = self.start.return_value.__enter__.return_value
        reply = json.loads(proc.stdin.write.call_args.args[0])["response"]["response"]
        self.assertEqual(reply["behavior"], "deny")

    def test_evidence_only_consolidates_a_blocked_answer_and_plans_without_more_lookups(self):
        self.plan_call = 3
        self.denied = True
        claude_local.run(self.store,self.job,Event())
        card, = self.store.board()["cases"]
        self.denied = False
        resume = self.store.request(self.pid,card["revision"],"resume",card["chat"]["id"],True,
                                    workflow=planning.WORKFLOW,assignment=SPEC,evidence_only=True)
        plan = claude_local.run(self.store,resume,Event())
        claude_local.run(self.store,plan,Event())
        updated, = self.store.board()["cases"]
        self.assertEqual(updated["workflow"]["state"],"decision")
        self.assertEqual([a["chat"] for a in updated["attempts"]], [card["chat"]["id"]]*3)
        for call in self.start.call_args_list[1:]:
            args = call.args[0]
            self.assertIn("--strict-mcp-config",args)
            self.assertEqual(args[args.index("--tools")+1],"")

    def test_project_turns_resume_one_session_and_only_approval_enables_edits(self):
        self.store.edit_skill("plan", 0, "Verify the input with the local tools")
        plan = claude_local.run(self.store,self.job,Event())
        self.assertIsNotNone(plan,self.store.board()["cases"][0]["attempts"])
        claude_local.run(self.store,plan,Event())
        proc = self.start.return_value.__enter__.return_value
        prompt = json.loads(proc.stdin.write.call_args.args[0])["message"]["content"]
        self.assertIn("Verify the input with the local tools", prompt)
        self.assertIn("Resultado de prueba.", prompt)
        card = self.store.board()["cases"][0]
        self.assertEqual(card["workflow"]["state"],"decision")
        # Plans from the old launcher live under the per-chat working directory.
        legacy = self.store.root/"claude"/plan["chat"]/"work"
        self.transcript.rename(self.transcript_path(legacy, plan["chat"]))
        job = self.store.implement(self.pid,card["revision"],plan["id"],plan["chat"])
        claude_local.run(self.store,job,Event())
        attempts = self.store.board()["cases"][0]["attempts"]
        self.assertEqual([(t["state"], t["chat"]) for t in attempts],[("completed",plan["chat"])]*3)
        self.assertEqual(len({t["turn"] for t in attempts}),3)
        for call, mode in zip(self.start.call_args_list,["default","default","acceptEdits"]):
            args = call.args[0]
            self.assertEqual(call.kwargs["cwd"],self.repo)
            self.assertNotIn("ANTHROPIC_API_KEY",call.kwargs["env"])
            self.assertEqual(args[args.index("--permission-mode")+1],mode)
            self.assertEqual(args[args.index("--setting-sources")+1],"user")
            self.assertNotIn("--strict-mcp-config",args)
            self.assertNotIn("--safe-mode",args)
            self.assertNotIn("--dangerously-skip-permissions",args)
            if mode == "default":
                tools = args[args.index("--tools")+1].split(",")
                self.assertIn("Read", tools)
                self.assertTrue({"Edit","Write","Agent"}.isdisjoint(tools))
                guard = json.loads(args[args.index("--settings")+1])["hooks"]["PreToolUse"][0]
                for name in ("mcp__bigquery__execute_bq_sql","mcp__claude_ai_Linear__RetrieveEntities"):
                    self.assertNotRegex(name,guard["matcher"])
                for name in ("mcp__composer__clear_task_instances","mcp__claude_ai_Slack__slack_send_message",
                             "mcp__bigquery__execute_bq_sql_write","mcp__other__execute_bq_sql"):
                    self.assertRegex(name,guard["matcher"])

    def test_denial_stops_before_plan_and_external_turn_invalidates_readback(self):
        self.denied = True
        self.assertIsNone(claude_local.run(self.store,self.job,Event()))
        card = self.store.board()["cases"][0]
        self.assertEqual(card["chat"]["state"],"blocked")
        attempt, = card["attempts"]
        self.assertEqual(attempt["denied_tools"],["mcp__demo__details","Bash"])
        self.assertEqual(attempt["partial_answer"],"Resultado de prueba.")
        self.assertNotIn("internal",json.dumps(attempt))
        self.assertIsNone(card["workflow"]["planning"])
        check = self.store.request(self.pid,card["revision"],"inspect",card["chat"]["id"])
        claude_local.verify(self.store,check)
        # Native Claude may flush bookkeeping after the original receipt was recorded.
        with self.transcript.open("a") as out:
            for kind in ("tools-used","api-request-route","permission-mode","cost-state"):
                out.write(json.dumps(dict(type=kind,sessionId=card["chat"]["id"]))+"\n")
        claude_local.verify(self.store,check)
        with self.transcript.open("a") as out:
            out.write('{"type":"user"}\n')
        with self.assertRaises(claude_local.Blocked):
            claude_local.verify(self.store,check)
        self.assertEqual(self.start.call_count,1)

    def test_inspection_recovers_only_the_final_response_from_a_verified_legacy_denial(self):
        chat,turn = str(uuid.uuid4()),str(uuid.uuid4())
        path = self.transcript_path(self.repo,chat)
        def line(role, *blocks):
            return json.dumps(dict(sessionId=chat, type=role, uuid=turn if role=="assistant" else None,
                                   message=dict(model=SPEC["model"],content=blocks)))+"\n"
        error = dict(type="tool_result",is_error=True,content="Permission for this tool use was denied.")
        path.write_text(json.dumps(dict(type="session-owner",sessionId=chat,accountUuid="operator"))+"\n" +
                        line("assistant",dict(type="tool_use",name="old",id="o")) +
                        line("user",dict(error,tool_use_id="o")) +
                        line("user",dict(type="text",text="New request")) +
                        line("assistant",dict(type="tool_use",name="mcp__demo__lookup",id="t")) +
                        line("user",dict(error,tool_use_id="t")) +
                        line("assistant",dict(type="text",text="Partial report")))
        directory = self.store.root/"claude"/chat
        checksum = claude_local.readback(directory,chat,turn,SPEC,native=True,repo=self.repo)
        self.store.update(self.job,"running",chat=chat)
        self.store.update(self.job,"blocked",turn=turn,verified=True,receipt="cli-local:"+checksum)
        with path.open("a") as log:
            log.write(line("user",dict(type="text",text="External request")))
        card, = self.store.board()["cases"]
        job = self.store.request(self.pid,card["revision"],"inspect",chat)
        claude_local.inspect(self.store,job)
        attempt, = self.store.board()["cases"][0]["attempts"]
        self.assertEqual(attempt["partial_answer"],"Partial report")
        self.assertEqual(attempt["denied_tools"],["mcp__demo__lookup"])
        self.start.assert_not_called()
        with self.assertRaises(claude_local.Blocked):
            claude_local.readback(directory,chat,turn,SPEC,checksum,True,self.repo,resume=True)
        with path.open("a") as log:
            log.write(json.dumps(dict(sessionId=chat,type="assistant",uuid=str(uuid.uuid4()),
                                     message=dict(model=SPEC["model"],stop_reason="end_turn")))+"\n")
        self.agents.return_value.stdout = json.dumps([dict(sessionId=chat,status="busy")])
        resume = self.store.request(self.pid,card["revision"],"resume",chat,True,workflow=planning.WORKFLOW,assignment=SPEC)
        claude_local.run(self.store,resume,Event())
        self.start.assert_not_called()
        self.agents.return_value.stdout = b"[]"
        card, = self.store.board()["cases"]
        resume = self.store.request(self.pid,card["revision"],"resume",chat,True,workflow=planning.WORKFLOW,assignment=SPEC)
        plan = claude_local.run(self.store,resume,Event())
        self.assertEqual(plan["chat"],chat)
        args = self.start.call_args.args[0]
        self.assertEqual(args[args.index("--resume")+1],str(path))

    def test_claude_host_replies_to_the_exact_tool_call_and_opens_its_session(self):
        self.job["activity"] = Activity()
        self.permission = dict(subtype="can_use_tool",tool_name="mcp__fixture__query",
                               input={"query":"SELECT 1"})
        stop = Event()
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(claude_local.run,self.store,self.job,stop)
            try:
                for _ in range(200):
                    item = self.store.permissions.snapshot().get(self.pid)
                    if item or future.done():
                        break
                    stop.wait(.01)
                self.assertIsNotNone(item)
                snapshot = self.job["activity"].snapshot()
                self.assertEqual(snapshot["draft"],"Next step")
                progress = snapshot["events"]
                self.assertEqual([e["text"] for e in progress],["Bash","Checking sample","Read"])
                self.assertNotIn("private",json.dumps(progress))
                self.assertEqual(item["tool"],self.permission["tool_name"])
                self.assertEqual(item["arguments"],self.permission["input"])
                decision = {k:item[k] for k in ("id","chat","attempt","token")}
                self.assertTrue(self.store.permissions.answer(self.store,dict(decision,allow=True)))
                plan = future.result(timeout=5)
            finally:
                stop.set()
        proc = self.start.return_value.__enter__.return_value
        reply = json.loads(proc.stdin.write.call_args.args[0])["response"]
        self.assertEqual(reply["request_id"],"fixture")
        self.assertEqual(reply["response"],dict(behavior="allow",updatedInput=self.permission["input"]))
        self.permission = None
        claude_local.run(self.store,plan,Event())
        with patch.object(Center,"refresh_codex"), patch("server.subprocess.run") as launch:
            center = Center(self.store)
            center.desktop(dict(id=self.pid,chat=self.transcript.stem))
            self.assertEqual(launch.call_args.args[0],[str(claude_local.BINARY),"--desktop","--resume",
                                                     self.transcript.stem])
            self.assertEqual(launch.call_args.kwargs["cwd"],self.repo)
