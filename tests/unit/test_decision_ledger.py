import sqlite3

from netpulse.core import decision_ledger
from netpulse.head.decision_log import DecisionLog
from tests.helpers import RuntimeTest


def entry(number=1, kind="ZONE_LEVEL"):
    return {"ts": float(number), "kind": kind, "subject": "boiler", "inputs": {"n": number}}


class LedgerTest(RuntimeTest):
    def setUp(self):
        super().setUp()
        self.path = self.runtime / "decisions.db"

    def open(self, **options):
        ledger = decision_ledger.Ledger(self.path, **options)
        self.addCleanup(ledger.close)
        return ledger

    def test_entries_are_kept_and_filtered(self):
        ledger = self.open()
        row = ledger.add(entry(1))
        ledger.add(entry(2, "ARBITER_COMMAND"))
        self.assertTrue(ledger.set_outcome(row, "worked"))
        newest, oldest = decision_ledger.read_recent(self.path)
        self.assertEqual(
            (newest["ts"], oldest["outcome"], oldest["inputs"]), (2, "worked", {"n": 1})
        )
        self.assertEqual(len(decision_ledger.read_recent(self.path, kinds=["ZONE_LEVEL"])), 1)
        self.assertEqual(len(decision_ledger.read_recent(self.path, since=2)), 1)

    def test_invalid_entries_are_refused(self):
        ledger = self.open()
        for bad in (None, {}, {"kind": "X"}, {"kind": "X", "ts": float("nan")}):
            self.assertIsNone(ledger.add(bad))
        self.assertEqual(decision_ledger.read_recent(self.path), [])

    def test_damaged_file_is_set_aside(self):
        self.path.write_bytes(b"this is not a database" * 100)
        ledger = self.open()
        self.assertIsNotNone(ledger.add(entry()))
        self.assertTrue(list(self.runtime.glob("decisions.db.corrupt-*")))

    def test_entries_wait_while_the_database_is_locked(self):
        ledger = self.open()
        ledger.conn.execute("PRAGMA busy_timeout=20")
        other = sqlite3.connect(self.path)
        self.addCleanup(other.close)
        other.execute("BEGIN IMMEDIATE")
        self.assertIsNone(ledger.add(entry(1)))
        other.rollback()
        self.assertIsNotNone(ledger.add(entry(2)))
        self.assertEqual([e["ts"] for e in decision_ledger.read_recent(self.path)], [2, 1])

    def test_old_entries_are_removed(self):
        ledger = self.open()
        for number in range(10):
            ledger.add(entry(number))
        self.open(max_rows=4)
        self.assertEqual(len(decision_ledger.read_recent(self.path)), 4)


class DecisionLogTest(RuntimeTest):
    def test_zone_changes_and_commands_are_recorded_once(self):
        log = DecisionLog(self.runtime / "decisions.db", self.runtime / "arbiter_ack.json")
        self.addCleanup(log.close)
        zone = {"hard": ["10.0.0.1"], "soft": [], "critical_count": 2, "level": "ALERT", "since": 5}
        command = {"seq": 1, "boot": "b", "polling_floor_s": 1, "escalate_ips": ["10.0.0.1"]}
        command |= {"issued_at": 5.0, "zones": {"boiler": "ALERT"}}
        for now in (5.0, 6.0):
            log.record({"boiler": zone}, command, now)
        entries = decision_ledger.read_recent(self.runtime / "decisions.db")
        self.assertEqual(len(entries), 2)
        self.assertEqual(len({e["kind"] for e in entries}), 2)
        self.write(
            "arbiter_ack.json",
            {"boot": "b", "seq": 1, "state": "applied", "applied_at": 5.4, "escalate_ips": ["x"]},
        )
        log.read_acknowledgement()
        entries = decision_ledger.read_recent(self.runtime / "decisions.db")
        self.assertTrue(any("0.40 s" in (e["outcome"] or "") for e in entries))
