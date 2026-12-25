"""The Topology Extender page: preview a change of the 10-sensor network, then apply it."""

import subprocess

from flask import Blueprint, jsonify, request

from netpulse import paths
from netpulse.extender import catalog, pipeline

api = Blueprint("extender", __name__)
_previewed = {"plan": None}


@api.route("/api/topology/sensor_types")
def sensor_types():
    return jsonify(sensor_types=sorted(catalog.load()), supported=paths.network() == "net10")


@api.before_request
def refuse_unsafe_requests():
    """Changes run commands as root. Only this machine may ask for them, and only with JSON,
    which a page from another website cannot send without permission."""
    if request.method != "POST":
        return None
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return jsonify(ok=False, error="only allowed from the dashboard's own machine"), 403
    if not request.is_json:
        return jsonify(ok=False, error="Content-Type must be application/json"), 415
    if paths.network() != "net10":
        return jsonify(ok=False, error="only the 10-sensor network can be extended"), 409
    return None


@api.route("/api/topology/preview", methods=["POST"])
def preview():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify(ok=False, error="expected a JSON object"), 400
    try:
        sensors = {kind: int(count) for kind, count in (body.get("add_sensors") or {}).items()}
        plan = pipeline.plan_extension(int(body.get("add_switches", 0)), sensors)
    except (KeyError, TypeError, ValueError, AttributeError, RuntimeError, OSError) as exc:
        return jsonify(ok=False, error=str(exc)), 400
    except subprocess.SubprocessError as exc:
        return jsonify(ok=False, error=str(exc)), 500
    _previewed["plan"] = plan
    shown = ("new_switches", "placements", "shell_plan", "load_comparison", "head_cmdline")
    return jsonify(ok=True, **{key: plan[key] for key in shown})


@api.route("/api/topology/apply", methods=["POST"])
def apply():
    """Only runs what was previewed; nothing in the request itself is executed."""
    plan, _previewed["plan"] = _previewed["plan"], None
    if plan is None:
        return jsonify(ok=False, error="preview the change first"), 400
    return jsonify(pipeline.apply_extension(plan))
