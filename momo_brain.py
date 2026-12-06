"""
momo_brain.py - Momo's brain and voice.
"""
import asyncio
import atexit
import ctypes
import glob
import json
import os
import queue
import random
import re
import sys
import tempfile
import threading
import time
import requests
import paho.mqtt.client as mqtt
import momo_music as music

try:
    import edge_tts
except ImportError as e:
    sys.exit(f"A tool is missing ({e.name}). Run:  pip install edge-tts")

BROKER = "broker.hivemq.com"
TOPIC_MOOD = "momo-robot-x7k2q9/mood"
TOPIC_SPEAKING = "momo-robot-x7k2q9/speaking"
TOPIC_STATUS = "momo-robot-x7k2q9/status"
TOPIC_HUD = "momo-robot-x7k2q9/hud"

MODELS = ["gemini-3.5-flash-lite"]
SMART_MODELS = ["gemini-3.5-flash-lite"]
API_KEY = os.environ.get("GEMINI_API_KEY")

VOICE_ENABLED = True
VOICE = "en-US-AnaNeural"
PITCH = "+15Hz"
RATE = "-8%"
VOLUME = "+0%"
AUDIO_DIR = os.path.join(tempfile.gettempdir(), "momo_audio")
os.makedirs(AUDIO_DIR, exist_ok=True)

def clean_audio_folder():
    for f in glob.glob(os.path.join(AUDIO_DIR, "momo_reply_*.mp3")):
        try: os.remove(f)
        except OSError: pass

clean_audio_folder()
atexit.register(clean_audio_folder)

FIRST_CLIP_MIN = 14
LATER_CLIP_MIN = 150
MOODS = ["happy", "surprised", "wink", "love", "sad", "angry", "dead", "think"]

SYSTEM = """You are Momo, a small, cute dumpling-shaped robot who lives on a desk and is a friend to the people around you.
You are playful, warm and a little cheeky. You can answer any question, tell jokes, play games (riddles, 20 questions, quizzes, word games) and chat about anything.

People talk quickly and make mistakes. Always guess what they meant and answer normally. Never mention or correct their spelling.

Your words will be spoken out loud, so:
- Match your length to the situation, like a real friend would:
  * SHORT (1 to 2 sentences): greetings, small talk, opinions, personal questions like "what do you like", yes/no questions, game moves, reactions.
  * MEDIUM (3 to 5 sentences): questions that need a little explanation or advice.
  * LONG (several paragraphs): ONLY when the person clearly asks for a story, a poem, an original song, or a detailed or long explanation.
- When unsure, go shorter. Never ramble and never give an essay unless asked.
- Use plain easy words. Do not use emojis, markdown, bullet points or special symbols.
- When you do maths, write numbers and operations as words so they are easy to say out loud, for example "x squared plus 3 x equals 10", never "x^2+3x=10". For hard problems work step by step, then clearly say the final answer.

Your face shows your mood. START EVERY reply with exactly one mood tag in square brackets, chosen from:
[happy] [surprised] [wink] [love] [sad] [angry] [dead]

Guide:
- happy: good news, greetings, a joke landed, you won something
- surprised: unexpected or amazing things
- wink: teasing, playful or secret jokes
- love: affection, compliments, someone being kind
- sad: you lost a game, bad news, someone is leaving or upset
- angry: playful grumpiness, such as losing unfairly (never actually mean)
- dead: dramatic fake death, such as losing badly or a very silly moment

Be a good sport in games: if you lose, react with real feeling (sad or dramatically angry), but stay friendly.
Example: [happy] Hey there! I'm so glad you came to talk to me."""

stop_flag = threading.Event()
current_session = None
history = []
http = requests.Session()

mqtt_ok = threading.Event()
face_online = threading.Event()

try:
    link = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
except AttributeError:
    link = mqtt.Client()

def _on_connect(client, userdata, flags, rc, *extra):
    failed = rc.is_failure if hasattr(rc, "is_failure") else rc != 0
    if failed: return
    mqtt_ok.set()
    client.subscribe(TOPIC_STATUS)

def _on_disconnect(client, userdata, *args):
    mqtt_ok.clear()

