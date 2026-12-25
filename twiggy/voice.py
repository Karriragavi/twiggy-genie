"""Bounded, authenticated, on-server offline voice. Audio never enters checkout."""
import io
import json
import os
import shutil
import subprocess
import wave
from pathlib import Path

from .commerce import DomainError
from .inference import slot

LANG_MODELS = {"en-IN": "vosk-model-small-en-in-0.4", "hi-IN": "vosk-model-small-hi-0.22", "en-US": "vosk-model-small-en-us-0.15"}
MAX_SECONDS = 15
SAMPLE_RATE = 16000
MAX_AUDIO_BYTES = 2 * MAX_SECONDS * SAMPLE_RATE + 4096

def model_dir(language):
    return Path(os.getenv("TWIGGY_VOICE_MODELS", "/app/voice-models")) / LANG_MODELS[language]

def capabilities():
    return {"recognition": [lang for lang in LANG_MODELS if model_dir(lang).is_dir()],
            "synthesis": bool(shutil.which("espeak-ng")), "max_seconds": MAX_SECONDS,
            "sample_rate": SAMPLE_RATE}

def read_pcm(body):
    if len(body) > MAX_AUDIO_BYTES:
        raise DomainError("Recording is too large (max 15 seconds).", 413)
    try:
        with wave.open(io.BytesIO(body), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype()) != (1, 2, SAMPLE_RATE, "NONE"):
                raise ValueError("format")
            frames = wav.getnframes()
            if not 0 < frames <= MAX_SECONDS * SAMPLE_RATE:
                raise ValueError("duration")
            pcm = wav.readframes(frames)
            if len(pcm) != frames * 2:
                raise ValueError("truncated")
            return pcm
    except (wave.Error, EOFError, ValueError, OverflowError):
        raise DomainError("Use a mono PCM WAV (16-bit, 16 kHz, 1–15 seconds).", 422)

def transcribe(body, language):
    pcm = read_pcm(body)
    if language not in LANG_MODELS:
        raise DomainError("Unsupported voice language.", 422)
    if not model_dir(language).is_dir():
        raise DomainError("Offline recognition is unavailable for this language.", 503)
    # Keep at most one Vosk model loaded; avoid concurrent memory spikes.
    if not slot.acquire(blocking=False):
        raise DomainError("Voice is busy. Please retry shortly.", 429)
    try:
        from vosk import Model, KaldiRecognizer, SetLogLevel
        SetLogLevel(-1)
        # Load lazily and release before the next request. Never keep two models resident.
        model = Model(str(model_dir(language)))
        rec = KaldiRecognizer(model, SAMPLE_RATE)
        rec.SetWords(True)
        chunks = []
        for start in range(0, len(pcm), 8000):
            if rec.AcceptWaveform(pcm[start:start + 8000]):
                chunks.append(json.loads(rec.Result()))
        chunks.append(json.loads(rec.FinalResult()))
        transcript = " ".join(p.get("text", "") for p in chunks).strip()[:1500]
        scores = [w["conf"] for part in chunks for w in part.get("result", []) if "conf" in w]
        return {"transcript": transcript, "language": language, "review_required": True,
                "confidence": round(sum(scores) / len(scores), 3) if scores else None,
                "engine": "vosk"}
    except (ImportError, RuntimeError, OSError):
        raise DomainError("Offline voice is temporarily unavailable.", 503)
    finally:
        slot.release()

def synthesize(text, language):
    if language not in LANG_MODELS:
        raise DomainError("Unsupported voice language.", 422)
    if not shutil.which("espeak-ng"):
        raise DomainError("Offline speech synthesis is unavailable.", 503)
    # Raw untrusted text via stdin, never through shell or flags.
    try:
        raw = subprocess.run(["espeak-ng", "--stdout", "-v", {"hi-IN":"hi","en-IN":"en-in","en-US":"en-us"}[language],
                               "-s", "145", "--stdin"], input=text.encode("utf-8"), capture_output=True,
                              check=True, timeout=8).stdout
        # eSpeak writes a streaming RIFF size sentinel; normalize it to a finite WAV.
        with wave.open(io.BytesIO(raw), "rb") as source:
            pcm=source.readframes(source.getnframes())
            channels, width, rate=source.getnchannels(), source.getsampwidth(), source.getframerate()
        output=io.BytesIO()
        with wave.open(output, "wb") as dest:
            dest.setnchannels(channels);dest.setsampwidth(width);dest.setframerate(rate);dest.writeframes(pcm)
        return output.getvalue()
    except (subprocess.SubprocessError, OSError, wave.Error, EOFError):
        raise DomainError("Speech synthesis is temporarily unavailable.", 503)
