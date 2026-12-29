from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import claude_local
from ledger import Ledger
import planning
from test_center import CHAT, sample
from test_claude_work import SPEC


class PartialResultTest(TestCase):
    def test_recover_only_the_matching_blocked_turn_and_keep_it_in_resume_context(self):
        with TemporaryDirectory() as tmp:
            store = Ledger(Path(tmp))
            store.interactive = True
            store.repo = Path(tmp)
            store.claude = claude_local.ClaudeCode()
            pid = store.observe(sample())
            job = store.request(pid, 1, "investigate", None, True, workflow=planning.WORKFLOW, assignment=SPEC)
            store.update(job, "running", chat=CHAT)
            store.update(job, "blocked", turn="first", verified=True, receipt="cli-local:original")
            before = store.board()["cases"][0]
            identity = (job["id"], CHAT, "first", "cli-local:original")
            tools = ["mcp__demo__read"]
            answer = "Markdown\n" * 600
            for index, other in enumerate([job["id"] + 1, "another-chat", "next", "cli-local:another"]):
                mismatch = list(identity)
                mismatch[index] = other
                self.assertFalse(store.backfill_partial(*mismatch, tools, answer))
            self.assertTrue(store.backfill_partial(*identity, tools, answer))
            self.assertFalse(store.backfill_partial(*identity, tools, "replacement"))

            card = Ledger(store.root, read_only=True).board()["cases"][0]
            self.assertEqual(card["revision"], before["revision"])
            self.assertEqual(card["workflow"], before["workflow"])
            self.assertEqual(card["attempts"], [dict(before["attempts"][0], denied_tools=tools, partial_answer=answer)])
            resume = store.request(pid, card["revision"], "resume", CHAT, True,
                                   workflow=planning.WORKFLOW, assignment=SPEC)
            attempt, = resume["context"]["attempts"]
            self.assertEqual((attempt["state"], attempt["partial_answer"], attempt["denied_tools"]),
                             ("blocked", answer, tools))
