"""What Hobkin can do for one phone. The AI, the buttons on the screen and a phone without AI all go through here."""
import asyncio
import datetime
import logging
import re
import time
import uuid

import plans
import undo
from gate import DOORS, as_list, calls, judge, members, opens
from house import DEAD, House, domain, one

BUTTON_S = 30        # to press the button before a door
UNDO_S = 300         # the last change can be put back this long
SETTLE_S = 2         # until devices show what they were told
JUST_S = 15           # a new game cannot begin while he still tells the end of the last one
GAME_S = 600         # his eyes stay covered at most this long
LATE_S = 600         # an order this late is no longer done: nobody expects it any more
TWICE_S = 7200       # a second good-night round so soon gives the first answer again
YES_S = 60           # a spoken yes counts this long after the question
HEARD_S = 2.5        # what was said is written down a moment later
YES = re.compile(r"(yes|yeah|yep|yup|sure|ok|okay|please do|go ahead|do it|absolutely|of course|ja|jawohl|klar|da|seveda|lahko|jā|jaa|protams|labi|oui|d'accord|sì|sí|certo|claro|sim|tak|jasne)\b", re.I)
NO = re.compile(r"\b(no|nope|not|never|don't|stop|wait|cancel|what|nein|nicht|nie|ne|ni|nehaj|nikoli|kaj|počakaj|nē|nevajag|nekad|ko|non|jamais|nee|niet|nooit|mai|nunca|não|nigdy)\b", re.I)
YES_WORDS = 6        # a yes is short; a long sentence is about something else
EXCEPT = re.compile(r"\b(except|apart from|but not|außer|ausser|razen|sauf|behalve|tranne|excepto|exceto|oprócz)\b", re.I)
FELT = ("light", "switch", "fan", "cover", "media_player", "climate", "binary_sensor", "input_boolean")  # locks stay out of the game
NEVER_TOLD = ("person", "device_tracker", "calendar", "camera")
log = logging.getLogger("hobkin")


def clock(text: str) -> datetime.time | None:
    m = re.fullmatch(r"\s*(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm)?\s*", str(text).lower())
    if not m:
        return None
    hour = int(m[1]) % 12 + (12 if m[3] == "pm" else 0) if m[3] else int(m[1])
    return datetime.time(hour, int(m[2] or 0)) if hour < 24 and int(m[2] or 0) < 60 else None


def number(text) -> float:
    try:
        return float(str(text).replace(",", ".") or 0)
    except ValueError:
        return 0


