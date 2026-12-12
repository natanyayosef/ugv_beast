"""
English voice assistant for the UGV Beast (spec: VOICE_COMMANDS.md).

Runs inside the silent PC AI service. Models are loaded onto the GPU only while voice mode is
enabled in the web UI, and unloaded when it is disabled or the robot disconnects.

  PC microphone (one utterance per "talk" press in the web UI)
    -> Whisper (speech-to-text, GPU)
    -> "stop" / "halt" / "emergency stop" matched directly (no LLM, no delay)
    -> otherwise a small LLM picks ONE tool from a closed list (or asks / declines)
    -> the robot server executes it and returns the sentence to say
    -> Piper (text-to-speech) -> WAV sent to the robot speaker and the operator's browser

The LLM never drives the robot itself: it only returns {"tool", "args"}; ugv_web validates and runs it.
"""
from __future__ import annotations

import base64
import gc
import io
import json
import os
import re
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

import numpy as np

WORKER_DIR = Path(__file__).resolve().parent
HF_CACHE = WORKER_DIR / ".cache" / "hf"
PIPER_DIR = WORKER_DIR / "models" / "piper"
os.environ.setdefault("HF_HOME", str(HF_CACHE))
# hf-xet downloads stalled on this Windows PC (Qwen weights stuck at 43 KB); plain HTTPS works
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

DEFAULTS = {
    "stt_model": "openai/whisper-small.en",
    "llm_model": "Qwen/Qwen2.5-1.5B-Instruct",
    "tts_voice": "en/en_US/lessac/medium/en_US-lessac-medium",
    "mic_device": None,
    "max_utterance_sec": 8.0,
    "no_speech_timeout_sec": 5.0,
    "end_silence_sec": 0.8,
}
SAMPLE_RATE = 16000
BLOCK = 480  # 30 ms

# ---------------------------------------------------------------- stop words (bypass the LLM)
_STOP_WORDS = {"stop", "stops", "stopped", "stopping", "halt", "freeze"}
# Whisper often mishears a lone, clipped "stop" / "halt" (measured: "Top.", "top", "Hold."). Alone,
# none of these is a command this robot has, so the safe reading is stop.
_STOP_MISHEARD = {"top", "stap", "stob", "stopp", "hold", "hault", "hall", "halt's", "freeze's"}
_FILLER = {"please", "now", "robot", "right", "away", "the", "it", "just", "ok", "okay", "hey", "all", "everything"}


def match_stop(text: str) -> Optional[str]:
    """Returns 'emergency_stop', 'stop' or None, without the LLM.

    Safety first: a stop word ANYWHERE in the sentence stops the robot (so the LLM can never turn
    "stop!" into motion), and a lone misheard stop ("top", "hold") stops it too.
    """
    words = re.findall(r"[a-z']+", text.lower())
    if not words:
        return None
    stopish = _STOP_WORDS | _STOP_MISHEARD
    if "emergency" in words and any(w in stopish for w in words):
        return "emergency_stop"
    if any(w in _STOP_WORDS for w in words):
        return "stop"
    if all(w in _STOP_MISHEARD or w in _FILLER for w in words) and any(w in _STOP_MISHEARD for w in words):
        return "stop"
    return None


