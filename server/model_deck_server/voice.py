"""Voice: saved voices, scripts and takes for the owner's text-to-speech models.

Voice samples, scripts and takes are the owner's own recordings and words, so they are kept like chats:
sealed in the state database, encrypted on disk, and never written to traces or logs.
"""
import asyncio
import base64
import binascii
import io
import os
import re
import secrets
import time
import wave
from pathlib import Path

import httpx
from fastapi.responses import JSONResponse, Response

from .store import Conflict
from .studio import StudioError
from .tasks import OwnedTask

ID = r"[a-f0-9]{24}"
SAMPLE_SECONDS = (3, 60)  # Drama 3 refuses a reference longer than 60 s.
MAX_SAMPLE_BYTES = 6 * 1024 * 1024
MAX_LINE_CHARS = 2000
MAX_LINES = 400
LINE_GAP_SECONDS = 0.4
WORD_TAGS = ("whisper", "emphasis", "soft", "fast", "slow", "stress", "forceful")
MARKUP = re.compile(r"\[[^\]]*\]|</?[a-z]+>")
PASSAGE = ("I build computers, test the gear I can get my hands on, and film what happens. Some days that means a quiet "
           "afternoon tuning fans until a machine stops whispering at me. Other days it is a rack of hardware, a deadline, "
           "and one sudden question: will this thing actually boot? Either way, I want you to hear exactly what I heard, "
           "why it surprised me, and whether it is worth your money.")
AUDIO_HEADERS = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}


def new_id():
    return secrets.token_hex(12)


def text_field(value, message, limit):
    if not isinstance(value, str) or not value.strip():
        raise Conflict(message)
    value = value.strip()
    if len(value) > limit:
        raise Conflict(f"Keep this under {limit} characters.")
    return value


def spoken(text):
    """The words a take says, without its directions and word tags."""
    return " ".join(MARKUP.sub(" ", text).split())


def prompt(line):
    direction = line.get("direction", "").strip().strip("[]").strip()
    return f"[{direction}] {line['text']}" if direction else line["text"]


def wav_facts(audio):
    """Seconds, sample rate, channels and sample width of a 16-bit PCM WAV, or None when it is not one."""
    try:
        with wave.open(io.BytesIO(audio)) as reader:
            frames, rate, channels, width = reader.getnframes(), reader.getframerate(), reader.getnchannels(), reader.getsampwidth()
    except (wave.Error, EOFError):
        return None
    if width != 2 or rate < 8000 or not frames:
        return None
    return frames / rate, rate, channels, width


def decode_sample(value):
    if not isinstance(value, str) or not value:
        raise Conflict("Record or choose a voice sample.")
    value = value.split(",", 1)[1] if value.startswith("data:") else value
    if len(value) > MAX_SAMPLE_BYTES * 4 // 3 + 4:
        raise Conflict("This sample is too large. Keep it under a minute of mono audio.")
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise Conflict("The sample could not be read. Record it again or choose another file.") from None


def split_lines(text):
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        raise Conflict("Write at least one line of script.")
    if len(lines) > MAX_LINES:
        raise Conflict(f"A script holds up to {MAX_LINES} lines. Split it into more scripts.")
    for number, line in enumerate(lines, 1):
        if len(line) > MAX_LINE_CHARS:
            raise Conflict(f"Line {number} is longer than {MAX_LINE_CHARS} characters. Break it into shorter lines.")
        if not spoken(line):
            raise Conflict(f"Line {number} has directions or tags but no words to say.")
    return lines


def chosen_take(line):
    ready = [take for take in line["takes"] if take["state"] == "ready"]
    picked = next((take for take in ready if take["id"] == line.get("picked")), None)
    return picked or (ready[-1] if ready else None)


