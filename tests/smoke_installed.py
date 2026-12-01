"""Smoke-test a wheel installed into the Python environment running this file."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import sysconfig
import tempfile
import time
from pathlib import Path
from urllib.request import Request, urlopen


def executable(name: str) -> Path:
    suffix = ".exe" if os.name == "nt" else ""
    return Path(sysconfig.get_path("scripts")) / f"{name}{suffix}"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def main() -> None:
    with tempfile.TemporaryDirectory() as directory:
        workdir = Path(directory)
        environment = dict(
            os.environ, PYTHONUTF8="1", PYTHONUNBUFFERED="1",
            TEMP=directory, TMP=directory, TMPDIR=directory,
        )
        environment.pop("PYTHONPATH", None)
        info = subprocess.check_output(
            [executable("artifact-sim"), "data", "info"],
            cwd=workdir, env=environment, encoding="utf-8", timeout=30,
        )
        require(bool(json.loads(info)), "The installed CLI could not load the game data")
        subprocess.run(
            [executable("genshin-analyzer"), "--help"],
            cwd=workdir, env=environment, capture_output=True, timeout=30, check=True,
        )
        calendar_path = workdir / "calendar"
        subprocess.run(
            [sys.executable, "-m", "tools.build_material_calendar", "--output", calendar_path],
            cwd=workdir, env=environment, capture_output=True, timeout=30, check=True,
        )
        require(
            {path.name for path in calendar_path.iterdir()} == {"index.html", "calendar.js", "materials.json"},
            "The packaged calendar did not build its three public assets",
        )

        log_path = workdir / "server.log"
        with log_path.open("wb") as log:
            server = subprocess.Popen(
                [sys.executable, "-m", "tools.acceptance_ui", "--port", "0", "--no-browser",
                 "--state-dir", workdir / "state"],
                cwd=workdir, env=environment, stdout=log, stderr=log,
            )
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and server.poll() is None:
                    match = re.search(r"http://127\.0\.0\.1:\d+/", log_path.read_text(encoding="utf-8"))
                    if match:
                        break
                    time.sleep(0.1)
                else:
                    raise RuntimeError("The installed Web launcher did not start")

                base = match.group()
                with urlopen(base, timeout=10) as response:
                    require("生成拟真账号" in response.read().decode("utf-8"), "The packaged HTML is missing")
                request = Request(
                    base + "api/generate",
                    data=json.dumps({"seed": 73, "characters": 3, "artifacts": 20}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                with urlopen(request, timeout=90) as response:
                    account = json.load(response)
                    require(bool(account.get("session_id")), "Installed account generation failed")
                    require(account["account"]["artifact_count"] == 20, "Generated artifact count differs")
            except Exception as error:
                raise RuntimeError(log_path.read_text(encoding="utf-8")) from error
            finally:
                server.terminate()
                server.wait(timeout=10)
    print("Installed CLI, Web launcher, HTML, and account generation passed.")


if __name__ == "__main__":
    main()
