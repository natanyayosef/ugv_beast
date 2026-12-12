"""
Vehicle sounds on the robot speaker: a horn (held from the UI or the H key) and a reverse beep that
sounds while the robot drives backward (manual driving and Nav2 alike).

Both sounds are synthesized here, so no audio files are needed. They play on two reserved pygame
mixer channels, so they never cut off a music file or a voice reply, and those never cut them off.

Reverse detection: RpiBridge reports every motion command it sends to the ESP32 (manual T:1 L/R and
Nav2 T:13 X/Z) and every stop. Motion commands repeat while the robot drives (manual ~7 Hz, Nav2
10-20 Hz), so the beep also stops by itself when reverse commands stop arriving.
"""
import io
import math
import threading
import time
import wave
from array import array
from typing import Any, Dict, Optional

from config import config_manager

RATE = 22050
HORN_MIN_SEC = 0.3        # a short tap still gives a real honk
HORN_MAX_SEC = 5.0        # safety: a release lost on disconnect does not honk forever
REVERSE_HOLD_SEC = 0.45   # no reverse command for this long -> beep stops
HORN_CHANNEL = 0
BEEP_CHANNEL = 1


def _wav(samples: array) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(samples.tobytes())
    return buf.getvalue()


def horn_wav() -> bytes:
    """Two-tone car horn (420 + 500 Hz with harmonics, soft-clipped). 0.5 s holds a whole number of
    cycles of both tones, so the clip loops without a click."""
    n = int(RATE * 0.5)
    out = array("h")
    for i in range(n):
        t = i / RATE
        s = 0.0
        for f in (420.0, 500.0):
            s += math.sin(2 * math.pi * f * t) + 0.5 * math.sin(4 * math.pi * f * t) + 0.25 * math.sin(6 * math.pi * f * t)
        out.append(int(32767 * 0.85 * math.tanh(0.9 * s)))
    return _wav(out)


def reverse_beep_wav() -> bytes:
    """Truck-style reverse beep: 1 kHz for 0.45 s, then 0.45 s of silence (looped)."""
    on, off, ramp = int(RATE * 0.45), int(RATE * 0.45), int(RATE * 0.006)
    out = array("h")
    for i in range(on):
        env = min(1.0, i / ramp, (on - 1 - i) / ramp)
        out.append(int(32767 * 0.8 * env * math.sin(2 * math.pi * 1000.0 * i / RATE)))
    out.extend([0] * off)
    return _wav(out)


class VehicleSounds:
    def __init__(self, audio: Any) -> None:
        self._audio = audio
        self._lock = threading.Lock()
        self._horn_snd: Any = None
        self._beep_snd: Any = None
        self._horn_ch: Any = None
        self._beep_ch: Any = None
        self.horn_on = False
        self._horn_started = 0.0
        self._horn_release_at: Optional[float] = None
        self.reversing = False
        self._last_reverse_cmd = 0.0
        self.reverse_beep_enabled = bool(config_manager.data.get("audio_config", {}).get("reverse_beep", True))
        self._init_sounds()
        threading.Thread(target=self._watchdog, daemon=True, name="ugv-vehicle-sounds").start()

    @property
    def available(self) -> bool:
        return self._horn_snd is not None

    def _init_sounds(self) -> None:
        pg = getattr(self._audio, "_pygame", None)
        if pg is None or not getattr(self._audio, "audio_available", False):
            return
        try:
            pg.mixer.set_reserved(2)  # Sound.play() of voice replies never takes these two channels
            self._horn_ch = pg.mixer.Channel(HORN_CHANNEL)
            self._beep_ch = pg.mixer.Channel(BEEP_CHANNEL)
            self._horn_snd = pg.mixer.Sound(file=io.BytesIO(horn_wav()))
            self._beep_snd = pg.mixer.Sound(file=io.BytesIO(reverse_beep_wav()))
        except Exception:
            self._horn_snd = self._beep_snd = None

    def _volume(self) -> float:
        return max(0.0, min(1.0, float(getattr(self._audio, "volume", 0.8))))

    # ------------------------------------------------------------------ horn
    def set_horn(self, on: bool) -> Dict[str, Any]:
        now = time.time()
        with self._lock:
            if on:
                self._horn_release_at = None
                if not self.horn_on:
                    self.horn_on = True
                    self._horn_started = now
                    if self._horn_snd is not None:
                        self._horn_ch.set_volume(self._volume())
                        self._horn_ch.play(self._horn_snd, loops=-1)
            elif self.horn_on:
                # keep a short tap audible for HORN_MIN_SEC; the watchdog stops it then
                self._horn_release_at = max(now, self._horn_started + HORN_MIN_SEC)
        return self.get_status()

    def _stop_horn_locked(self) -> None:
        self.horn_on = False
        self._horn_release_at = None
        if self._horn_ch is not None:
            self._horn_ch.fadeout(60)

    # ------------------------------------------------------------------ reverse beep
    def on_motion(self, reversing: bool) -> None:
        """Called by RpiBridge for every motion command (True = driving backward) and every stop."""
        with self._lock:
            if reversing:
                self._last_reverse_cmd = time.time()
                if not self.reversing:
                    self.reversing = True
                    self._start_beep_locked()
            elif self.reversing:
                self.reversing = False
                self._stop_beep_locked()

    def set_reverse_beep(self, enabled: bool) -> Dict[str, Any]:
        with self._lock:
            self.reverse_beep_enabled = bool(enabled)
            if self.reverse_beep_enabled and self.reversing:
                self._start_beep_locked()
            elif not self.reverse_beep_enabled:
                self._stop_beep_locked()
        try:
            config_manager.update_section({"audio_config": {"reverse_beep": bool(enabled)}})
        except Exception:
            pass
        return self.get_status()

    def _start_beep_locked(self) -> None:
        if self.reverse_beep_enabled and self._beep_snd is not None and not self._beep_ch.get_busy():
            self._beep_ch.set_volume(self._volume())
            self._beep_ch.play(self._beep_snd, loops=-1)

    def _stop_beep_locked(self) -> None:
        if self._beep_ch is not None:
            self._beep_ch.stop()

    # ------------------------------------------------------------------ housekeeping
    def _watchdog(self) -> None:
        while True:
            time.sleep(0.1)
            now = time.time()
            with self._lock:
                if self.horn_on and ((self._horn_release_at is not None and now >= self._horn_release_at)
                                     or now - self._horn_started > HORN_MAX_SEC):
                    self._stop_horn_locked()
                if self.reversing and now - self._last_reverse_cmd > REVERSE_HOLD_SEC:
                    self.reversing = False
                    self._stop_beep_locked()

    def get_status(self) -> Dict[str, Any]:
        return {
            "available": self.available,
            "horn": self.horn_on,
            "reversing": self.reversing,
            "reverse_beep": self.reverse_beep_enabled,
        }
