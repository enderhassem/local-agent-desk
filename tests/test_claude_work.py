"""Native Claude workflow with the CLI and its transcript in a disposable profile."""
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

import claude_local
from ledger import Ledger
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
        self.start = fixtures.enter_context(patch("claude_local.subprocess.Popen"))
        proc = self.start.return_value.__enter__.return_value
        proc.returncode = 0
        proc.communicate.side_effect = self.respond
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

    def transcript_path(self, cwd, chat):
        project = re.sub("[^A-Za-z0-9]","-",str(cwd.resolve()))
        path = self.root/".claude"/"projects"/project/(chat+".jsonl")
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def respond(self, prompt, timeout):
        args, options = self.start.call_args.args[0], self.start.call_args.kwargs
        if "--resume" in args:
            path = Path(args[args.index("--resume")+1])
        else:
            chat = args[args.index("--session-id")+1]
            path = self.transcript_path(options["cwd"],chat)
        self.transcript = path
        chat, turn = path.stem, str(uuid.uuid4())
        mode = args[args.index("--permission-mode")+1]
        answer = planning.DEMO_PLAN if self.start.call_count == 2 else "Resultado de prueba."
        message = dict(model=SPEC["model"],content=[dict(type="text",text=answer)])
        with path.open("a") as out:
            out.write(json.dumps(dict(type="assistant",uuid=turn,sessionId=chat,message=message))+"\n")
        stream = [
            dict(type="system",subtype="init",model=SPEC["model"],permissionMode=mode,
                 tools=["Bash","Read"],mcp_servers=[{"name":"fixture"}]),
            dict(type="assistant",message=dict(content=[dict(type="tool_use",name="Bash")])),
            dict(type="assistant",uuid=turn,message=message),
            dict(type="result",subtype="success",result=answer,is_error=False,
                 permission_denials=[{"tool_name":"Bash"}] if self.denied else []),
        ]
        return "\n".join(json.dumps(dict(e,session_id=chat)) for e in stream).encode(), b""

    def test_project_turns_resume_one_session_and_only_approval_enables_edits(self):
        self.store.edit_skill("plan", 0, "Verify the input with the local tools")
        plan = claude_local.run(self.store,self.job,Event())
        self.assertIsNotNone(plan,self.store.board()["cases"][0]["attempts"])
        claude_local.run(self.store,plan,Event())
        proc = self.start.return_value.__enter__.return_value
        prompt = proc.communicate.call_args.args[0].decode()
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
        for call, mode in zip(self.start.call_args_list,["plan","plan","acceptEdits"]):
            args = call.args[0]
            self.assertEqual(call.kwargs["cwd"],self.repo)
            self.assertNotIn("ANTHROPIC_API_KEY",call.kwargs["env"])
            self.assertEqual(args[args.index("--permission-mode")+1],mode)
            self.assertEqual(args[args.index("--setting-sources")+1],"user")
            self.assertNotIn("--strict-mcp-config",args)
            self.assertNotIn("--safe-mode",args)
            self.assertNotIn("--dangerously-skip-permissions",args)

    def test_denial_stops_before_plan_and_external_turn_invalidates_readback(self):
        self.denied = True
        self.assertIsNone(claude_local.run(self.store,self.job,Event()))
        card = self.store.board()["cases"][0]
        self.assertEqual(card["chat"]["state"],"blocked")
        check = self.store.request(self.pid,card["revision"],"inspect",card["chat"]["id"])
        claude_local.verify(self.store,check)
        with self.transcript.open("a") as out:
            out.write('{"type":"user"}\n')
        with self.assertRaises(claude_local.Blocked):
            claude_local.verify(self.store,check)
        self.assertEqual(self.start.call_count,1)
