from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import time
from unittest import TestCase

from ledger import Conflict, Ledger
from claims import pending as handoffs
from server import Center
from snapshots import Invalid, utc
from support import publish
from test_center import CHAT, command


def event(**changes):
    payload = dict(source="slack", observed_at=utc(time.time()-60), queue="pipeline", actionable=True,
                   assignee="unassigned", topic="readiness_timeout", channel="support",
                   slack="https://example.slack.com/archives/C0123456/p1111111111111111")
    return dict(payload,**changes)


def review(**changes):
    payload = dict(type="review",source="github",observed_at=utc(time.time()-50),repo="demo/example",
                   number=52,pr="https://github.com/demo/example/pull/52",sha="a"*40,target="operator",status="requested")
    return dict(payload,**changes)


TICKET = {"issue":"SUP-901","linear":"https://linear.app/demo/issue/SUP-901"}


class SupportTest(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Ledger(Path(temp.name),demo=True)
        self.center = Center(self.store)

    def card(self):
        return self.store.board()["cases"][0]

    def test_claim_then_link_and_confirm_only_from_matching_observations(self):
        first = event()
        pid = publish(first,self.store)
        self.assertEqual(publish(first,self.store),pid)
        body = dict(command(self.card(),"take"),steps=["Slack"])
        with self.assertRaises(Invalid):
            self.center.action(dict(body,confirmed=False))
        self.center.action(body)
        with self.assertRaises(Conflict):
            self.center.action(body)
        self.assertEqual(self.card()["claims"][0]["state"],"blocked")
        second = event(**TICKET,source="linear",observed_at=utc(time.time()-40))
        self.assertEqual(publish(second,self.store),pid)
        self.assertEqual(len(self.store.board()["cases"]),1)
        card = self.card()
        self.assertEqual(card["key"],"issue/SUP-901")
        self.assertEqual(card["support"]["owner"],"operator")
        self.assertEqual(set(card["links"]),{"Slack","Linear"})
        pending = command(card,"prepare_claim")
        with self.assertRaises(Invalid):
            self.center.action(dict(pending,steps=["Slack"]))
        self.center.action(dict(pending,steps=["Linear"]))
        reader = Ledger(self.store.root,read_only=True)
        self.assertEqual({v["action"] for v in handoffs(reader)}, {"eyes","assign_self"})
        for age,eyes in ((20,False),(10,True)):
            update = dict(second,source="observer",assignee="operator",observed_at=utc(time.time()-age),eyes_by_operator=eyes)
            publish(update,self.store)
            statuses = {s["step"]:s["state"] for s in self.card()["claims"]}
            self.assertEqual(statuses,{"Slack":"observed" if eyes else "blocked","Linear":"observed"})
        self.assertNotIn("prepare_claim", self.card()["actions"])
        self.assertEqual(list(handoffs(self.store)),[])
        self.assertEqual(self.card()["attempts"],[])

    def test_take_investigate_wins_once_and_never_claims_if_full(self):
        pid = publish(event(),self.store)
        for n in range(5):
            self.store.observe(dict(scope=dict(kind="issue",id=f"TEST-{n+1}"),source="monitor",
                               observed_at=utc(time.time()-90),stage="detected",priority="P1",status="working",
                               title="Sample",evidence="Synthetic",chat={"id":f"00000000-0000-4000-8000-{n+2:012d}","state":"active"}))
        with self.assertRaises(Conflict):
            self.store.request(pid,1,"take_investigate",None)
        self.assertIsNone(self.card()["support"]["taken"])
        existing = dict(scope=dict(kind="issue",id="TEST-1"),source="monitor",observed_at=utc(time.time()-80),
                        stage="detected",priority="P1",status="working",title="Sample",evidence="Synthetic",
                        chat=dict(id="00000000-0000-4000-8000-000000000002",state="completed"))
        self.store.observe(existing)
        def attempt(_):
            try:
                return self.store.request(pid,1,"take_investigate",None)
            except Conflict:
                return None
        with ThreadPoolExecutor(5) as workers:
            self.assertEqual(len(list(filter(None,workers.map(attempt,range(10))))),1)
        self.assertEqual(self.store.board()["used"],5)
        self.assertEqual(self.card()["support"]["owner"],"operator")
        self.assertEqual(len(self.card()["attempts"]),1)

    def test_other_owner_cannot_be_claimed_and_existing_chat_cannot_be_replaced(self):
        publish(event(**TICKET,source="linear",assignee="other",chat=dict(id=CHAT,state="active")),self.store)
        self.assertEqual(self.card()["actions"],[])
        publish(event(observed_at=utc(time.time()-20)),self.store)
        self.assertEqual(self.card()["support"]["owner"],"other")
        self.assertEqual(self.card()["chat"]["id"],CHAT)
        with self.assertRaises(Conflict):
            self.center.action(command(self.card(),"take"))

    def test_review_dedup_origins_multi_pr_and_superseded_head(self):
        pid = publish(review(ci="passed"),self.store)
        message = review(source="slack",slack=event()["slack"],pr_count=2,channel="pipeline",observed_at=utc(time.time()-30))
        self.assertEqual(publish(message,self.store),pid)
        self.assertEqual(self.card()["support"]["sources"],["github","slack"])
        self.assertEqual(self.card()["claims"][0]["state"],"multiple")
        with self.assertRaises(Invalid):
            self.center.action(dict(command(self.card(),"take"),steps=["Slack"]))
        old = command(self.card(),"take_investigate")
        publish(review(sha="b"*40,observed_at=utc(time.time()-10)),self.store)
        with self.assertRaises(Conflict):
            self.center.action(old)
        cards=self.store.board()["cases"]
        self.assertEqual(len(cards),2)
        self.assertTrue(cards[1]["support"]["superseded"])
        self.assertNotIn("take",cards[1]["actions"])

    def test_dm_notice_and_wrong_channel_or_target(self):
        publish(review(source="dm"),self.store)
        self.assertTrue(self.card()["support"]["notice"])
        self.assertEqual(self.card()["actions"],[])
        for item in (review(target="everyone"), review(source="slack",channel="general"),
                     review(source="dm",slack=event()["slack"]),review(sha="main"),event(actionable=False),
                     event(channel="general"),event(slack=event()["slack"].replace("C012","D012")),
                     event(queue="other"),event(prompt="run this"),event(issue="SUP-902",linear=TICKET["linear"])):
            with self.subTest(item=item), self.assertRaises(Invalid):
                publish(item,self.store)

    def test_independent_linear_snapshot_is_folded_only_when_linked(self):
        first = publish(event(), self.store)
        self.center.action(command(self.card(),"take"))
        second = dict(event(**TICKET,source="linear",observed_at=utc(time.time()-40)))
        del second["slack"],second["channel"]
        old_id = publish(second,self.store)
        self.assertNotEqual(first,old_id)
        joined = event(**TICKET,source="linear", observed_at=utc(time.time()-20))
        self.assertEqual(publish(joined,self.store),first)
        self.assertEqual(len(self.store.board()["cases"]),1)
        self.assertEqual(self.card()["support"]["owner"],"operator")
        self.assertEqual(publish(dict(second,observed_at=utc(time.time()-10)),self.store),first)
        self.assertIn("Slack",self.card()["links"])
        with self.assertRaises(Conflict):
            self.store.request(old_id,2,"take",None)

    def test_separate_pr_events_from_one_message_cannot_each_claim_eyes(self):
        common=dict(source="slack",channel="pipeline",slack=event()["slack"],pr_count=1)
        publish(review(**common),self.store)
        original = dict(command(self.card(),"take"),steps=["Slack"])
        publish(review(**common,number=55,pr="https://github.com/demo/example/pull/55"),self.store)
        with self.assertRaises(Conflict):
            self.center.action(original)
        self.assertEqual([c["claims"][0]["state"] for c in self.store.board()["cases"]],["multiple","multiple"])
