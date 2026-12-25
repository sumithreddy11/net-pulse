#!/usr/bin/env python3
"""The web dashboard for the network selected with SDN_NETWORK."""

import json
import os
import sqlite3
import sys
from pathlib import Path

from flask import Flask, jsonify, render_template

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from netpulse import paths
from netpulse.dashboard import (
    control_api,
    extender_api,
    incidents,
    live,
    logs,
    network_api,
    sensors_api,
)

DEFAULT_PORT = 15000

app = Flask(__name__)
for module in (network_api, control_api, sensors_api, incidents, logs, extender_api):
    app.register_blueprint(module.api)


@app.route("/")
def index():
    return render_template("index.html")


@app.errorhandler(sqlite3.Error)
def database_unavailable(exc):
    app.logger.warning("Database unavailable: %s", exc)
    return jsonify(error="The database is not available at the moment"), 503


@app.after_request
def finish(response):
    if response.is_json:
        response.headers["Cache-Control"] = "no-store"
        if paths.network() != "net10" and response.status_code == 200:
            response.set_data(json.dumps(live.number_switches_from_one(response.get_json())))
    return response


def main():
    # Local access only: the pages have no login.
    app.run(host="127.0.0.1", port=int(os.environ.get("SDN_DASH_PORT") or DEFAULT_PORT))


if __name__ == "__main__":
    main()