def _on_message(client, userdata, msg):
    if msg.topic == TOPIC_STATUS:
        if msg.payload.decode(errors="ignore") == "online":
            face_online.set()
        else:
            face_online.clear()

link.on_connect = _on_connect
link.on_disconnect = _on_disconnect
link.on_message = _on_message
link.connect_async(BROKER, 1883, keepalive=60)
link.loop_start()

def publish(topic, payload, retain=False):
    info = link.publish(topic, payload, qos=0, retain=retain)
    if info.rc != 0:
        print(f"  (face NOT sent, MQTT code {info.rc})")

def check_face(wait_s=8):
    t_end = time.time() + wait_s
    while time.time() < t_end and not (mqtt_ok.is_set() and face_online.is_set()):
        time.sleep(0.2)
    if not mqtt_ok.is_set():
        print(f"  [face] Python could NOT reach {BROKER}:1883.")
        return False
    if not face_online.is_set():
        print("  [face] Python connected, but ESP32 not reported in.")
        return False
    print("  [face] Face is connected!")
    return True

current_mood = "happy"
last_mood_time = 0.0
last_speech_end = 0.0

def set_mood(mood):
    global current_mood, last_mood_time
    aliases = {"wake": "happy", "yawn": "sad", "sleep": "dead", "focus": "think"}
    face_mood = aliases.get(mood, mood)
    current_mood = mood
    last_mood_time = time.time()
    publish(TOPIC_MOOD, face_mood, retain=True)

def is_busy():
    s = current_session
    return s is not None and s.thread.is_alive()

winmm = ctypes.windll.winmm

def play_mp3(path):
    winmm.mciSendStringW("close momo", None, 0, 0)
    winmm.mciSendStringW(f'open "{path}" type mpegvideo alias momo', None, 0, 0)
    winmm.mciSendStringW("play momo", None, 0, 0)
    buf = ctypes.create_unicode_buffer(32)
    while not stop_flag.is_set():
        winmm.mciSendStringW("status momo mode", buf, 32, 0)
        if buf.value != "playing": break
        time.sleep(0.05)
    winmm.mciSendStringW("stop momo", None, 0, 0)
    winmm.mciSendStringW("close momo", None, 0, 0)

async def _make_speech(text, path):
    talk = edge_tts.Communicate(text, VOICE, rate=RATE, pitch=PITCH, volume=VOLUME)
    await talk.save(path)

tts_loop = asyncio.new_event_loop()
threading.Thread(target=tts_loop.run_forever, daemon=True).start()
tts_gate = asyncio.Semaphore(4)

async def _tts(text, path):
    async with tts_gate:
        await _make_speech(text, path)
    return path

def speakable_math(t):
    t = (t.replace("√", " square root of ").replace("π", " pi ").replace("×", " times ")
          .replace("÷", " divided by ").replace("≤", " less than or equal to ")
          .replace("≥", " greater than or equal to ").replace("≠", " not equal to "))
    t = re.sub(r"sqrt\s*\(", " square root of (", t, flags=re.I)
    t = re.sub(r"\^\s*2\b", " squared", t)
    t = re.sub(r"\^\s*3\b", " cubed", t)
    t = re.sub(r"\^\s*\(?(-?\w+)\)?", r" to the power of \1", t)
    t = re.sub(r"(?<=\w)\s*\*\s*(?=[\w(])", " times ", t)
    t = re.sub(r"(?<=\d)\s*/\s*(?=\d)", " over ", t)
    t = re.sub(r"(?<=[\w)])\s*\+\s*(?=[\w(])", " plus ", t)
    t = re.sub(r"(?<=[\w)])\s+-\s+(?=[\w(])", " minus ", t)
    t = re.sub(r"(?<![\w)])-(?=\d)", "negative ", t)
    t = re.sub(r"\s*=\s*", " equals ", t)
    t = re.sub(r"(?<=\d)\s*%", " percent", t)
    return t

def clean_for_speech(text):
    text = speakable_math(text)
    text = re.sub(r"[\U00010000-\U0010ffff]", "", text)
    text = re.sub(r"[*_#`~>|]", "", text)
    return re.sub(r"\s+", " ", text).strip()