def joined_wav(parts):
    facts = [wav_facts(part) for part in parts]
    if any(fact is None for fact in facts) or len({fact[1:] for fact in facts}) != 1:
        raise StudioError("These takes have different audio formats, so they cannot be joined. Render the odd ones again.", 409, "format_mismatch")
    _, rate, channels, width = facts[0]
    gap = b"\0" * (round(rate * LINE_GAP_SECONDS) * channels * width)
    out = io.BytesIO()
    with wave.open(out, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(width)
        writer.setframerate(rate)
        for index, part in enumerate(parts):
            with wave.open(io.BytesIO(part)) as reader:
                writer.writeframes((gap if index else b"") + reader.readframes(reader.getnframes()))
    return out.getvalue()


def upstream_message(reply):
    try:
        message = reply.json()["error"]["message"]
    except (ValueError, KeyError, TypeError):
        message = ""
    if reply.status_code < 500 and isinstance(message, str) and message:
        message = message.split("request: ", 1)[-1].strip()[:300]
        return f"The voice model refused this take: {message}"
    return "The voice model failed on this take. Render it again; if it keeps failing, check the model’s log on its machine."


class Voice:
    def __init__(self, deck):
        self.deck, self.s = deck, deck.s
        self.root = Path(deck.db_path).parent / "voice"
        self.tasks = {}
        for row in self.deck.db.all("voice_scripts", 100000):
            script = self.s.unseal(row["sealed"])
            stale = [take for line in script["lines"] for take in line["takes"] if take["state"] == "rendering"]
            for take in stale:
                take.update(state="failed", error="The server restarted while this take rendered. Render it again.")
            if stale:
                self.save_script(script, touch=False)

    def path(self, kind, ident):
        return self.root / kind / f"{ident}.wav.enc"

    def write(self, kind, ident, audio):
        folder = self.root / kind
        self.root.mkdir(mode=0o700, exist_ok=True)
        folder.mkdir(mode=0o700, exist_ok=True)
        temp = folder / f".{ident}.{secrets.token_hex(4)}.tmp"
        temp.write_bytes(self.s.cipher().encrypt(audio))
        os.replace(temp, self.path(kind, ident))

    def read(self, kind, ident):
        try:
            return self.s.cipher().decrypt(self.path(kind, ident).read_bytes())
        except FileNotFoundError:
            raise StudioError("This recording is no longer available. Refresh Voice.", 404, "not_found") from None

    def remove(self, kind, ident):
        self.path(kind, ident).unlink(missing_ok=True)

    def voice(self, ident):
        row = self.deck.db.get("voices", ident)
        if not row:
            raise StudioError("This voice was deleted. Choose another voice.", 404, "not_found")
        return {"id": ident, **self.s.unseal(row["sealed"])}

    def voices(self):
        return sorted(({"id": row["id"], **self.s.unseal(row["sealed"])} for row in self.deck.db.all("voices", 1000)),
                      key=lambda voice: voice["createdAt"])

    def create_voice(self, data):
        name = text_field(data.get("name"), "Name the voice.", 60)
        transcript = text_field(data.get("transcript"), "Type exactly what the sample says, so the model can match words to sounds.", 2000)
        if data.get("consent") is not True:
            raise Conflict("Confirm that this is your voice, or that its speaker agreed to have it cloned.")
        audio = decode_sample(data.get("audio"))
        facts = wav_facts(audio)
        if facts is None:
            raise Conflict("Send the sample as a 16-bit PCM WAV file.")
        low, high = SAMPLE_SECONDS
        if not low <= facts[0] <= high:
            raise Conflict(f"This sample is {facts[0]:.1f} s long. Use one between {low} and {high} seconds; 10 to 30 seconds works best.")
        ident = new_id()
        self.write("samples", ident, audio)
        voice = {"name": name, "transcript": transcript, "consent": True, "seconds": round(facts[0], 2), "createdAt": time.time()}
        self.deck.db.put("voices", ident, {"id": ident, "sealed": self.s.seal(voice)})
        return {"id": ident, **voice}

    def update_voice(self, ident, data):
        voice = self.voice(ident)
        if "name" in data:
            voice["name"] = text_field(data["name"], "Name the voice.", 60)
        if "transcript" in data:
            voice["transcript"] = text_field(data["transcript"], "Type exactly what the sample says.", 2000)
        self.deck.db.put("voices", ident, {"id": ident, "sealed": self.s.seal({k: v for k, v in voice.items() if k != "id"})})
        return voice

    def delete_voice(self, ident):
        self.voice(ident)
        self.deck.db.delete("voices", ident)
        self.remove("samples", ident)
        return {"deleted": ident}

    def script(self, ident):
        row = self.deck.db.get("voice_scripts", ident)
        if not row:
            raise StudioError("This script was deleted. Refresh Voice.", 404, "not_found")
        return self.s.unseal(row["sealed"])

    def save_script(self, script, touch=True):
        if touch:
            script["updatedAt"] = time.time()
        self.deck.db.put("voice_scripts", script["id"], {"id": script["id"], "sealed": self.s.seal(script)})
        return script

    def summaries(self):
        scripts = (self.s.unseal(row["sealed"]) for row in self.deck.db.all("voice_scripts", 1000))
        return [{"id": s["id"], "title": s["title"], "voice": s["voice"], "lines": len(s["lines"]), "updatedAt": s["updatedAt"]} for s in scripts]

    def chosen_voice(self, value):
        if value in (None, ""):
            return None
        if not isinstance(value, str) or not re.fullmatch(ID, value):
            raise Conflict("Choose a saved voice.")
        self.voice(value)
        return value

    def create_script(self, data):
        now = time.time()
        script = {"id": new_id(), "title": text_field(data.get("title"), "Name the script.", 120), "voice": self.chosen_voice(data.get("voice")),
                  "lines": [{"id": new_id(), "text": line, "direction": "", "picked": None, "takes": []}
                            for line in split_lines(text_field(data.get("text"), "Write at least one line of script.", MAX_LINES * MAX_LINE_CHARS))],
                  "createdAt": now, "updatedAt": now}
        return self.save_script(script)

    def update_script(self, ident, data):
        script = self.script(ident)
        if "title" in data:
            script["title"] = text_field(data["title"], "Name the script.", 120)
        if "voice" in data:
            script["voice"] = self.chosen_voice(data["voice"])
        if "text" in data:
            # A line whose words did not change keeps its direction and takes.
            unused = list(script["lines"])
            lines = []
            for text in split_lines(text_field(data["text"], "Write at least one line of script.", MAX_LINES * MAX_LINE_CHARS)):
                kept = next((line for line in unused if line["text"] == text), None)
                if kept:
                    unused.remove(kept)
                lines.append(kept or {"id": new_id(), "text": text, "direction": "", "picked": None, "takes": []})
            script["lines"] = lines
            for line in unused:
                for take in line["takes"]:
                    self.remove("takes", take["id"])
        return self.save_script(script)

    def delete_script(self, ident):
        script = self.script(ident)
        self.deck.db.delete("voice_scripts", ident)
        for line in script["lines"]:
            for take in line["takes"]:
                self.remove("takes", take["id"])
        return {"deleted": ident}

    def line(self, script, ident):
        line = next((line for line in script["lines"] if line["id"] == ident), None)
        if line is None:
            raise StudioError("This line is no longer in the script. Refresh Voice.", 404, "not_found")
        return line

    def update_line(self, script_id, line_id, data):
        script = self.script(script_id)
        line = self.line(script, line_id)
        if "text" in data:
            line["text"] = split_lines(text_field(data["text"], "Write the line’s words.", MAX_LINE_CHARS))[0]
        if "direction" in data:
            if not isinstance(data["direction"], str) or len(data["direction"]) > 400:
                raise Conflict("Keep the direction under 400 characters.")
            line["direction"] = data["direction"].strip()
        if "picked" in data:
            if data["picked"] is not None and not any(take["id"] == data["picked"] and take["state"] == "ready" for take in line["takes"]):
                raise Conflict("Choose a finished take from this line.")
            line["picked"] = data["picked"]
        return self.save_script(script)

    def delete_take(self, script_id, line_id, take_id):
        script = self.script(script_id)
        line = self.line(script, line_id)
        if not any(take["id"] == take_id for take in line["takes"]):
            raise StudioError("This take was already deleted. Refresh Voice.", 404, "not_found")
        if take_id in self.tasks:
            raise Conflict("This take is still rendering. Wait for it to finish, then delete it.")
        line["takes"] = [take for take in line["takes"] if take["id"] != take_id]
        if line.get("picked") == take_id:
            line["picked"] = None
        self.remove("takes", take_id)
        return self.save_script(script)

    async def speech_model(self, model):
        if not isinstance(model, str) or not model:
            raise Conflict("Load a voice model in Library, then render the take.")
        await self.s.require_model(model)
        if not self.deck.capabilities(model).get("speech"):
            raise Conflict("This model does not speak. Choose a voice model.")
        return model

    def references(self, script, keep):
        references = []
        if script["voice"]:
            voice = self.voice(script["voice"])
            references.append({"data": base64.b64encode(self.read("samples", voice["id"])).decode(), "media_type": "audio/wav", "text": voice["transcript"]})
        if keep:
            take = next((t for line in script["lines"] for t in line["takes"] if t["id"] == keep and t["state"] == "ready"), None)
            if take is None:
                raise Conflict("The take to keep the delivery of is gone. Choose another take.")
            # An earlier take as a second reference steers the new one toward its delivery.
            references.append({"data": base64.b64encode(self.read("takes", take["id"])).decode(), "media_type": "audio/wav", "text": spoken(take["text"])})
        return references

    async def render(self, script_id, line_id, data):
        model = await self.speech_model(data.get("model"))
        script = self.script(script_id)
        line = self.line(script, line_id)
        keep = data.get("keep")
        if keep is not None and (not isinstance(keep, str) or not re.fullmatch(ID, keep)):
            raise Conflict("Choose a take to keep the delivery of.")
        text = prompt(line)
        payload = {"model": model, "input": text, "response_format": "wav"}
        references = self.references(script, keep)
        if references:
            payload["references"] = references
        # The browser call answers at once: a load or control operation holding the machine is reported instead of waited for.
        ident, deadline = await self.s.enter_request(model, wait=False, source="ownlight", meta={"voice": True})
        task = None
        try:
            if self.deck.resident_models:
                await self.deck.prepare_resident(model, ident, data.get("unloadChoice"))
            take = {"id": new_id(), "state": "rendering", "model": model, "text": line["text"], "direction": line.get("direction", ""),
                    "keep": keep, "seconds": None, "error": None, "createdAt": time.time()}
            line["takes"].append(take)
            self.save_script(script)
            task = OwnedTask(self.run_take(script_id, line_id, take["id"], ident, deadline, payload))
            self.tasks[take["id"]] = task
            self.s.RT.requests[ident]["task"] = task
            return script
        except BaseException:
            if task is None:
                await self.s.finish_request(ident)
            raise

    async def run_take(self, script_id, line_id, take_id, ident, deadline, payload):
        completed, error, seconds = False, None, None
        cold = self.s.RT.requests.get(ident, {}).get("cold")
        try:
            async with asyncio.timeout(max(1, deadline - time.time())):
                if self.deck.resident_models:
                    await self.deck.ensure_resident(payload["model"], deadline, ident)
                elif cold:
                    self.s.begin_load(payload["model"])
                reply = await self.s.RT.http.post(self.s.swap_base(payload["model"]) + "/v1/audio/speech", json=payload,
                                                  timeout=httpx.Timeout(self.s.LOAD_TIMEOUT + 900, connect=10))
                if cold and not self.deck.resident_models:
                    self.s.end_load(payload["model"])
            facts = wav_facts(reply.content) if reply.status_code == 200 else None
            if reply.status_code != 200:
                error = upstream_message(reply)
            elif facts is None:
                error = "The voice model answered without usable audio. Render the take again."
            else:
                self.write("takes", take_id, reply.content)
                seconds, completed = round(facts[0], 2), True
        except Conflict as exc:
            error = str(exc)
        except TimeoutError:
            error = "This take ran past the request time limit. Shorten the line or render it again."
        except httpx.HTTPError:
            error = "The voice model did not answer. Check that it is loaded in Library, then render the take again."
        finally:
            self.tasks.pop(take_id, None)
            self.finish_take(script_id, line_id, take_id, completed, seconds, error)
            await self.s.finish_request(ident, completed)

    def finish_take(self, script_id, line_id, take_id, completed, seconds, error):
        row = self.deck.db.get("voice_scripts", script_id)
        script = self.s.unseal(row["sealed"]) if row else None
        line = next((line for line in script["lines"] if line["id"] == line_id), None) if script else None
        take = next((take for take in line["takes"] if take["id"] == take_id), None) if line else None
        if take is None:
            # The line or script was removed while the take rendered.
            self.remove("takes", take_id)
            return
        take.update(state="ready" if completed else "failed", seconds=seconds, error=None if completed else error or "This take failed. Render it again.")
        self.save_script(script)

    def export(self, ident):
        script = self.script(ident)
        parts = []
        for number, line in enumerate(script["lines"], 1):
            take = chosen_take(line)
            if take is None:
                raise StudioError(f"Line {number} has no finished take. Render it, or remove the line from the script, then export again.", 409, "take_missing")
            parts.append(self.read("takes", take["id"]))
        return Response(joined_wav(parts), media_type="audio/wav", headers=AUDIO_HEADERS)

    def index(self):
        return {"voices": self.voices(), "scripts": self.summaries(), "passage": PASSAGE, "wordTags": list(WORD_TAGS),
                "sampleSeconds": list(SAMPLE_SECONDS)}

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def route(self, request, method, path, data):
        try:
            if method == "GET" and path == "voice":
                answer = self.index()
            elif method == "POST" and path == "voice/voices":
                answer = self.create_voice(data)
            elif method == "PUT" and (match := re.fullmatch(rf"voice/voices/({ID})", path)):
                answer = self.update_voice(match[1], data)
            elif method == "DELETE" and (match := re.fullmatch(rf"voice/voices/({ID})", path)):
                answer = self.delete_voice(match[1])
            elif method == "GET" and (match := re.fullmatch(rf"voice/voices/({ID})/sample", path)):
                return Response(self.read("samples", match[1]), media_type="audio/wav", headers=AUDIO_HEADERS)
            elif method == "POST" and path == "voice/scripts":
                answer = self.create_script(data)
            elif method == "GET" and (match := re.fullmatch(rf"voice/scripts/({ID})", path)):
                answer = self.script(match[1])
            elif method == "PUT" and (match := re.fullmatch(rf"voice/scripts/({ID})", path)):
                answer = self.update_script(match[1], data)
            elif method == "DELETE" and (match := re.fullmatch(rf"voice/scripts/({ID})", path)):
                answer = self.delete_script(match[1])
            elif method == "PUT" and (match := re.fullmatch(rf"voice/scripts/({ID})/lines/({ID})", path)):
                answer = self.update_line(match[1], match[2], data)
            elif method == "POST" and (match := re.fullmatch(rf"voice/scripts/({ID})/lines/({ID})/takes", path)):
                answer = await self.render(match[1], match[2], data)
            elif method == "DELETE" and (match := re.fullmatch(rf"voice/scripts/({ID})/lines/({ID})/takes/({ID})", path)):
                answer = self.delete_take(match[1], match[2], match[3])
            elif method == "GET" and (match := re.fullmatch(rf"voice/takes/({ID})", path)):
                return Response(self.read("takes", match[1]), media_type="audio/wav", headers=AUDIO_HEADERS)
            elif method == "GET" and (match := re.fullmatch(rf"voice/scripts/({ID})/export", path)):
                return self.export(match[1])
            else:
                raise StudioError("Voice operation not found.", 404, "not_found")
            return JSONResponse(answer, headers={"Cache-Control": "no-store"})
        except StudioError as exc:
            return exc.response()

    async def gateway(self, request):
        """POST /v1/audio/speech on the LAN gateway: admitted on the model's lane like a chat, answered with its audio."""
        data = await self.s.body(request)
        if not isinstance(data, dict):
            raise Conflict("Send a JSON object.")
        if data.get("stream"):
            raise Conflict("Streamed speech is not available through Model Deck yet. Send stream false.")
        model = await self.speech_model(data.get("model"))
        ident, deadline = await self.s.enter_request(model, source="api")
        cold = self.s.RT.requests[ident].get("cold") and not self.deck.resident_models
        completed = False
        try:
            async with asyncio.timeout(max(1, deadline - time.time())):
                if self.deck.resident_models:
                    await self.deck.ensure_resident(model, deadline, ident)
                elif cold:
                    self.s.begin_load(model)
                reply = await self.s.RT.http.post(self.s.swap_base(model) + "/v1/audio/speech", json=data,
                                                  timeout=httpx.Timeout(self.s.LOAD_TIMEOUT + 900, connect=10))
                if cold:
                    self.s.end_load(model)
            completed = reply.status_code == 200
            kind = reply.headers.get("content-type", "application/json").split(";")[0]
            return Response(reply.content, status_code=reply.status_code, media_type=kind if completed else "application/json")
        finally:
            await self.s.finish_request(ident, completed)
