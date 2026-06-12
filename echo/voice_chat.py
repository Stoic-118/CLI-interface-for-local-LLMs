"""Echo voice mode (echo-voice) — hands-free, fully-offline voice chat with a
Claude-Code-style console.

    microphone -> faster-whisper (STT) -> local LLM (Ollama) -> Kokoro British
    TTS -> speakers, repeated.

Say "goodbye Echo" or press Ctrl+C to stop.
"""
from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

import numpy as np

import echo_ui as ui

SAMPLE_RATE = 16000          # faster-whisper wants 16 kHz mono
BLOCK = 480                  # 30 ms blocks
HERE = Path(__file__).resolve().parent
MODEL_DIR = HERE / "models"
ONNX_PATH = MODEL_DIR / "kokoro-v1.0.onnx"
VOICES_PATH = MODEL_DIR / "voices-v1.0.bin"
VOICE_FILE = HERE / "voice_config.txt"
DEFAULT_VOICE = "bm_george"
TTS_LANG = "en-gb"

SYSTEM_PROMPT = (
    "You are Echo, a sophisticated personal AI assistant. You speak with a calm, "
    "articulate, polite British demeanour and address the user as 'sir'. Your "
    "replies are spoken aloud, "
    "so keep them concise and conversational - usually one to three sentences "
    "unless the user explicitly asks for detail. Never use markdown, bullet "
    "points, asterisks, emojis, or code formatting; reply in plain spoken prose."
)

STOP_PHRASES = ("goodbye echo", "good bye echo", "shut down echo",
                "stop listening", "that is all echo", "thank you that is all")


def get_voice() -> str:
    env = os.environ.get("ECHO_VOICE", "").strip()
    if env:
        return env
    try:
        v = VOICE_FILE.read_text(encoding="utf-8").strip()
        if v:
            return v.splitlines()[0].strip()
    except OSError:
        pass
    return DEFAULT_VOICE


def sanitize_for_speech(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.DOTALL)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"[*_#>]+", " ", text)
    text = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x)) + 1e-12))


def record_until_silence(sd, *, max_seconds=20.0, silence_hang=1.1,
                         start_timeout=12.0):
    block_dur = BLOCK / SAMPLE_RATE
    stream = sd.InputStream(samplerate=SAMPLE_RATE, channels=1,
                            dtype="float32", blocksize=BLOCK)
    stream.start()
    try:
        ambient = []
        for _ in range(int(0.4 / block_dur)):
            data, _ = stream.read(BLOCK)
            ambient.append(_rms(data[:, 0]))
        floor = float(np.median(ambient)) if ambient else 0.0
        thresh = max(floor * 3.0, 0.012)

        frames, speaking, silent, waited, elapsed = [], False, 0.0, 0.0, 0.0
        while True:
            data, _ = stream.read(BLOCK)
            mono = data[:, 0].copy()
            level = _rms(mono)
            if not speaking:
                waited += block_dur
                if level > thresh:
                    speaking = True
                    frames.append(mono)
                elif waited >= start_timeout:
                    return None
            else:
                frames.append(mono)
                elapsed += block_dur
                silent = silent + block_dur if level <= thresh else 0.0
                if silent >= silence_hang or elapsed >= max_seconds:
                    break
    finally:
        stream.stop()
        stream.close()
    return np.concatenate(frames) if frames else None


def load_stt():
    from faster_whisper import WhisperModel
    return WhisperModel("base", device="cpu", compute_type="int8")


def transcribe(stt_model, audio: np.ndarray) -> str:
    segments, _info = stt_model.transcribe(audio, language="en")
    return "".join(seg.text for seg in segments).strip()


def load_tts():
    from kokoro_onnx import Kokoro
    if not ONNX_PATH.exists() or not VOICES_PATH.exists():
        raise RuntimeError(f"Kokoro model files missing in {MODEL_DIR}.")
    return Kokoro(str(ONNX_PATH), str(VOICES_PATH))


def speak(sd, kokoro, text: str, voice: str, speed: float = 1.0) -> None:
    if not text:
        return
    samples, sr = kokoro.create(text, voice=voice, speed=speed, lang=TTS_LANG)
    sd.play(np.asarray(samples, dtype=np.float32), sr)
    sd.wait()


def load_llm():
    from openjarvis.core.config import load_config
    from openjarvis.engine import get_engine
    from openjarvis.intelligence import register_builtin_models
    config = load_config()
    register_builtin_models()
    resolved = get_engine(config, None)
    if resolved is None:
        raise RuntimeError("No inference engine available (is Ollama running?)")
    ename, engine = resolved
    model = config.intelligence.default_model or "qwen3:8b"
    return engine, ename, model


def llm_reply(engine, model, history, user_text) -> str:
    from openjarvis.core.types import Message, Role
    history.append(Message(role=Role.USER, content=user_text))
    result = engine.generate(history, model=model)
    content = (result.get("content", "") if isinstance(result, dict) else str(result))
    history.append(Message(role=Role.ASSISTANT, content=content))
    return content.strip()


def main() -> int:
    ap = argparse.ArgumentParser(description="Echo voice chat")
    ap.add_argument("--voice", default=None, help="Kokoro voice id override")
    ap.add_argument("--list-devices", action="store_true")
    args = ap.parse_args()

    import sounddevice as sd
    if args.list_devices:
        print(sd.query_devices())
        return 0

    voice = args.voice or get_voice()

    ui.console.print()
    ui.console.print("[dim]Booting local systems (first run downloads models once)…[/dim]")
    try:
        engine, ename, model = load_llm()
        stt = load_stt()
        kokoro = load_tts()
    except Exception as exc:
        ui.console.print(f"[red]Startup failed:[/red] {exc}")
        return 1

    ui.print_banner(
        "voice mode",
        rows=[("Model", f"{model} (via {ename})", ui.ACCENT),
              ("Voice", f"Kokoro British male ({voice})", None),
              ("Hearing", "faster-whisper (local)", None)],
        tips_markup=("Speak after the prompt. Say "
                     f"[{ui.ACCENT}]“goodbye Echo”[/] or press Ctrl+C to stop."),
    )
    ui.console.print()

    from openjarvis.core.types import Message, Role
    history = [Message(role=Role.SYSTEM, content=SYSTEM_PROMPT)]

    speak(sd, kokoro, "Good day, sir. Echo online and at your service.", voice)

    try:
        while True:
            ui.status_line("listening…")
            audio = record_until_silence(sd)
            if audio is None:
                continue
            text = transcribe(stt, audio)
            if not text:
                continue
            ui.echo_prompt(text)

            if any(p in text.lower() for p in STOP_PHRASES):
                speak(sd, kokoro, "Very good, sir. Powering down. Goodbye.", voice)
                break

            reply = llm_reply(engine, model, history, text)
            spoken = sanitize_for_speech(reply)
            ui.render_reply(spoken)
            speak(sd, kokoro, spoken, voice)
    except KeyboardInterrupt:
        ui.console.print("\n[dim]Shutting down. Goodbye, sir.[/dim]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