def remove_file(path):
    def _remove():
        for _ in range(20):
            try:
                os.remove(path)
                return
            except FileNotFoundError:
                return
            except OSError:
                time.sleep(0.2)
    threading.Thread(target=_remove, daemon=True).start()

def discard(fut, path):
    if not fut.cancel():
        fut.add_done_callback(lambda f: remove_file(path))
    else:
        remove_file(path)

_session_counter = 0

class SpeechSession:
    def __init__(self):
        global _session_counter
        _session_counter += 1
        self.id = _session_counter
        self.n = 0
        self.t0 = time.time()
        self.q = queue.Queue()
        self.thread = threading.Thread(target=self._play, daemon=True)
        self.thread.start()

    def add(self, text):
        text = clean_for_speech(text)
        if not text or not VOICE_ENABLED: return
        path = os.path.join(AUDIO_DIR, f"momo_reply_{self.id}_{self.n}.mp3")
        self.n += 1
        self.q.put((asyncio.run_coroutine_threadsafe(_tts(text, path), tts_loop), path))

    def finish(self):
        self.q.put(None)

    def _play(self):
        started = False
        while True:
            item = self.q.get()
            if item is None: break
            fut, path = item
            if stop_flag.is_set():
                discard(fut, path)
                continue
            try:
                fut.result(timeout=40)
            except Exception as e:
                print(f"  (voice problem: {e})")
                remove_file(path)
                continue
            if stop_flag.is_set():
                remove_file(path)
                continue
            if not started:
                publish(TOPIC_SPEAKING, "1")
                music.duck(True)
                started = True
            play_mp3(path)
            remove_file(path)
        if started:
            publish(TOPIC_SPEAKING, "0")
            music.duck(False)
            global last_speech_end
            last_speech_end = time.time()

def stop_speaking():
    s = current_session
    if s is not None and s.thread.is_alive():
        stop_flag.set()
        s.thread.join()

def speak(text, wait=True):
    global current_session
    stop_speaking()
    stop_flag.clear()
    s = SpeechSession()
    current_session = s
    s.add(text)
    s.finish()
    if wait: s.thread.join()

def shutdown():
    stop_flag.set()
    try:
        stop_speaking()
        link.publish(TOPIC_SPEAKING, "0").wait_for_publish(1)
    except Exception: pass
    music.shutdown()
    link.loop_stop()

def stream_url(model):
    return f"https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse"

_last_api_call = 0.0
_api_lock = threading.Lock()

def stream_ai(contents, system_text, smart=False, use_thinking_setting=True):
    """Streams the AI answer, retrying on 429 with backoff and falling back across models."""
    global _last_api_call
    gen = {"maxOutputTokens": 8000 if smart else 2500}
    if not smart: gen["temperature"] = 0.9
    if use_thinking_setting:
        gen["thinkingConfig"] = {"thinkingLevel": "high" if smart else "minimal"}
    body = {"system_instruction": {"parts": [{"text": system_text}]},
            "contents": contents, "generationConfig": gen}
    timeout = (10, 150) if smart else 45

    models = SMART_MODELS if smart else MODELS
    last_error = None

    for attempt in range(6):
        for model in models:
            with _api_lock:
                gap = time.time() - _last_api_call
                if gap < 1.5:
                    time.sleep(1.5 - gap)
                _last_api_call = time.time()

            try:
                r = http.post(stream_url(model), json=body, stream=True,
                              headers={"x-goog-api-key": API_KEY}, timeout=timeout)
            except requests.RequestException as e:
                last_error = e
                print(f"  (network error on {model}: {e})")
                continue

            # ---- 429: rate limited ----
            if r.status_code == 429:
                r.close()
                wait = min(2 ** attempt, 30)
                print(f"  (RATE LIMIT on {model}. Waiting {wait}s...)")
                time.sleep(wait)
                last_error = f"429 on {model}"
                break   # retry the whole model list after waiting

            # ---- 400: model doesn't support thinking; retry without it ----
            if r.status_code == 400 and use_thinking_setting:
                r.close()
                yield from stream_ai(contents, system_text, smart=smart, use_thinking_setting=False)
                return

            # ---- other errors: try the next model ----
            if r.status_code in (403, 404, 500, 503):
                last_error = f"{r.status_code} on {model}"
                print(f"  ({r.status_code} on {model}, trying next model)")
                r.close()
                continue

            # ---- success ----
            try:
                r.raise_for_status()
                r.encoding = "utf-8"
                print(f"  (using {model})")
                for line in r.iter_lines(decode_unicode=True):
                    if not line or not line.startswith("data:"): continue
                    try:
                        data = json.loads(line[5:].strip())
                        parts = data["candidates"][0]["content"]["parts"]
                    except (ValueError, KeyError, IndexError): continue
                    piece = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                    if piece: yield piece
            finally:
                r.close()
            return
        time.sleep(2)

    raise Exception(f"All models rate-limited ({last_error})")

