"""Starts (or restarts) the ROS 2 stack from the web UI by running ugv_cont/start_ros.sh on the host.

start_ros.sh restarts the ROS container, so everything ROS held in memory is reset. Before it runs,
the autonomy node is asked to auto-save an unsaved live mapping.
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, Optional

REPO_ROOT = Path(__file__).resolve().parents[3]
START_SCRIPT = REPO_ROOT / "ugv_cont" / "start_ros.sh"
LOG_PATH = Path("/tmp/ugv_web_start_ros.log")
AUTONOMY_ACTION_URL = "http://127.0.0.1:5812/action"
TIMEOUT_SEC = 300.0
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class RosLauncher:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self.state = "idle"  # idle | running | done | failed
        self.started_at: Optional[float] = None
        self.finished_at: Optional[float] = None
        self.message = ""
        self._lines: Deque[str] = deque(maxlen=40)

    def start(self) -> Dict[str, Any]:
        with self._lock:
            if self.state == "running":
                return {"ok": False, "message": "ROS כבר בתהליך הפעלה"}
            if not START_SCRIPT.exists():
                return {"ok": False, "message": f"הסקריפט לא נמצא: {START_SCRIPT}"}
            self.state = "running"
            self.started_at, self.finished_at = time.time(), None
            self.message = "מפעיל את ROS 2 (כ-45 שניות)..."
            self._lines.clear()
        threading.Thread(target=self._run, daemon=True, name="ros-launcher").start()
        return {"ok": True, "message": self.message}

    def _autosave(self) -> None:
        """Best effort: keep an unsaved live mapping before the container restart wipes it."""
        try:
            req = urllib.request.Request(AUTONOMY_ACTION_URL, data=json.dumps({"action": "autosave"}).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=60) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            if res.get("ok") and res.get("saved"):
                self._lines.append(f"המיפוי שלא נשמר נשמר אוטומטית בשם '{res['saved']}'")
        except Exception:
            pass  # ROS is not running, or an older autonomy node without the action

    def _run(self) -> None:
        self._autosave()
        ok, msg = False, ""
        try:
            with open(LOG_PATH, "w", encoding="utf-8") as log:
                proc = subprocess.Popen(["bash", str(START_SCRIPT)], cwd=str(START_SCRIPT.parent),
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                        text=True, encoding="utf-8", errors="replace", start_new_session=True)
                self._proc = proc
                deadline = time.time() + TIMEOUT_SEC
                assert proc.stdout is not None
                for raw in proc.stdout:
                    line = _ANSI.sub("", raw.rstrip("\n"))
                    log.write(line + "\n")
                    log.flush()
                    if line.strip():
                        self._lines.append(line)
                    if time.time() > deadline:
                        proc.kill()
                        break
                code = proc.wait(timeout=10)
            text = "\n".join(self._lines)
            if code == 0 and "ALL SYSTEMS GO" in text:
                ok, msg = True, "ROS 2 פועל"
            elif code == 0:
                ok, msg = True, "ROS 2 הופעל עם אזהרות (ראה יומן)"
            else:
                msg = f"הפעלת ROS נכשלה (קוד {code}). ראה יומן"
        except Exception as exc:
            msg = f"הפעלת ROS נכשלה: {exc}"
        with self._lock:
            self._proc = None
            self.state = "done" if ok else "failed"
            self.finished_at = time.time()
            self.message = msg

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "state": self.state,
                "message": self.message,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "log": list(self._lines)[-15:],
            }
