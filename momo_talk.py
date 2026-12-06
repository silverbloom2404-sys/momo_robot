"""
momo_talk.py - Talk to Momo with your VOICE.
"""
import argparse
import base64
import collections
import io
import queue
import re
import sys
import threading
import time
import wave

try:
    import numpy as np
    import requests
    import sounddevice as sd
except ImportError as e:
    sys.exit(f"A tool is missing ({e.name}). Run:  pip install sounddevice numpy")

parser = argparse.ArgumentParser()
parser.add_argument("--wake", action="store_true")
parser.add_argument("--mic", type=int, default=None)
parser.add_argument("--list-mics", action="store_true")
parser.add_argument("--no-voice", action="store_true")
ARGS, _ = parser.parse_known_args()

if ARGS.list_mics:
    print(sd.query_devices())
    sys.exit(0)

import momo_brain
import momo_chat as chat
import momo_music

if ARGS.no_voice: momo_brain.VOICE_ENABLED = False

RATE = 16000
FRAME_MS = 30
FRAME = RATE * FRAME_MS // 1000
PREROLL_FRAMES = 12
START_FRAMES = 3
SPEC_SILENCE_S = 0.30
END_SILENCE_S = 0.55
MIN_SPEECH_S = 0.35
MAX_UTTERANCE_S = 14
TAIL_S = 0.6
MIN_THRESHOLD = 150
NOISE_MULT = 3.0
BARGE_FRAMES = 8
BARGE_GRACE_S = 0.5
BARGE_MIN_MULT = 1.5
AWAKE_WINDOW_S = 12

WAKE_ANY = re.compile(r"\b(?:momo|mo mo|mumu|mommo)\b", re.I)
STOP_RE = re.compile(r"^(?:(?:ok(?:ay)?|hey|please|momo)[\s,]+)*(?:stop|stop it|stop talking|shh+|shush|quiet|be quiet|enough|that'?s enough|wait|hold on|never ?mind)(?:[\s,]+(?:please|momo|now))*\W*$", re.I)
TAIL_NAME_RE = re.compile(r"[\s,.!?\-]*\b(?:momo|mo mo|mumu|mommo)\b[\s.!?]*$", re.I)

PLAY_RE = re.compile(r"(?:play|put on|start playing|i want to hear|i wanna hear|i want to listen to|i wanna listen to)\s+(?:me\s+)?(?:the\s+)?(?:song\s+)?(.+?)\s*[.!?]*$", re.I)
STOP_MUSIC_RE = re.compile(r"\b(?:stop|turn off|end|switch off|kill)\b.*\b(?:music|song|playing|it)\b", re.I)
PAUSE_MUSIC_RE = re.compile(r"\b(?:pause|hold|wait)\b.*\b(?:music|song|playing|it)\b|\bpause\b", re.I)
RESUME_MUSIC_RE = re.compile(r"\b(?:resume|continue|unpause|play it again)\b.*\b(?:music|song|playing|it)\b|\bresume\b", re.I)
VOL_UP_RE = re.compile(r"\b(?:louder|volume up|increase)\b", re.I)
VOL_DOWN_RE = re.compile(r"\b(?:quieter|softer|volume down|decrease)\b", re.I)

listener = None
awake_until = 0.0

STT_PROMPT = ("Transcribe this audio exactly as spoken. The speaker is chatting with a small robot named Momo. "
              "Write plain text. If there is no clear human speech, reply with exactly: NONE.")

def to_wav(pcm):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(pcm)
    return buf.getvalue()

def transcribe(pcm):
    data = base64.b64encode(to_wav(pcm)).decode()
    parts = [{"inline_data": {"mime_type": "audio/wav", "data": data}}, {"text": STT_PROMPT}]
    for use_think in (True, False):
        gen = {"maxOutputTokens": 150, "temperature": 0.0}
        if use_think: gen["thinkingConfig"] = {"thinkingLevel": "minimal"}
        body = {"contents": [{"role": "user", "parts": parts}], "generationConfig": gen}
        retry_plain = False
        for model in momo_brain.MODELS:
            try:
                r = momo_brain.http.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent", json=body, headers={"x-goog-api-key": momo_brain.API_KEY}, timeout=15)
            except requests.RequestException: continue
            if r.status_code == 400 and use_think:
                retry_plain = True; break
            if r.status_code != 200: continue
            try:
                out = r.json()["candidates"][0]["content"]["parts"]
                text = "".join(p.get("text", "") for p in out if not p.get("thought")).strip()
            except (ValueError, KeyError, IndexError): continue
            text = re.sub(r"^(?:transcript|transcription)\s*:\s*", "", text, flags=re.I).strip().strip('"')
            if text.upper().strip(" .") == "NONE" or len(text) < 2: return ""
            return text
        if not retry_plain: break
    return ""

