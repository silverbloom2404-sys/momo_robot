"""
momo_chat.py  -  Chat with Momo by TYPING. (momo_talk.py, the voice version, uses the helpers in this file.)

  Face    : mood changes on the face while you chat; he yawns and falls asleep when you go quiet
  Smart   : hard questions (maths, logic, code) automatically use a stronger thinking model
  Music   : "play <song>" (your own files in momo_songs/, or YouTube), pause, resume, stop, volume
  Clock   : "show the clock", "what time is it", "what's the date"
  Sleep   : he yawns and falls asleep when you go quiet, and wakes up when you type

Needs momo_brain.py, momo_music.py and momo_study.py in the SAME folder.

Run:
    python momo_chat.py                    # everything on
    python momo_chat.py --no-voice         # text only, no speaking (fastest for testing)
    python momo_chat.py --sleep-after 60   # fall asleep after 60 quiet seconds (0 = never sleep)
    python momo_chat.py --clock24          # 24-hour clock

Things you can type:
    solve x squared plus 5x plus 6 equals 0     (any hard question)
    play shape of you / pause / resume / stop the music / volume down
    show the clock / hide the clock / what time is it
    go to sleep / stay awake
    /face   /mood sleep   stop   quit
"""

import argparse
import re
import sys
import threading
import time

import momo_brain
import momo_music
from momo_brain import (ask_and_speak, stop_speaking, speak, warm_up, shutdown, check_face,
                        set_mood, ALL_MOODS, API_KEY)
from momo_study import life

_parser = argparse.ArgumentParser(add_help=False)
_parser.add_argument("--no-voice", action="store_true")
_parser.add_argument("--sleep-after", type=int, default=180)
_parser.add_argument("--clock24", action="store_true")
CHAT_ARGS, _ = _parser.parse_known_args()

if CHAT_ARGS.no_voice:
    momo_brain.VOICE_ENABLED = False

lock = threading.RLock()   # so announcements (timer breaks) and your typing never talk over each other

PLAY_RE = re.compile(
    r"^\W*(?:(?:okay|ok|so|um|uh|umm|hmm|yes|yeah|hi|hey|hello|please|pls|plz|can|could|would|will|you|u|ya|kindly|just|now|then|also|and|momo|"
    r"go ahead and|i want you to|i'?d like you to|i would like you to)\W+)*"
    r"(?:play|put on|start playing|i want to hear|i wanna hear|i want to listen to|i wanna listen to|let'?s listen to)\s+"
    r"(.+?)\s*[.!?]*\s*$", re.I)
PAUSE_RE = re.compile(r"^\s*(?:please\s+)?pause(?:\s+the)?(?:\s+(?:music|song|it))?\s*[.!?]*$", re.I)
RESUME_RE = re.compile(r"^\s*(?:please\s+)?(?:resume|continue|unpause)(?:\s+the)?(?:\s+(?:music|song|it))?\s*[.!?]*$", re.I)
STOP_MUSIC_RE = re.compile(r"\b(?:stop|turn off|end|switch off)\b.*\b(?:music|song|playing)\b|\b(?:music|song)\b.*\b(?:off|stop)\b", re.I)
VOLUME_RE = re.compile(r"\b(volume|louder|quieter|softer|turn it (?:up|down))\b", re.I)
GAME_WORDS = re.compile(r"\b(game|games|riddle|riddles|quiz|questions|chess|hide and seek|truth or dare|trivia|with me|story|tag)\b", re.I)

WAKE_RE = re.compile(r"^\s*(?:(?:hey|hi|hello|ok|okay)\s+)?(?:momo|mo mo|mumu)\b[\s,.!?:\-]*", re.I)


def strip_wake(text):
    """'hi momo play shape of you' -> 'play shape of you' (so commands work after his name)."""
    out = WAKE_RE.sub("", text, count=1).strip()
    return out or text


def say(text, mood="happy", wait=False):
    """Momo says a ready-made line with a face."""
    with lock:
        set_mood(mood)
        print(f"Momo [{mood}]: {text}")
        speak(text, wait=wait)


