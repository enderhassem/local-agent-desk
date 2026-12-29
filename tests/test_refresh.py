"""Synthetic source reads against the real private ledger and its passive ingest paths."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
import tempfile
import time
from unittest import TestCase
from unittest.mock import patch

import planning
import refresh
import snapshots
from ledger import Ledger, creation_group
from snapshots import Invalid, utc
from test_center import CHAT, sample


def issue(**updates):
    row = dict(kind="issue",source="linear",id="DEMO-1",assignee="operator",state="open",
               observed_at="2025-03-03T14:00:00Z",url="https://linear.app/demo/issue/DEMO-1")
    return dict(row,**updates)


def pr(**updates):
    row = dict(kind="pr",source="github",repo="demo/repo",number=2,sha="a"*40,
               state="open",url="https://github.com/demo/repo/pull/2",observed_at="2025-03-03T15:00:00Z")
    return dict(row,**updates)


class RefreshTest(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/"personal"

    def batch(self, *events, apply=True, **sources):
        coverage = dict.fromkeys(refresh.SOURCES,"ok")
        coverage.update(sources)
        report = refresh.reconcile(dict(sources=coverage,events=list(events)), self.root,apply=apply)
        return [row["status"] for row in report["results"]]

    def cards(self):
        return Ledger(self.root,read_only=True).board()["cases"]

    def test_linear_filter_metadata_is_independent_of_the_case_and_summary(self):
        self.batch(issue())
        case, = self.cards()
        self.assertEqual(case["linear_status"], "Open")
        status = dict(kind="linear_status", source="linear", id="DEMO-1",
                      observed_at="2025-03-03T16:00:00Z",status="Prioritized Backlog")
        self.assertEqual(self.batch(status,apply=False),["status_updated"])
        self.assertEqual(self.batch(status,linear="unavailable"),["unverified"])
        self.assertEqual(self.batch(dict(status,id="OTHER-1"),dict(status,status="bad\nstatus")),
                         ["conflict_or_invalid","conflict_or_invalid"])
        self.assertEqual(self.cards(),[case])
        self.assertEqual(self.batch(status,status,dict(status,status="In Review"),
                                    dict(status,status="Blocked",observed_at="2025-03-03T15:00:00Z")),
                         ["status_updated","unchanged","conflict_or_invalid","stale"])
        self.assertEqual(self.cards(),[dict(case,linear_status="Prioritized Backlog",
                                            linear_status_at=status["observed_at"])])
        self.batch(issue(state="review",observed_at="2025-03-03T17:00:00Z"))
        self.assertEqual(self.cards()[0]["linear_status"],"In Review")

    def test_preview_uses_snapshot_without_writes_and_reobservation_does_not_fake_recency(self):
        first = issue()
        self.assertEqual(self.batch(first,apply=False),["created"])
        self.assertFalse(self.root.exists())
        self.assertEqual(self.batch(first),["created"])
        before = self.cards()
        later = issue(observed_at="2025-03-03T16:00:00Z")
        changed = dict(later,state="in_progress")
        self.assertEqual(self.batch(later,changed,apply=False), ["unchanged","updated"])
        self.assertEqual(self.cards(),before)
        with ThreadPoolExecutor(2) as workers:
            results = list(workers.map(lambda _:self.batch(changed)[0],range(2)))
        self.assertCountEqual(results,["updated","unchanged"])
        self.assertEqual(self.batch(first), ["stale"])
        self.assertEqual(self.batch(dict(changed,state="done",closed_at=changed["observed_at"]),linear="unavailable"),["unverified"])
        current, = self.cards()
        self.assertEqual((current["id"],current["revision"],current["status"]),(before[0]["id"],2,"working"))
        self.assertEqual(current["attempts"],[])

    def test_verified_sources_only_and_merge_never_validates(self):
        events = [issue(url="https://linear.app/demo/issue/DEMO-2"), issue(title="outside text"),
                  issue(chat=dict(id=CHAT,state="active")), issue(state="done"), pr(ci="passed",ci_sha="b"*40),
                  pr(ci="failed",ci_sha="a"*40,ci_url="https://github.com/demo/other/actions/runs/9"),
                  pr(state="merged",ci="passed",ci_sha="a"*40)]
        self.assertEqual(self.batch(*events), ["conflict_or_invalid"]*6+["created"])
        merged, = self.cards()
        self.assertEqual((merged["stage"],merged["ci"],merged["status"]),("merge","passed","working"))
        self.assertNotIn("validation",merged)

    def test_date_is_shared_across_heads_without_collapsing_reviews(self):
        start = "2025-02-01T00:00:00Z"
        self.batch(pr(),pr(sha="b"*40,observed_at="2025-03-04T15:00:00Z"))
        old = refresh.inventory(self.root)
        dated = dict(kind="origin",key=old[0]["key"],source="github",observed_at="2025-03-05T00:00:00Z",origin_at=start)
        self.assertEqual(self.batch(dict(dated,source="slack",key="thread/unknown"),
                                    dict(dated,origin_at="2025-03-04T00:00:00Z")),
                         ["conflict_or_invalid","conflict_or_invalid"])
        self.assertEqual(self.batch(dated,dated,dict(dated,origin_at="2025-01-01T00:00:00Z")),
                         ["dated","unchanged","conflict_or_invalid"])
        self.assertEqual({c["scope"]["sha"] for c in self.cards()}, {"a"*40,"b"*40})
        self.assertEqual(refresh.inventory(self.root), [dict(i,origin_at=start) for i in old])
        self.assertEqual([c["revision"] for c in self.cards()], [1,1])

    def test_pagerduty_requires_explicit_resolution_after_creation_and_preserves_origin(self):
        event = dict(kind="pd",source="pagerduty",id="DEMO01",state="acknowledged",
                     origin_at="2025-03-02T12:00:00Z",observed_at="2025-03-03T14:00:00Z",
                     url="https://example.pagerduty.com/incidents/DEMO01")
        self.assertEqual(self.batch(event), ["created"])
        resolved = dict(event,state="resolved",observed_at="2025-03-03T15:00:00Z")
        closed = dict(resolved,closed_at="2025-03-03T14:30:00Z")
        self.assertEqual(self.batch(resolved,dict(resolved,origin_at=None,closed_at="2025-03-01T12:00:00Z")),
                         ["conflict_or_invalid","conflict_or_invalid"])
        self.assertEqual(self.batch(closed,pagerduty="stale"), ["unverified"])
        self.assertEqual(self.cards()[0]["status"],"alert")
        self.assertEqual(self.batch(dict(closed,origin_at=None)),["updated"])
        card, = self.cards()
        self.assertEqual((card["status"],card["origin_at"]), ("validated",event["origin_at"]))

    def test_slack_root_joins_linear_preserving_local_owner_and_verified_source_dates(self):
        row = dict(kind="support",source="slack",channel="support",
                   slack="https://example.slack.com/archives/C112233/p1738454400123456",
                   queue="pipeline",topic="support",actionable=True,assignee="unassigned",
                   observed_at="2025-03-03T14:00:00Z",origin_at="2025-02-02T00:00:00.123456Z")
        self.assertEqual(self.batch(dict(row,origin_at="2025-02-03T00:00:00Z"),row),["conflict_or_invalid","created"])
        card, = self.cards()
        Ledger(self.root).request(card["id"],1,"take",None)
        linked = dict(row,source="linear",issue="SUP-1",linear="https://linear.app/demo/issue/SUP-1",
                      observed_at="2025-03-04T14:00:00Z",origin_at=None,linear_state="triage")
        self.assertEqual(self.batch(linked,slack="stale"),["unverified"])
        self.assertEqual(self.batch(linked),["updated"])
        item, = self.cards()
        self.assertEqual((item["id"],item["key"],item["support"]["owner"]),(card["id"],"issue/SUP-1","operator"))
        self.assertEqual((item["origin_at"],item["origin_source"]),(row["origin_at"],"slack"))
        stamp="2025-02-04T11:03:00Z"
        self.assertEqual(self.batch(dict(linked,origin_at=stamp)),["dated"])
        self.assertEqual(self.cards()[0]["origin_at"],stamp)

    def test_dag_requires_publication_and_does_not_change_an_active_monitor(self):
        item = sample(age=60,chat=dict(id=CHAT,state="active"))
        Ledger(self.root).observe(item)
        before, = self.cards()
        dag = dict(item["scope"], source="composer", observed_at=utc(time.time()-1),task_state="success",
                   links={"DAG":"https://example.composer.googleusercontent.com/dags/sample_0/grid"})
        self.assertEqual(self.batch(dict(dag,result="validated"),dag),["conflict_or_invalid","protected"])
        self.assertEqual(self.cards(),[before])
        new = dict(dag,task="new",origin_at="2025-03-01T00:00:00Z")
        self.assertEqual(self.batch(new),["created"])
        self.assertEqual(self.cards()[0]["status"],"working")

    def test_refresh_can_date_a_pending_plan_without_replacing_it_or_its_chat(self):
        store = Ledger(self.root,allowed={("staging","sample_0")})
        pid = store.observe(sample())
        job = store.request(pid,1,"investigate",None,workflow=planning.WORKFLOW)
        store.update(job,"running",chat=CHAT,turn="one")
        plan = store.update(job,"completed",verified=True,note="Timeout")
        store.update(plan,"running",turn="two")
        store.update(plan,"completed",verified=True,note=planning.DEMO_PLAN)
        before, = self.cards()
        event = dict(before["scope"], source="composer",observed_at=utc(time.time()-2),task_state="success",
                     origin_at="2025-01-05T00:00:00Z",links={"DAG":"https://example.composer.googleusercontent.com/dags/sample_0/grid"})
        self.assertEqual(self.batch(event), ["protected"])
        after, = self.cards()
        self.assertEqual(after["origin_at"],event["origin_at"])
        for key in ("observed_at","revision","status","pending","workflow","chat","assignment","attempts"):
            self.assertEqual(after[key],before[key])
        self.assertEqual(after["workflow"]["state"],"decision")
        brief = dict(kind="summary",source="composer",key=after["key"],observed_at=utc(time.time()),
                     fields=dict(problem="La carga se retrasó.",waiting="Confirmar los totales."))
        self.assertEqual(self.batch(brief),["summarized"])
        pending, = self.cards()
        self.assertEqual(pending["workflow"],after["workflow"])
        store.authorize(pid,after["revision"],plan["id"])
        final, = self.cards()
        self.assertEqual(final["summary"]["fields"],brief["fields"])
        self.assertEqual(final["summary"]["events"][-1]["source"],"decision")
        self.assertEqual(len(final["attempts"]),2)

    def test_summary_keeps_local_overrides_and_orders_verified_comments_without_duplicates(self):
        self.batch(issue())
        original, = self.cards()
        store = Ledger(self.root)
        store.interactive = True
        store.edit_summary(original["id"],1,0,{"problem":"Mi explicación"},"")
        slack = dict(source="slack",at="2025-03-03T14:15:00Z",text="Nueva solicitud",
                     url="https://example.slack.com/archives/C0000000/p1741011300000000")
        linear = dict(source="linear",at="2025-03-03T14:30:00Z",text="Se acotó el caso",url=issue()["url"])
        event = dict(kind="summary",key=original["key"],source="linear",observed_at="2025-03-03T15:00:00Z",
                     fields=dict(problem="Contexto del ticket",status="En revisión",blocked="Falta el archivo"),
                     events=[linear,slack])
        self.assertEqual(self.batch(event,apply=False),["summarized"])
        self.assertEqual(self.batch(event,slack="unavailable"),["unverified"])
        self.assertEqual(self.batch(dict(event,events=[slack,dict(linear,url="https://invalid.example")])),
                         ["conflict_or_invalid"])
        before, = self.cards()
        self.assertEqual(before["summary"]["events"],[])
        self.assertEqual(self.batch(event,event,dict(event,observed_at="2025-03-03T14:59:00Z")),
                         ["summarized","unchanged","stale"])
        after, = self.cards()
        self.assertEqual(after["summary"]["fields"],dict(event["fields"],problem="Mi explicación"))
        self.assertEqual(after["summary"]["events"],[slack,linear])
        self.assertEqual(after["observed_at"],original["observed_at"])
        store.edit_summary(after["id"],1,after["summary"]["version"],{},"")
        self.assertEqual(self.cards()[0]["summary"]["fields"],event["fields"])
        self.batch(issue(state="done",closed_at="2025-03-03T15:30:00Z",observed_at="2025-03-03T16:00:00Z"))
        closed, = self.cards()
        self.assertEqual(closed["stage"],"validated")
        self.assertEqual(closed["summary"]["fields"],{"problem":"Contexto del ticket"})
        self.assertEqual(closed["summary"]["events"],[slack,linear])

    def test_passive_sdk_preserves_date_on_legacy_replay_and_rejects_future_or_conflicting_origin(self):
        record = sample()
        with patch("snapshots.ROOT", self.root.parent):
            pid = snapshots.ingest(record)
            # A passive-only ledger has never been opened by the interactive panel.
            prior, = refresh.inventory(self.root)
            origin = dict(kind="origin",key=prior["key"],source="composer",
                          origin_at="2025-01-01T02:09:15Z",observed_at=utc(time.time()))
            self.assertEqual(self.batch(origin,apply=False),["dated"])
            self.assertEqual(refresh.inventory(self.root),[prior])
            Ledger(self.root)
            self.assertIsNone(self.cards()[0]["origin_at"])
            self.assertEqual(self.cards()[0]["origin_group"],"unknown")
            start = "2025-01-01T02:09:15Z"
            snapshots.ingest(dict(record,origin_at=start))
            self.assertEqual(self.cards()[0]["revision"],1)
            self.assertEqual(snapshots.ingest(dict(record,origin_at=None)),pid)
            snapshots.ingest(sample(age=50))
            for bad in ("2025-01-02T00:00:00Z","2099-01-01T00:00:00Z","today"):
                with self.assertRaises(Invalid):
                    snapshots.ingest(sample(age=40,origin_at=bad))
            self.assertEqual(self.cards()[0]["origin_at"],start)

    def test_local_calendar_prioritizes_yesterday_over_monday_and_handles_year_boundary(self):
        today = date(2026,1,5)  # Monday
        for at, expected in [(None,"unknown"),("2026-01-05T06:00:00Z","today"),
                             ("2026-01-05T05:59:59Z","yesterday"),("2025-12-29T06:00:00Z","last_week"),
                             ("2025-12-29T05:59:59Z","older")]:
            with self.subTest(at=at):
                self.assertEqual(creation_group(at,today),expected)
        self.assertEqual(creation_group("2026-01-05T06:00:00Z",date(2026,1,11)),"week")
        self.assertEqual(creation_group("2026-07-01T05:59:59Z",date(2026,7,1)),"yesterday")