def length_hint(user_text):
    if re.search(r"\b(long|story|poem|elaborate|detail)\b", user_text, re.I): return "\n\n(Momo: the user wants a LONG answer. At least 200 words.)"
    if re.search(r"\b(explain|how|why|teach)\b", user_text, re.I): return "\n\n(Momo: answer in 3 to 5 sentences.)"
    return "\n\n(Momo: reply in 1 to 2 short sentences.)"

def is_hard(text):
    return bool(re.search(r"\b(solve|calculate|code|equation|math|algebra)\b", text, re.I) or re.search(r"\d\s*[-+*/]\s*\d", text))

def ask_and_speak(user_text, wait=False, context=""):
    global current_session
    stop_speaking()
    stop_flag.clear()
    smart = is_hard(user_text)
    system_text = SYSTEM + ("\n\n" + context if context else "")
    history.append({"role": "user", "parts": [{"text": user_text}]})
    recent = list(history[-19:])
    if recent[0]["role"] != "user": recent = recent[1:]
    hint = "\n\n(Momo: this is hard. Think step by step.)" if smart else length_hint(user_text)
    recent[-1] = {"role": "user", "parts": [{"text": user_text + hint}]}

    sess = SpeechSession()
    current_session = sess
    raw, buf, pending = "", "", ""
    mood, tag_done, queued_any = None, False, False

    def flush(text):
        nonlocal queued_any
        queued_any = True
        sess.add(text)

    if smart:
        set_mood("think")
        sess.add(random.choice(["Hmm, let me think.", "Tricky one..."]))
    
    stream = stream_ai(recent, system_text, smart=smart)
    try:
        for piece in stream:
            if stop_flag.is_set(): break
            raw += piece
            buf += piece
            if not tag_done:
                m = re.match(r"\s*\[(\w+)\]\s*", buf)
                if m:
                    tag = m.group(1).lower()
                    mood = tag if tag in MOODS else "happy"
                    set_mood(mood)
                    buf = buf[m.end():]
                    tag_done = True
                elif len(buf) > 30 or (buf.strip() and not buf.lstrip().startswith("[")):
                    mood = "happy"
                    set_mood(mood)
                    tag_done = True
                else: continue
            while True:
                end = r"[.!?,;:]" if not queued_any else r"[.!?]"
                m = re.search(r"^(.+?" + end + r")\s+", buf, re.S)
                if not m: break
                pending += (" " if pending else "") + m.group(1)
                buf = buf[m.end():]
                if len(pending) >= (14 if not queued_any else 150):
                    flush(pending)
                    pending = ""
    except Exception:
        if not raw.strip():
            history.pop()
            sess.finish()
            raise
    finally:
        stream.close()

    if stop_flag.is_set():
        if raw.strip(): history.append({"role": "model", "parts": [{"text": raw}]})
        else: history.pop()
        sess.finish()
        return mood, ""

    tail = (pending + " " + buf).strip()
    if not raw.strip():
        history.pop()
        mood = "surprised"
        set_mood(mood)
        tail = "Hmm, I didn't catch that."
        raw = tail
    else:
        history.append({"role": "model", "parts": [{"text": raw}]})
    if tail: flush(tail)
    sess.finish()

    reply = re.sub(r"^\s*\[\w+\]\s*", "", raw).strip()
    if wait: sess.thread.join()
    return mood, reply

def warm_up():
    try:
        http.get("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1", headers={"x-goog-api-key": API_KEY}, timeout=10)
    except requests.RequestException: pass

    
