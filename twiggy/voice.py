"""Bounded, authenticated, on-server offline voice. Audio never enters checkout."""
import io
import json
import os
import shutil
import subprocess
import wave
from pathlib import Path

from .commerce import DomainError, DISHES
from .spoken import SMALL,SCALES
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
            "sample_rate": SAMPLE_RATE,"review_candidates":True}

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

# Vocabulary hints are built from public dish names and ordinary ordering
# vocabulary, not restaurant descriptions, test transcripts, or user data.
# The unrestricted candidate is always preserved. A biased candidate is never
# submitted automatically, even if its decoder confidence is high.
def grammar_words(model):
    core="""i me my want get order add some something food meal please lunch dinner breakfast snack
        vegetarian veg non vegetarian vegan jain eggetarian spicy hot mild light less more
        no not without avoid allergic allergy contain free peanut peanuts nuts tree dairy milk gluten
        wheat eggs egg soy soya shellfish shrimp prawn fish chicken meat sesame almond almonds cashews
        under below within budget rupees rupee rs inr maximum max at most than minutes minute hour hours
        and for to in with make it change swap replace rice dosa paneer biryani noodles salad dessert
        yes confirm wait cancel stop don't do not no thanks half an""".split()
    core+=list(SMALL)+list(SCALES)
    core+=sorted({d["name"].split(" (")[0].lower() for d in DISHES.values()})
    # Productive combinations: not case-specific phrases.
    core += [f"{diet} {spice} {meal}" for diet in ("vegetarian","non vegetarian","jain","vegan")
             for spice in ("spicy","mild","hot","light") for meal in ("food","meal","lunch","dinner")]
    core += [f"{diet} {meal}" for diet in ("vegetarian","non vegetarian","jain","vegan")
             for meal in ("food","meal","lunch","dinner")]
    core += [f"{spice} {meal}" for spice in ("spicy","mild","hot","light") for meal in ("food","meal","lunch","dinner")]
    core += [f"{op} {allergen}" for op in ("no","without","avoid") for allergen in
             ("peanuts","tree nuts","dairy","milk","gluten","eggs","soy","shellfish","sesame","almonds","cashews")]
    for n in ("one","two","three","four","five","six","seven","eight","nine"):
        for scale in ("hundred","thousand"):
            core.extend([f"{n} {scale}", f"under {n} {scale}", f"within {n} {scale}"])
    # Avoid hints that cannot be represented by this model's vocabulary.
    return ["[unk]"]+sorted({phrase for phrase in core if all(model.vosk_model_find_word(w)>=0 for w in phrase.split())})

def decode(rec,pcm):
    rec.SetWords(True);chunks=[]
    for start in range(0,len(pcm),8000):
        if rec.AcceptWaveform(pcm[start:start+8000]):chunks.append(json.loads(rec.Result()))
    chunks.append(json.loads(rec.FinalResult()))
    text=" ".join(p.get("text","") for p in chunks).strip()[:1500]
    scores=[w["conf"] for part in chunks for w in part.get("result",[]) if "conf" in w]
    return text,round(sum(scores)/len(scores),3) if scores else None

def recognize_model(pcm,language,guided=True):
    from vosk import Model,KaldiRecognizer
    # Model and recognizers go out of scope together before loading another
    # locale; no simultaneous model allocations on the free-tier server.
    model=Model(str(model_dir(language)))
    raw,conf=decode(KaldiRecognizer(model,SAMPLE_RATE),pcm)
    candidates=[{"text":raw,"language":language,"method":"unrestricted","confidence":conf}]
    if guided and language.startswith("en-"):
        hint,score=decode(KaldiRecognizer(model,SAMPLE_RATE,json.dumps(grammar_words(model))),pcm)
        if hint and "[unk]" not in hint:
            candidates.append({"text":hint,"language":language,"method":"food_vocabulary","confidence":score})
    return candidates

def transcribe(body, language):
    pcm = read_pcm(body)
    if language not in LANG_MODELS:
        raise DomainError("Unsupported voice language.", 422)
    if not model_dir(language).is_dir():
        raise DomainError("Offline recognition is unavailable for this language.", 503)
    if not slot.acquire(blocking=False):
        raise DomainError("Voice is busy. Please retry shortly.", 429)
    try:
        from vosk import SetLogLevel
        SetLogLevel(-1)
        candidates=recognize_model(pcm,language)
        primary=candidates[0]
        # A conflicting food-vocabulary result triggers an independent English
        # locale pass. This is a candidate only, not automatic correction.
        if language.startswith("en-") and (not primary["text"] or primary["confidence"] is None
                or primary["confidence"]<0.85 or any(x["text"]!=primary["text"] for x in candidates[1:])):
            other="en-US" if language=="en-IN" else "en-IN"
            if model_dir(other).is_dir():
                candidates+=recognize_model(pcm,other)
        dedup=[];seen=set()
        for c in candidates:
            key=c["text"].strip().lower()
            if key and key not in seen:
                dedup.append(c);seen.add(key)
        return {"transcript":primary["text"],"language":language,"review_required":True,
                "confidence":primary["confidence"],"engine":"vosk","candidates":dedup[:4],
                "requires_candidate_choice":len(dedup)>1}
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
