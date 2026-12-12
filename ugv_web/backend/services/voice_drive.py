"""
VoiceDriver: drives the robot from spoken commands (spec: ugv_ai_worker/VOICE_COMMANDS.md, "Driving").

One motion at a time: drive forward / backward (until told otherwise, or a given distance), or turn in
place by an angle and then go on with the drive that was running. A 10 Hz loop sends ESP32 T:13
velocity commands and checks on every tick:
  * E-Stop latched                          -> stop (silent: the E-Stop reply / UI already says it)
  * lidar obstacle in the driving lane      -> stop and say so
  * lidar lost while driving with it        -> stop and say so
  * open-ended drive with no new voice command for MAX_DRIVE_SEC -> stop and say so
  * stuck: the motors push but the robot does not move (STUCK_SEC) or turn (TURN_STUCK_SEC) -> stop
    and say so. Measured with the ROS map pose while ROS runs (this also catches slipping tracks), else
    with wheel odometry once it has shown it works
  * distance reached / turn finished

The operator always wins: a joystick / keyboard drive or stop in the web UI cancels voice driving
(ws_hub calls cancel()). Voice driving counts as manual driving in the E-Stop service, so Nav2 yields to
it and the <500 ms dead-man stops the motors if this loop ever dies.

Turn angles: the IMU of this robot reports zeros, so a turn is measured with the ROS map pose while ROS
runs, else estimated from time (UGV_VOICE_TURN_GAIN = real / commanded in-place rotation rate).
Obstacles: only the 2D lidar (LD19) is used, so low objects under its plane are not seen.
"""
from __future__ import annotations

import math
import os
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

from services.ros_link import cmd_vel_to_esp32

VOICE_SID = "voice-drive"
TICK_SEC = 0.1

SPEED_ORDER = ("slow", "normal", "fast")
SPEEDS = {"slow": 0.10, "normal": 0.18, "fast": 0.28}  # m/s, ESP32 closed-loop T:13
SPEED_WORDS = {"slow": "slowly", "normal": "at normal speed", "fast": "fast"}
MAX_DRIVE_SEC = 30.0

TURN_RATE = 0.6  # rad/s
TURN_RATE_FINE = 0.3  # rad/s for the last FINE_DEG of a turn
FINE_DEG = 20.0
TURN_GAIN = float(os.environ.get("UGV_VOICE_TURN_GAIN", "1.0"))
# Voice turns send this many times the normal ESP32 turn power (Z), past the shared MAX_ESP32_Z cap
TURN_POWER = float(os.environ.get("UGV_VOICE_TURN_POWER", "2.0"))
ROS_LEAD_SEC = 0.2  # the polled ROS pose lags: stop this much earlier

STUCK_SEC = 3.0  # driving: no STUCK_MOVE_M of movement for this long = stuck
STUCK_MOVE_M = 0.04
TURN_STUCK_SEC = 2.5  # turning: no TURN_STUCK_DEG of rotation for this long = stuck
TURN_STUCK_DEG = 3.0
STUCK_SAY = "I'm stuck, so I stopped. Something is blocking me."
TURN_STUCK_SAY = "I'm stuck and can't turn here, so I stopped."

# Body in base_footprint (metres), same as the Nav2 footprint
BODY_FRONT = 0.15
BODY_BACK = 0.15
BODY_HALF_WIDTH = 0.13
LANE_MARGIN = 0.06
BODY_RADIUS = 0.20
TURN_MARGIN = 0.05
STOP_BASE = 0.25  # free space kept in front of the bumper ...
STOP_PER_SPEED = 1.0  # ... plus this many seconds of travel
LIDAR_MAX_AGE = 1.0

ESTOP_ACTIVE_SAY = "Emergency stop is active. Clear it in the web UI first."
NO_SPEECH = ""


def _stop_dist(v: float) -> float:
    return STOP_BASE + STOP_PER_SPEED * abs(v)


def say_distance(m: float) -> str:
    if m >= 0.95:
        num = f"{m:.1f}".rstrip("0").rstrip(".")
        return f"about {num} meter{'' if num == '1' else 's'}"
    return f"about {max(5, int(round(m * 20)) * 5)} centimeters"


def _wrap_deg(a: float) -> float:
    return (a + 180.0) % 360.0 - 180.0


