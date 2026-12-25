from types import SimpleNamespace

from ryu.ofproto import ofproto_v1_3

from netpulse.controller.packet_in_guard import PacketInGuard
from tests.controller.fakes import HEAD_MAC, ControllerTest, output_ports
from tests.helpers import Clock

SENSOR_MAC = "00:00:00:00:00:01"


class ForwardingTest(ControllerTest):
    def learn_head(self):
        self.app.mac_locations[HEAD_MAC] = (5, 9)

    def test_new_switch_sends_unknown_packets_to_the_controller(self):
        switch = self.switches[1]
        self.app.switch_features_handler(SimpleNamespace(msg=SimpleNamespace(datapath=switch)))
        self.assertIn([ofproto_v1_3.OFPP_CONTROLLER], [output_ports(r) for r in switch.rules()[:1]])

    def test_sensor_traffic_gets_a_rule_with_its_queue(self):
        self.learn_head()
        self.packet_in(3, 3, self.reading())
        (rule,) = self.switches[3].rules()
        self.assertEqual(output_ports(rule), [2])  # straight to switch 5
        queue = rule.instructions[0].actions[0].queue_id
        metadata = self.app._get_sensor_metadata("10.0.0.1")
        self.assertEqual(queue, self.app._get_queue_id(metadata))
        self.assertEqual(rule.priority, 100 + metadata["priority"])
        self.assertEqual(self.app.mac_locations[SENSOR_MAC], (3, 3))

    def test_transit_ports_are_not_mistaken_for_hosts(self):
        self.packet_in(5, 2, self.reading())
        self.assertNotIn(SENSOR_MAC, self.app.mac_locations)

    def test_broadcast_follows_the_loop_free_tree(self):
        self.packet_in(3, 3, self.question())
        (sent,) = self.switches[3].packets_out()
        ports = output_ports(sent)
        self.assertNotIn(3, ports)  # not back to the sender
        self.assertEqual(
            set(ports), {1, 2, 4} - {p for s, p in self.app.flood_blocked_ports if s == 3}
        )
        self.assertTrue(self.app.flood_blocked_ports)

    def test_broadcast_waits_until_the_topology_is_known(self):
        self.app._topology_changed_at = 2e10
        self.packet_in(3, 3, self.question())
        self.assertEqual(output_ports(self.switches[3].packets_out()[0]), [])
        self.assertEqual(self.app.flood_held_count, 1)

    def test_repeats_of_an_installed_flow_are_not_processed_again(self):
        self.learn_head()
        for _ in range(3):
            self.packet_in(3, 3, self.reading())
        self.assertEqual(len(self.switches[3].rules()), 1)
        self.assertEqual(len(self.switches[3].packets_out()), 3)


class PriorityTest(ControllerTest):
    def setUp(self):
        super().setUp()
        self.app.mac_locations[HEAD_MAC] = (5, 9)
        self.key = ("10.0.0.1", 3, SENSOR_MAC, HEAD_MAC, 3)

    def sample(self, rate, anomaly=False, port=3):
        self.app._update_sensor_flow_priority(
            self.switches[3], SENSOR_MAC, HEAD_MAC, port, "10.0.0.1", 10, rate, anomaly
        )
        return self.app.sensor_flow_priorities.get(self.key, 110)

    def test_raised_at_once_and_restored_after_three_normal_samples(self):
        self.assertEqual(self.sample(900, anomaly=True), 210)
        self.assertEqual([self.sample(150) for _ in range(3)], [210, 210, 110])

    def test_idle_sensor_needs_three_quiet_samples(self):
        self.sample(900, anomaly=True)
        self.assertEqual([self.sample(rate) for rate in (1, 1, 150, 1, 1, 1)][-2:], [210, 110])

    def test_rule_never_points_back_to_the_sender(self):
        self.app.mac_locations[HEAD_MAC] = (3, 3)
        self.assertEqual(self.sample(900, anomaly=True), 110)
        self.assertEqual(self.switches[3].sent, [])


class FlowRemovedTest(ControllerTest):
    KEY = ("10.0.0.1", 3, SENSOR_MAC, HEAD_MAC, 3)

    def removed(self, cookie, reason):
        message = SimpleNamespace(cookie=cookie, reason=reason, datapath=self.switches[3])
        self.app.flow_removed_handler(SimpleNamespace(msg=message))
        return self.KEY in self.app.sensor_flow_priorities

    def setUp(self):
        super().setUp()
        self.app.sensor_flow_priorities[self.KEY] = 210
        self.app._register_sensor_flow_cookie(self.KEY, 1)

    def test_idle_flow_is_forgotten(self):
        self.assertFalse(self.removed(1, ofproto_v1_3.OFPRR_IDLE_TIMEOUT))

    def test_priority_survives_a_replaced_rule(self):
        self.assertTrue(self.removed(1, ofproto_v1_3.OFPRR_DELETE))

    def test_late_message_about_an_older_rule_is_ignored(self):
        self.app._register_sensor_flow_cookie(self.KEY, 2)
        self.assertTrue(self.removed(1, ofproto_v1_3.OFPRR_IDLE_TIMEOUT))
        self.assertTrue(self.removed(99, ofproto_v1_3.OFPRR_IDLE_TIMEOUT))


class PacketInGuardTest(ControllerTest):
    def test_only_the_general_rule_is_metered(self):
        switch = self.switches[1]
        PacketInGuard(pps=50).install(switch, lambda datapath, rule: datapath.send_msg(rule))
        metered = [
            rule.priority
            for rule in switch.rules()
            if any(getattr(i, "meter_id", None) for i in rule.instructions)
        ]
        self.assertEqual((metered, len(switch.rules())), ([0], 3))

    def test_zero_switches_it_off(self):
        PacketInGuard(pps=0).install(self.switches[1], None)
        self.assertEqual(self.switches[1].sent, [])

    def test_repeats_are_only_recognised_briefly(self):
        clock = Clock()
        guard = PacketInGuard(pps=1, window_s=1, clock=clock)
        guard.remember("flow", ["out"])
        self.assertEqual(guard.recent_actions("flow"), ["out"])
        clock.now += 1.1
        self.assertIsNone(guard.recent_actions("flow"))
