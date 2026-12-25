#!/usr/bin/env python3
"""Opens every page of a running dashboard in headless Firefox and looks for errors.

    python3 tests/browser/check_dashboard.py [folder for screenshots]

This is not part of run_tests.sh, because it needs a running network, Firefox and geckodriver.
"""

import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

DASHBOARD = f"http://127.0.0.1:{os.environ.get('SDN_DASH_PORT') or 15000}"
SENSOR = "SENSOR-001"


class Browser:
    """The few WebDriver commands that are needed here."""

    def __init__(self, profile, port):
        self.port = port
        self.driver = subprocess.Popen(
            ["geckodriver", "--port", str(port)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        options = {"args": ["-headless", "-no-remote", "-profile", profile]}
        capabilities = {"browserName": "firefox", "moz:firefoxOptions": options}
        for _attempt in range(30):
            try:
                answer = self.send("POST", "", {"capabilities": {"alwaysMatch": capabilities}})
                break
            except urllib.error.URLError:
                time.sleep(0.3)
        self.session = f"/{answer['sessionId']}"

    def send(self, method, path, body=None):
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/session{path}",
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)["value"]
        except urllib.error.HTTPError as exc:
            raise RuntimeError(json.load(exc)["value"]["message"]) from exc

    def resize(self, width, height):
        self.send("POST", f"{self.session}/window/rect", {"width": width, "height": height})

    def open(self, url):
        self.send("POST", f"{self.session}/url", {"url": url})

    def run(self, script):
        return self.send("POST", f"{self.session}/execute/sync", {"script": script, "args": []})

    def screenshot(self, path):
        path.write_bytes(base64.b64decode(self.send("GET", f"{self.session}/screenshot")))

    def close(self):
        self.send("DELETE", self.session)
        self.driver.terminate()


# What must be on a page once it has loaded: an expression that becomes true.
PAGES = {
    "overview": "$('#overview-cards .big').length === 6 && $('#overview-health .row').length >= 6",
    "topology": "$('#topology-size')[0].textContent.includes(' switches, ')",
    "traffic": "$('#traffic-ports .bar').length > 0",
    "flows": "$('#flow-table tr[data-row]').length > 0",
    "switches": "$('#switch-cards button').length >= 5 && $('#switch-table tr[data-row]').length",
    "adaptive": "$('#adaptive-cards .big').length === 4 && $('#backup-status .row').length",
    "zones": "$('#zone-list .row').length > 0 && $('#zone-table tr[data-row]').length > 0",
    "incidents": "$('#incident-cards .big').length === 7 && $('#history-table tr[data-row]').length",
    f"sensors/{SENSOR}": "!$('#sensor-details')[0].hidden && $('#sensor-list a').length > 0",
    "controller": "$('#controller-cards .big').length === 8",
    "logs": "$('#log-table tr[data-row]').length > 0",
    "extender": "!$('#extender-form')[0].hidden || !$('#extender-unsupported')[0].hidden",
}
QUERY = "const $ = (selector) => document.querySelectorAll(selector);"
RECORD_ERRORS = """
    window.problems = [];
    console.error = (...parts) => window.problems.push(parts.join(" "));
    window.addEventListener("error", (event) => window.problems.push(event.message));
    window.addEventListener("unhandledrejection", (event) => window.problems.push(String(event.reason)));
"""


def check_page(browser, page, condition):
    browser.run(f"window.location.hash = '{page}'")
    deadline = time.monotonic() + 15
    while not browser.run(f"{QUERY} return Boolean({condition})"):
        if time.monotonic() > deadline:
            return "the expected content did not appear"
        time.sleep(0.2)
    time.sleep(0.4)
    problems = browser.run("return window.problems.splice(0)")
    if browser.run("return document.documentElement.scrollWidth > window.innerWidth"):
        problems.append("the page is wider than the window")
    return "; ".join(problems)


def check_all_pages(size, width, port, folder):
    """Number of pages with a problem."""
    failed = 0
    # Firefox from the snap store can only read visible folders below the home folder.
    with tempfile.TemporaryDirectory(dir=Path.home(), prefix="netpulse-browser-") as profile:
        browser = Browser(profile, port)
        try:
            browser.resize(width, 1000)
            browser.open(DASHBOARD)
            browser.run(RECORD_ERRORS)
            for page, condition in PAGES.items():
                problem = check_page(browser, page, condition)
                failed += bool(problem)
                print("FAIL" if problem else "ok  ", page + size, problem, flush=True)
                if folder:
                    browser.screenshot(folder / f"{page.split('/')[0]}{size}.png")
        finally:
            browser.close()
    return failed


def main():
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if folder:
        folder.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor() as pool:
        wide = pool.submit(check_all_pages, "", 1440, 4455, folder)
        narrow = pool.submit(check_all_pages, "-small", 500, 4456, folder)
    sys.exit(1 if wide.result() + narrow.result() else 0)


if __name__ == "__main__":
    main()
