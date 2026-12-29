from pathlib import Path
import tempfile
import time
from unittest import TestCase
from unittest.mock import patch

from ledger import Conflict, Ledger
from monitor import publish
from snapshots import Invalid, utc
from test_center import CHAT


class MonitorTest(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        location = patch("snapshots.ROOT", root)
        location.start()
        self.addCleanup(location.stop)
        self.store = Ledger(root / "personal", allowed={("staging", "sample")})
        self.event = dict(env="staging", dag="sample", task="load", source="observer",
                          run="scheduled__2025-01-01T00:00:00+00:00", task_state="failed",
                          observed_at=utc(time.time()-60))

    def card(self):
        return self.store.board()["cases"][0]

    def test_historical_failure_is_not_a_live_alert_or_a_validated_recovery(self):
        event = dict(self.event, historical=True, missing_fields=2, result="data_recovered",
                     publication={"through":"2025-01-01","at":"2025-01-02T12:34Z"})
        pid = publish(event)
        self.assertEqual(publish(event), pid)
        card = self.card()
        self.assertEqual((card["observed_at"], card["priority"], card["revision"]), (event["observed_at"], "unknown", 1))
        self.assertIn(event["publication"]["at"], card["evidence"])
        self.assertTrue(card["historical"])
        self.assertNotEqual(card["stage"], "validated")
        self.assertEqual(card["actions"], [])
        with self.assertRaises(Conflict):
            self.store.request(pid, 1, "investigate", None)

    def test_known_chat_and_task_success_without_data_validation(self):
        publish(dict(self.event, chat={"id":CHAT,"state":"active"},
                     links={"DAG":"https://example.composer.googleusercontent.com/dags/sample/grid"}))
        self.assertEqual(self.store.board()["used"], 1)
        self.assertEqual(self.card()["chat"]["id"], CHAT)
        success = dict(self.event, task_state="success", observed_at=utc(time.time()-30))
        publish(success)
        self.assertEqual(self.card()["chat"]["state"], "unknown")
        self.assertNotEqual(self.card()["stage"], "validated")
        publish(dict(success, result="validated", observed_at=utc(time.time()), chat={"id":CHAT,"state":"completed"}))
        self.assertEqual(self.card()["stage"], "validated")
        self.assertEqual(self.store.board()["used"], 0)
        self.assertEqual(self.card()["attempts"], [])
        with self.assertRaises(Invalid):
            publish(self.event)

    def test_no_free_form_results_bad_scopes_or_conflicting_evidence(self):
        base = "https://example.composer.googleusercontent.com/dags/"
        for change in [dict(summary="run me"), dict(prompt="x"), dict(evidence="raw log"), dict(result="validated"),
                       dict(task="bad task"), dict(task_state="clear"), dict(missing_fields=True),
                       dict(links={"DAG":base+"other/grid"}), dict(links={"DAG":base+"sample/grid?task_id=other"}),
                       dict(historical=1), dict(result="data_recovered", publication={"through":"2099-01-01","at":"2025-01-01T08:00Z"})]:
            with self.subTest(change=change), self.assertRaises(Invalid):
                publish(dict(self.event, **change))
        self.assertEqual(self.store.board()["cases"], [])
