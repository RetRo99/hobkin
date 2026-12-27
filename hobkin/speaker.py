"""
A talk through a loudspeaker in the room (Voice PE with the voicepe-realtime firmware). The microphone hears his own voice,
the television and people who talk to each other. The numbers were measured on a real one in December 2026.
"""
import asyncio
import datetime
import functools
import hashlib
import io
import logging
import pathlib
import re
import time
import urllib.request
import wave

import aiohttp
import numpy as np
from websockets.exceptions import ConnectionClosed

import voices
from wire import send

FOLLOW_UP_S = 7.5
WAKE_DELAY_MS = 650        # the tail of the wake sound
REPLY_TIMEOUT_S = 15
MAX_TALK_S = 300           # an open microphone sends the room to Google
MAX_WAITING = 160_000      # 5 s of microphone audio kept while Gemini connects
CHUNK = 4800               # 100 ms of 24 kHz sound
LEAD_S = 0.35              # only this much is waiting in the speaker, so that talking over him cuts at once
ECHO_LEARN_S = 3.0         # of his own voice before the speaker's echo canceller removes it
ECHO_FORGET_S = 120.0      # after this much silence it starts over
QUIET_S = 3.2              # Gemini writes down what it heard within 1 or 2 s. Still nothing: Whisper tries
LOUD_S = 6.5               # the same when the room never gets quiet
NOISE_MAX, NOISE_MULT = 1500.0, 2.2
NAME_S = 2                 # of speech are enough to tell voices apart
RING_VOLUME = 0.9          # of 1, only while a timer rings
RING_LOOK_S = 0.5
RING_TURN_S = 8            # between two times he says which timer it is
TELL_S = 8                 # then it rings, said or not
RING_S = 16 * 60           # the speaker itself gives up after 15 minutes
FILM_WAIT_S = 1            # the wake word may come again at once
RECENT, RECENT_S = 5, 900  # talks he still knows about at the next wake word
VOICE_MODEL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
               "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5")
# After these the talk is over unless he asks something. The owner's own scripts count too
ONE_SHOT = {"home_assistant", "set_mode", "change_list", "take_back", "later", "cancel_later", "remember", "forget", "done", "good_night", "tonight", "film"}
LANGUAGES = {"en": "English", "sl": "Slovenian", "lv": "Latvian", "de": "German", "fr": "French", "nl": "Dutch", "it": "Italian", "es": "Spanish",
             "pt": "Portuguese", "pl": "Polish", "hr": "Croatian", "cs": "Czech", "da": "Danish", "sv": "Swedish", "fi": "Finnish", "hu": "Hungarian"}
RULES = """
You speak through a small loudspeaker in a room, not through a phone, and there is no screen. The word that wakes you may be another name than yours.
- The room can be noisy, and people have accents. Take what sounds odd in the sense that fits this home. If an order stays unclear, ask one short question instead of guessing. Change nothing on a stray word or two.
- After a change confirm in a few words what was done ("Kitchen light on."), nothing more. Never ask "anything else?" and never offer help.
- Never ask for permission before a tool call, even if the tool's description says so: call it at once. Only when a tool answers NOT DONE YET, ask its question once, and after a clear yes call it again in exactly the same way.
- A note like [speaker: Ana] is a guess from the voice: use the name naturally, never read the note out. [speaker: unknown]: do not guess a name.
- Asked to learn a voice: ask for the first name if you do not know it, have them talk for about fifteen seconds with nobody else speaking, then call learn_voice.
- When somebody says stop, enough, thanks or bye in any language, or the talk is clearly not meant for you (people talking to each other, television), call end_conversation and say nothing."""
log = logging.getLogger("hobkin")


def codes(text: str) -> list[str]:
    return [c for c in text.lower().replace(",", " ").split() if c]


