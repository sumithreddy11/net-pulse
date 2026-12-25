"""Records why the HEAD changed a zone level or commanded the controller, and what happened."""

from netpulse.core import decision_ledger
from netpulse.core.files import read_json
from netpulse.head.zone_correlation import LEVELS

ACTIONS = {
    "NORMAL": "Return to the normal schedule",
    "WATCH": "Poll faster",
    "ALERT": "Poll at the shortest interval and give the zone's sensors priority",
    "CRITICAL": "Poll at the shortest interval and give the zone's sensors priority",
}


def listed(addresses):
    return ", ".join(addresses) or "none"


class DecisionLog:
    def __init__(self, path, ack_path):
        self.ledger = decision_ledger.Ledger(str(path))
        self.ack_path = ack_path
        self.levels = {}
        self.commands = {}  # sequence number -> (ledger row, time issued)
        self.acknowledged = set()
        self.ack_mtime = None

    def record(self, zones, command, now):
        for name, zone in zones.items():
            old, new = self.levels.get(name, "NORMAL"), zone["level"]
            self.levels[name] = new
            if old != new:
                self._zone_changed(name, zone, old, new, now)
        if command["seq"] not in self.commands:
            self._command_issued(command, now)

    def _zone_changed(self, name, zone, old, new, now):
        direction = "raised" if LEVELS.index(new) > LEVELS.index(old) else "lowered"
        self.ledger.add(
            {
                "ts": now,
                "kind": "ZONE_LEVEL",
                "subject": name,
                "trigger": (
                    f"Zone {name} {direction} {old} -> {new}: "
                    f"critical {listed(zone['hard'])}, warning {listed(zone['soft'])}"
                ),
                "inputs": {key: zone[key] for key in ("hard", "soft", "critical_count")},
                "action": ACTIONS[new],
                "expected_outcome": (
                    "Evidence must stay below this level for the hold period before stepping down"
                ),
            }
        )

    def _command_issued(self, command, now):
        number, floor = command["seq"], command["polling_floor_s"]
        escalated = command["escalate_ips"]
        if floor or escalated:
            trigger = f"Command #{number}: poll every {floor} s, priority for {listed(escalated)}"
        else:
            trigger = f"Command #{number}: back to the normal schedule"
        row = self.ledger.add(
            {
                "ts": now,
                "kind": "COMMAND",
                "subject": "controller",
                "trigger": trigger,
                "inputs": dict(command),
                "action": (
                    "The controller uses the shorter of its own interval and this one, and "
                    "raises the priority of the listed sensors"
                ),
                "expected_outcome": (
                    "Controller acknowledges within one polling tick; the command expires "
                    "unless it is refreshed"
                ),
            }
        )
        self.commands[number] = (row, now)  # the row is None while the ledger cannot be written

    def read_acknowledgement(self):
        """Complete a command's record once the controller reports that it was applied."""
        try:
            mtime = self.ack_path.stat().st_mtime
            if mtime == self.ack_mtime:
                return
        except OSError:
            return
        ack, self.ack_mtime = read_json(self.ack_path), mtime
        if not isinstance(ack, dict) or ack.get("state") != "applied":
            return
        number, applied = ack.get("seq"), ack.get("applied_at")
        escalated = ack.get("escalate_ips", [])
        if number not in self.commands or number in self.acknowledged:
            return
        row, issued = self.commands[number]
        if type(applied) not in (int, float) or applied < issued or not isinstance(escalated, list):
            return
        outcome = (
            f"Applied {applied - issued:.2f} s after it was issued, "
            f"with priority for {len(escalated)} sensors"
        )
        if self.ledger.set_outcome(row, outcome, applied):
            self.acknowledged.add(number)

    def close(self):
        self.ledger.close()
