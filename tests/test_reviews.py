"""Drive explicit reviews through the local server with synthetic PRs and provider transports."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import claude_local
import codex_local
import external_reviews
from ledger import Conflict, Ledger
from providers import DEFAULT
from server import Center
import reviews
from snapshots import utc
from test_center import CHAT, local_server, request
from test_codex import RepositoryProvider
from test_work import wait_for_agent

HEAD = "a"*40
BASE = "b"*40


def pr(sha=HEAD,age=90,**updates):
    return dict(source="github", observed_at=utc(time.time()-age), priority="unknown", title="Example",
                scope=dict(kind="pr", repo="example/project", number=7, sha=sha),
                status="working", stage="review", evidence="Review requested", **updates)


class Reviews(TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        self.store = Ledger(self.root / "personal")
        (self.root / ".git").mkdir()
        (self.store.root / "repositories.json").write_text(json.dumps(
            dict(default=str(self.root),github=["example/project"])))
        for rel in ("skill/SKILL.md","skill/references/evidence.md","skill/references/pipeline.md",
                    "software-development/references/ticket-scope.md"):
            path = self.root/rel
            path.parent.mkdir(exist_ok=True,parents=True)
            path.write_text("Example guide")
        stack.enter_context(patch("reviews.SKILL",self.root/"skill/SKILL.md"))
        self.rpc = RepositoryProvider()
        def profile(center):
            center.store.checked.add("codex")
            center.store.codex_route = codex_local.route_identity(self.rpc.call("account/read"))
        stack.enter_context(patch.object(Center,"refresh_codex",profile))
        stack.enter_context(patch("codex_local.connect", self.rpc.client))
        self.target = stack.enter_context(patch("review_source.target", return_value=dict(head=HEAD,base=BASE)))
        self.checkout = stack.enter_context(patch("review_source.prepare",side_effect=self.checkout_pr))

    def checkout_pr(self,store,job):
        Path(job["repo"]).mkdir(parents=True)
        return dict(self.target.return_value,merge_base="c"*40)

    def start(self):
        return local_server(self.root,False,interactive=True)

    def answer(self,head=HEAD):
        self.rpc.diagnosis = json.dumps(dict(head=head,base=BASE,skill=str(reviews.SKILL),
            verdict="One issue",summary="Example",limitations="Synthetic",
            findings=[dict(title="Missing index",body="Example evidence",draft="Check the index.")]))

    def submit(self,http,card,**changes):
        body = dict(id=card["id"],revision=card["revision"],confirmed=True,assignment=DEFAULT)
        return request(http,dict(body,**changes),"/api/review")

    def test_single_private_turn_keeps_monitor_and_repeats_on_new_head_after_restart(self):
        monitor = dict(id=str(uuid4()),state="completed")
        pid = self.store.observe(pr(chat=monitor))
        self.store.propose(pid,1,"review")
        self.answer()
        with self.start() as http:
            card, = request(http)[1]["cases"]
            self.assertEqual(card["actions"],[])
            self.assertFalse(card["review"]["reason"])
            for bad in (dict(prompt="ignored"),dict(confirmed=False),dict(assignment=dict(DEFAULT,model="other"))):
                self.assertEqual(self.submit(http,card,**bad)[0],400)
            with ThreadPoolExecutor(4) as pool:
                results = list(pool.map(lambda _: self.submit(http,card)[0],range(4)))
            self.assertCountEqual(results,[202,409,409,409])
            wait_for_agent(http)
            after, = request(http)[1]["cases"]
            self.assertEqual(after["chat"]["id"],monitor["id"])
            self.assertEqual(after["attempts"],[])
            self.assertIsNone(after["manual_request"])
            first, = after["review"]["history"]
            self.assertEqual(first["report"]["findings"][0]["draft"],"Check the index.")
            self.assertNotEqual(first["chat"],monitor["id"])
            self.assertEqual(self.store.review_target(pid,first["id"]),dict(head=HEAD,base=BASE))
            turn, = self.rpc.inputs
            self.assertEqual(turn["sandboxPolicy"]["type"],"readOnly")
            self.assertEqual(self.checkout.call_count,1)
            with patch("server.subprocess.run") as launch:
                self.assertEqual(request(http,dict(id=pid,chat=monitor["id"]),"/api/desktop")[0],409)
                self.assertEqual(request(http,dict(id=pid,chat=first["chat"]),"/api/desktop")[0],202)
                self.assertEqual(launch.call_count,1)
                self.assertEqual(launch.call_args.kwargs["cwd"],Path(self.rpc.repo))
                self.assertEqual(launch.call_args.args[0][-1],"codex://threads/"+first["chat"])
        # A new monitor observation owns the same PR but a different case key.
        new = "d"*40
        latest = self.store.observe(pr(new,age=10))
        self.target.return_value["head"] = new
        self.answer(new)
        self.rpc.previous = None
        self.rpc.inputs.clear()
        with patch("test_codex.CHAT",str(uuid4())), self.start() as http:
            card, = [c for c in request(http)[1]["cases"] if c.get("review")]
            self.assertEqual(card["id"],latest)
            self.assertEqual(self.submit(http,card)[0],202)
            wait_for_agent(http)
            card, = [c for c in request(http)[1]["cases"] if c.get("review")]
            history = card["review"]["history"]
            self.assertEqual([a["head"] for a in history],[new,HEAD])
            self.assertEqual(len({a["chat"] for a in history}),2)
            self.assertEqual(self.store.review_target(latest,history[0]["id"])["head"],new)
            with self.assertRaises(Conflict):
                self.store.review_target(latest,first["id"])

    def test_head_changed_during_review_preserves_report_but_cannot_publish(self):
        self.answer()
        pid = self.store.observe(pr())
        self.target.side_effect = lambda scope:dict(head="f"*40,base=BASE)
        with self.start() as http:
            self.assertEqual(self.submit(http,request(http)[1]["cases"][0])[0],202)
            wait_for_agent(http)
            item, = request(http)[1]["cases"][0]["review"]["history"]
            self.assertTrue(item["stale"])
            self.assertEqual(item["report"]["verdict"],"One issue")
            with self.assertRaises(Conflict):
                self.store.review_target(pid,item["id"])

    def test_external_activity_is_scoped_and_an_interrupted_snapshot_is_not_a_close(self):
        scope = pr()["scope"]
        store = self.store
        store.codex_route = codex_local.route_identity(self.rpc.call("account/read"))
        turn = dict(id=str(uuid4()), status="interrupted", completedAt=None,
                    items=[dict(type="userMessage", content=[dict(type="text",text=f"Review example/project PR #7 HEAD {HEAD}")])])
        def reader(method, **params):
            if method == "thread/read":
                return dict(thread=dict(self.rpc.call(method)["thread"],updatedAt=time.time(),status=dict(type="notLoaded")))
            if method == "thread/turns/list":
                return dict(data=[turn])
            if method == "thread/items/list":
                return dict(data=[dict(turnId=turn["id"],item=item,completedAtMs=1000) for item in [
                    dict(type="agentMessage",text="Checking branch"), dict(type="reasoning",text="private"),
                    dict(type="commandExecution",command="private",aggregatedOutput="private",status="completed")]])
            if method == "account/read":
                return self.rpc.call(method)
            raise AssertionError(method)
        with patch("codex_local.connect") as client:
            client.return_value.__enter__.return_value.call.side_effect = reader
            observed = external_reviews.read(store,CHAT,scope)
            self.assertEqual(observed["state"],"active")
            self.assertFalse(observed["reusable"])
            self.assertEqual([e["label"] for e in observed["events"]],["Comando","Codex"])
            self.assertEqual(observed["events"][-1]["text"],"Checking branch")
            self.assertNotIn("private",json.dumps(observed))
            for change in (dict(number=17),dict(sha=BASE),dict(repo="other/project")):
                self.assertIsNone(external_reviews.read(store,CHAT,dict(scope,**change)))
            turn.update(status="completed",completedAt=time.time())
            self.assertTrue(external_reviews.read(store,CHAT,scope)["reusable"])

    def test_external_close_frees_slot_and_only_explicit_repeat_resumes_the_same_turn(self):
        self.store.observe(pr(chat=dict(id=CHAT,state="active")))
        turn = str(uuid4())
        self.rpc.previous = dict(id=turn,status="completed",completedAt=time.time())
        self.answer()
        external = dict(chat=CHAT,turn=turn,assignment=DEFAULT,state="completed",reusable=True,
                        reason="",events=[],updated=time.time())
        reuse = dict(chat=CHAT,turn=turn)
        with patch("external_reviews.read",return_value=external):
            with self.start() as http:
                wait_for_agent(http)
                self.assertEqual(request(http)[1]["used"],0)
            with self.start() as http:
                card, = request(http)[1]["cases"]
                self.assertEqual(card["chat"]["state"],"completed")
                self.assertEqual(card["stage"],"review")
                self.assertEqual(self.submit(http,card,reuse=dict(reuse,prompt="anything"))[0],400)
                self.assertEqual(self.submit(http,card,reuse=dict(reuse,chat=str(uuid4())))[0],409)
                self.assertEqual(self.submit(http,card,reuse=dict(reuse,turn=str(uuid4())))[0],409)
                self.assertEqual(self.submit(http,card,reuse=reuse,assignment=dict(DEFAULT,effort="low"))[0],409)
                self.assertEqual(self.rpc.inputs,[])
                with ThreadPoolExecutor(3) as pool:
                    codes = list(pool.map(lambda _:self.submit(http,card,reuse=reuse)[0],range(3)))
                self.assertCountEqual(codes,[202,409,409])
                wait_for_agent(http)
                latest, = request(http)[1]["cases"][0]["review"]["history"]
                self.assertEqual((latest["state"],latest["chat"]),("completed",CHAT))
                self.assertIsNotNone(latest["report"])
                submitted, = self.rpc.inputs
                self.assertEqual(submitted["threadId"],CHAT)
                self.assertEqual(submitted["sandboxPolicy"]["type"],"readOnly")
                self.store.observe(pr(age=1,chat=dict(id=CHAT,state="completed")))

    def test_turn_changed_after_confirmation_does_not_send_or_start_another_chat(self):
        self.store.observe(pr(chat=dict(id=CHAT,state="completed")))
        reuse = dict(chat=CHAT,turn=str(uuid4()))
        self.rpc.previous = dict(id=str(uuid4()),status="inProgress")
        observed = dict(reuse,state="completed",assignment=DEFAULT,reusable=True,updated=time.time())
        with patch("external_reviews.read",return_value=observed), self.start() as http:
            card, = request(http)[1]["cases"]
            self.assertEqual(self.submit(http,card,reuse=reuse)[0],202)
            wait_for_agent(http)
            last, = request(http)[1]["cases"][0]["review"]["history"]
            self.assertEqual(last["state"],"blocked")
            self.assertEqual(self.rpc.inputs,[])

    def test_monitor_blocks_review_then_only_the_matching_review_can_be_cancelled(self):
        chat = str(uuid4())
        pid = self.store.observe(pr(chat=dict(id=chat,state="active")))
        with self.start() as http:
            card, = request(http)[1]["cases"]
            self.assertEqual(self.submit(http,card)[0],409)
            self.store.observe(pr(age=45,chat=dict(id=chat,state="completed")))
            entered, release = Event(), Event()
            def wait(store,job):
                entered.set()
                release.wait(4)
                return self.checkout_pr(store,job)
            self.checkout.side_effect = wait
            try:
                spec = dict(provider="claude",model="claude-opus-5-6",effort="medium")
                with patch.object(http.center.store,"claude",claude_local.ClaudeCode()):
                    code, result = self.submit(http,request(http)[1]["cases"][0],assignment=spec)
                    self.assertEqual(code,202)
                    self.assertTrue(entered.wait(1))
                    card, = request(http)[1]["cases"]
                    self.assertEqual(card["review"]["history"][0]["assignment"],spec)
                    self.assertEqual(self.submit(http,card)[0],409)
                    cancel = dict(id=pid,revision=card["revision"],attempt=result["attempt"],confirmed=True)
                    self.assertEqual(request(http,dict(cancel,attempt=999),"/api/review/cancel")[0],409)
                    self.assertEqual(request(http,cancel,"/api/review/cancel")[0],202)
            finally:
                release.set()
            wait_for_agent(http)
            card, = request(http)[1]["cases"]
            self.assertEqual(card["review"]["history"][0]["state"],"cancelled")
            self.assertEqual(card["chat"]["id"],chat)
