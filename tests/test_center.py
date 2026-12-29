from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import tempfile
import threading
import time
from unittest import TestCase
from unittest.mock import patch

from demo import fixtures
from ledger import Conflict, Ledger
from server import Center, main, serve
from snapshots import Invalid, ingest, utc

CHAT = "00000000-0000-4000-8000-000000000001"


def sample(index=0, age=60, **changes):
    item = next(fixtures())
    item["scope"].update(env="staging", dag=f"sample_{index}", run="scheduled__2025-01-01T00:00:00+00:00")
    item.update(observed_at=utc(time.time() - age))
    item.update(changes)
    return item


def command(case, action="investigate"):
    return dict(id=case["id"], revision=case["revision"], chat=case.get("chat", {}).get("id"),
                action=action, confirmed=True)


class LocalTest(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.allowed = {("staging", f"sample_{i}") for i in range(10)}
        self.store = Ledger(self.root / "personal", allowed=self.allowed)

    def card(self):
        return self.store.board()["cases"][0]

    def test_same_problem_across_connections_has_one_winner(self):
        pid = self.store.observe(sample())
        other = Ledger(self.store.root, allowed=self.allowed)

        def submit(i):
            try:
                return (self.store if i%2 else other).request(pid, 1, "investigate", None)["id"]
            except Conflict:
                return None

        with ThreadPoolExecutor(12) as pool:
            results = list(pool.map(submit, range(32)))
        self.assertEqual(sum(r is not None for r in results), 1)
        self.assertEqual(len(self.card()["attempts"]), 1)
        with self.assertRaises(Conflict):
            other.request(pid, self.card()["revision"], "investigate", None)

    def test_limit_counts_unknown_and_known_monitor_while_racing(self):
        self.store.observe(sample(9, chat=dict(id=CHAT, state="active")))
        job = self.store.request(self.store.observe(sample(8)), 1, "investigate", None)
        self.store.update(job, "unknown")
        ids = [self.store.observe(sample(i)) for i in range(8)]

        def submit(pid):
            try:
                return self.store.request(pid, 1, "investigate", None)
            except Conflict:
                return None

        with ThreadPoolExecutor(8) as pool:
            accepted = list(filter(None, pool.map(submit, ids)))
        self.assertEqual(len(accepted), 3)
        self.assertEqual(self.store.board()["used"], 5)
        self.store.update(accepted[0], "cancelled")
        self.assertEqual(self.store.board()["used"], 4)

    def test_monitor_identity_and_older_observations_cannot_be_lost(self):
        item = sample(chat=dict(id=CHAT, state="active"))
        with patch("snapshots.ROOT", self.root):
            pid = ingest(item)
            self.assertEqual(ingest(item), pid)
            self.assertEqual(self.card()["chat"]["state"], "active")
            ingest(sample(age=40))
            with self.assertRaises(Invalid):
                ingest(sample(age=50, status="validated", stage="validated", validation="synthetic"))
        c = self.card()
        self.assertEqual((c["chat"]["id"], c["chat"]["state"], c["actions"]), (CHAT, "unknown", []))
        self.assertEqual(c["attempts"], [])
        for action in ("cancel", "resume", "inspect", "investigate"):
            with self.assertRaises(Conflict):
                self.store.request(pid, c["revision"], action, CHAT)
        with self.assertRaises(Invalid):
            self.store.observe(sample(1, chat=item["chat"]))

    def test_stale_active_observation_keeps_a_slot_without_claiming_liveness(self):
        self.store.observe(sample(age=3600, chat=dict(id=CHAT, state="active")))
        self.assertEqual(self.card()["chat"]["state"], "unknown")
        self.assertEqual(self.store.board()["used"], 1)
        self.store.observe(sample(chat=dict(id=CHAT, state="completed")))
        self.assertEqual(self.store.board()["used"], 0)
        self.assertEqual(self.card()["actions"], [])

    def test_exact_scope_and_timestamp_are_required_for_personal_mode(self):
        item = sample()
        self.store.observe(item)
        c = self.card()
        with self.assertRaises(Invalid):
            Center(self.store).action(dict(command(c), confirmed=False))
        self.store.observe(sample(age=5))
        with self.assertRaises(Conflict):
            Center(self.store).action(command(c))
        for candidate in (sample(1, age=3600), sample(12),
                          sample(scope=dict(item["scope"], env="prod"))):
            pid = self.store.observe(candidate)
            with self.assertRaises(Conflict):
                self.store.request(pid, 1, "investigate", None)

    def test_separate_tasks_and_pr_revisions(self):
        item = sample()
        first = self.store.observe(item)
        second = self.store.observe(sample(scope=dict(item["scope"], task="other")))
        pr = list(fixtures())[6]
        third = self.store.observe(pr)
        fourth = self.store.observe(dict(pr, scope=dict(pr["scope"], sha="a"*40)))
        self.assertEqual(len({first, second, third, fourth}), 4)
        with self.assertRaises(Conflict):
            self.store.request(third, 1, "investigate", None)

    def test_validated_requires_evidence_and_matching_status(self):
        for kwargs in (dict(stage="merge", status="validated", validation="merge"),
                       dict(stage="validated", status="validated"), dict(stage="validated")):
            with self.assertRaises(Invalid):
                self.store.observe(sample(**kwargs))
        self.store.observe(sample(stage="validated", status="validated", validation="dos lotes verificados"))
        self.assertEqual(self.card()["actions"], [])

    def test_links_and_input_boundaries(self):
        links = {"DAG":"https://sandbox.composer.googleusercontent.com/dags/sample/grid",
                 "Slack":"https://sandbox.slack.com/archives/C000000/p11111111111111",
                 "Linear":"https://linear.app/sample/issue/TEST-1",
                 "PR":"https://github.com/sample/test/pull/12",
                 "PagerDuty":"https://sample.pagerduty.com/incidents/PSAMPLE",
                 "CI":"https://github.com/sample/test/actions/runs/12"}
        self.store.observe(sample(links=links))
        self.assertEqual(self.card()["links"], links)
        for changes in (dict(links={"PR":"https://github.com@host.invalid/r/p/pull/1"}),
                        dict(links={"Slack":"javascript:alert(1)"}),
                        dict(links={"DAG":links["DAG"]+"?access_token=fake"}),
                        dict(links={"CI":"https://github.com/a/b/../../logout"}),
                        dict(prompt="free form"), dict(source="other"), dict(signals={"task":"$(echo x)"}),
                        dict(scope=dict(sample()["scope"], dag="../bad")), dict(observed_at="tomorrow"),
                        dict(chat=dict(id="xxx", state="active"))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.store.observe(sample(1, **changes))

    def test_only_server_owner_marks_unfinished_attempts_unknown(self):
        with serve(self.root, demo=False, allowed=self.allowed) as http:
            pid = self.store.observe(sample())
            job = self.store.request(pid, 1, "investigate", None)
            self.store.update(job, "running", chat=CHAT, turn="t1")
            with self.assertRaises(Conflict):
                with serve(self.root):
                    self.fail("two server owners")
            self.assertEqual(http.center.store.board()["cases"][0]["chat"]["state"], "running")
        with serve(self.root, demo=False) as restarted:
            board = restarted.center.store.board()
            self.assertEqual(board["used"], 1)
            case = board["cases"][0]
            self.assertEqual((case["chat"]["state"],case["chat"]["id"]), ("unknown", CHAT))
            self.assertEqual(case["actions"], ["inspect"])
            self.assertEqual(case["attempts"][0]["turn"], "t1")


@contextmanager
def local_server(root, demo=True, *, interactive=False, port=0):
    with serve(root, port=port, demo=demo, interactive=interactive) as http:
        worker = threading.Thread(target=http.serve_forever, args=(.03,), daemon=True)
        worker.start()
        try:
            yield http
        finally:
            http.shutdown()
            worker.join()


def request(http, body=None, path=None, **override):
    host = "127.0.0.1:" + str(http.server_port)
    headers = {} if body is None else {"Origin":"http://"+host, "Content-Type":"application/json"}
    headers.update(override)
    headers = {k:v for k,v in headers.items() if v is not None}
    conn = HTTPConnection(host, timeout=5)
    try:
        if body is None:
            conn.request("GET", path or "/api/board", headers=headers)
        else:
            conn.request("POST", path or "/api/action", json.dumps(body), headers=headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())
    finally:
        conn.close()


class HTTPTest(TestCase):
    def test_normal_launchers_enable_editing_without_an_allowlist(self):
        for args in ([], ["--work"], ["--personal"]):
            with self.subTest(args=args), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                Ledger(root/"personal").observe(sample())
                def edit(http):
                    card, = http.center.board()["cases"]
                    http.center.summary(dict(id=card["id"], revision=card["revision"],version=0,
                                             fields={"problem":"Un **cambio**"},note=""))
                with patch("server.ROOT",root), patch("sys.argv", ["server.py","--port","0",*args]), \
                        patch("server.ThreadingHTTPServer.serve_forever",edit), patch("server.os.umask"):
                    main()
                card, = Ledger(root/"personal",read_only=True).board()["cases"]
                self.assertEqual(card["summary"]["fields"]["problem"],"Un **cambio**")

    def test_personal_panel_reports_pending_setup_and_cannot_open_trials(self):
        with tempfile.TemporaryDirectory() as tmp, patch("server.webbrowser.open") as browser:
            root = Path(tmp)
            with local_server(root, demo=False) as personal:
                self.assertTrue(request(personal)[1]["passive"])
                with (root/"personal"/"setup.lock").open("a") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.assertTrue(request(personal)[1]["connecting"])
                self.assertFalse(request(personal)[1]["connecting"])
                self.assertEqual(request(personal, {}, "/api/open-trials")[0], 404)
                with local_server(root) as demo:
                    self.assertEqual(request(personal, {"provider":"codex", "count":0}, "/api/trial")[0], 400)
                    self.assertEqual(request(personal, {"url":"https://example.com"}, "/api/open-trials")[0], 404)
                    self.assertEqual(request(demo, {}, "/api/open-trials")[0], 404)
                    browser.assert_not_called()
                    self.assertEqual(request(personal)[1]["cases"], [])
                    self.assertFalse(any(c["attempts"] for c in request(demo)[1]["cases"]))

    def test_explicit_case_launch_cannot_silently_open_existing_passive_server(self):
        with tempfile.TemporaryDirectory() as tmp, local_server(Path(tmp), demo=False), \
                patch("server.ROOT", Path(tmp)), patch("server.webbrowser.open") as browser, \
                patch("sys.argv", ["server.py","--personal","--open","--allow-case","a"*32]), \
                patch("server.os.umask"), patch("sys.stderr"):
            with self.assertRaises(SystemExit) as error:
                main()
            self.assertEqual(error.exception.code, 1)
            browser.assert_not_called()

    def test_passive_personal_launcher_keeps_demo_and_personal_origins_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with local_server(root) as demo, local_server(root, demo=False) as personal:
                self.assertEqual(request(personal, Origin=f"http://127.0.0.1:{demo.server_port}")[0], 403)
                self.assertEqual(request(demo, Origin=f"http://127.0.0.1:{personal.server_port}")[0], 403)
                self.assertEqual(request(personal)[1]["cases"], [])
                with patch("server.ROOT", root), patch("server.webbrowser.open") as browser, \
                        patch("sys.argv", ["server.py","--open","--personal","--port","0"]), patch("server.os.umask"):
                    main()
                browser.assert_called_once_with((root/"personal"/"abrir.html").as_uri())
                self.assertTrue(request(demo)[1]["demo"])
            with local_server(root):
                with self.assertRaises(Conflict):
                    with serve(root, demo=False, allowed=[("staging","sample")]):
                        self.fail("two launchers")

    def test_direct_access_and_launcher_keep_the_same_url_across_restarts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            link = root / "personal" / "abrir.html"
            link.parent.mkdir()
            link.write_text("stale access")
            with local_server(root, demo=False, interactive=True) as http:
                port = http.server_port
                self.assertEqual(http.server_address, ("127.0.0.1", port))
                url = f"http://127.0.0.1:{port}/"
                self.assertEqual(re.search(r'href="([^"]+)"', link.read_text())[1], url)
                self.assertTrue(request(http)[1]["interactive"])
                with patch("server.ROOT", root), patch("sys.argv", ["server.py", "--open", "--port", "0"]), \
                        patch("server.webbrowser.open") as browser, patch("server.os.umask"):
                    main()
                browser.assert_called_once_with(link.as_uri())
                self.assertEqual(request(http, **{"Sec-Fetch-Site":"same-origin"})[0], 200)
            self.assertFalse(link.exists())
            with local_server(root, demo=False, interactive=True, port=port) as restarted:
                self.assertEqual(re.search(r'href="([^"]+)"', link.read_text())[1], url)
                self.assertTrue(request(restarted)[1]["interactive"])

    def test_origin_host_and_closed_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp, local_server(Path(tmp)) as http:
            for site in ("same-site", "cross-site"):
                self.assertEqual(request(http, **{"Sec-Fetch-Site":site})[0], 403)
            self.assertEqual(request(http, Host="rebinding.invalid")[0], 403)
            self.assertEqual(request(http, path="/.control/board.sqlite3")[0], 404)
            case = request(http)[1]["cases"][0]
            body = command(case)
            for origin in (None, "null", "https://other.invalid"):
                self.assertEqual(request(http, body, Origin=origin)[0], 403)
            self.assertEqual(request(http, body, **{"Content-Type":"text/plain"})[0], 400)
            for changes in (dict(prompt="arbitrary"),dict(command="bash"),dict(action="clear"),
                            dict(action="merge"),dict(action="resume",chat="--last"),dict(id="../bad"),
                            dict(confirmed=1),dict(model="other"),dict(chat=CHAT)):
                with self.subTest(changes=changes):
                    self.assertEqual(request(http, dict(body, **changes))[0], 400)
            self.assertEqual(request(http, dict(body,id="a"*32))[0], 409)
            self.assertTrue(all(not c["attempts"] for c in request(http)[1]["cases"]))