class Transcription:
    def __init__(self, pcm, on_text):
        self.on_text = on_text; self.lock = threading.Lock()
        self.text = None; self.final = False; self.cancelled = False; self.delivered = False; self.t_voice_end = 0.0
        threading.Thread(target=self._run, args=(pcm,), daemon=True).start()
    def _run(self, pcm):
        try: text = transcribe(pcm)
        except Exception: text = ""
        with self.lock: self.text = text
        self._maybe_deliver()
    def commit(self, t_voice_end):
        with self.lock: self.final = True; self.t_voice_end = t_voice_end
        self._maybe_deliver()
    def cancel(self):
        with self.lock: self.cancelled = True
    def _maybe_deliver(self):
        with self.lock:
            if self.cancelled or self.delivered or not self.final or self.text is None: return
            self.delivered = True; text, t_end = self.text, self.t_voice_end
        if text: self.on_text(text)

def busy_session():
    s = momo_brain.current_session
    return s if (s is not None and s.thread.is_alive()) else None

audio_state = {"playing": False, "clip_start": 0.0, "burst_start": 0.0, "last_end": 0.0}
_real_play_mp3 = momo_brain.play_mp3
def _tracked_play_mp3(path):
    now = time.time()
    if now - audio_state["last_end"] > 1.0: audio_state["burst_start"] = now
    audio_state["clip_start"] = now; audio_state["playing"] = True
    try: _real_play_mp3(path)
    finally: audio_state["playing"] = False; audio_state["last_end"] = time.time()
momo_brain.play_mp3 = _tracked_play_mp3

def rms_of(frame):
    a = np.frombuffer(frame, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(a * a))) if a.size else 0.0

