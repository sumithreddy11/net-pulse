"""Commands to a running sensor, as files in the runtime folder.

Every command has a version that only goes up. The sender remembers the last one it applied,
ignores anything older and writes back an acknowledgement of what it really did.
"""

import time
import uuid

from netpulse import paths
from netpulse.core.files import read_json, write_json


class CommandChannel:
    def __init__(self, kind):
        self.kind = kind

    def _file(self, folder, sensor_id):
        return paths.runtime_dir() / f"{self.kind}_{folder}" / f"{sensor_id}.json"

    def clear(self):
        """Forget what an earlier run left behind."""
        for folder in ("commands", "acks"):
            for path in (paths.runtime_dir() / f"{self.kind}_{folder}").glob("*.json"):
                path.unlink(missing_ok=True)

    def issue(self, sensor_id, **content):
        previous = self.command(sensor_id) or {}
        command = {
            "command_id": str(uuid.uuid4()),
            "version": previous.get("version", 0) + 1,
            "sensor_id": sensor_id,
            "issued_at": time.time(),
            **content,
        }
        write_json(self._file("commands", sensor_id), command)
        return command

    def command(self, sensor_id):
        return read_json(self._file("commands", sensor_id))

    def acknowledge(self, command, **applied):
        write_json(
            self._file("acks", command["sensor_id"]),
            {
                "command_id": command.get("command_id"),
                "version": command["version"],
                "sensor_id": command["sensor_id"],
                "applied_at": time.time(),
                **applied,
            },
        )

    def acknowledgement(self, sensor_id):
        return read_json(self._file("acks", sensor_id))