def rules(languages: list[str], slow: list[str]) -> str:
    text = RULES.strip()
    if slow:
        text += (f"\n- Slow tools ({', '.join(slow)}): in the same moment as you call one, say two to five words aloud (\"One moment, starting the robot.\"), "
                 "without claiming that it worked. When the result arrives, say briefly what really happened.")
    if not languages:
        return text
    names = ", ".join(LANGUAGES.get(c, c) for c in languages)
    return text + (f"\n- The household speaks only: {names}. Answer in the language of the person's last sentence, whatever was spoken before: an English sentence gets an English answer. Never use any other. If you seem to hear another "
            f"language, it was one of these misheard: then answer in {LANGUAGES.get(languages[-1], languages[-1]) if 'en' not in languages else 'English'}.")


def rms(pcm: bytes) -> float:
    x = np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype="<i2").astype(np.float32)
    return float(np.sqrt(np.mean(x * x))) if len(x) else 0.0


class Ears:
    """What this home keeps for its speaker: voices, a second pair of ears for what Gemini misses, and the last talks."""

    def __init__(self, data: pathlib.Path, folder: pathlib.Path, languages: list[str], keep_audio: int = 0):
        self.models, self.folder, self.languages, self.keep_audio = data / "models", folder, languages, keep_audio
        self.voices = self.whisper = None
        self.talks: list[tuple[float, str]] = []
        self.own_voice: dict = {}  # for each speaker, how much of his voice its echo canceller has learned, and when

    def load(self):
        """Downloads the models once. They are only needed where there is a speaker."""
        self.models.mkdir(parents=True, exist_ok=True)
        for what in (self._voices, self._whisper):
            try:
                what()
            except Exception as e:  # he still talks without them
                log.warning("not available: %r", e)

    def _voices(self):
        file = self.models / "voices.onnx"
        if not file.exists():
            log.info("downloading the model that tells voices apart (28 MB)")
            data = urllib.request.urlopen(VOICE_MODEL[0], timeout=60).read()
            if hashlib.sha256(data).hexdigest() != VOICE_MODEL[1]:
                raise ValueError("the voice model is not the expected file")
            file.with_suffix(".tmp").write_bytes(data)
            file.with_suffix(".tmp").replace(file)
        self.voices = voices.Speakers(str(file), self.folder / "voices", 0.35)

    def _whisper(self):
        from faster_whisper import WhisperModel, download_model
        folder = self.models / "whisper-small"
        if not (folder / "ready").exists():
            log.info("downloading Whisper (480 MB)")
            download_model("small", output_dir=str(folder))
            (folder / "ready").touch()
        self.whisper = WhisperModel(str(folder), device="cpu", compute_type="int8", cpu_threads=2)

    def transcribe(self, pcm: bytes) -> tuple[str, str]:
        """About 6 s for a sentence on a small computer."""
        audio = voices.pcm_to_float(pcm)
        language, _, probs = self.whisper.detect_language(audio)
        if self.languages:
            language = max(self.languages, key=lambda c: dict(probs).get(c, 0.0))
        found, _ = self.whisper.transcribe(audio, language=language, beam_size=1)
        kept = [s.text.strip() for s in found if not (s.no_speech_prob > 0.85 and s.avg_logprob < -1.0) and s.compression_ratio <= 2.4]
        return " ".join(t for t in kept if t).strip(), language

    def recent(self) -> str:
        self.talks = [t for t in self.talks if time.monotonic() - t[0] < RECENT_S][-RECENT:]
        return "\n".join(t[1] for t in self.talks)

    def talked(self, clock: str, who: str, heard: str, said: str):
        heard, said = (" ".join(x.split())[:240] for x in (heard, said))
        if heard or said:
            self.talks.append((time.monotonic(), f"- [{clock}] {who or 'Somebody'}: {heard} | You: {said}"))

    def record(self, pcm: bytes, text: str):
        folder = self.folder / "recordings"
        folder.mkdir(parents=True, exist_ok=True)
        stem = folder / f"{datetime.datetime.now():%Y%m%d-%H%M%S-%f}"
        with wave.open(f"{stem}.wav", "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(pcm)
        stem.with_suffix(".txt").write_text(text.strip() + "\n")
        for old in sorted(folder.glob("*.wav"))[:-self.keep_audio]:
            old.unlink(missing_ok=True)
            old.with_suffix(".txt").unlink(missing_ok=True)


class WithoutGemini:
    """No key, no internet or no minutes left: Whisper listens, Home Assistant acts and speaks. One order, then it ends."""
    single = True
    in_model_turn, pending = False, 0

    def __init__(self, ears: Ears, hands):
        self.ears, self.hands, self.q = ears, hands, asyncio.Queue()
        self.tools_used: list[str] = []
        self.buf, self.first, self.last, self.task = bytearray(), 0.0, 0.0, None

    async def start(self):
        pass

    async def send_text(self, text: str):
        pass

    async def send_audio(self, pcm: bytes):
        if self.task:
            return
        self.buf += pcm
        now = time.monotonic()
        if rms(pcm) > voices.SPEECH_RMS:
            self.first, self.last = self.first or now, now
        if self.first and (now - self.last >= 1.2 or now - self.first >= 10) and voices.speech_seconds(bytes(self.buf)) >= 0.3:
            self.task = asyncio.create_task(self._answer(bytes(self.buf)))

    async def _answer(self, pcm: bytes):
        why = "nothing"
        try:
            await self.q.put(("thinking",))
            text, language = await asyncio.to_thread(self.ears.transcribe, pcm)
            if text:
                await self.q.put(("heard", text))
                said = await self.hands.order(text, language)
                if said.startswith(("failed", "NOT DONE")):  # worded for the AI; the error sound says it here
                    raise RuntimeError(said)
                await self.q.put(("said", said))
                await self.q.put(("audio", await speech(self.hands.home, said)))
            why = ""
            await self.q.put(("bye",))
        except Exception as e:
            log.warning("without Gemini: %r", e)
            await self.q.put(("closed", why))

    async def events(self):
        while True:
            yield await self.q.get()

    async def close(self):
        if self.task and self.task is not asyncio.current_task():
            self.task.cancel()


def voice_of(house) -> str:
    engines = [e for e, x in house.all.items() if e.startswith("tts.") and x["state"] != "unavailable"]
    return next((e for e in engines if "piper" in e), engines[0] if engines else "")


async def speech(home, text: str) -> bytes:
    """Home Assistant's own voice, as 24 kHz sound."""
    engine = voice_of(await home.look())
    if not engine:
        raise RuntimeError("Home Assistant has no voice of its own")
    data = await home.speech(engine, text)

    def decode() -> bytes:
        import av
        to = av.AudioResampler(format="s16", layout="mono", rate=24000)
        frames = [f for frame in av.open(io.BytesIO(data)).decode(audio=0) for f in to.resample(frame)] + to.resample(None)
        return b"".join(f.to_ndarray().tobytes() for f in frames)
    return await asyncio.to_thread(decode)


class Talk:
    """From the wake word until the speaker stops listening."""

    def __init__(self, ws, brain, hands, ears: Ears, on_end):
        self.ws, self.brain, self.hands, self.ears, self.on_end = ws, brain, hands, ears, on_end
        hands.begin()
        hands.heard, hands.question = [], None
        self.send = functools.partial(send, ws)
        self.host = (getattr(ws, "remote_address", None) or [""])[0]
        self.began = self.turn_at = self.heard_at = time.monotonic()
        self.ready_at = 0.0
        self.closed = self.acked = self.turn_open = self.replying = self.answered = False
        self.named, self.name = False, ""
        self.waiting, self.mic, self.turn_mic = bytearray(), bytearray(), bytearray()
        self.said: list[str] = []
        self.said_from = self.turn_from = 0  # where this turn begins in [said] and in what was heard
        self.first_loud = self.last_loud = self.noise = self.reply_at = 0.0
        self.rescued = self.rescuing = False
        self.player, self.play_q = None, asyncio.Queue()
        self.aside: set[asyncio.Task] = set()
        self._take(brain)
        self.tasks = [asyncio.create_task(self._run()), asyncio.create_task(self._watch())]

    def _take(self, brain):
        brain.hands = self.hands
        brain.talk = self
        self.brain, self.single = brain, getattr(brain, "single", False)

    def _spawn(self, coro):
        async def quietly():
            try:
                await coro
            except Exception as e:  # the talk ended meanwhile, or goes on without this
                log.info("beside the talk: %r", e)
        self.aside.add(task := asyncio.create_task(quietly()))
        task.add_done_callback(self.aside.discard)

    # --- the microphone

    def _own_voice(self) -> float:
        learned, spoke = self.ears.own_voice.get(self.host, (0.0, 0.0))
        return time.monotonic() - self.reply_at + (learned if self.reply_at - spoke < ECHO_FORGET_S else 0.0)

    def _loud(self) -> float:
        return max(float(voices.SPEECH_RMS), self.noise * NOISE_MULT)

    def _new_turn(self):
        self.turn_open, self.turn_at = True, time.monotonic()
        self.turn_from, self.said_from = len(self.hands.heard), len(self.said)
        self.turn_mic, self.named, self.rescued = bytearray(), False, False
        self.first_loud = self.last_loud = self.noise = 0.0

    async def on_mic(self, pcm: bytes):
        if self.closed:
            return
        if self.replying:
            if self.single:
                return
            self.mic += pcm
            if self.ready_at:  # until the echo canceller knows his voice he would hear himself: silence keeps the sound continuous
                await self.brain.send_audio(bytes(len(pcm)) if self._own_voice() < ECHO_LEARN_S else pcm)
            return
        if not self.turn_open:
            self._new_turn()
            if not self.acked:
                self.acked = True
                await self.send("ack")
            await self.send("phase", value="listening")
        self.mic += pcm
        self.turn_mic += pcm
        level, now = rms(pcm), time.monotonic()
        if level < NOISE_MAX:
            self.noise = level if not self.noise else 0.8 * self.noise + 0.2 * level if level < self.noise else 0.985 * self.noise + 0.015 * level
        if level > self._loud():
            self.first_loud, self.last_loud = self.first_loud or now, now
        if self.ready_at:
            await self.brain.send_audio(pcm)
        else:
            self.waiting += pcm
            del self.waiting[:-MAX_WAITING]
        known = self.ears.voices
        if known and known.people and not self.named and len(self.turn_mic) % 16000 < len(pcm):
            speech_ = voices.from_speech(bytes(self.turn_mic), threshold=self._loud())
            if len(speech_) >= NAME_S * 32000:
                self.named = True
                self._spawn(self._who(speech_))

    async def _who(self, pcm: bytes):
        name, score = await asyncio.to_thread(self.ears.voices.identify, pcm)
        log.info("voice: %s (%.2f)", name, score)
        name = name or "unknown"
        if name != self.name and not self.replying and not self.closed and self.ready_at:
            self.name = name
            await self.brain.send_text(f"[speaker: {name}]")

    async def learn(self, name: str) -> str:
        if not self.ears.voices:
            return "failed: voices cannot be told apart here"
        return await asyncio.to_thread(self.ears.voices.learn, name, bytes(self.mic))

    # --- his voice

    async def barge_in(self):
        """Somebody talks over him, or wants him to be quiet."""
        if not self.replying or self.closed:
            return
        self._hush()
        self.replying = False
        self._new_turn()
        await self.send("phase", value="listening")

    def _hush(self):
        if self.replying:
            self.ears.own_voice[self.host] = self._own_voice(), time.monotonic()
        if self.player and self.player is not asyncio.current_task():
            self.player.cancel()
        self.player, self.play_q = None, asyncio.Queue()

    async def _play(self, q: asyncio.Queue):
        try:
            await self._sound(q)
        except ConnectionClosed:
            pass

    async def _sound(self, q: asyncio.Queue):
        """No faster than it sounds. After the last piece comes what to do when it has been heard."""
        start, sent = 0.0, 0
        while True:
            piece = await q.get()
            if not isinstance(piece, bytes):
                if not q.empty() and not piece[2]:
                    continue  # he went on speaking meanwhile
                if start:
                    await asyncio.sleep(max(0.0, start + sent / 48000 - time.monotonic() - 0.15))
                return await self._turn_done(piece)
            for i in range(0, len(piece), CHUNK):
                start = start or time.monotonic()
                await asyncio.sleep(max(0.0, start + sent / 48000 - LEAD_S - time.monotonic()))
                await self.ws.send(piece[i:i + CHUNK])
                sent += len(piece[i:i + CHUNK])

    async def _turn_done(self, last: tuple):
        """[last]: whether he spoke, which tools he used, whether the talk ends here in any case."""
        spoke, used, over = last
        if self.closed:
            return
        if spoke:
            self.ears.own_voice[self.host] = self._own_voice(), time.monotonic()
        question = "?" in "".join(self.said[self.said_from:])
        self.said_from = len(self.said)
        was_open, self.replying, self.turn_open = self.turn_open and not spoke, False, False
        if over or spoke and used and not question and all(t in ONE_SHOT or t in getattr(self.brain, "own_tools", ()) for t in used):
            # followup:false while its microphone is open would kill the follow-up of the NEXT talk (firmware 1.4.2)
            await self.send("phase", value="idle", **({} if was_open else {"followup": False}))
            return self._finish()
        await self.send("phase", value="idle")
        if not spoke and self.answered:
            return self._finish()  # what he heard after his answer was not meant for him
        self.answered |= spoke

    # --- the talk

    async def _run(self):
        try:
            try:
                await self.brain.start()
            except Exception as e:
                if self.single or not self.ears.whisper:
                    raise
                log.warning("no Gemini, going on without it: %r", e)
                await self._close_brain()
                self._take(WithoutGemini(self.ears, self.hands))
            while self.waiting:
                chunk, self.waiting = bytes(self.waiting), bytearray()
                await self.brain.send_audio(chunk)
            self.ready_at = time.monotonic()
            async for ev in self.brain.events():
                if await self._event(*ev):
                    return
        except Exception as e:
            log.warning("the talk on the speaker failed: %r", e)
            await self.send("error", audible=True)
            self._finish()

    async def _event(self, what: str, value=None) -> bool:
        """True when nothing more will come."""
        if what == "audio":
            if not self.replying:
                self._hush()
                self.replying, self.reply_at = True, time.monotonic()
                await self.send("phase", value="replying")
                self.player = asyncio.create_task(self._play(self.play_q))
            self.play_q.put_nowait(value)
        elif what == "said":
            self.said.append(value)
        elif what == "heard":
            self.heard_at = time.monotonic()
            if self.single:
                self.hands.heard.append(value)
            if self.replying and not self.brain.in_model_turn:  # Gemini had finished, only the speaker had not
                await self.barge_in()
                self.turn_from -= 1
        elif what == "thinking":
            self.heard_at = time.monotonic()
            if not self.replying:
                await self.send("phase", value="thinking")
        elif what == "interrupted":
            await self.barge_in()
        elif what in ("done", "bye"):
            used, self.brain.tools_used = list(self.brain.tools_used), []
            last = self.replying, used, what == "bye"
            if self.replying:
                self.play_q.put_nowait(last)
            else:
                await self._turn_done(last)
            return what == "bye"
        elif what == "closed":
            if self.replying and not value:
                self.play_q.put_nowait((True, [], True))
            else:
                await self.send("error", audible=True)
                self._finish()
            return True
        return False

    async def _rescue(self, pcm: bytes):
        """Gemini heard nothing, but somebody spoke."""
        try:
            await self.send("phase", value="thinking")
            text, _ = await asyncio.to_thread(self.ears.transcribe, pcm)
            log.info("Gemini heard nothing, Whisper heard: %r", text)
            if text and not self.replying and not self.closed and len(self.hands.heard) == self.turn_from and not self.brain.pending:
                self.hands.heard.append(text)
                await self.brain.send_text(f"(You could not hear this; it was written down by another program and may have small mistakes:) {text}")
        except Exception as e:
            log.info("Whisper failed: %r", e)
        finally:
            self.rescuing, self.heard_at = False, time.monotonic()

    async def _watch(self):
        while not self.closed:
            await asyncio.sleep(0.5)
            now = time.monotonic()
            waiting = self.turn_open and not self.replying and self.ready_at
            silent = len(self.hands.heard) == self.turn_from
            # only right after the wake word: later it turned the television into questions
            if waiting and silent and self.ears.whisper and not self.single and not self.rescued and not self.answered and not self.brain.pending and (
                    self.last_loud and now - max(self.last_loud, self.ready_at) > QUIET_S or self.first_loud and now - max(self.first_loud, self.ready_at) > LOUD_S
                    ) and voices.speech_seconds(bytes(self.turn_mic), threshold=self._loud()) >= 0.8:
                self.rescued = self.rescuing = True
                self._spawn(self._rescue(bytes(self.turn_mic)))
            if self.rescuing or self.brain.pending:
                continue
            nobody = waiting and silent and now - max(self.turn_at, self.heard_at, self.last_loud, self.ready_at) > FOLLOW_UP_S
            stuck = waiting and now - max(self.turn_at, self.heard_at, self.ready_at) > REPLY_TIMEOUT_S and not self.single
            if nobody or stuck or now - self.began > MAX_TALK_S:
                await self.send("phase", value="idle", **({} if self.turn_open else {"followup": False}))
                self._finish()

    def _finish(self):
        if self.closed:
            return
        self.closed = True
        self._hush()
        self.on_end(0 if self.single else time.monotonic() - self.began)
        heard = " ".join(self.hands.heard)
        self.ears.talked(f"{datetime.datetime.now(self.hands.home.zone):%H:%M}", "" if self.name == "unknown" else self.name, heard, "".join(self.said))
        if self.ears.keep_audio and self.mic:
            self.ears.record(bytes(self.mic), heard)
        self.closing = asyncio.create_task(self._close_brain())
        for t in [*self.tasks, *self.aside]:
            if t is not asyncio.current_task():
                t.cancel()

    async def _close_brain(self):
        try:
            await self.brain.close()
        except Exception as e:
            log.info("closing Gemini: %r", e)

    async def close(self):
        self._finish()
        await self.closing


class Film:
    """Pauses the television while somebody talks with the speaker."""

    def __init__(self, home, player: str):
        self.home, self.player = home, player
        self.talking = self.paused = False
        self.stays = ""  # the person wants it paused; holds until the television is switched off or on
        self.lock, self.tasks = asyncio.Lock(), set()

    def _spawn(self, coro):
        if not self.player:
            return coro.close()
        self.tasks.add(task := asyncio.create_task(coro))
        task.add_done_callback(self.tasks.discard)

    def hush(self):
        self.talking = True
        self._spawn(self._do(self._pause))

    def go_on(self):
        self.talking = False
        self._spawn(self._do(self._play, FILM_WAIT_S))

    def wish(self, action: str) -> str:
        if action not in ("stay_paused", "play"):
            return "failed: stay_paused or play"
        self.stays = "yes" if action == "stay_paused" else ""
        self.paused = self.paused or action == "play"
        if self.stays:
            self._spawn(self._do(self._pause))  # it may have been started during this talk
        return "It stays paused." if self.stays else "It goes on as soon as this talk is over."

    async def _do(self, what, wait: float = 0):
        await asyncio.sleep(wait)
        async with self.lock:
            try:
                await what(await self.home.state(self.player))
            except Exception as e:  # the talk matters more
                log.warning("could not pause or start %s: %r", self.player, e)

    async def _pause(self, now: dict):
        if self.stays not in ("", "yes", now["last_changed"]):
            self.stays = ""
        # Some televisions only tell that they are on. shortcut: a film paused with the remote starts after the talk; needs a player that tells more
        if self.talking and not self.paused and (now["state"] == "playing" or now["state"] == "on" and now["attributes"].get("assumed_state")):
            await self.home.service("media_player", "media_pause", {"entity_id": self.player})
            self.paused = True

    async def _play(self, now: dict):
        if self.talking:
            return
        was, self.paused = self.paused, False
        if self.stays:
            self.stays = now["last_changed"]
        elif was and now["state"] in ("paused", "on"):
            await self.home.service("media_player", "media_play", {"entity_id": self.player})


def over_text(house, timer: str) -> str:
    """The name is in the text field input_text.<timer>_label where there is one, or else it is the timer's own."""
    name = house.all.get(f'input_text.{timer.split(".")[1]}_label', {}).get("state", "")
    name = " ".join((house.name(timer) if name in ("", "unknown", "unavailable") else name).split())
    for short, word in (("h", "hour"), ("min", "minute"), ("s", "second")):
        name = re.sub(rf"(?<=\d )({short})\b", word, name)
    return f"{name}{'' if name.lower().endswith('timer') else ' timer'} is done."


async def _tell(home, engine: str, player: str, text: str, seconds: float) -> bool:
    """Says it and waits until it was heard. True when somebody cut it short with the button."""
    async with asyncio.timeout(TELL_S):
        await home.service("tts", "speak", {"entity_id": engine, "media_player_entity_id": player, "message": text})
        began = 0.0
        for speaking in (True, False):
            while ((await home.state(player))["state"] == "playing") is not speaking:
                await asyncio.sleep(RING_LOOK_S / 5)
            began = began or time.monotonic()
        return time.monotonic() - began < seconds * 0.7


async def _ring(home, house, bell: str, text: str, busy):
    """Says which timer it is and rings, in turns, until the button or the wake word. It rings louder than he speaks:
    the ring of the speaker's software is a soft one."""
    device = house.entities.get(bell, {}).get("device_id")
    player = next((e for e in house.all if device and e.startswith("media_player.") and house.entities.get(e, {}).get("device_id") == device), "")
    volume = house.all[player]["attributes"].get("volume_level") if player else None
    engine = "" if busy() or not player else voice_of(house)  # he does not talk into a talk
    seconds, loud, end = 0.0, False, time.monotonic() + RING_S

    async def louder(yes: bool):
        nonlocal loud
        if volume is not None and volume < RING_VOLUME and loud is not yes:
            try:
                await home.service("media_player", "volume_set", {"entity_id": player, "volume_level": RING_VOLUME if yes else volume})
                loud = yes
            except Exception as e:
                log.warning("cannot change the volume for the ring: %r", e)

    async def turn() -> bool:
        """True when somebody heard it."""
        nonlocal engine, seconds
        if engine:
            try:
                seconds = seconds or len(await speech(home, text)) / 48000
                if await _tell(home, engine, player, text, seconds) or busy():
                    return True
            except Exception as e:
                log.warning("could not say which timer: %r", e)
                engine = ""  # then it only rings
        await louder(True)
        await home.service("switch", "turn_on", {"entity_id": bell})
        until = min(end, time.monotonic() + RING_TURN_S) if engine else end
        while time.monotonic() < until:
            await asyncio.sleep(RING_LOOK_S)
            if (await home.state(bell))["state"] != "on":
                return True
        await home.service("switch", "turn_off", {"entity_id": bell})
        await louder(False)
        return False
    try:
        while time.monotonic() < end:
            try:
                if await turn():
                    return
            except Exception as e:  # Home Assistant is away for a moment: a timer must not fall silent
                log.warning("the ring: %r", e)
            await asyncio.sleep(RING_LOOK_S / 2)
    finally:  # shortcut: stays loud when Hobkin is stopped in the middle of a ring; keep the old volume in a file if that happens
        await louder(False)


async def ring(home, prefixes: list[str], busy):
    """When one of these timers of Home Assistant is over, the speaker rings until its button is pressed."""
    tasks: set[asyncio.Task] = set()
    while prefixes:
        try:
            async for timer in home.finished_timers():
                if timer.startswith(tuple(prefixes)):
                    house = await home.look()
                    bells = [e for e in house.all if e.startswith("switch.") and e.endswith("_timer_ringing")]
                    for bell in bells:
                        tasks.add(task := asyncio.create_task(_ring(home, house, bell, over_text(house, timer), busy)))
                        task.add_done_callback(tasks.discard)
                    log.info("a timer is over, ringing %s", bells)
        except (OSError, TimeoutError, aiohttp.ClientError, ValueError, TypeError) as e:
            log.info("not hearing timers right now: %r", e)
        await asyncio.sleep(10)
