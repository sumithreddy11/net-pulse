"""Identity and ownership checks, so a shutdown only touches what the same run created."""

import json
import os
import signal
import subprocess
from pathlib import Path

OWNER_KEY = "netpulse_owner"


def identity(pid):
    stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return {
        "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        "pid": pid,
        "parent": int(stat[1]),
        "group": int(stat[2]),
        "session": int(stat[3]),
        "start_ticks": int(stat[19]),
        "argv": [
            os.fsdecode(arg)
            for arg in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            if arg
        ],
    }


def verify_process(saved):
    if identity(saved["pid"]) != saved:
        raise RuntimeError(f"Process identity changed: {saved['pid']}")


def verify_node(saved, name, runner_pid):
    verify_process(saved)
    pid = saved["pid"]
    if (
        saved["parent"] != runner_pid
        or saved["group"] != pid
        or saved["session"] != pid
        or saved["argv"][-1:] != [f"mininet:{name}"]
    ):
        raise RuntimeError(f"Unrecognized Mininet node identity: {name}")
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal() or int(process.name) == pid:
            continue
        try:
            stat = (process / "stat").read_text().rsplit(")", 1)[1].split()
        except (FileNotFoundError, ProcessLookupError):
            continue
        if int(stat[2]) == pid or int(stat[3]) == saved["session"]:
            raise RuntimeError(f"Unexpected process {process.name} in node group or session {name}")


def signal_owned(saved, sig):
    pid = saved["pid"]
    fd = os.pidfd_open(pid)
    try:
        verify_process(saved)
        signal.pidfd_send_signal(fd, sig)
    finally:
        os.close(fd)


def stop_head(process, saved, deadline):
    if process.poll() is None:
        signal_owned(saved, signal.SIGTERM)
        try:
            process.wait(timeout=deadline)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"HEAD PID {process.pid} still alive after {deadline}s") from exc
    if process.returncode != 0:
        raise RuntimeError(
            f"HEAD PID {process.pid} exited {process.returncode}; finalization unverified"
        )


def ovsdb(operations, endpoint="unix:/var/run/openvswitch/db.sock"):
    response = subprocess.run(
        [
            "ovsdb-client",
            "--timeout=6",
            "transact",
            endpoint,
            json.dumps(["Open_vSwitch", *operations]),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=8,
    )
    results = json.loads(response.stdout)
    if (
        not isinstance(results, list)
        or len(results) != len(operations)
        or any(not isinstance(row, dict) or "error" in row for row in results)
    ):
        raise RuntimeError(f"Conditional OVSDB transaction failed: {results!r}")
    return results


def bridge_snapshot(names, owner, transact=ovsdb, allow_missing=False):
    results = transact(
        [
            {
                "op": "select",
                "table": "Bridge",
                "where": [["name", "==", name]],
                "columns": ["_uuid", "name", "external_ids", "ports"],
            }
            for name in names
        ]
    )
    bridges = {}
    for name, result in zip(names, results):
        rows = result["rows"]
        if not rows and allow_missing:
            continue
        if len(rows) != 1 or dict(rows[0]["external_ids"][1]).get(OWNER_KEY) != owner:
            raise RuntimeError(f"Bridge identity or ownership mismatch: {name}")
        bridges[name] = rows[0]
    return bridges


def remove_bridges(bridges, transact=ovsdb):
    if not bridges:
        return
    waits = [
        {
            "op": "wait",
            "timeout": 0,
            "table": "Bridge",
            "where": [["name", "==", name]],
            "columns": list(row),
            "until": "==",
            "rows": [row],
        }
        for name, row in bridges.items()
    ]
    ids = [row["_uuid"] for row in bridges.values()]
    # Atomically detach the ports and remove the owned bridges from the root
    # set. OVSDB garbage collection removes the now-unreferenced bridge rows.
    transact(
        waits
        + [
            {
                "op": "mutate",
                "table": "Open_vSwitch",
                "where": [],
                "mutations": [["bridges", "delete", ["set", ids]]],
            },
        ]
    )


def verify_bridge_ports(bridges, endpoints, transact=ovsdb):
    expected = {name: {name} for name in bridges}
    for link in endpoints:
        for node, name in link:
            if node in expected:
                expected[node].add(name)
    ports = transact(
        [{"op": "select", "table": "Port", "where": [], "columns": ["_uuid", "name"]}]
    )[0]["rows"]
    names = {row["_uuid"][1]: row["name"] for row in ports}
    for name, row in bridges.items():
        data = row["ports"]
        ids = data[1] if data[0] == "set" else [data]
        actual = {names[item[1]] for item in ids}
        if actual != expected[name]:
            raise RuntimeError(f"Unexpected port membership on {name}: {sorted(actual)}")


def retire_bridges(saved, owner, steps, persist, transact=ovsdb):
    observed = bridge_snapshot(list(saved), owner, transact, allow_missing=True)
    phase = steps.get("bridges")
    if phase == "DONE":
        if observed:
            raise RuntimeError("A bridge name was reused after verified removal")
        return
    if phase == "STARTED" and not observed:
        steps["bridges"] = "DONE"
        persist()
        return
    if observed != saved:
        raise RuntimeError("Bridge UUID, ownership or ports changed before cleanup")
    steps["bridges"] = "STARTED"
    persist()
    remove_bridges(saved, transact)
    if bridge_snapshot(list(saved), owner, transact, allow_missing=True):
        raise RuntimeError("An expected bridge still exists after conditional removal")
    steps["bridges"] = "DONE"
    persist()


def stop_identity(state):
    return {"owner": state["owner"], "runner_identity": state["runner_identity"]}


def validated_stop_request(state, launcher, network):
    """The request a running launcher accepts, after checking that it is still that process."""
    if state.get("network") != network or state.get("status") not in {
        "RUNNING",
        "CLEANUP_INCOMPLETE",
    }:
        raise RuntimeError("Lifecycle state does not allow a stop request")
    request = stop_identity(state)
    saved = request["runner_identity"]
    verify_process(saved)
    scripts = [arg for arg in saved["argv"] if Path(arg).name == launcher.name]
    if len(scripts) != 1 or saved["argv"][-1:] != ["--start"]:
        raise RuntimeError("The recorded process is not a network launcher")
    script = Path(scripts[0])
    if not script.is_absolute():
        script = Path(f"/proc/{saved['pid']}/cwd").resolve() / script
    if script.resolve() != launcher.resolve():
        raise RuntimeError("The recorded launcher belongs to another folder")
    return request
