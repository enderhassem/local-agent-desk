from pathlib import Path
import tempfile
import time
from unittest import TestCase

from ledger import Conflict, Ledger
from snapshots import utc
from support import publish
from test_center import local_server, request, sample
from test_support import TICKET, event, review


class FollowingTest(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Ledger(self.root / "personal")
        self.store.interactive = True

    def test_following_is_idempotent_and_independent_of_agent_state(self):
        pid = self.store.observe(sample())
        body = dict(id=pid, following=True)
        with local_server(self.root, False, interactive=True) as http:
            card, = request(http)[1]["cases"]
            self.assertIs(card["following"], False)
            for invalid in (dict(body, following=1), dict(body, action="take"), dict(body, id="invalid")):
                self.assertEqual(request(http, invalid, "/api/following")[0], 400)
            self.assertEqual(request(http, dict(body, id="0"*32), "/api/following")[0], 409)
            for _ in range(2):
                self.assertEqual(request(http, body, "/api/following"), (202, {"following": True}))
            self.assertEqual(request(http)[1]["cases"], [dict(card, following=True)])

        self.store.observe(sample(age=20))
        with local_server(self.root, False) as passive:
            self.assertEqual(request(passive, dict(body, following=False), "/api/following")[0], 400)
            self.assertIs(request(passive)[1]["cases"][0]["following"], True)

    def test_pr_follows_the_number_within_its_repository_across_heads(self):
        first = publish(review(), self.store)
        self.store.set_following(first, True)
        second = publish(review(sha="b"*40, observed_at=utc(time.time()-20)), self.store)
        publish(review(repo="demo/other", pr="https://github.com/demo/other/pull/52"), self.store)
        def followed():
            return {c["id"] for c in self.store.board()["cases"] if c["following"]}
        self.assertEqual(followed(), {first, second})
        self.store.set_following(second, False)
        self.assertEqual(followed(), set())

    def test_linking_a_followed_thread_keeps_one_star_and_rejects_the_alias(self):
        thread = publish(event(), self.store)
        self.store.set_following(thread, True)
        ticket = event(source="linear", **TICKET)
        del ticket["slack"], ticket["channel"]
        alias = publish(ticket, self.store)
        publish(event(**TICKET, observed_at=utc(time.time()-20)), self.store)
        with self.assertRaises(Conflict):
            self.store.set_following(alias, False)
        card, = self.store.board()["cases"]
        self.assertEqual((card["key"], card["following"]), ("issue/SUP-901", True))

    def test_read_only_legacy_board_needs_no_schema_update(self):
        self.store.observe(sample())
        with self.store.db(True) as db:
            db.execute("DROP TABLE follows")
        reader = Ledger(self.store.root, read_only=True)
        self.assertIs(reader.board()["cases"][0]["following"], False)
