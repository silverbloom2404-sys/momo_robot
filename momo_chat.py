"""
momo_chat.py - Chat with Momo by TYPING.
"""
import re
import sys
import threading

import momo_brain
import momo_music
from momo_brain import (ask_and_speak, stop_speaking, warm_up, shutdown, check_face,
                        set_mood, MOODS, API_KEY)

class FakeLife:
    def __init__(self): pass
    def start(self, say_func, sleep_after=180): pass
    def shutdown(self): pass
    def activity(self): pass
    def context(self): return "The current local time is normal."
    def try_command(self, text): return False
life = FakeLife()

WAKE_RE = re.compile(r"^\s*(?:(?:hey|hi|hello|ok|okay)\s+)?(?:momo|mo mo|mumu)\b[\s,.!?:\-]*", re.I)

# SUPER AGGRESSIVE REGEX
PLAY_RE = re.compile(r"(?:play|put on|start playing|i want to hear|i wanna hear|i want to listen to|i wanna listen to)\s+(?:me\s+)?(?:the\s+)?(?:song\s+)?(.+?)\s*[.!?]*$", re.I)
STOP_MUSIC_RE = re.compile(r"\b(?:stop|turn off|end|switch off)\b.*\b(?:music|song|playing)\b", re.I)

def strip_wake(text):
    out = WAKE_RE.sub("", text, count=1).strip()
    return out or text

def say(text, mood="happy", wait=False):
    set_mood(mood)
    print(f"Momo [{mood}]: {text}")
    momo_brain.speak(text, wait=wait)

def play_job(query):
    print(f"  [MUSIC] Searching YouTube for: '{query}'...")
    try:
        path, title = momo_music.find_song(query)
        momo_music.player.play(path, title)
        print(f"  [MUSIC] Now playing: {title}")
        say("Here it comes!", "love")
    except Exception as e:
        print("  [MUSIC ERROR]:", e)
        say("Sorry, I couldn't get that song right now.", "sad")

def try_music_command(text):
    print(f"  [MUSIC DEBUG] Testing music command against: '{text}'")
    
    p = momo_music.player
    if STOP_MUSIC_RE.search(text):
        if p.is_active():
            p.stop()
            say("Okay, music off.", "happy")
        else:
            say("Nothing is playing right now.", "surprised")
        return True
    m = PLAY_RE.search(text)
    if m:
        q = m.group(1).strip()
        print(f"  [MUSIC DEBUG] CAUGHT! Query: '{q}'")
        say("Okay, let me find that!", "happy")
        threading.Thread(target=play_job, args=(q,), daemon=True).start()
        return True
    return False

def main():
    if not API_KEY:
        sys.exit("No GEMINI_API_KEY found.")
    warm_up()
    print("Checking the face connection...")
    check_face()
    life.start(say, sleep_after=180)
    
    say("Hi hi! I'm Momo. Type to me!", "happy")
    print("\nMomo is ready. Type 'quit' to exit.\n")
    
    try:
        while True:
            try:
                text = input("You: ").strip()
            except EOFError:
                break
            if not text: continue
                
            low = text.lower().strip(" .!?,")
            if low in ("quit", "exit", "bye"): break
            if low in ("stop", "shh", "quiet", "enough"):
                stop_speaking(); continue
            if low.startswith("/mood"):
                parts = low.split()
                if len(parts) == 2 and parts[1] in MOODS:
                    set_mood(parts[1]); print(f"  (sent mood '{parts[1]}')")
                continue
                
            life.activity()
            clean = strip_wake(text)
            
            if try_music_command(clean): continue
            if life.try_command(clean): continue
                
            try:
                ask_and_speak(clean, wait=False, context=life.context())
            except Exception as e:
                print("Brain error:", e)
    finally:
        life.shutdown()
        momo_music.player.stop()
        momo_music.shutdown()
        shutdown()
        print("\nBye!")

if __name__ == "__main__":
    try: main()
    except KeyboardInterrupt: pass
