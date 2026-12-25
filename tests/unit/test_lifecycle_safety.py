"""The bigger networks only stop programs and switches that they started themselves."""

import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from netpulse import paths
from netpulse.network import lifecycle_safety as safety

LAUNCHER = paths.ROOT / "netpulse/network/lifecycle.py"


class ProcessTest(unittest.TestCase):
    def test_reused_process_number_is_noticed(self):
        current = safety.identity(os.getpid())
        saved = {**current, "start_ticks": current["start_ticks"] - 1}
        with self.assertRaisesRegex(RuntimeError, "identity changed"):
            safety.verify_process(saved)

    def test_stop_request_needs_the_recorded_process(self):
        actual = {"pid": 12, "start_ticks": 8, "argv": ["python3", str(LAUNCHER), "--start"]}
        state = {"network": "net50", "status": "RUNNING", "owner": "run"}
        with patch.object(safety, "identity", return_value=actual):
            state["runner_identity"] = {**actual, "start_ticks": 7}
            with self.assertRaisesRegex(RuntimeError, "identity changed"):
                safety.validated_stop_request(state, LAUNCHER, "net50")
            state["runner_identity"] = actual
            self.assertEqual(
                safety.validated_stop_request(state, LAUNCHER, "net50"),
                {"owner": "run", "runner_identity": actual},
            )
            with self.assertRaisesRegex(RuntimeError, "does not allow"):
                safety.validated_stop_request(state, LAUNCHER, "net100")
            with self.assertRaisesRegex(RuntimeError, "another folder"):
                safety.validated_stop_request(state, Path("/elsewhere/lifecycle.py"), "net50")

    def test_foreign_host_process_is_refused(self):
        saved = {"pid": 50, "parent": 42, "group": 50, "session": 50, "argv": ["mininet:s50h1"]}
        for overrides in ({"parent": 41}, {"session": 49}, {"argv": ["mininet:other"]}):
            candidate = {**saved, **overrides}
            with patch.object(safety, "identity", return_value=candidate):
                with self.assertRaisesRegex(RuntimeError, "node identity"):
                    safety.verify_node(candidate, "s50h1", 42)

    def test_unexpected_program_in_a_host_is_noticed(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = Path(directory) / "51"
            fake.mkdir()
            (fake / "stat").write_text("51 (unrelated) S 1 50 51")
            saved = {"pid": 50, "parent": 42, "group": 50, "session": 50, "argv": ["mininet:s50h1"]}
            with patch.object(safety, "identity", return_value=saved), patch.object(
                safety, "Path", return_value=Path(directory)
            ):
                with self.assertRaisesRegex(RuntimeError, "Unexpected process"):
                    safety.verify_node(saved, "s50h1", 42)

    def test_slow_head_is_not_killed(self):
        proc = Mock(pid=123, returncode=None)
        proc.poll.return_value = None
        proc.wait.side_effect = subprocess.TimeoutExpired("HEAD fixture", 1)
        with patch.object(safety, "signal_owned") as send:
            with self.assertRaisesRegex(RuntimeError, "still alive"):
                safety.stop_head(proc, {"pid": 123}, 1)
            send.assert_called_once_with({"pid": 123}, signal.SIGTERM)
            proc.kill.assert_not_called()
            send.reset_mock()
            proc.poll.return_value = proc.returncode = 0
            safety.stop_head(proc, {"pid": 123}, 1)
            send.assert_not_called()

    def test_failed_head_shutdown_is_reported(self):
        proc = Mock(pid=123, returncode=1)
        proc.poll.return_value = 1
        with self.assertRaisesRegex(RuntimeError, "finalization unverified"):
            safety.stop_head(proc, {"pid": 123}, 1)


class SwitchDatabaseTest(unittest.TestCase):
    def test_changed_bridges_are_left_alone(self):
        tools = [
            shutil.which(name)
            for name in ("ovsdb-tool", "ovsdb-server", "ovsdb-client", "ovs-vsctl")
        ]
        schema = Path("/usr/share/openvswitch/vswitch.ovsschema")
        if not all(tools) or not schema.exists():
            self.skipTest("Open vSwitch is not installed")
        tool, server, _, vsctl = tools
        with tempfile.TemporaryDirectory(prefix="netpulse-ovsdb-") as directory:
            directory = Path(directory)
            db, unix = directory / "fixture.db", directory / "db.sock"
            remote = f"unix:{unix}"
            subprocess.run([tool, "create", str(db), str(schema)], check=True)
            with subprocess.Popen(
                [
                    server,
                    str(db),
                    f"--remote=punix:{unix}",
                    f"--unixctl={directory / 'ctl'}",
                    f"--pidfile={directory / 'pid'}",
                ],
                stderr=subprocess.PIPE,
            ) as proc:
                try:
                    until = time.monotonic() + 5
                    while not unix.exists() and proc.poll() is None and time.monotonic() < until:
                        time.sleep(0.02)
                    self.assertTrue(unix.is_socket())

                    def ctl(*args):
                        return subprocess.check_output(
                            [vsctl, f"--db={remote}", "--timeout=3", "--no-wait", *args], text=True
                        ).strip()

                    def tx(ops):
                        return safety.ovsdb(ops, remote)

                    ctl("init")
                    ctl("add-br", "unrelated")
                    for change in ("owner", "ports", "uuid"):
                        ctl(
                            "add-br",
                            "owned",
                            "--",
                            "set",
                            "Bridge",
                            "owned",
                            "external_ids:netpulse_owner=run",
                        )
                        old = safety.bridge_snapshot(["owned"], "run", tx)
                        if change == "owner":
                            ctl("set", "Bridge", "owned", "external_ids:netpulse_owner=other")
                        elif change == "ports":
                            ctl("add-port", "owned", "foreign-port")
                        else:
                            ctl("del-br", "owned")
                            ctl(
                                "add-br",
                                "owned",
                                "--",
                                "set",
                                "Bridge",
                                "owned",
                                "external_ids:netpulse_owner=run",
                            )
                        with self.subTest(change=change), self.assertRaisesRegex(
                            RuntimeError, "Conditional OVSDB"
                        ):
                            safety.remove_bridges(old, tx)
                        self.assertEqual(set(ctl("list-br").splitlines()), {"owned", "unrelated"})
                        ctl("del-br", "owned")
                    ctl(
                        "add-br",
                        "owned",
                        "--",
                        "set",
                        "Bridge",
                        "owned",
                        "external_ids:netpulse_owner=run",
                    )
                    saved = safety.bridge_snapshot(["owned"], "run", tx)
                    # The connection breaks after the removal but before it was recorded.
                    steps = {}

                    def interrupted(ops):
                        results = tx(ops)
                        if any(op["op"] == "mutate" for op in ops):
                            raise RuntimeError("connection lost after commit")
                        return results

                    with self.assertRaisesRegex(RuntimeError, "lost after commit"):
                        safety.retire_bridges(saved, "run", steps, lambda: None, interrupted)
                    self.assertEqual(steps, {"bridges": "STARTED"})
                    safety.retire_bridges(saved, "run", steps, lambda: None, tx)
                    self.assertEqual(steps, {"bridges": "DONE"})
                    self.assertEqual(ctl("list-br"), "unrelated")
                    ctl(
                        "add-br",
                        "owned",
                        "--",
                        "set",
                        "Bridge",
                        "owned",
                        "external_ids:netpulse_owner=run",
                    )
                    with self.assertRaisesRegex(RuntimeError, "reused"):
                        safety.retire_bridges(saved, "run", steps, lambda: None, tx)
                    self.assertEqual(set(ctl("list-br").splitlines()), {"owned", "unrelated"})
                finally:
                    proc.terminate()
                    proc.wait(timeout=5)