# ---------------------------------------------------------------------
# music
# ---------------------------------------------------------------------
def play_job(query):
    """Background: find the song (your folder first, then YouTube) and start it."""
    try:
        path, title = momo_music.find_song(query)
    except Exception as e:
        print("  music problem:", e)
        say("Sorry, I couldn't get that song right now.", "sad")
        return
    momo_music.player.play(path, title)
    print(f"  now playing: {title}")          # the song name also appears on Momo's screen by itself
    say("Here it comes!", "love")


def try_music_command(text):
    """Returns True if the text was a music command (and has been handled)."""
    p = momo_music.player
    if STOP_MUSIC_RE.search(text):
        if p.is_active():
            p.stop()
            say("Okay, music off.", "happy")
        else:
            say("Nothing is playing right now.", "surprised")
        return True
    if PAUSE_RE.match(text) and p.is_active():
        p.pause()
        say("Paused.", "happy")
        return True
    if RESUME_RE.match(text) and p.is_active():
        p.resume()
        say("Back to the music!", "happy")
        return True
    if VOLUME_RE.search(text) and p.is_active():
        down = re.search(r"\b(down|quieter|softer|lower|decrease|less)\b", text, re.I)
        v = p.change_volume(-20 if down else 20)
        print(f"  (music volume {v}%)")
        say("Quieter." if down else "Louder!", "happy")
        return True
    m = PLAY_RE.match(text)
    if m and not GAME_WORDS.search(text):
        q = m.group(1).strip()
        while True:
            q2 = re.sub(r"^(?:me|a|an|some|the|song|songs|music)\b\s*", "", q, flags=re.I)
            if q2 == q:
                break
            q = q2
        q = re.sub(r"\s*\b(?:please|for me|now|again)\s*$", "", q, flags=re.I).strip()
        if not q or q.lower() in {"something", "anything", "random", "more"}:
            q = "popular hit songs"
        say("Okay, let me find that!", "happy")
        threading.Thread(target=play_job, args=(q,), daemon=True).start()
        return True
    return False


# ---------------------------------------------------------------------
# main loop
# ---------------------------------------------------------------------
def main():
    if not API_KEY:
        sys.exit("No GEMINI_API_KEY found. Run:  setx GEMINI_API_KEY your-key  and open a NEW Command Prompt.")

    warm_up()
    print("Checking the face connection...")
    check_face()
    life.start(say, sleep_after=CHAT_ARGS.sleep_after, clock24=CHAT_ARGS.clock24)
    time.sleep(1.0)                                   # let the wake-up face show
    say("Hi hi! I'm Momo. Type to me!", "happy")
    print("\nMomo is ready. Type and press Enter. Try: 'play <song>', 'show the clock', 'what time is it', 'solve 3x + 5 = 20'")
    print("Other: '/face', '/mood sleep', 'stop', 'quit'\n")

    while True:
        try:
            text = input("You: ").strip()
        except EOFError:
            break
        if not text:
            continue

        low = text.lower().strip(" .!?,")
        if low in ("quit", "exit", "bye"):
            break
        if low in ("stop", "shh", "quiet", "enough"):
            stop_speaking()
            continue
        if low == "/face":
            check_face(3)
            continue
        if low.startswith("/mood"):
            parts = low.split()
            if len(parts) == 2 and parts[1] in ALL_MOODS:
                set_mood(parts[1])
                print(f"  (sent mood '{parts[1]}' to the face)")
            else:
                print("  Use: /mood " + " | ".join(ALL_MOODS))
            continue

        with lock:
            life.activity()                           # wakes him up if he was asleep
            clean = strip_wake(text)
            if try_music_command(clean):              # music first, so "start playing study music" is music
                continue
            if life.try_command(clean):               # sleep, clock
                continue
            try:
                ask_and_speak(clean, wait=False, context=life.context())
            except momo_brain.BrainBusy as e:
                print("Brain busy:", e)
                say("My brain is a bit busy right now. Give me a minute, or ask me to play a song!", "think")
            except Exception as e:
                print("Brain error:", e)
                say("Sorry, something went wrong while I was thinking.", "sad")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            life.shutdown()                           # clock off, face goes to sleep
        except Exception:
            pass
        momo_music.player.stop()
        shutdown()                                    # (this also closes the music player)
        print("\nBye!")