# ---------------------------------------------------------------- LLM tool selection
TOOLS_PROMPT = """You control a small ground robot by choosing ONE tool for the operator's spoken request.
Answer with ONE JSON object only, no other text.

Tools:
- {"tool": "drive", "args": {"direction": "forward"|"backward", "speed": "slow"|"normal"|"fast"|null, "meters": <number>|null}}  move the robot itself forward or in reverse; speed null unless the operator says how fast; meters null unless a distance is said
- {"tool": "turn", "args": {"direction": "left"|"right", "degrees": <5-360, default 90>}}  turn the robot itself in place
- {"tool": "change_speed", "args": {"change": "faster"|"slower"}}  speed up / slow down the driving
- {"tool": "start_exploration", "args": {"minutes": <1-120, default 5>}}  explore / map the area by itself
- {"tool": "go_home", "args": {}}  drive back to the start point / base
- {"tool": "set_lights", "args": {"target": "base"|"head"|"both", "state": "on"|"off"}}  default target "both"
- {"tool": "take_photo", "args": {"camera": "top"|"bottom"}}  default camera "top" (the front/main camera)
- {"tool": "move_camera", "args": {"direction": "left"|"right"|"up"|"down"|"center", "amount": "small"|"normal"|"large"}}  turn / tilt only the CAMERA (look, aim, point the camera); default amount "normal"
- {"tool": "get_status", "args": {"topic": "battery"|"detections"|"activity"}}  battery level / what it sees / what it is doing
- {"tool": "clarify", "args": {"question": "<short question>"}}  the request is unclear or missing something essential
- {"tool": "unsupported", "args": {}}  anything else (the robot cannot do it)

Examples:
"drive forward slowly" -> {"tool": "drive", "args": {"direction": "forward", "speed": "slow", "meters": null}}
"go ahead" -> {"tool": "drive", "args": {"direction": "forward", "speed": null, "meters": null}}
"move forward two meters" -> {"tool": "drive", "args": {"direction": "forward", "speed": null, "meters": 2}}
"move back fifty centimeters" -> {"tool": "drive", "args": {"direction": "backward", "speed": null, "meters": 0.5}}
"keep going" -> {"tool": "drive", "args": {"direction": "forward", "speed": null, "meters": null}}
"back up a little" -> {"tool": "drive", "args": {"direction": "backward", "speed": "slow", "meters": 0.3}}
"back up" -> {"tool": "drive", "args": {"direction": "backward", "speed": null, "meters": null}}
"reverse fast" -> {"tool": "drive", "args": {"direction": "backward", "speed": "fast", "meters": null}}
"speed up" -> {"tool": "change_speed", "args": {"change": "faster"}}
"go slower" -> {"tool": "change_speed", "args": {"change": "slower"}}
"turn left thirty degrees" -> {"tool": "turn", "args": {"direction": "left", "degrees": 30}}
"turn right" -> {"tool": "turn", "args": {"direction": "right", "degrees": 90}}
"turn around" -> {"tool": "turn", "args": {"direction": "left", "degrees": 180}}
"point the camera to the left" -> {"tool": "move_camera", "args": {"direction": "left", "amount": "normal"}}
"explore the room for ten minutes" -> {"tool": "start_exploration", "args": {"minutes": 10}}
"go back to where you started" -> {"tool": "go_home", "args": {}}
"it's too dark in here" -> {"tool": "set_lights", "args": {"target": "both", "state": "on"}}
"snap a picture" -> {"tool": "take_photo", "args": {"camera": "top"}}
"look a little to the left" -> {"tool": "move_camera", "args": {"direction": "left", "amount": "small"}}
"are you running low on power" -> {"tool": "get_status", "args": {"topic": "battery"}}
"what do you see" -> {"tool": "get_status", "args": {"topic": "detections"}}
"go over there" -> {"tool": "clarify", "args": {"question": "Where should I go? I can only go back to the start point."}}
"open the door" -> {"tool": "unsupported", "args": {}}"""

_ENUMS = {
    "drive": {"direction": ("forward", "backward"), "speed": ("slow", "normal", "fast")},
    "turn": {"direction": ("left", "right")},
    "change_speed": {"change": ("faster", "slower")},
    "set_lights": {"target": ("base", "head", "both"), "state": ("on", "off")},
    "take_photo": {"camera": ("top", "bottom")},
    "move_camera": {"direction": ("left", "right", "up", "down", "center"), "amount": ("small", "normal", "large")},
    "get_status": {"topic": ("battery", "detections", "activity")},
}
_ARG_DEFAULTS = {
    "drive": {"direction": "forward"},
    "turn": {"degrees": 90},
    "start_exploration": {"minutes": 5},
    "set_lights": {"target": "both", "state": "on"},
    "take_photo": {"camera": "top"},
    "move_camera": {"amount": "normal"},
    "get_status": {"topic": "battery"},
}
ROBOT_TOOLS = ("drive", "turn", "change_speed", "start_exploration", "go_home", "set_lights", "take_photo",
               "move_camera", "get_status")


