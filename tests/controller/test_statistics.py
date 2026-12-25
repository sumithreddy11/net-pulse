import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

from ryu.lib import hub

from netpulse import paths
from netpulse.controller import traffic_stats
from tests.controller.fakes import HEAD_MAC, ControllerTest, FakeSwitch


class FakeTime:
    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    monotonic = time


class StatisticsTest(ControllerTest):
    def setUp(self):
        super().setUp()
        self.clock = FakeTime()
        change = patch.object(traffic_stats, "time", self.clock)
        change.start()
        self.addCleanup(change.stop)
        self.rates = []
        self.app._update_adaptive_polling = self.rates.append
        self.app._backup_path_tick = lambda: None
        self.app.ADAPTIVE_SWITCH, self.app.ADAPTIVE_PORTS = 5, {1, 2}

    def port(self, number, rx, tx=0, **more):
        counters = {"rx_packets": 0, "tx_packets": 0, "rx_dropped": 0, "tx_dropped": 0}
        return SimpleNamespace(port_no=number, rx_bytes=rx, tx_bytes=tx, **{**counters, **more})

    def ports(self, *stats, after=5, **options):
        self.clock.now += after
        self.app.port_stats_reply_handler(self.reply(5, list(stats), **options))

    def rows(self, sql):
        with closing(sqlite3.connect(paths.telemetry_db())) as db:
            return db.execute(sql).fetchall()


class PortRateTest(StatisticsTest):
    def test_busiest_watched_port_counts(self):
        self.ports(self.port(1, 0), self.port(2, 0))
        self.assertEqual(self.rates, [])  # one sample is no rate
        self.ports(self.port(1, 5_000_000), self.port(2, 0, 10_000_000))
        self.assertEqual(self.rates, [16.0])
        self.assertEqual(self.rows("SELECT COUNT(*) FROM ports"), [(4,)])

    def test_waits_for_every_watched_port(self):
        self.ports(self.port(1, 0))
        self.ports(self.port(1, 5_000_000))
        self.assertEqual(self.rates, [])

    def test_restarted_counter_starts_over(self):
        self.ports(self.port(1, 9_000_000, 5), self.port(2, 9_000_000, 5))
        self.ports(self.port(1, 1_000, 6), self.port(2, 9_000_000, 5))
        self.assertEqual(self.rates, [])
        self.ports(self.port(1, 626_000, 6), self.port(2, 9_000_000, 5))
        self.assertEqual(self.rates, [1.0])

    def test_impossible_rate_is_averaged_with_the_next_sample(self):
        self.app.ADAPTIVE_PORTS = {1}
        self.ports(self.port(1, 0))
        self.ports(self.port(1, 10**9))
        self.assertEqual(self.rates, [])
        self.assertEqual(self.app.previous_port_stats[(5, 1)]["rx_bytes"], 0)

    def test_old_rates_are_not_used(self):
        self.ports(self.port(1, 0), self.port(2, 0))
        self.ports(self.port(1, 1000), self.port(2, 1000))
        self.ports(self.port(1, 2000), after=20)
        self.assertEqual(len(self.rates), 1)

    def test_unsupported_counters_become_null(self):
        self.ports(self.port(1, 0, rx_dropped=2**64 - 1))
        self.assertEqual(self.rows("SELECT rx_drops, tx_drops FROM ports"), [(None, 0)])