class Listener:
    def __init__(self, inbox):
        self.inbox = inbox; self.frames_q = queue.Queue(); self.stream = None; self.running = False
        self.noise = 60.0; self.threshold = 300.0; self.level = 0.0; self.quiet_until = 0.0
        self.echo_peak = 0.0; self.barge_run = 0; self.barged_session = None
    def start(self):
        self.stream = sd.RawInputStream(samplerate=RATE, channels=1, dtype="int16", blocksize=FRAME, device=ARGS.mic, callback=self._callback)
        self.stream.start(); self._calibrate(); self.running = True
        threading.Thread(target=self._loop, daemon=True).start()
    def stop(self):
        self.running = False
        try:
            if self.stream: self.stream.stop(); self.stream.close()
        except Exception: pass
    def barge_level(self):
        return max(self.threshold * BARGE_MIN_MULT, self.echo_peak * 1.6)
    def _check_barge(self, level, now):
        self.echo_peak *= 0.992; st = audio_state
        if st["playing"] and now - st["burst_start"] < BARGE_GRACE_S:
            self.echo_peak = max(self.echo_peak, level); self.barge_run = 0; return False
        if level > self.barge_level(): self.barge_run += 1
        else: self.barge_run = 0; self.echo_peak = max(self.echo_peak, level)
        return self.barge_run >= BARGE_FRAMES
    def _callback(self, indata, frames, t, status):
        self.frames_q.put(bytes(indata))
    def _calibrate(self):
        levels = []; t_end = time.time() + 1.0
        while time.time() < t_end:
            try: levels.append(rms_of(self.frames_q.get(timeout=2)))
            except queue.Empty: raise RuntimeError("mic is not sending sound")
        self.noise = float(np.median(levels)) if levels else 60.0
        self.threshold = max(MIN_THRESHOLD, self.noise * NOISE_MULT)
    def _learn_noise(self, level):
        self.noise = 0.97 * self.noise + 0.03 * min(level, self.noise * 2 + 5)
        self.threshold = max(MIN_THRESHOLD, self.noise * NOISE_MULT)
    def _absorb_noise(self, levels):
        self.noise = max(self.noise, float(np.mean(levels)) * 0.8)
        self.threshold = max(MIN_THRESHOLD, self.noise * NOISE_MULT)
    @staticmethod
    def _steady(levels):
        arr = np.array(levels, dtype=np.float32)
        return arr.mean() > 0 and float(arr.std() / arr.mean()) < 0.4
    @staticmethod
    def _pcm(audio, silence):
        keep = len(audio) - max(0, silence - 5)
        return b"".join(audio[:keep])
    def _on_text(self, text): self.inbox.put(("voice", text))
    def _loop(self):
        preroll = collections.deque(maxlen=PREROLL_FRAMES)
        audio, levels = [], []
        in_speech, voiced_run, silence = False, 0, 0
        spec = None; fs = FRAME_MS / 1000.0
        while self.running:
            try: fr = self.frames_q.get(timeout=0.5)
            except queue.Empty: continue
            now = time.time(); sess = busy_session()
            if sess is not None and sess is self.barged_session: pass
            elif sess is not None:
                self.quiet_until = now + TAIL_S
                if spec is not None: spec.cancel()
                spec = None; audio, levels = [], []; in_speech, voiced_run, silence = False, 0, 0
                level = rms_of(fr); self.level = level; preroll.append(fr)
                if self._check_barge(level, now):
                    self.barged_session = sess; self.quiet_until = 0.0; self.barge_run = 0
                    threading.Thread(target=momo_brain.stop_speaking, daemon=True).start()
                    in_speech, silence = True, 0; audio, levels = list(preroll), []; preroll.clear()
                continue
            if now < self.quiet_until:
                if spec is not None: spec.cancel()
                spec = None; preroll.clear(); audio, levels = [], []; in_speech, voiced_run, silence = False, 0, 0
                continue
            level = rms_of(fr); self.level = level; voiced = level > self.threshold
            if not in_speech:
                preroll.append(fr)
                if not voiced: self._learn_noise(level)
                voiced_run = voiced_run + 1 if voiced else 0
                if voiced_run >= START_FRAMES:
                    in_speech = True; audio, levels, silence = list(preroll), [], 0
                continue
            audio.append(fr); levels.append(level)
            if voiced:
                silence = 0
                if spec is not None: spec.cancel(); spec = None
            else: silence += 1
            quiet_s = silence * fs
            if silence and spec is None and quiet_s >= SPEC_SILENCE_S:
                spec = Transcription(self._pcm(audio, silence), self._on_text)
            too_long = len(audio) * fs >= MAX_UTTERANCE_S
            if quiet_s < END_SILENCE_S and not too_long: continue
            speech_s = (len(audio) - silence) * fs
            steady = too_long and self._steady(levels)
            if steady: self._absorb_noise(levels)
            if speech_s < MIN_SPEECH_S or steady:
                if spec is not None: spec.cancel()
            else:
                if spec is None: spec = Transcription(self._pcm(audio, silence), self._on_text)
                spec.commit(now - silence * fs)
            spec = None; preroll.clear(); audio, levels = [], []; in_speech, voiced_run, silence = False, 0, 0

