"""Shared by the tests: every test gets its own empty runtime folder."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class Clock:
    """A clock that only moves when a test says so."""

    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class RuntimeTest(unittest.TestCase):
    network = "net10"

    def setUp(self):
        self.runtime = Path(tempfile.mkdtemp(prefix="netpulse-test-"))
        self.addCleanup(shutil.rmtree, self.runtime, ignore_errors=True)
        settings = {k: v for k, v in os.environ.items() if not k.startswith("SDN_")}
        settings |= {"SDN_NETWORK": self.network, "SDN_RUNTIME_DIR": str(self.runtime)}
        environment = patch.dict(os.environ, settings, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def write(self, name, content):
        path = self.runtime / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return path

    def read(self, name):
        return json.loads((self.runtime / name).read_text())