class LongReplyTest(StatisticsTest):
    def complete(self, *body, number=5, xid=1, more=False, switch=None):
        event = self.reply(number, list(body), xid, more)
        if switch is not None:
            event.msg.datapath = switch
        pending, expired = (
            self.app._pending_port_stats_replies,
            self.app._expired_port_stats_replies,
        )
        return self.app._complete_stats_reply(event.msg, "PORT", pending, expired)

    def test_parts_are_joined_in_order(self):
        self.assertIsNone(self.complete("a", more=True))
        self.assertIsNone(self.complete("x", number=4, more=True))
        self.assertIsNone(self.complete("y", xid=2, more=True))
        self.assertEqual(self.complete("b"), ["a", "b"])
        self.assertEqual(self.complete(number=4), ["x"])

    def test_oversized_reply_is_dropped_completely(self):
        self.assertIsNone(self.complete(*range(65536), more=True))
        self.assertIsNone(self.complete("b", more=True))
        self.assertIsNone(self.complete("c"))
        self.assertEqual(self.complete("d", xid=2), ["d"])

    def test_replaced_connection_is_not_mixed_in(self):
        self.complete("a", more=True)
        old, new = self.switches[5], FakeSwitch(5)
        self.app.datapaths[5] = new
        self.assertIsNone(self.complete("b", switch=old))
        self.assertEqual(self.complete("c", switch=new), ["c"])

    def test_malformed_reply_is_ignored(self):
        self.assertIsNone(self.complete("a", xid=None))


class FlowRateTest(StatisticsTest):
    def flow(self, number_of_bytes, seconds, sensor=1):
        actions = SimpleNamespace(actions=[SimpleNamespace(port=2)])
        return SimpleNamespace(
            priority=110,
            packet_count=1,
            byte_count=number_of_bytes,
            duration_sec=seconds,
            duration_nsec=0,
            table_id=0,
            cookie=7,
            match={"in_port": 3, "eth_src": f"00:00:00:00:00:{sensor:02x}", "eth_dst": HEAD_MAC},
            instructions=[actions],
        )

    def poll(self, number_of_bytes, seconds):
        self.clock.now += 5
        self.app.flow_stats_reply_handler(self.reply(3, [self.flow(number_of_bytes, seconds)]))
        return self.rows(
            "SELECT observed_rate_kbps, anomaly FROM flows WHERE rate_sample_valid = 1 "
            "AND sensor_ip = '10.0.0.1'"
        )

    def test_unusual_traffic_is_detected(self):
        self.app.mac_locations[HEAD_MAC] = (5, 9)
        self.assertEqual(self.poll(0, 5), [])
        normal = self.app.sensors["10.0.0.1"]["normal_rate_kbps"]
        usual = int(normal * 1000 / 8 * 5)
        self.assertEqual([a for _, a in self.poll(usual, 10)], [0])
        rate = max(20 * normal, 500)
        found = self.poll(usual + int(rate * 1000 / 8 * 5), 15)
        self.assertEqual(found[-1][1], 1)
        self.assertAlmostEqual(found[-1][0], rate, delta=1)
        self.assertGreaterEqual(self.switches[3].rules()[-1].priority, 200)

    def test_spike_needs_factor_and_minimum(self):
        normal = self.app.sensors["10.0.0.1"]["normal_rate_kbps"]
        limit = max(100, 5 * normal)
        for rate, expected in ((limit, True), (limit - 1, False), (float("nan"), False)):
            self.assertEqual(self.app._detect_sensor_spike("10.0.0.1", rate), expected)
        self.assertFalse(self.app._detect_sensor_spike("10.9.9.9", 1e6))


class EventWriterTest(ControllerTest):
    def count(self, table):
        with closing(sqlite3.connect(paths.telemetry_db())) as db:
            return db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    def test_events_reach_the_database(self):
        self.port_status(3, 2, down=True)
        self.app._queue_flow_lifecycle("FLOW_INSTALLED", ("10.0.0.1", 3), 5, {})
        deadline = time.monotonic() + 5
        while not (self.count("events") and self.count("flow_lifecycle")):
            self.assertLess(time.monotonic(), deadline)
            hub.sleep(0.05)

    def test_nothing_is_lost_while_the_database_is_locked(self):
        with closing(sqlite3.connect(paths.telemetry_db())) as other:
            other.execute("BEGIN IMMEDIATE")
            for number in range(20):
                self.app._log_event("TEST", number)
            hub.sleep(0.5)
            other.rollback()
        deadline = time.monotonic() + 8
        while self.count("events") < 20:
            self.assertLess(time.monotonic(), deadline)
            hub.sleep(0.05)