# --- MUSIC HANDLER ---
def handle_music(text):
    print(f"  [MUSIC DEBUG] Testing command: '{text}'")
    p = momo_music.player
    
    if STOP_MUSIC_RE.search(text):
        if p.is_active():
            p.stop()
            chat.say("Okay, music off.", "happy")
            momo_brain.publish(momo_brain.TOPIC_HUD, "off", retain=True)
        else:
            chat.say("Nothing is playing right now.", "surprised")
        return True
        
    if PAUSE_MUSIC_RE.search(text) and p.is_active():
        p.pause()
        chat.say("Paused.", "happy")
        return True
        
    if RESUME_MUSIC_RE.search(text) and p.is_active():
        p.resume()
        chat.say("Back to the music!", "happy")
        return True
        
    if VOL_UP_RE.search(text) and p.is_active():
        v = p.change_volume(20)
        chat.say("Louder!", "happy")
        return True
        
    if VOL_DOWN_RE.search(text) and p.is_active():
        v = p.change_volume(-20)
        chat.say("Quieter.", "happy")
        return True
        
    m = PLAY_RE.search(text)
    if m:
        q = m.group(1).strip()
        print(f"  [MUSIC DEBUG] CAUGHT! Query: '{q}'")
        chat.say("Okay, let me find that!", "happy")
        
        def play_job(query):
            try:
                path, title = momo_music.find_song(query)
                momo_music.player.play(path, title)
                print(f"  [MUSIC] Now playing: {title}")
                # Tell screen to show music UI!
                momo_brain.publish(momo_brain.TOPIC_HUD, f"music|♪ {title}", retain=True)
                chat.say("Here it comes!", "love")
            except Exception as e:
                print("  [MUSIC ERROR]:", e)
                chat.say("Sorry, I couldn't get that song right now.", "sad")
                
        threading.Thread(target=play_job, args=(q,), daemon=True).start()
        return True
    return False
# -------------------

def music_playing():
    p = momo_music.player
    return p.is_active() and not p.paused

def strip_name(text):
    out = chat.strip_wake(text)
    out2 = TAIL_NAME_RE.sub("", out).strip()
    return out2 or out

def process(text, typed):
    global awake_until
    text = text.strip()
    if not text: return True
    low = text.lower().strip(" .!?,")

    if typed:
        if low in ("quit", "exit", "bye"): return False
        if low == "/mic":
            print("  [mic] listening...")
            return True
        if low.startswith("/mood"):
            parts = low.split()
            if len(parts) == 2 and parts[1] in momo_brain.MOODS:
                momo_brain.set_mood(parts[1]); print(f"  (sent mood '{parts[1]}')")
            return True
    else:
        print(f"You: {text}")

    if STOP_RE.match(strip_name(text)):
        momo_brain.stop_speaking(); return True

    now = time.time()
    woke = bool(WAKE_ANY.search(text))
    if not typed:
        if music_playing(): need, window_open = True, False
        elif ARGS.wake: need, window_open = True, now < awake_until
        else: need, window_open = False, True
        if need and not woke and not window_open:
            print("  (ignored: say 'Momo' first)")
            return True
    if woke and not WAKE_ANY.sub("", text, count=1).strip(" ,.!?-:"):
        awake_until = now + AWAKE_WINDOW_S
        chat.say("Yes?", "happy")
        return True
    awake_until = now + AWAKE_WINDOW_S

    clean = strip_name(text)
    print(f"  [DEBUG] Sending to music check: '{clean}'")
    
    if handle_music(clean): return True
    chat.life.activity()
    if chat.life.try_command(clean): return True
    
    try:
        momo_brain.ask_and_speak(clean, wait=False, context=chat.life.context())
    except Exception as e:
        print("Brain error:", e)
        chat.say("Sorry, something went wrong while I was thinking.", "sad")
    return True

def typing_thread(inbox):
    while True:
        try: line = input()
        except EOFError: return
        if line.strip(): inbox.put(("typed", line))

def main():
    global listener
    if not momo_brain.API_KEY: sys.exit("No GEMINI_API_KEY found.")
    momo_brain.warm_up()
    print("Checking the face connection...")
    momo_brain.check_face()
    chat.life.start(chat.say, sleep_after=180)

    inbox = queue.Queue()
    listener = Listener(inbox)
    try: listener.start()
    except Exception as e: sys.exit(f"Could not open the microphone: {e}")

    threading.Thread(target=typing_thread, args=(inbox,), daemon=True).start()
    chat.say("Hi hi! I'm Momo. Talk to me!", "happy")
    print(f"\nMomo is listening. Say 'quit' to exit.\n")

    while True:
        try: kind, text = inbox.get(timeout=0.2)
        except queue.Empty: continue
        if not process(text, kind == "typed"): break

if __name__ == "__main__":
    try: main()
    except KeyboardInterrupt: pass
    finally:
        try:
            if listener is not None: listener.stop()
        except Exception: pass
        momo_music.player.stop()
        momo_brain.shutdown()
        print("\nBye!")
