"""
Audio & Text-to-Speech (TTS) service wrapping ugv_rpi audio capabilities
with safe storage management in ugv_web/storage/audio/.
"""
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from werkzeug.utils import secure_filename

from config import AUDIO_DIR, LEGACY_AUDIO_DIR, config_manager


class AudioService:
    """Manages audio file listing, upload, playback, volume, and TTS on the robot."""

    ALLOWED_EXTENSIONS = {".mp3", ".wav", ".ogg"}

    def __init__(self) -> None:
        self._lock = threading.RLock()
        cfg = config_manager.data.get("audio_config", {})
        self.volume: float = float(cfg.get("default_volume", 0.8))
        self.speech_rate: int = int(cfg.get("speed_rate", 175))
        self.audio_available: bool = False
        self.currently_playing: Optional[str] = None
        self._pygame: Any = None
        self._tts_engine: Any = None

        if os.environ.get("UGV_MOCK") != "1":
            self._init_hardware_audio()

    def _init_hardware_audio(self) -> None:
        try:
            import pygame
            pygame.mixer.init()
            pygame.mixer.music.set_volume(self.volume)
            self._pygame = pygame
            self.audio_available = True
        except Exception:
            self._pygame = None
            self.audio_available = False

        try:
            import pyttsx3
            engine = pyttsx3.init()
            engine.setProperty("rate", self.speech_rate)
            self._tts_engine = engine
        except Exception:
            self._tts_engine = None

    def list_files(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        seen = set()
        for source_label, folder, deletable in (
            ("הועלה בממשק", AUDIO_DIR, True),
            ("ספריית רובוט", LEGACY_AUDIO_DIR, False),
        ):
            if not folder.exists():
                continue
            for f in sorted(folder.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                if f.is_file() and f.suffix.lower() in self.ALLOWED_EXTENSIONS and f.name not in seen:
                    seen.add(f.name)
                    stat = f.stat()
                    items.append({
                        "filename": f.name,
                        "source": source_label,
                        "deletable": deletable,
                        "size_kb": round(stat.st_size / 1024, 1),
                    })
        return items

    def _resolve_file(self, filename: str) -> Optional[Path]:
        safe = os.path.basename(filename)
        for folder in (AUDIO_DIR, LEGACY_AUDIO_DIR):
            cand = folder / safe
            if cand.exists() and cand.is_file():
                return cand
        return None

    def save_upload(self, file_storage: Any) -> Dict[str, Any]:
        orig_name = file_storage.filename or ""
        ext = Path(orig_name).suffix.lower()
        if ext not in self.ALLOWED_EXTENSIONS:
            raise ValueError("פורמט קובץ לא נתמך. ניתן להעלות קובצי MP3, WAV או OGG בלבד.")
        safe_name = secure_filename(orig_name)
        if not safe_name or not Path(safe_name).suffix:
            safe_name = f"audio_{int(os.times().elapsed * 1000)}{ext}"
        dest = AUDIO_DIR / safe_name
        file_storage.save(str(dest))
        return {
            "filename": dest.name,
            "size_kb": round(dest.stat().st_size / 1024, 1),
            "deletable": True,
        }

    def delete_file(self, filename: str) -> None:
        safe = os.path.basename(filename)
        target = AUDIO_DIR / safe
        if not target.exists():
            raise FileNotFoundError("ניתן למחוק רק קובצי שמע שהועלו דרך הממשק.")
        if self.currently_playing == safe:
            self.stop()
        target.unlink()

    def play_file(self, filename: str) -> Dict[str, Any]:
        path = self._resolve_file(filename)
        if not path:
            raise FileNotFoundError(f"קובץ השמע '{filename}' לא נמצא.")

        with self._lock:
            self.currently_playing = path.name
            if self.audio_available and self._pygame is not None:
                try:
                    self._pygame.mixer.music.load(str(path))
                    self._pygame.mixer.music.set_volume(self.volume)
                    self._pygame.mixer.music.play()
                except Exception as exc:
                    self.currently_playing = None
                    raise RuntimeError(f"שגיאה בהשמעת הקובץ ברמקול הרובוט: {exc}") from exc

        return {"playing": path.name, "audio_available": self.audio_available}

    def stop(self) -> Dict[str, Any]:
        with self._lock:
            self.currently_playing = None
            if self.audio_available and self._pygame is not None:
                try:
                    self._pygame.mixer.music.stop()
                except Exception:
                    pass
        return {"playing": None}

    def set_volume(self, volume: float) -> float:
        clamped = round(max(0.0, min(1.0, float(volume))), 2)
        with self._lock:
            self.volume = clamped
            if self.audio_available and self._pygame is not None:
                try:
                    self._pygame.mixer.music.set_volume(clamped)
                except Exception:
                    pass
        return clamped

    def speak(self, text: str) -> Dict[str, Any]:
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("נא להזין טקסט להקראה.")
        if len(cleaned) > 300:
            raise ValueError("אורך הטקסט להקראה מוגבל ל-300 תווים.")

        def _worker() -> None:
            # Prefer espeak subprocess on Raspberry Pi (non-blocking & thread-safe)
            if os.name != "nt":
                try:
                    import subprocess
                    amp = max(10, min(200, int(self.volume * 200)))
                    subprocess.run(["espeak", "-a", str(amp), "-s", str(self.speech_rate), cleaned], timeout=20, check=False)
                    return
                except Exception:
                    pass
            if self._tts_engine is not None:
                with self._lock:
                    try:
                        self._tts_engine.say(cleaned)
                        self._tts_engine.runAndWait()
                    except Exception:
                        pass

        threading.Thread(target=_worker, daemon=True, name="ugv-tts").start()
        return {"ok": True, "text": cleaned, "audio_available": self.audio_available}

    def play_wav_bytes(self, wav: bytes, fallback_text: str = "") -> Dict[str, Any]:
        """Plays a WAV clip (e.g. the voice assistant's reply synthesized on the PC) on the robot speaker.
        Uses a pygame Sound so it does not interrupt a music file; falls back to espeak with fallback_text."""
        if wav and self.audio_available and self._pygame is not None:
            try:
                import io
                with self._lock:
                    snd = self._pygame.mixer.Sound(file=io.BytesIO(wav))
                    snd.set_volume(self.volume)
                    snd.play()
                return {"ok": True, "played": "wav"}
            except Exception:
                pass
        if fallback_text:
            return self.speak(fallback_text[:300])
        return {"ok": False, "played": None}

    def get_status(self) -> Dict[str, Any]:
        is_busy = False
        if self.audio_available and self._pygame is not None:
            try:
                is_busy = bool(self._pygame.mixer.music.get_busy())
            except Exception:
                is_busy = False
            if not is_busy:
                self.currently_playing = None
        return {
            "audio_available": self.audio_available,
            "volume": self.volume,
            "playing": self.currently_playing if is_busy or not self.audio_available else None,
        }
