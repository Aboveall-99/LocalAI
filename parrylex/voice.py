# ============================================================
# STAGE 9: VOICE (push-to-talk in, Windows speech out)
# Speech recognition runs on the CPU so Qwen keeps the GPU.
# Confirmations are always typed, never spoken.
# ============================================================

import os
import tempfile
import threading

WHISPER_MODEL = "small.en"    # "base.en" is faster but less accurate
MICROPHONE = None             # a device number, or None for the Windows default
VOICE_HINT = ("Commands for Parrylex: open start menu, open Notepad, RAM, "
              "CPU, VRAM, folder, screenshot, volume, search the web.")
MAX_RECORD_SECONDS = 30
_whisper = None


def load_whisper():
    global _whisper
    if _whisper is None:
        from faster_whisper import WhisperModel
        print("  Loading speech model (the first time downloads it)...")
        _whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
    return _whisper


def listen():
    """Record until Enter is pressed, then return the words."""
    import numpy
    import sounddevice

    model = load_whisper()
    chunks = []

    def collect(data, frames, when, status):
        if len(chunks) * frames < 16000 * MAX_RECORD_SECONDS:
            chunks.append(data.copy())

    with sounddevice.InputStream(samplerate=16000, channels=1,
                                 dtype="float32", callback=collect,
                                 device=MICROPHONE):
        name = sounddevice.query_devices(MICROPHONE, "input")["name"]
        input(f"  Recording from {name}... press Enter to stop.")
    if not chunks:
        return ""
    audio = numpy.concatenate(chunks)[:, 0]
    peak = float(numpy.abs(audio).max())
    print(f"  Mic level: {round(peak * 100)}%")
    if peak < 0.01:
        print("  Almost silent. Check the microphone and its volume in Windows.")
        return ""
    audio = audio * min(0.9 / peak, 20.0)          # boost quiet speech
    segments, _ = model.transcribe(
        audio, language="en", vad_filter=True, beam_size=5,
        initial_prompt=VOICE_HINT, condition_on_previous_text=False)
    return " ".join(part.text.strip() for part in segments).strip()


def speak(text):
    """Read a reply aloud with the voice built into Windows."""
    text = re.sub(r"https?://\S+", "", str(text))
    text = re.sub(r"[*_`#|>\[\]()]", "", text).strip()[:600]
    if not text:
        return
    env = os.environ.copy()
    env["PARRYLEX_SAY"] = text       # passed as data, never as script
    try:
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "Add-Type -AssemblyName System.Speech; "
             "(New-Object System.Speech.Synthesis.SpeechSynthesizer)"
             ".Speak($env:PARRYLEX_SAY)"],
            env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=90)
    except KeyboardInterrupt:
        print("  (speech stopped)")
    except (OSError, subprocess.TimeoutExpired):
        print("  (could not speak the reply)")


def voice_input():
    """One push-to-talk turn. Returns the accepted text, or ''."""
    try:
        heard = listen()
    except ImportError:
        print("Run: python -m pip install faster-whisper sounddevice")
        return ""
    except KeyboardInterrupt:
        print("\n  Recording cancelled.")
        return ""
    except Exception as error:
        print(f"Voice input failed: {error}")
        return ""
    if not heard:
        print("  I did not catch anything.")
        return ""
    print(f"  You said: {heard}")
    reply = input("  Enter to send, n to discard, or type a correction: ").strip()
    if reply.lower() in ("n", "no"):
        return ""
    text = reply or heard
    # A transcript must not trigger slash commands; drop the final full stop.
    return text.lstrip("/ ").rstrip(" .!")


