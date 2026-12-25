import os
import subprocess
import sys
import tempfile
from unittest.mock import patch

from netpulse import launcher
from netpulse.core import scenario_control
from tests.helpers import RuntimeTest


class LauncherTest(RuntimeTest):
    def test_one_sensor_per_host(self):
        for name, count, last in (("net10", 10, "ch10"), ("net50", 50, "s50h50")):
            with self.subTest(name), patch.dict(os.environ):
                hosts = launcher.Runner(name).sensor_hosts()
                self.assertEqual(len(hosts), count)
                self.assertEqual(hosts[last], f"SENSOR-{count:03d}")

    def test_finds_only_programs_of_its_own_runtime_folder(self):
        script = self.write("sender.py", "import time; time.sleep(30)")
        with tempfile.TemporaryDirectory() as other:
            programs = [
                subprocess.Popen(
                    [sys.executable, str(script)], env={**os.environ, "SDN_RUNTIME_DIR": folder}
                )
                for folder in (str(self.runtime), other)
            ]
            try:
                runner = launcher.Runner("net10")
                launcher.wait_until(runner.processes, 5, "not found")
                self.assertEqual(runner.processes(), {programs[0].pid: "sender.py"})
            finally:
                for program in programs:
                    program.terminate()
                    program.wait()

    def test_refuses_to_start_without_a_network(self):
        runner = launcher.Runner("net10")
        with patch.object(runner, "namespaces", return_value={}):
            with self.assertRaisesRegex(SystemExit, "is not up"):
                runner.start_services()

    def test_refuses_to_start_while_the_network_is_being_built(self):
        self.write("lifecycle_state.json", {"status": "STARTING"})
        runner = launcher.Runner("net50")
        with patch.object(runner, "namespaces", return_value=dict.fromkeys(range(51))):
            with self.assertRaisesRegex(SystemExit, "STARTING"):
                runner.start_services()

    def test_waits_until_sensors_reach_the_head(self):
        runner = launcher.Runner("net10")
        hosts = {host: pid for pid, host in enumerate(runner.sensor_hosts(), 1)}
        self.write("topology_status.json", {"switch_links": 4})
        with self.assertRaisesRegex(SystemExit, "every switch link"):
            runner.wait_for_routes(hosts, timeout=0.1)
        self.write("topology_status.json", {"switch_links": 5})
        with patch.object(launcher.subprocess, "Popen") as ping:
            ping.return_value.wait.side_effect = [1] * 10 + [0] * 10
            runner.wait_for_routes(hosts)
            self.assertEqual(ping.call_count, 20)
            ping.return_value.wait.side_effect = None
            ping.return_value.wait.return_value = 1
            with self.assertRaisesRegex(SystemExit, "cannot reach the HEAD"):
                runner.wait_for_routes(hosts, timeout=0.1)

    def test_new_run_ignores_the_commands_of_the_last_one(self):
        runner = launcher.Runner("net10")
        runner.change_scenario("SENSOR-001", "critical")
        with patch.object(runner, "start_sensor") as start:
            runner.start_sensors(dict.fromkeys(runner.sensor_hosts(), 1))
        self.assertEqual(start.call_count, 10)
        self.assertFalse(scenario_control.CHANNEL.command("SENSOR-001"))

    def test_scenario_command(self):
        runner = launcher.Runner("net10")
        runner.change_scenario("SENSOR-001", "critical")
        self.assertEqual(scenario_control.CHANNEL.command("SENSOR-001")["scenario"], "critical")
        with self.assertRaises(SystemExit):
            runner.change_scenario("SENSOR-999", "critical")
