"""Outgoing comments with synthetic local service boundaries."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import comments
from ledger import Conflict, Ledger
from snapshots import Invalid
from test_center import local_server, request, sample


URLS = dict(PR="https://github.com/demo/repo/pull/2", Linear="https://linear.app/demo/issue/DEMO-1",
            Slack="https://demo.slack.com/archives/C123/p1680100001000444?thread_ts=1680100000.000123&cid=C123")


class CommentTest(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Ledger(Path(directory.name)/"personal")
        self.store.interactive = True
        pid = self.store.observe(sample(links=URLS))
        self.draft = dict(id=pid, revision=1, service="GitHub", text="@example\n**Hello** $(echo demo)")

    def confirm(self):
        preview = comments.submit(self.store, self.draft)
        self.assertEqual(preview["text"], self.draft["text"])
        self.assertEqual(preview["url"], URLS.get(self.draft["service"], URLS["PR"]))
        return dict(self.draft, token=preview["token"], confirmed=True)

    def test_github_binds_preview_and_claims_one_submission(self):
        user = dict(login="tester", id=2)
        posts = []

        def gh(args, **kwargs):
            if "user" in args:
                result = user
            elif "repos/demo/repo/pulls/2" in args:
                result = dict(id=44, html_url=URLS["PR"])
            else:
                posts.append((args, json.loads(kwargs["input"])))
                result = dict(id=73, user=user, body=self.draft["text"])
            return CompletedProcess(args, 0, stdout=json.dumps(result).encode())

        with patch("comments.subprocess.run", side_effect=gh):
            body = self.confirm()
            with self.assertRaises(Conflict):
                comments.submit(self.store, dict(body, text="changed"))
            user["id"] = 8
            with self.assertRaises(Conflict):
                comments.submit(self.store, body)
            user["id"] = 2
            self.assertFalse(posts)

            def submit(_):
                try:
                    return comments.submit(self.store, body)["url"]
                except Conflict:
                    return None

            with ThreadPoolExecutor(4) as pool:
                self.assertEqual(list(filter(None, pool.map(submit, range(4)))), [URLS["PR"]+"#issuecomment-73"])
            (args, data), = posts
            self.assertIn("repos/demo/repo/issues/2/comments", args)
            self.assertEqual(data, {"body":self.draft["text"]})

    def test_linear_uncertain_post_is_not_repeated_after_restart(self):
        self.draft["service"] = "Linear"
        issue = "00000000-0000-4000-8000-000000000001"
        writes = []

        @contextmanager
        def mcp(service):
            def call(tool, **params):
                if tool == "get_user":
                    return dict(name="tester", id=2)
                if tool == "get_issue":
                    return dict(id=issue, identifier="DEMO-1", url=URLS["Linear"]+"/slug")
                writes.append((tool,params))
                raise TimeoutError()
            yield call, {"save_comment"}

        with patch("comments.mcp", mcp):
            body = self.confirm()
            with self.assertRaises(Conflict):
                comments.submit(self.store, body)
            restarted = Ledger(self.store.root)
            restarted.interactive = True
            restarted.observe(sample(age=5,links=URLS))
            with self.assertRaises(Conflict):
                comments.submit(restarted, dict(self.draft,revision=2))
        self.assertEqual(writes, [("save_comment",dict(issueId=issue, body=self.draft["text"]))])

    def test_slack_verifies_workspace_and_reads_back_thread_reply(self):
        self.draft["service"] = "Slack"
        calls = []
        host = "https://other.slack.com/"
        root = "1680100000.000123"
        reply = "1680111111.111111"

        @contextmanager
        def mcp(service):
            def call(tool, **params):
                calls.append((tool,params))
                if tool == "slack_auth_test":
                    return dict(team_id="T100", user_id="U100", url=host)
                if tool == "slack_read_message":
                    return dict(message=dict(ts=params["ts"], thread_ts=root, user="U100"))
                if tool == "slack_send_message":
                    return dict(ts=reply)
            yield call, {"slack_send_message"}

        with patch("comments.mcp", mcp), local_server(self.store.root.parent, False, interactive=True) as http:
            endpoint = "/api/comment"
            self.assertEqual(request(http)[1]["cases"][0]["destinations"]["Slack"], URLS["Slack"])
            self.assertEqual(request(http, self.draft, endpoint)[0], 409)
            self.assertEqual(calls, [("slack_auth_test",{})])
            host = "https://demo.slack.com/"
            status, preview = request(http, self.draft, endpoint)
            self.assertEqual(status, 202)
            self.assertEqual(preview["account"], "U100")
            self.assertEqual(preview["url"], URLS["Slack"])
            status, result = request(http, dict(self.draft, confirmed=True, token=preview["token"]), endpoint)
            self.assertEqual(status, 202)
        self.assertEqual([c for c in calls if c[0] == "slack_send_message"], [
            ("slack_send_message",dict(channel_id="C123",thread_ts=root,text=self.draft["text"]))])
        self.assertEqual(calls[-1][1]["ts"], reply)
        self.assertEqual(result["url"], URLS["Slack"].replace("1680100001000444", "1680111111111111"))

    def test_rejects_unlinked_destinations_and_stale_cases_before_service_access(self):
        unlinked = self.store.observe(sample(1,links={}))
        with patch("comments.connection") as connect:
            for change in [dict(url=URLS["PR"]), dict(id=unlinked), dict(revision=2), dict(confirmed=True)]:
                with self.subTest(change=change), self.assertRaises(Invalid):
                    comments.submit(self.store, dict(self.draft, **change))
            self.store.interactive = False
            with self.assertRaises(Invalid):
                comments.submit(self.store, self.draft)
            connect.assert_not_called()