class VoiceDriver:
    def __init__(self, rpi: Any, estop: Any, autonomy: Any) -> None:
        self._rpi = rpi
        self._estop = estop
        self._autonomy = autonomy
        self._lock = threading.RLock()
        self.speed = "normal"
        self.motion: Optional[Dict[str, Any]] = None
        self._announce: Callable[[str], None] = lambda _text: None
        self._changed: Callable[[], None] = lambda: None
        estop.add_listener(self._on_safety_event)
        threading.Thread(target=self._loop, daemon=True, name="ugv-voice-drive").start()

    def set_callbacks(self, announce: Callable[[str], None], changed: Callable[[], None]) -> None:
        """announce(text): speak a sentence the robot says by itself. changed(): voice status changed."""
        self._announce = announce
        self._changed = changed

    # ------------------------------------------------------------------ sensing
    def _clearance(self, direction: str) -> Optional[float]:
        """Free distance (m) from the bumper to the nearest lidar point in the driving lane.
        inf = nothing seen, None = no fresh lidar."""
        scan = self._autonomy.lidar_scan()
        if scan is None or scan[1] > LIDAR_MAX_AGE:
            return None
        best = math.inf
        lane = BODY_HALF_WIDTH + LANE_MARGIN
        for p in scan[0]:
            x, y = float(p[0]), float(p[1])
            if abs(y) > lane or (abs(x) <= BODY_FRONT and abs(y) <= BODY_HALF_WIDTH):
                continue  # outside the lane, or a return from the robot itself
            if direction == "forward" and x > BODY_FRONT:
                best = min(best, x - BODY_FRONT)
            elif direction == "backward" and x < -BODY_BACK:
                best = min(best, -x - BODY_BACK)
        return best

    def _turn_clearance(self) -> Optional[float]:
        """Free distance (m) around the body while turning in place. inf = nothing seen, None = no lidar."""
        scan = self._autonomy.lidar_scan()
        if scan is None or scan[1] > LIDAR_MAX_AGE:
            return None
        best = math.inf
        for p in scan[0]:
            x, y = float(p[0]), float(p[1])
            if abs(x) <= BODY_FRONT and abs(y) <= BODY_HALF_WIDTH:
                continue
            best = min(best, math.hypot(x, y) - BODY_RADIUS)
        return best

    def _odom(self) -> float:
        return (float(self._rpi.odom_left_m) + float(self._rpi.odom_right_m)) / 2.0

    @staticmethod
    def _blocked_say(direction: str, clear: float) -> str:
        where = "ahead" if direction == "forward" else "behind me"
        return f"I see an obstacle {where}, {say_distance(clear)} away. I can't move {direction}."

    # ------------------------------------------------------------------ motions
    def _new_drive(self, direction: str, meters: Optional[float], lidar: bool) -> Dict[str, Any]:
        now = time.time()
        odom = self._odom()
        return {"kind": "drive", "direction": direction, "meters": meters, "started": now, "last_t": now,
                "est": 0.0, "odom_start": odom, "odom_alive": False, "lidar": lidar,
                "prog_xy": None, "prog_odom": odom, "prog_t": now}

    def drive(self, direction: str, speed: Optional[str] = None, meters: Optional[float] = None) -> Dict[str, Any]:
        direction = "backward" if direction == "backward" else "forward"
        with self._lock:
            if self._estop.estop_active:
                return {"ok": False, "say": ESTOP_ACTIVE_SAY}
            if speed in SPEEDS:
                self.speed = speed
            clear = self._clearance(direction)
            ok = clear is None or clear >= _stop_dist(SPEEDS[self.speed])
            if not ok:
                if self.motion is not None:
                    self._halt_locked(stop_motors=True)
                say = self._blocked_say(direction, clear)
            else:
                self.motion = self._new_drive(direction, meters, clear is not None)
                self._step_locked()
                say = f"Driving {direction} {SPEED_WORDS[self.speed]}"
                say += f" for {say_distance(meters)}." if meters else "."
                if clear is None:
                    say += " Careful, my lidar is off, so I can't see obstacles."
        self._changed()
        return {"ok": ok, "say": say}

    def turn(self, direction: str, degrees: float) -> Dict[str, Any]:
        direction = "right" if direction == "right" else "left"
        degrees = max(5.0, min(360.0, float(degrees)))
        with self._lock:
            if self._estop.estop_active:
                return {"ok": False, "say": ESTOP_ACTIVE_SAY}
            clear = self._turn_clearance()
            if clear is not None and clear < TURN_MARGIN:
                return {"ok": False, "say": "Something is too close to my side. I can't turn safely here."}
            prev = self.motion
            resume = prev if prev and prev["kind"] == "drive" else (prev or {}).get("resume")
            if resume and resume.get("meters"):
                resume = dict(resume, meters=max(0.05, resume["meters"] - self._travelled(resume)))
            heading = self._autonomy.heading_deg()
            now = time.time()
            self.motion = {"kind": "turn", "direction": direction, "target": degrees, "started": now,
                           "last_t": now, "turned": 0.0, "est": 0.0, "rate": TURN_RATE,
                           "prog_deg": 0.0, "prog_t": now,
                           "src": "ros" if heading is not None else "est", "heading": heading, "resume": resume}
            self._step_locked()
            say = f"Turning {direction} {int(round(degrees))} degrees"
            say += f", then driving {resume['direction']} again." if resume else "."
        self._changed()
        return {"ok": True, "say": say}

    def change_speed(self, change: str) -> Dict[str, Any]:
        faster = change != "slower"
        with self._lock:
            idx = SPEED_ORDER.index(self.speed) + (1 if faster else -1)
            if idx < 0:
                return {"ok": True, "say": "I'm already at my slowest speed."}
            if idx >= len(SPEED_ORDER):
                return {"ok": True, "say": "I'm already at top speed."}
            self.speed = SPEED_ORDER[idx]
            m = self.motion
            moving = m is not None and (m["kind"] == "drive" or m.get("resume"))
            if moving and m["kind"] == "drive":
                m["started"] = time.time()  # a voice command resets the 30 s limit
        self._changed()
        if moving:
            return {"ok": True, "say": "Speeding up." if faster else "Slowing down."}
        return {"ok": True, "say": f"Speed set to {self.speed}. I'm not moving right now."}

    def cancel(self, stop_motors: bool = True, say: str = NO_SPEECH) -> bool:
        """Ends voice driving. stop_motors=False when someone else already controls the motors
        (the operator's joystick, E-Stop). Returns True if a voice motion was running."""
        with self._lock:
            active = self.motion is not None
            if active:
                self._halt_locked(stop_motors)
        if active:
            self._changed()
            if say:
                self._announce(say)
        return active

    def _halt_locked(self, stop_motors: bool) -> None:
        self.motion = None
        if stop_motors:
            self._estop.record_drive_command(VOICE_SID, False)
            self._rpi.send_immediate_stop()

    # ------------------------------------------------------------------ status
    def status(self) -> Dict[str, Any]:
        with self._lock:
            m = self.motion
            return {
                "active": m is not None,
                "kind": m["kind"] if m else None,
                "direction": m["direction"] if m else None,
                "speed": self.speed,
            }

    def describe(self) -> Optional[str]:
        """English sentence for 'what are you doing', or None when not voice driving."""
        with self._lock:
            m = self.motion
            if m is None:
                return None
            if m["kind"] == "turn":
                return f"I'm turning {m['direction']}."
            return f"I'm driving {m['direction']} {SPEED_WORDS[self.speed]}."

    def _on_safety_event(self, evt: Dict[str, Any]) -> None:
        if evt.get("type") == "estop_triggered":
            self.cancel(stop_motors=False)

    # ------------------------------------------------------------------ control loop
    def _travelled(self, m: Dict[str, Any]) -> float:
        moved = abs(self._odom() - m["odom_start"])
        if moved > 0.02:
            m["odom_alive"] = True  # wheel odometry works: trust it over the time estimate
        return moved if m["odom_alive"] else m["est"]

    def _stuck_driving(self, m: Dict[str, Any], now: float) -> bool:
        """True when the motors pushed for STUCK_SEC and the robot did not move STUCK_MOVE_M."""
        xy = self._autonomy.pose_xy()
        if xy is not None:
            ref = m["prog_xy"]
            if ref is None or math.hypot(xy[0] - ref[0], xy[1] - ref[1]) > STUCK_MOVE_M:
                m["prog_xy"], m["prog_t"] = xy, now
                return False
            return now - m["prog_t"] > STUCK_SEC
        if m["prog_xy"] is not None:  # ROS pose just went away: start over with the wheels
            m["prog_xy"], m["prog_odom"], m["prog_t"] = None, self._odom(), now
            return False
        odom = self._odom()
        if abs(odom - m["prog_odom"]) > 0.02:
            m["odom_alive"] = True
            m["prog_odom"], m["prog_t"] = odom, now
            return False
        # without ROS, only wheels that have shown they report movement can tell "stuck" from "no odometry"
        return m["odom_alive"] and now - m["prog_t"] > STUCK_SEC

    def _tick_drive(self, m: Dict[str, Any], now: float, dt: float) -> Tuple[Optional[Tuple[float, float]], str]:
        v = SPEEDS[self.speed]
        m["est"] += v * dt
        direction = m["direction"]
        clear = self._clearance(direction)
        if clear is None and m["lidar"]:
            return None, "I lost my lidar, so I stopped."
        if clear is not None:
            m["lidar"] = True
            if clear < _stop_dist(v):
                where = "ahead" if direction == "forward" else "behind me"
                return None, f"Obstacle {where}, {say_distance(clear)} away. I stopped."
        if m["meters"]:
            if self._travelled(m) >= m["meters"] - 0.02:
                return None, "Done."
            if now - m["started"] > m["meters"] / v * 2.0 + 5.0:
                return None, "I stopped. I couldn't drive the whole distance."
        elif now - m["started"] > MAX_DRIVE_SEC:
            return None, f"I stopped after {int(MAX_DRIVE_SEC)} seconds of driving. Tell me to drive again to keep going."
        if self._stuck_driving(m, now):
            return None, STUCK_SAY
        return (v if direction == "forward" else -v, 0.0), NO_SPEECH

    def _tick_turn(self, m: Dict[str, Any], now: float, dt: float) -> Tuple[Optional[Tuple[float, float]], str]:
        sign = 1.0 if m["direction"] == "left" else -1.0  # left = counter-clockwise = +z
        m["est"] += math.degrees(m["rate"]) * TURN_GAIN * TURN_POWER * dt
        lead = 0.0
        if m["src"] == "ros":
            h = self._autonomy.heading_deg()
            if h is None:
                m["src"] = "est"
                m["est"] = max(m["est"], m["turned"])
            else:
                m["turned"] += _wrap_deg(h - m["heading"]) * sign
                m["heading"] = h
                lead = math.degrees(m["rate"]) * TURN_POWER * ROS_LEAD_SEC
                if m["turned"] > m["prog_deg"] + TURN_STUCK_DEG:
                    m["prog_deg"], m["prog_t"] = m["turned"], now
                elif now - m["prog_t"] > TURN_STUCK_SEC:
                    return None, TURN_STUCK_SAY
        if m["src"] == "est":
            m["turned"] = m["est"]
        remaining = m["target"] - m["turned"] - lead
        if remaining <= 1.0:
            return None, NO_SPEECH  # finished
        if now - m["started"] > m["target"] / (math.degrees(TURN_RATE_FINE) * TURN_GAIN) + 3.0:
            return None, "I stopped. I couldn't finish the turn."
        clear = self._turn_clearance()
        if clear is not None and clear < TURN_MARGIN:
            return None, "Something is too close to my side. I stopped turning."
        m["rate"] = TURN_RATE if remaining > FINE_DEG else TURN_RATE_FINE
        return (0.0, sign * m["rate"]), NO_SPEECH

    def _step_locked(self) -> str:
        """Runs one control step for the current motion. Returns a sentence to announce ('' = none)."""
        m = self.motion
        if m is None:
            return NO_SPEECH
        if self._estop.estop_active:
            self._halt_locked(stop_motors=False)
            return NO_SPEECH
        now = time.time()
        dt = min(0.5, max(0.0, now - m["last_t"]))
        m["last_t"] = now
        tick = self._tick_drive if m["kind"] == "drive" else self._tick_turn
        cmd, say = tick(m, now, dt)
        if cmd is None and m["kind"] == "turn" and not say and m.get("resume"):
            # turn finished: go on with the drive that was running before it
            resume = m["resume"]
            clear = self._clearance(resume["direction"])
            if clear is not None and clear < _stop_dist(SPEEDS[self.speed]):
                self._halt_locked(stop_motors=True)
                return self._blocked_say(resume["direction"], clear)
            self.motion = self._new_drive(resume["direction"], resume.get("meters"), clear is not None)
            return self._step_locked()
        if cmd is None:
            self._halt_locked(stop_motors=True)
            return say
        if not self._estop.record_drive_command(VOICE_SID, True):
            self._halt_locked(stop_motors=False)
            return NO_SPEECH
        out = cmd_vel_to_esp32(cmd[0], cmd[1])
        if m["kind"] == "turn":
            out["Z"] = round(out["Z"] * TURN_POWER, 4)
        self._rpi.send_command(out)
        return NO_SPEECH

    def _loop(self) -> None:
        while True:
            time.sleep(TICK_SEC)
            try:
                with self._lock:
                    if self.motion is None:
                        continue
                    say = self._step_locked()
                    ended = self.motion is None
                if ended:
                    self._changed()
                if say:
                    self._announce(say)
            except Exception as exc:  # never let the loop die while the robot moves
                print(f"[UGV VoiceDrive] tick failed: {exc!r}")
                try:
                    self.cancel(stop_motors=True)
                except Exception:
                    pass