class Hands:
    """One connected phone. [push] sends it a message; [can] is what its screen offers."""

    def __init__(self, home, store, phone: str, push, speaker: bool = False):
        self.home, self.store, self.phone, self.push, self.speaker = home, store, phone, push, speaker
        self.heard: list[str] = []  # the person's own words in this talk
        self.question: dict | None = None  # what a spoken yes is wanted for
        self.can: list[str] = []
        self.asked: dict[str, asyncio.Future] = {}  # buttons and clocks waiting for the phone
        self.wish, self.wish_at = home.wishes.get(phone, (undo.Wish(), 0.0))
        self.new_talk = True
        self.told_at = float("-inf")
        self.tasks: set[asyncio.Task] = set()

    # --- orders

    async def order(self, text: str, language: str, sure: bool = False) -> str:
        """One plain sentence for Home Assistant, after a press on the button where it could let somebody in."""
        text = " ".join(text.split())
        if EXCEPT.search(text):
            return "NOT DONE: Home Assistant misunderstands exceptions. Send one order for each thing instead."
        text, dry, house = await self._understood(text, language)
        if dry is not None and not dry.get("match"):
            log.info("not understood: %r", text[:120])
            return "failed: not understood, nothing was done. One thing at a time, with a name from the list."
        if not sure and (why := await self.refused(await judge(house, dry, text, self.inside(house)))):
            return why
        before = undo.look(house)
        said, touched = await self.home.command(text, language)
        if touched:
            self._remember(before, [e for e in touched if domain(e) not in ("scene", "script")] or touched)
        return said

    async def _understood(self, text: str, language: str) -> tuple[str, dict | None, House]:
        """Home Assistant does not know everything by the name it shows. Then the same order is tried with the thing's other names."""
        dry, house = await self._dry(text, language)
        if dry is None or dry.get("match"):
            return text, dry, house

        def shown(e):
            return {house.name(e), str(house.all[e]["attributes"].get("friendly_name") or "")} - {""}
        there = {e: max(found, key=len) for e in house.shared if (found := [n for n in shown(e) if re.search(rf"(?<!\w){re.escape(n)}(?!\w)", text, re.I)])}
        longest = max(map(len, there.values()), default=0)
        there = {e: n for e, n in there.items() if len(n) == longest}
        if not there:
            return text, dry, house
        try:
            entries = (await self.home.asks({"type": "config/entity_registry/get_entries", "entity_ids": list(there)}))[0] or {}
            tries = [(e, re.sub(rf"(?<!\w){re.escape(n)}(?!\w)", lambda _, o=other: o, text, flags=re.I)) for e, n in there.items()
                     for other in [house.name(e), *((entries.get(e) or {}).get("aliases") or ())] if other and other.lower() != n.lower()][:20]
            if tries:
                r = await self.home.asks({"type": "conversation/agent/homeassistant/debug", "sentences": [t for _, t in tries], "language": language})
                for (e, other), found in zip(tries, r[0]["results"]):
                    if found and found.get("match") and list(found.get("targets") or {}) == [e]:  # that thing and nothing else
                        return other, found, house
        except Exception as e:
            log.warning("could not try other names: %r", e)
        return text, dry, house

    async def _dry(self, text: str, language: str) -> tuple[dict | None, House]:
        house = await self.home.look()
        try:
            r = await self.home.asks({"type": "conversation/agent/homeassistant/debug", "sentences": [text], "language": language})
            return (r[0]["results"][0] or {"match": False}), house
        except Exception as e:
            log.warning("Home Assistant could not say what an order would do: %r", e)
            return None, house

    def inside(self, house: House):
        async def reads(e: str, seen=()) -> list[tuple[str, list[str]]] | None:
            if domain(e) == "scene":
                return [("", as_list(house.all.get(e, {}).get("attributes", {}).get("entity_id")))] if e in house.all else None
            found = (await self.home.asks({"type": "script/config", "entity_id": e}))[0]
            steps = calls(((found or {}).get("config") or {}).get("sequence"))
            if not steps or e in seen:
                return None
            out = []
            for act, target in steps:
                d = domain(act)
                if act == "automation.trigger":
                    return None
                if d in ("notify", "persistent_notification", "timer", "logbook", "counter", "input_number", "input_text", "input_select", "input_datetime"):
                    continue
                ids = await self.targets(target)
                if d in ("script", "scene") or any(domain(i) in ("script", "scene") for i in ids):
                    for inner in ids if act in ("script.turn_on", "scene.turn_on", "homeassistant.turn_on") else [act]:
                        deeper = await reads(inner, (*seen, e))
                        if deeper is None:
                            return None
                        out += deeper
                elif not ids or "all" in ids:
                    return None  # a command of the owner's own, or everything at once
                else:
                    out.append((act, ids))
            return out
        return reads

    async def targets(self, target: dict) -> list[str]:
        ids = list(target.get("entity_id", []))
        wide = {k: v for k, v in target.items() if k != "entity_id"}
        if wide:
            found = (await self.home.asks({"type": "extract_from_target", "target": wide, "primary_entities_only": False}))[0]
            ids += (found or {}).get("referenced_entities", [])
        return ids

    async def refused(self, need: dict | None, what: str = "") -> str:
        """Empty when it may be done: no button needed, or pressed. [what] tells two orders for the same thing apart."""
        if not need:
            return ""
        if self.speaker:
            return await self._spoken(need, what or f'{need["verb"]} {need["name"]}')
        if "confirm" not in self.can:
            return "NOT DONE: this needs a button the app on this phone does not have yet. It must be updated."
        pressed = await self._ask("confirm", BUTTON_S, verb=need["verb"], name=need["name"], seconds=BUTTON_S)
        return "" if pressed else "NOT DONE: the button on the screen was not pressed in time."

    async def _spoken(self, need: dict, what: str) -> str:
        """A speaker has no button. Doors stay shut; what only the owner's label asks for needs a yes that was really heard."""
        if not need.get("soft"):
            return "NOT DONE: for safety this works only in the Hobkin app on a phone, with a press on a button. Say so."
        asked, self.question = self.question, None
        if asked and asked["what"] == what and asked["heard"] is not None and time.monotonic() - asked["at"] < YES_S:
            for _ in range(int(HEARD_S * 10)):
                if words := "".join(self.heard[asked["heard"]:]).replace("’", "'").strip(" .,!…"):
                    break
                await asyncio.sleep(0.1)
            if YES.match(words) and not NO.search(words) and "?" not in words and len(words.split()) <= YES_WORDS:
                return ""
        self.question = {"what": what, "at": time.monotonic(), "said": False, "heard": None}
        return f'NOT DONE YET. Ask now in one short question whether you really should: {need["name"]}. Only after a clear yes make exactly the same call again.'

    def speaks(self):
        if self.question:
            self.question["said"] = True

    def turn_over(self):
        """He has asked aloud and finished: only what is heard from now on can be the answer."""
        if self.question and self.question["said"] and self.question["heard"] is None:
            self.question["heard"] = len(self.heard)

    async def _ask(self, type_: str, wait: float, **fields):
        """Sends something the phone must answer; None when it does not."""
        id_ = uuid.uuid4().hex[:12]
        answer = self.asked[id_] = asyncio.get_running_loop().create_future()
        await self.push(type_, id=id_, **fields)
        try:
            return await asyncio.wait_for(answer, wait)
        except TimeoutError:
            return None
        finally:
            del self.asked[id_]
            if type_ == "confirm":
                await asyncio.shield(self.push("confirm_gone", id=id_))

    def answered(self, id_: str, value=True):
        if (f := self.asked.get(id_)) and not f.done():
            f.set_result(value)

    # --- take it back

    def begin(self):
        """A new talk. What the last one changed can still be put back until this one changes something."""
        self.new_talk = True

    def _remember(self, before: dict, touched: list[str]):
        if self.new_talk or time.monotonic() - self.wish_at > UNDO_S:
            self.wish, self.new_talk = undo.Wish(), False
        self.wish.did(before, touched)
        self.wish_at = time.monotonic()
        self.home.wishes[self.phone] = self.wish, self.wish_at
        self._spawn(self._settle(self.wish))
        if self.wish.before:
            self._spawn(self.push("can_undo", seconds=UNDO_S))

    async def _settle(self, wish):
        await asyncio.sleep(SETTLE_S)
        if wish is self.wish:
            wish.settled(undo.look(await self.home.look()))

    async def take_back(self) -> dict:
        """Puts back what this phone changed last. Opening something this way needs the button too."""
        wish, self.wish = self.wish, undo.Wish()
        self.home.wishes.pop(self.phone, None)
        if time.monotonic() - self.wish_at > UNDO_S:
            wish = undo.Wish()
        house = await self.home.look()
        put, left = wish.back(undo.look(house))
        opening = [e for e, was in put.items() if any(opens(house, x, undo.action(e, was["state"])) for x in members(house, [e]))]
        if opening:
            verb = "unlock" if all(domain(e) == "lock" for e in opening) else "open"
            if await self.refused({"verb": verb, "name": ", ".join(house.name(e) for e in opening)}):
                put, left = {e: v for e, v in put.items() if e not in opening}, left + opening
        moving = [e for e in put if domain(e) == "cover" and house.all[e]["state"] in undo.MOVING]
        if moving:  # told to go where it still is, a moving blind may simply go on
            await self.home.service("cover", "stop_cover", {"entity_id": moving})
            await asyncio.sleep(1)
        if put:
            await self.home.service("scene", "apply", {"entities": put})
        result = {"back": len(put), "left": [house.name(e) for e in left], "cannot": [house.name(e) for e in wish.cannot]}
        await self.push("undone", **result)
        return result

    # --- later

    async def later(self, text: str, language: str, minutes: float, at: str, label: str) -> str:
        now = datetime.datetime.now(self.home.zone)
        if at:
            t = clock(at)
            if not t:
                return "failed: give the time as HH:MM"
            due = datetime.datetime.combine(now.date(), t, now.tzinfo)
            due += datetime.timedelta(due <= now)
        elif minutes > 0:
            due = now + datetime.timedelta(minutes=minutes)
        else:
            return "failed: say when"
        if due - now > datetime.timedelta(hours=24):
            return "failed: at most a day ahead"
        if EXCEPT.search(text):
            return "NOT DONE: one order for each thing, no exceptions."
        text, dry, house = await self._understood(text, language)
        if dry is not None and not dry.get("match"):
            return "failed: not understood, nothing is planned."
        need = await judge(house, dry, text, self.inside(house))
        if why := await self.refused(need and {**need, "verb": "do", "name": f"{due:%H:%M}: {text}"}, f"later {text} {minutes} {at}"):
            return why
        self.store.add_later({"need": need, "id": uuid.uuid4().hex[:12], "phone": self.phone, "text": one(label or text), "command": text,
                              "language": language, "at": round(due.timestamp()), "state": "waiting"})
        await self.tell_later()
        return f"planned for {due:%H:%M}."

    async def do_later(self, x: dict) -> bool:
        """Only if it would still do what was agreed to: a script may have been changed since."""
        dry, house = await self._dry(x["command"], x["language"])
        def asked(need):  # orders from before version 1.2 have no "soft"
            return need and (need["verb"], need["name"])
        if asked(await judge(house, dry, x["command"], self.inside(house))) != asked(x.get("need")):
            return False
        return not (await self.home.command(x["command"], x["language"]))[0].startswith("failed")

    async def tell_later(self):
        items = self.store.later(self.phone)
        await self.push("later", items=[{k: x[k] for k in ("id", "text", "at", "state")} for x in items])
        self.store.drop_told(self.phone)

    async def cancel_later(self, about: str) -> str:
        waiting = [x for x in self.store.later(self.phone) if x["state"] == "waiting"]
        hit = [x for x in waiting if about.strip() and about.strip().lower() in f'{x["text"]} {x["command"]}'.lower()] or (waiting if len(waiting) == 1 or not about.strip() else [])
        for x in hit:
            self.store.drop_later(x["id"])
        await self.tell_later()
        return f'cancelled: {", ".join(x["text"] for x in hit)}' if hit else "nothing like that is planned; planned: " + (", ".join(x["text"] for x in waiting) or "nothing")

    # --- the phone's clock, the weather, lists

    async def set_clock(self, **fields) -> str:
        if "clock" not in self.can:
            return "failed: this phone's app cannot set timers or alarms"
        return "set in the phone's clock; it rings on this phone" if await self._ask("clock", 6, **fields) else "failed: the phone's clock did not take it"

    async def forecast(self) -> str:
        house = await self.home.look()
        e = next((e for e in house.shared if domain(e) == "weather" and house.all[e]["state"] not in DEAD), None)
        if not e:
            return "no weather is shared with you"
        for kind in ("daily", "twice_daily", "hourly"):
            try:
                r = await self.home.service("weather", "get_forecasts", {"entity_id": e, "type": kind}, answer=True)
            except Exception:
                continue  # not every weather service has every kind
            lines, unit = [], house.all[e]["attributes"].get("temperature_unit", "")
            for f in ((r.get(e) or {}).get("forecast") or [])[:24 if kind == "hourly" else 7]:
                t = datetime.datetime.fromisoformat(f["datetime"]).astimezone(self.home.zone)
                days = (t.date() - datetime.datetime.now(self.home.zone).date()).days
                day = {0: "today", 1: "tomorrow"}.get(days, f"{t:%A}") + (f" {t:%H:%M}" if kind != "daily" else "")
                low = f', lowest {f["templow"]}' if f.get("templow") is not None else ""
                rain = f', rain {f["precipitation"]}' if f.get("precipitation") is not None else ""
                chance = f' ({f["precipitation_probability"]}% likely)' if f.get("precipitation_probability") is not None else ""
                lines.append(f'{day}: {f.get("condition")}, {f.get("temperature")} {unit}{low}{rain}{chance}')
            if lines:
                return "\n".join(lines)
        return "the weather service gives no forecast"

    async def read_list(self, name: str) -> str:
        house = await self.home.look()
        lists = [e for e in house.shared if domain(e) == "todo"]
        lists = [e for e in lists if name.strip() and name.strip().lower() in house.name(e).lower()] or lists
        if not lists:
            return "no list is shared with you"
        r = await self.home.service("todo", "get_items", {"entity_id": lists, "status": ["needs_action"]}, answer=True)
        out = []
        for e in lists:
            items = [f'"{one(i.get("summary"))}"' for i in (r.get(e) or {}).get("items", [])]
            out.append(f"{house.name(e)}: " + (", ".join(items[:60]) or "empty") + (f" and {len(items) - 60} more" if len(items) > 60 else ""))
        return "\n".join(out)

    async def change_list(self, what: str, item: str, name: str) -> str:
        house = await self.home.look()
        lists = [e for e in house.shared if domain(e) == "todo"]
        lists = [e for e in lists if name.strip() and name.strip().lower() in house.name(e).lower()] or lists
        if not lists or not item.strip():
            return "failed: no such list is shared with you" if not lists else "failed: say what"
        if what == "add":
            await self.home.service("todo", "add_item", {"entity_id": lists[0], "item": item.strip()})
            return f"{item.strip()} added to {house.name(lists[0])}"
        r = await self.home.service("todo", "get_items", {"entity_id": lists[0], "status": ["needs_action"]}, answer=True)
        items = (r.get(lists[0]) or {}).get("items", [])
        low = item.strip().lower()
        hits = [i for i in items if i["summary"].lower() == low] or [i for i in items if low in i["summary"].lower()]
        if len(hits) != 1:
            return "failed: which one? " + ", ".join(i["summary"] for i in hits) if hits else f"failed: {item} is not on {house.name(lists[0])}"
        await self.home.service("todo", "remove_item", {"entity_id": lists[0], "item": hits[0].get("uid") or hits[0]["summary"]})
        return f'{hits[0]["summary"]} removed from {house.name(lists[0])}'

    async def set_mode(self, name: str, option: str) -> str:
        """Choices like "Heating mode: Comfort, Away". Home Assistant's own sentences cannot change them."""
        house = await self.home.look()
        hits = [e for e in house.shared if domain(e) in ("input_select", "select") and name.strip() and name.strip().lower() in house.name(e).lower()]
        hits = [e for e in hits if house.name(e).lower() == name.strip().lower()] or hits
        if len(hits) != 1:
            return "failed: no single choice has that name"
        options = house.all[hits[0]]["attributes"].get("options", [])
        pick = next((o for o in options if o.lower() == option.strip().lower()), None)
        if pick is None:
            return "failed: it can only be " + ", ".join(options)
        if why := await self.refused(await judge(house, {"intent": {"name": "choose"}, "targets": {hits[0]: {}}}, f"{house.name(hits[0])}: {pick}", self.inside(house))):
            return why
        before = undo.look(house)
        await self.home.service(domain(hits[0]), "select_option", {"entity_id": hits[0], "option": pick})
        self._remember(before, hits)
        return f"{house.name(hits[0])} set to {pick}"

    # --- why, and tonight

    async def why(self, about: str, hours: float) -> str:
        house = await self.home.look()
        hours = min(max(hours or 3, 1), 72)
        shared = {e for e in house.shared if domain(e) not in NEVER_TOLD}
        named = {e for e in shared if about.strip() and about.strip().lower() == house.name(e).lower()}
        since = datetime.datetime.now(self.home.zone) - datetime.timedelta(hours=hours)
        lines = []
        for x in await self.home.logbook(since):
            e = x.get("entity_id", "")
            if e not in (named or shared) or not x.get("state") or x["state"] in DEAD or domain(e) in ("script", "scene", "automation"):
                continue
            t = datetime.datetime.fromisoformat(x["when"]).astimezone(self.home.zone)
            lines.append(f"{t:%a %H:%M} {house.name(e)}: {x['state']}, {self._cause(x, shared)}")
        left = len(lines) - 40
        if not lines:
            return f"nothing changed in the last {hours:.0f} hours" + (f" for {about}" if named else "")
        return "\n".join(([f"({left} earlier changes left out)"] if left > 0 else []) + lines[-40:])

    @staticmethod
    def _cause(x: dict, shared: set) -> str:
        """Never who: he does not tell on people."""
        kind, by = x.get("context_domain"), x.get("context_name") or x.get("context_entity_id_name")
        if x.get("context_event_type") == "automation_triggered" or kind == "automation":
            source = x.get("context_source") or ""
            if any(e not in shared or domain(e) in NEVER_TOLD for e in re.findall(r"[a-z_]+\.[a-z0-9_]+", source)):
                source = ""
            return f'because of the automation "{one(by)}"' + (f", set off by {one(source)}" if source else "")
        if x.get("context_event_type") == "script_started" or kind == "script":
            return f'because of the script "{one(by)}"'
        if x.get("context_user_id") or kind in ("conversation", "homeassistant"):
            return "by somebody in the home, in the app or by voice"
        return "not through Home Assistant: a wall switch, its own app or remote, or the thing itself"

    async def tonight(self, action: str, what: str, until: str) -> str:
        if action == "wake":
            return "awake again: " + (", ".join(await self.home.wake()) or "nothing was resting")
        now = datetime.datetime.now(self.home.zone)
        end = datetime.datetime.combine(now.date(), clock(until) or datetime.time(4), now.tzinfo)
        end += datetime.timedelta(end <= now)
        house = await self.home.look()
        on = [e for e, x in house.all.items() if domain(e) == "automation" and x["state"] == "on"]
        configs = await self.home.asks(*({"type": "automation/config", "entity_id": e} for e in on))

        def state(ref: str):
            e, _, attribute = ref.partition(":")
            x = house.all.get(e) or {}
            return x.get("attributes", {}).get(attribute) if attribute else x.get("state")
        wanted = [w.strip().lower() for w in what.split(",") if w.strip() and w.strip().lower() not in ("all", "everything")]
        rest, stays = {}, []
        for e, c in zip(on, configs):
            plan = plans.sort((c or {}).get("config") or {}, now, end, state)
            if not plan:
                continue
            ids = {i for _, t in plan["targets"] for i in await self.targets(t)}
            if not ids & set(house.shared):
                continue  # about things that are not shared with him
            times = ", ".join(f"{h:%H:%M}" for h in plan["at"]) or "when nobody moves"
            line = f'{times}: "{house.name(e)}" ({", ".join(sorted(plan["what"])) or "unclear what"})'
            if any(domain(i) == "valve" or domain(i) == "cover" and house.cls(i) in (*DOORS, "") for i in members(house, ids)):
                plan["rest"] = False  # it may be what closes the garage at night
            if plan["rest"] and (not wanted or plan["what"] <= set(wanted)):
                rest[e] = line
                end = max(end, *(h + datetime.timedelta(minutes=1) for h in plan["at"])) if plan["at"] else end
            else:
                stays.append(line + ("" if plan["rest"] else ", you must not stop this one"))
        others = "\nThere may be plans about things not shared with you. You cannot see those."
        if action != "rest":
            return "The home's own plans until " + f"{end:%H:%M}:\n" + ("\n".join([*rest.values(), *stays]) or "none that you can see") + others
        if not rest:
            return "NOTHING was stopped. Still going to happen:\n" + ("\n".join(stays) or "nothing that you can see") + others
        await self.home.rest(list(rest), end)
        return f"Resting until {end:%H:%M}:\n" + "\n".join(rest.values()) + ("\nStill going to happen:\n" + "\n".join(stays) if stays else "") + others

    # --- "What did you touch?"

    def _felt(self, house: House) -> dict:
        looks = undo.look(house)
        return {e: (looks.get(e) or {"state": house.all[e]["state"]}, house.all[e]["last_changed"]) for e in house.shared
                if domain(e) in FELT and house.all[e]["state"] not in DEAD and house.cls(e) != "garage_door" and house.cls(e) not in ("garage", "gate", "door")
                and (domain(e) != "binary_sensor" or house.cls(e) in ("window", "opening"))}

    async def cover_eyes(self) -> str:
        if time.monotonic() - self.told_at < JUST_S:
            return "not now: first tell what was touched"
        house = await self.home.look()
        before = self._felt(house)
        if len(before) < 2:
            return "not possible: hardly anything here can be felt"
        self.home.games[self.phone] = (time.monotonic(), before)
        await self.push("pose", value="hands")
        return "eyes covered. Say: touch one thing in the house, a lamp or a switch, then come back and tap me. Then call end_conversation."

    async def uncover_eyes(self) -> str:
        """What to say first in this talk when a game is on, else empty."""
        at, before = self.home.games.pop(self.phone, (0, None))
        if before:
            await self.push("pose", value="")
        if not before or time.monotonic() - at > GAME_S:
            return ""
        self.told_at = time.monotonic()
        house = await self.home.look()
        now, hits = self._felt(house), []
        for e, (was, changed) in before.items():
            x = house.all.get(e)
            if not x:
                continue
            if e not in now:
                hits.append((x["last_changed"], f"{house.name(e)} went dead, perhaps at its wall switch"))
            elif x["context"].get("parent_id"):
                continue  # an automation did it, not a hand
            elif undo.differs(was, now[e][0]):
                hits.append((x["last_updated"], f'{house.name(e)}: was {was["state"]}, is {house.value(e)}'))
            elif now[e][1] != changed:
                hits.append((x["last_updated"], f"{house.name(e)}: touched and put back as it was"))
        facts = "; ".join(h[1] for h in sorted(hits, reverse=True)[:3])
        found = f"This is all that changed: {facts}." if hits else "Nothing changed: it was something you cannot feel, or nothing."
        return f"(The game: I touched something while your eyes were covered. {found} Tell me now what I touched, in one or two playful sentences, truthfully, without a tool.)"

    # --- the evening, and what happened

    async def good_night(self) -> str:
        await self.push("pose", value="lantern")
        last = self.home.rounds.get(self.phone)
        if last and time.monotonic() - last[0] < TWICE_S:
            return f"You looked already at {last[1]}. It was: {last[2]}"
        house = await self.home.look()
        now = datetime.datetime.now(self.home.zone)

        def matters(e, state):
            d, c = domain(e), house.cls(e)
            if d == "binary_sensor":
                return state == "on" and c in ("door", "window", "opening", "garage_door", "smoke", "gas", "moisture", "problem")
            if d == "cover":
                return c in (*DOORS,) and state == "open"
            return d == "lock" and state in ("unlocked", "open", "jammed") or d == "vacuum" and state in ("cleaning", "error") \
                or d in ("light", "switch", "fan", "media_player", "climate", "humidifier") and state not in ("off", "idle", "standby", "paused", *DEAD)
        found = [e for e in house.shared if matters(e, house.all[e]["state"])]
        habit = [e for e in found if domain(e) in ("light", "switch", "fan", "media_player", "climate", "humidifier")]
        past = await self.home.history(habit, now - datetime.timedelta(days=7)) if habit else {}

        def usual(e):
            at = [now - datetime.timedelta(days=d) for d in range(1, 8)]
            return sum(matters(e, _state_at(past.get(e, []), t)) for t in at) >= 3
        lines = [f"{house.name(e)}{' (' + house.room(e) + ')' if house.room(e) else ''}: {house.value(e)}" for e in found if not (e in habit and usual(e))]
        blind = [line for line in house.text().splitlines() if line.startswith(("Not shared", "Not answering"))]
        text = ("Worth a word: " + "; ".join(lines) if lines else "Nothing unusual is on or open.") + "".join(" " + line for line in blind)
        self.home.rounds[self.phone] = (time.monotonic(), f"{now:%H:%M}", text)
        return text

    async def tell_pose(self):
        """The app was closed while his eyes were covered."""
        if (game := self.home.games.get(self.phone)) and time.monotonic() - game[0] < GAME_S:
            await self.push("pose", value="hands")

    async def gossip(self) -> dict | None:
        """The one thing worth knowing since this phone's last visit."""
        now = datetime.datetime.now(self.home.zone)
        last = self.store.visit(self.phone, now.timestamp())
        if not last:
            return None
        since = max(last, now.timestamp() - 2 * 86400)
        house = await self.home.look()
        kinds = {}
        for e in house.shared:
            c = house.cls(e)
            if domain(e) == "vacuum":
                kinds[e] = "robot"
            elif domain(e) == "binary_sensor":
                k = "alarm" if c in ("smoke", "gas", "moisture") else "open" if c in ("door", "window", "opening", "garage_door") else "printed" if e.endswith("_printing") else ""
                if k:
                    kinds[e] = k
        if not kinds:
            return None
        found = []
        for e, rows in (await self.home.history(list(kinds), now - datetime.timedelta(days=7))).items():
            found += [{**x, "name": house.name(e)} for x in _events(kinds[e], rows, now.timestamp())]
        rank = ("alarm", "stuck", "open", "was_alarm", "printed", "cleaned", "free")

        def usual(kind):  # on four of the last seven days: no news
            return kind in ("printed", "cleaned", "free") and len({datetime.date.fromtimestamp(x["at"]) for x in found if x["kind"] == kind and x["at"] < since}) >= 4
        news = [x for x in found if (x["at"] > since or x["kind"] in ("alarm", "stuck")) and not usual(x["kind"])]
        best = min(news, key=lambda x: (rank.index(x["kind"]), -x["at"]), default=None)
        return best and {**best, "at": round(best["at"])}  # the app reads whole seconds

    async def looked(self, key: str) -> dict:
        house = await self.home.look()
        light = next((house.name(e) for e in house.shared if domain(e) == "light" and house.all[e]["state"] not in DEAD), "")
        return {"things": len(house.shared), "key": key, "light": light}

    # --- housekeeping

    def _spawn(self, coro):
        task = asyncio.create_task(self._quietly(coro))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    @staticmethod
    async def _quietly(coro):
        try:
            await coro
        except Exception as e:
            log.info("in the background: %r", e)


def _state_at(rows: list[tuple[float, str]], t: datetime.datetime) -> str:
    return next((s for at, s in reversed(rows) if at <= t.timestamp()), "unknown")


def _events(kind: str, rows: list[tuple[float, str]], now: float) -> list[dict]:
    """[rows] are (time, state), oldest first. A restart is no event: the last known state stays."""
    out, began, last = [], None, None
    names = {"alarm": ("alarm", "was_alarm"), "open": ("open", ""), "printed": ("", "printed"), "robot": ("stuck", "free")}[kind]
    for at, state in rows:
        if state in DEAD:
            continue
        active = state == ("error" if kind == "robot" else "on")
        if active and began is None:
            began = at
        elif not active and began is not None:
            if names[1] and at - began >= (300 if kind == "robot" else 0):  # a door that was opened would tell on people
                out.append({"kind": names[1], "at": at})
            began = None
        if kind == "robot" and state in ("docked", "idle") and last in ("cleaning", "returning"):
            out.append({"kind": "cleaned", "at": at})
        last = state
    if began is not None and names[0] and now - began >= {"robot": 300, "open": 1800}.get(kind, 0):
        out.append({"kind": names[0], "at": began})
    return out