_SPEED_WORDS = re.compile(r"slow|fast|quick|speed|careful|gentl|hurry|rapid|normal|regular|full|little|bit", re.I)


def _number(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def parse_tool_call(raw: str) -> Tuple[str, Dict[str, Any]]:
    """Extracts and validates the first JSON object of the LLM answer. Invalid -> ('clarify', ...)."""
    unclear = ("clarify", {"question": "Sorry, I didn't get that. Could you say it again?"})
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        return unclear
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        # small models sometimes add trailing text inside the braces: try the shortest balanced object
        depth, end = 0, -1
        for i, ch in enumerate(m.group(0)):
            depth += ch == "{"
            depth -= ch == "}"
            if depth == 0:
                end = i
                break
        try:
            obj = json.loads(m.group(0)[: end + 1])
        except Exception:
            return unclear
    tool = str(obj.get("tool", ""))
    args = obj.get("args") if isinstance(obj.get("args"), dict) else {}
    if tool == "clarify":
        q = str(args.get("question") or "").strip()
        return ("clarify", {"question": q or unclear[1]["question"]})
    if tool == "unsupported":
        return ("unsupported", {})
    if tool not in ROBOT_TOOLS:
        return unclear
    clean = dict(_ARG_DEFAULTS.get(tool, {}))
    for k, allowed in _ENUMS.get(tool, {}).items():
        v = str(args.get(k, "")).lower()
        if v in allowed:
            clean[k] = v
    if tool == "move_camera" and "direction" not in clean:
        return ("clarify", {"question": "Which way should I look?"})
    if tool == "turn":
        if "direction" not in clean:
            return ("clarify", {"question": "Should I turn left or right?"})
        deg = _number(args.get("degrees"))
        clean["degrees"] = max(5, min(360, int(round(deg)))) if deg and deg > 0 else 90
    if tool == "change_speed" and "change" not in clean:
        return ("clarify", {"question": "Faster or slower?"})
    if tool == "drive":
        meters = _number(args.get("meters"))
        if meters and meters > 0:
            clean["meters"] = round(max(0.1, min(5.0, meters)), 2)
    if tool == "start_exploration":
        try:
            clean["minutes"] = max(1, min(120, int(round(float(args.get("minutes", 5))))))
        except (TypeError, ValueError):
            clean["minutes"] = 5
    return tool, clean


# ---------------------------------------------------------------- assistant
class VoiceAssistant:
    def __init__(self, emit: Callable[..., Any], call: Callable[..., Any], cfg: Optional[Dict[str, Any]] = None) -> None:
        """emit(event, payload) and call(event, payload, timeout) are the worker's Socket.IO client methods."""
        self._emit = emit
        self._call = call
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self._lock = threading.RLock()
        self._busy = threading.Lock()
        self.enabled = False
        self.state = "off"
        self.stt: Any = None
        self.llm: Any = None
        self.tok: Any = None
        self.tts: Any = None
        self._loader: Optional[threading.Thread] = None

    # ------------------------------------------------------------ state
    def _set_state(self, state: str, detail: str = "", transcript: Optional[str] = None) -> None:
        self.state = state
        payload: Dict[str, Any] = {"state": state, "detail": detail}
        if transcript:
            payload["transcript"] = transcript
        try:
            self._emit("voice_state", payload)
        except Exception:
            pass
        print(f"[Voice] {state} {detail} {transcript or ''}".rstrip())

    def apply_settings(self, settings: Dict[str, Any]) -> None:
        """Called on every voice_status from the server: load / unload on the 'enabled' switch."""
        want = bool(settings.get("enabled"))
        with self._lock:
            # No state is emitted here: voice_state -> server -> voice_status comes back here (no echo loop)
            if want == self.enabled and not (want and self.state == "off"):
                return
            self.enabled = want
        if want:
            if self._loader is None or not self._loader.is_alive():
                self._loader = threading.Thread(target=self._load, daemon=True, name="voice-load")
                self._loader.start()
        else:
            threading.Thread(target=self.unload, daemon=True, name="voice-unload").start()

    def announce(self) -> None:
        """Re-sends the current state (after the worker reconnects / registers with the robot)."""
        self._set_state(self.state)

    # ------------------------------------------------------------ models
    def _load(self) -> None:
        if self.stt is not None and self.llm is not None and self.tts is not None:
            self._set_state("ready")
            return
        self._set_state("loading", "loading speech models (first time downloads ~4 GB)")
        try:
            import torch
            from transformers import AutoModelForCausalLM, AutoTokenizer, pipeline

            cuda = torch.cuda.is_available()
            dtype = torch.float16 if cuda else torch.float32
            device = "cuda:0" if cuda else "cpu"
            t0 = time.perf_counter()
            stt = pipeline("automatic-speech-recognition", model=self.cfg["stt_model"], dtype=dtype, device=device)
            tok = AutoTokenizer.from_pretrained(self.cfg["llm_model"])
            llm = AutoModelForCausalLM.from_pretrained(self.cfg["llm_model"], dtype=dtype).to(device)
            llm.eval()
            tts = self._load_piper()
            with self._lock:
                if not self.enabled:  # switched off while loading
                    del stt, llm, tok, tts
                    self._free_gpu()
                    self._set_state("off")
                    return
                self.stt, self.llm, self.tok, self.tts = stt, llm, tok, tts
            # First Piper call takes ~5 s (ONNX session warmup): pay it here, not on the first reply
            self.synthesize("Ready.")
            print(f"[Voice] models loaded in {time.perf_counter() - t0:.1f}s on {device}")
            self._set_state("ready")
        except Exception as exc:
            print(f"[Voice] load failed: {exc!r}")
            self._set_state("error", f"load failed: {exc}"[:200])

    def _load_piper(self) -> Any:
        from huggingface_hub import hf_hub_download
        try:
            from piper_tts import PiperVoice
        except ImportError:  # piper-tts < 1.9
            from piper import PiperVoice

        PIPER_DIR.mkdir(parents=True, exist_ok=True)
        voice = self.cfg["tts_voice"]
        onnx = hf_hub_download("rhasspy/piper-voices", f"{voice}.onnx", local_dir=PIPER_DIR)
        hf_hub_download("rhasspy/piper-voices", f"{voice}.onnx.json", local_dir=PIPER_DIR)
        return PiperVoice.load(onnx)

    @staticmethod
    def _free_gpu() -> None:
        gc.collect()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except Exception:
            pass

    def unload(self) -> None:
        with self._lock:
            self.enabled = False
            had = self.stt is not None or self.llm is not None
            self.stt = self.llm = self.tok = self.tts = None
        if had:
            self._free_gpu()
            print("[Voice] models unloaded")
        self._set_state("off")

    # ------------------------------------------------------------ one utterance
    def listen(self) -> bool:
        """Records and handles one utterance in the background. False if not ready or already busy."""
        if self.state != "ready" or not self._busy.acquire(blocking=False):
            return False
        threading.Thread(target=self._handle_utterance, daemon=True, name="voice-utterance").start()
        return True

    def _handle_utterance(self) -> None:
        try:
            self._set_state("listening")
            audio = self._record()
            if audio is None:
                self._set_state("ready", "no speech heard")
                return
            self._set_state("thinking")
            text = self.transcribe(audio)
            if not text:
                self._set_state("ready", "no speech recognized")
                return
            self._set_state("thinking", "", transcript=text)
            tool, args = self.interpret(text)
            say = self._run_tool(tool, args, text)
            self._speak(say, text)
            self._set_state("ready")
        except Exception as exc:
            print(f"[Voice] utterance failed: {exc!r}")
            self._set_state("ready", f"error: {exc}"[:200])
        finally:
            self._busy.release()

    def interpret(self, text: str) -> Tuple[str, Dict[str, Any]]:
        stop = match_stop(text)
        if stop:
            return stop, {}
        tool, args = parse_tool_call(self._ask_llm(text))
        if tool == "drive" and "speed" in args and not _SPEED_WORDS.search(text):
            del args["speed"]  # the small LLM often adds "normal" by itself: keep the current speed instead
        return tool, args

    def _run_tool(self, tool: str, args: Dict[str, Any], transcript: str) -> str:
        if tool == "clarify":
            return str(args.get("question"))
        if tool == "unsupported":
            return "Sorry, I can't do that yet."
        try:
            res = self._call("voice_command", {"tool": tool, "args": args, "transcript": transcript}, timeout=30)
        except Exception as exc:
            print(f"[Voice] command '{tool}' got no answer from the robot: {exc!r}")
            return "I couldn't reach the robot."
        return str((res or {}).get("say") or "Done.")

    # ------------------------------------------------------------ audio in
    def _record(self) -> Optional[np.ndarray]:
        """Records one utterance from the PC microphone with a simple energy VAD."""
        import sounddevice as sd

        max_blocks = int(self.cfg["max_utterance_sec"] * SAMPLE_RATE / BLOCK)
        wait_blocks = int(self.cfg["no_speech_timeout_sec"] * SAMPLE_RATE / BLOCK)
        end_blocks = int(self.cfg["end_silence_sec"] * SAMPLE_RATE / BLOCK)
        chunks = []
        noise = None
        speaking = False
        silent = 0
        with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", blocksize=BLOCK,
                            device=self.cfg.get("mic_device")) as stream:
            for i in range(max_blocks):
                block, _ = stream.read(BLOCK)
                block = block[:, 0].copy()
                rms = float(np.sqrt(np.mean(block ** 2)) + 1e-9)
                if i < 10:  # first 0.3 s: estimate the room noise
                    noise = rms if noise is None else max(noise, rms)
                    chunks.append(block)
                    continue
                threshold = max(0.008, (noise or 0.0) * 3.0)
                chunks.append(block)
                if rms > threshold:
                    speaking, silent = True, 0
                elif speaking:
                    silent += 1
                    if silent >= end_blocks:
                        break
                elif i >= wait_blocks:
                    return None
        if not speaking:
            return None
        return np.concatenate(chunks)

    def transcribe(self, audio: np.ndarray) -> str:
        out = self.stt({"raw": audio.astype(np.float32), "sampling_rate": SAMPLE_RATE})
        return str(out.get("text", "")).strip()

    # ------------------------------------------------------------ LLM
    def _ask_llm(self, text: str) -> str:
        import torch

        messages = [{"role": "system", "content": TOOLS_PROMPT}, {"role": "user", "content": text}]
        inputs = self.tok.apply_chat_template(messages, add_generation_prompt=True, return_tensors="pt",
                                              return_dict=True).to(self.llm.device)
        with torch.no_grad():
            out = self.llm.generate(**inputs, max_new_tokens=80, do_sample=False,
                                    pad_token_id=self.tok.eos_token_id)
        answer = self.tok.decode(out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True)
        print(f"[Voice] LLM: {answer.strip()}")
        return answer

    # ------------------------------------------------------------ audio out
    def synthesize(self, text: str) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            self.tts.synthesize_wav(text, wf)
        return buf.getvalue()

    def say(self, text: str) -> None:
        """A sentence the robot says by itself (e.g. it stopped for an obstacle while driving by voice).
        Does not change the state: it may arrive while the operator is talking."""
        text = str(text or "").strip()[:300]
        if not text:
            return

        def run() -> None:
            wav = b""
            try:
                if self.tts is not None:
                    wav = self.synthesize(text)
            except Exception as exc:
                print(f"[Voice] TTS failed: {exc!r}")  # the robot falls back to espeak with the text
            print(f"[Voice] robot says: {text}")
            self._emit("voice_reply_push", {
                "text": text,
                "transcript": "",
                "wav_b64": base64.b64encode(wav).decode("ascii") if wav else "",
            })

        threading.Thread(target=run, daemon=True, name="voice-say").start()

    def _speak(self, text: str, transcript: str) -> None:
        self._set_state("speaking", text)
        wav = b""
        try:
            wav = self.synthesize(text)
        except Exception as exc:
            print(f"[Voice] TTS failed: {exc!r}")  # the robot falls back to espeak with the text
        self._emit("voice_reply_push", {
            "text": text,
            "transcript": transcript,
            "wav_b64": base64.b64encode(wav).decode("ascii") if wav else "",
        })
