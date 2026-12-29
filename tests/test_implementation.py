"""An explicit authorization operates inside one disposable Git checkout."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import planning
from server import Center
from test_center import CHAT, command, local_server, request, sample
from test_work import wait_for_agent, work_request
from ledger import Ledger
from workspace import git


def setup(root):
    source = root / "source"
    source.mkdir()
    git(source, "init", "-q")
    (source / "example").write_text("initial")
    git(source, "add", "example")
    git(source, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
        "commit", "-m", "Set up fixture")
    (source / "example").write_text("personal changes")
    store = Ledger(root / "personal")
    (store.root / "repositories.json").write_text(json.dumps({"default":str(source)}))
    store.observe(sample(age=7200))
    return source


def profile(center):
    center.store.checked.add("codex")
    center.store.codex_route = "fixture"


def respond(store, job, stop):
    repo = Path(job["repo"])
    assert repo.is_dir() and "example" in git(repo,"ls-files")
    assert job["chat"] == (None if job["action"] == "investigate" else CHAT)
    prior = {"plan":("investigate","resume"), "implement":("plan",), "resume":("implement",)}
    if job["action"] in prior:
        assert job["previous"] in prior[job["action"]]
    store.update(job, "running", chat=CHAT, turn=job["action"])
    if job["action"]=="implement":
        assert job["plan"] == json.loads(planning.DEMO_PLAN)
        (repo / "example").write_text("local change")
    answer = planning.DEMO_PLAN if job["action"]=="plan" else "Local"
    return store.update(job,"completed",verified=True,note=answer)


class Implementation(TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.source=setup(self.root)
        auth=patch.object(Center,"refresh_codex",profile)
        auth.start()
        self.addCleanup(auth.stop)
        runner=patch("codex_local.run",side_effect=respond)
        self.run_mock=runner.start()
        self.addCleanup(runner.stop)

    def start(self):
        return local_server(self.root,False,interactive=True)

    def authorize(self, http):
        card = request(http)[1]["cases"][0]
        if not card["attempts"]:
            self.assertEqual(request(http, work_request(card))[0],202)
            wait_for_agent(http)
            card=request(http)[1]["cases"][0]
        self.assertEqual(card["workflow"]["state"],"decision",card["reason"])
        return dict(id=card["id"],revision=card["revision"],chat=CHAT,planning=card["workflow"]["planning"],
                    confirmed=True, execute=True)

    def test_authorization_reserves_once_on_the_original_chat_and_old_chat_can_resume(self):
        with self.start() as http:
            body=self.authorize(http)
            self.assertEqual((Path(request(http)[1]["cases"][0]["repo"])/"example").read_text(),"initial")
            self.assertEqual(self.run_mock.call_count,2)
        with self.start() as http:
            def send(data):
                return request(http,data,"/api/decision")[0]
            for bad in [dict(body,chat=CHAT[:-1]+"9"),dict(body,planning=100),dict(body,execute=False),
                        dict(body,repo="/tmp"),dict(body,confirmed=False),dict(body,plan="different")]:
                self.assertIn(send(bad),(400,409))
            with ThreadPoolExecutor(4) as pool:
                self.assertCountEqual(list(pool.map(send,[body]*4)),[202,409,409,409])
            wait_for_agent(http)
            card = request(http)[1]["cases"][0]
            self.assertEqual(card["workflow"]["state"],"review")
            self.assertEqual(card["attempts"][0]["action"],"implement")
            self.assertEqual(len({a["chat"] for a in card["attempts"]}),1)
            self.assertEqual((Path(card["repo"])/"example").read_text(),"local change")
            self.assertEqual((self.source/"example").read_text(),"personal changes")
            self.assertIsNone(card["pending"])
            with http.center.store.db(True) as db:
                db.execute("UPDATE attempts SET started=started-864000")
        with self.start() as http:
            card=request(http)[1]["cases"][0]
            self.assertIn("resume", card["actions"])
            self.assertEqual(request(http,dict(command(card,"resume"),assignment=card["assignment"],
                                               workflow=planning.WORKFLOW))[0],202)
            wait_for_agent(http)
            resumed=request(http)[1]["cases"][0]
            self.assertEqual(resumed["chat"]["id"],CHAT)
            self.assertEqual(resumed["workflow"]["state"],"decision")

    def test_no_review_without_git_changes(self):
        with self.start() as http:
            body=self.authorize(http)
            def no_change(store,job,stop):
                store.update(job,"running",turn="third")
                store.update(job,"completed",verified=True,note="Done")
            self.run_mock.side_effect=no_change
            self.assertEqual(request(http,body,"/api/decision")[0],202)
            wait_for_agent(http)
            self.assertEqual(request(http)[1]["cases"][0]["workflow"]["state"],"incomplete")

    def test_setup_failure_preserves_plan_and_requires_another_explicit_click(self):
        with self.start() as http:
            body=self.authorize(http)
            file=Path(request(http)[1]["cases"][0]["repo"])/"example"
            file.write_text("pending changes")
            self.assertEqual(request(http,body,"/api/decision")[0],202)
            wait_for_agent(http)
            card=request(http)[1]["cases"][0]
            self.assertEqual(card["attempts"][0]["state"],"blocked")
            self.assertEqual(card["workflow"]["planning"],body["planning"])
            self.assertEqual(file.read_text(),"pending changes")
            self.assertEqual(self.run_mock.call_count,2)
            file.write_text("initial")
            self.assertEqual(request(http,body,"/api/decision")[0],409)
            self.assertEqual(request(http,self.authorize(http),"/api/decision")[0],202)
            wait_for_agent(http)
            self.assertEqual(file.read_text(),"local change")
