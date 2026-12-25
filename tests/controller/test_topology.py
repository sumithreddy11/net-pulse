from unittest.mock import patch

from ryu.controller.handler import DEAD_DISPATCHER, MAIN_DISPATCHER
from ryu.lib import hub

from netpulse.controller import backup_path
from netpulse.controller.topology_events import compute_blocked_flood_ports
from tests.controller.fakes import HEAD_MAC, ControllerTest, FakeSwitch

KEY = ("10.0.0.1", 3, "00:00:00:00:00:01", HEAD_MAC, 3)


class RoutingTest(ControllerTest):
    def test_traffic_avoids_a_failed_port(self):
        self.assertEqual(self.app._next_hop(3, 5), 2)
        self.port_status(3, 2, down=True)
        self.assertEqual(self.app._next_hop(3, 5), 1)
        self.port_status(3, 2)
        self.assertEqual(self.app._next_hop(3, 5), 2)

    def test_failure_seen_only_by_the_other_end_counts_too(self):
        self.port_status(5, 2, down=True)
        self.assertEqual(self.app._next_hop(3, 5), 1)

    def test_deleted_port_is_not_used(self):
        self.port_status(3, 2, reason="DELETE")
        self.assertEqual(self.app._next_hop(3, 5), 1)

    def test_links_are_added_and_removed_in_both_directions(self):
        self.app.topology_link_deleted(self.link_event(3, 2, 5, 2))
        self.assertEqual((self.app._next_hop(3, 5), self.app._next_hop(5, 3)), (1, 1))
        self.assertEqual(self.read("topology_status.json")["switch_links"], len(self.LINKS) - 1)
        self.app.topology_link_added(self.link_event(5, 2, 3, 2))
        self.assertEqual((self.app._next_hop(3, 5), self.app._next_hop(5, 3)), (2, 2))

    def test_failure_deletes_only_rules_that_use_the_port(self):
        self.port_status(3, 2, down=True)
        self.assertEqual([rule.out_port for rule in self.switches[3].deletions()], [2])
        self.assertEqual(self.switches[1].deletions(), [])

    def test_host_behind_a_new_link_is_forgotten(self):
        self.app.mac_locations["aa"] = (4, 2)
        self.app.topology_link_added(self.link_event(4, 2, 5, 3))
        self.assertNotIn("aa", self.app.mac_locations)

    def test_no_path(self):
        self.assertIsNone(self.app._next_hop(1, 99))


class FloodTreeTest(ControllerTest):
    def test_tree_reaches_every_switch_without_a_loop(self):
        links, blocked = self.app.topology_links, self.app.flood_blocked_ports
        used = {frozenset((a, b)) for a, ap, b, bp in links if (a, ap) not in blocked}
        self.assertEqual(len(used), 4)  # five switches need exactly four links
        self.assertEqual(frozenset().union(*used), {1, 2, 3, 4, 5})

    def test_failed_link_opens_the_blocked_one(self):
        self.assertEqual(compute_blocked_flood_ports(self.app.topology_links, {(2, 1)}), set())


class SwitchConnectionTest(ControllerTest):
    def change(self, switch, state):
        event = type("Event", (), {"datapath": switch, "state": state})
        self.app.state_change_handler(event)

    def test_disconnected_switch_is_removed(self):
        self.app.mac_locations["aa"] = (3, 3)
        self.app.previous_port_stats[(3, 1)] = {}
        self.change(self.switches[3], DEAD_DISPATCHER)
        self.assertNotIn(3, self.app.datapaths)
        self.assertFalse([link for link in self.app.topology_links if 3 in (link[0], link[2])])
        self.assertEqual((self.app.mac_locations, self.app.previous_port_stats), ({}, {}))

    def test_late_goodbye_of_a_replaced_connection_is_ignored(self):
        new = FakeSwitch(3)
        self.change(new, MAIN_DISPATCHER)
        self.change(self.switches[3], DEAD_DISPATCHER)
        self.assertIs(self.app.datapaths[3], new)


class GradualRecoveryTest(ControllerTest):
    """The optional setting that moves flows back slowly after a repair."""

    def setUp(self):
        super().setUp()
        self.app._recovery_cfg = {"enabled": True, "hold_down_s": 0.05, "stagger_ms": 1}
        self.app.sensor_flow_priorities = {
            KEY: 210,
            ("10.0.0.2", 3, "00:00:00:00:00:02", HEAD_MAC, 4): 110,
        }

    def test_flows_wait_and_the_most_important_one_moves_last(self):
        self.app._recovery_on_restore("link added")
        self.assertEqual(self.switches[3].deletions(), [])
        hub.sleep(0.5)
        moved = [rule.match["eth_src"] for rule in self.switches[3].deletions()]
        self.assertEqual(moved, ["00:00:00:00:00:02", "00:00:00:00:00:01"])

    def test_new_failure_cancels_the_move(self):
        self.app._recovery_on_restore("link added")
        self.app._recovery_generation += 1
        hub.sleep(0.5)
        self.assertEqual(self.switches[3].deletions(), [])


class BackupRoutingTest(ControllerTest):
    def setUp(self):
        super().setUp()
        self.app._backup_path_tick()
        self.primary = self.app._backup.cfg["primary"]
        self.port = (self.primary.get("ports") or [self.primary.get("port")])[0]

    def rules(self):
        return [
            rule
            for switch in self.switches.values()
            for rule in switch.rules()
            if rule.cookie == backup_path.COOKIE
        ]

    def test_link_failure_installs_the_backup_rules_at_once(self):
        self.assertEqual(self.rules(), [])
        self.port_status(self.primary["switch"], self.port, down=True)
        self.assertTrue(self.app._backup.active)
        wanted = len(backup_path.flow_specs(self.app._backup.cfg))
        self.assertGreaterEqual(len(self.rules()), wanted)
        self.assertEqual(self.read("backup_path_status.json")["state"], "ACTIVE")

    def test_rules_are_put_back_after_a_flow_deletion(self):
        self.port_status(self.primary["switch"], self.port, down=True)
        before = len(self.rules())
        self.app._invalidate_forwarding_flows("test")
        self.assertGreater(len(self.rules()), before)

    def test_raising_a_priority_leaves_the_backup_rules_in_place(self):
        self.port_status(self.primary["switch"], self.port, down=True)
        self.app.mac_locations[HEAD_MAC] = (5, 9)
        self.switches[3].sent.clear()
        self.app._update_sensor_flow_priority(
            self.switches[3], KEY[2], HEAD_MAC, 3, "10.0.0.1", 7, 500.0, True
        )
        raised = self.switches[3].rules()[-1]
        self.assertLess(raised.priority, self.rules()[0].priority)
        (deletion,) = self.switches[3].deletions()
        self.assertEqual(raised.cookie & deletion.cookie_mask, deletion.cookie)
        self.assertNotEqual(backup_path.COOKIE & deletion.cookie_mask, deletion.cookie)

    def test_error_does_not_stop_the_controller(self):
        with patch.object(self.app._backup, "update", side_effect=RuntimeError("broken")):
            self.app._backup_path_tick()
        self.assertIn("broken", self.output.getvalue())
