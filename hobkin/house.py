"""The home as Hobkin sees it: only what the owner shares with Assist, with the kind and the room of everything."""
import collections

MANY = 6  # more than this of one kind are counted here: a model miscounts long lists
DEAD = ("unavailable", "unknown")
START = ("script", "scene", "button", "input_button")
KIND = {"climate": "heating or cooling", "vacuum": "robot vacuum", "media_player": "player", "todo": "list",
        "alarm_control_panel": "alarm", "lawn_mower": "mower", "input_boolean": "on/off setting", "switch": "plug or switch",
        "input_number": "number setting", "number": "number setting", "input_select": "choice", "select": "choice"}
SENSOR = {"door": "door sensor", "window": "window sensor", "opening": "door or window sensor", "garage_door": "garage door sensor",
          "motion": "motion sensor", "occupancy": "presence sensor", "smoke": "smoke alarm", "gas": "gas alarm",
          "moisture": "water leak sensor"}
SAY = {"door": ("open", "closed"), "window": ("open", "closed"), "opening": ("open", "closed"), "garage_door": ("open", "closed"),
       "motion": ("motion", "no motion"), "occupancy": ("somebody there", "nobody there"), "smoke": ("SMOKE", "no smoke"),
       "gas": ("GAS", "no gas"), "moisture": ("WET", "dry")}
COVER = {"garage": "garage door", "window": "window", "curtain": "curtain", "blind": "blind", "shutter": "shutter",
         "door": "door", "gate": "gate"}
GROUP = {"window": "windows", "opening": "doors", "door": "doors", "garage_door": "doors", "motion": "people",
         "occupancy": "people", "presence": "people", "smoke": "smoke", "gas": "smoke", "moisture": "water"}
WATCH = {"door sensors": {"door", "opening", "garage_door"}, "window sensors": {"window", "opening"},
         "smoke or gas alarms": {"smoke", "gas"}, "water leak sensors": {"moisture"}, "locks": {"lock"}, "lights": {"light"}}


def one(text, n: int = 60) -> str:
    """A name or title from outside, on one line: a line break could pass for a new instruction."""
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1] + "…"


def domain(entity: str) -> str:
    return entity.partition(".")[0]


def heats(x: dict) -> bool:
    return (x["attributes"].get("hvac_action") or x["state"]) in ("heat", "heating", "cool", "cooling", "preheating")


def is_(*states: str):
    return lambda x: x["state"] in states


def low(x: dict) -> bool:
    try:
        return float(x["state"]) < 15
    except ValueError:
        return False


COUNTS = {  # title, which ones to name, what it means when there are none
    "heating": ("Radiators and heaters switched on", heats, "all off"), "lights": ("Lights on", is_("on"), "all off"),
    "windows": ("Windows open", is_("on", "open", "opening"), "all closed"), "doors": ("Doors open", is_("on", "open", "opening"), "all closed"),
    "people": ("Motion or somebody there", is_("on"), "nobody seen"), "smoke": ("Smoke or gas", is_("on"), "none"),
    "water": ("Water leaks", is_("on"), "all dry"), "blinds": ("Blinds open", is_("open", "opening"), "all closed"),
    "batteries": ("Batteries under 15%", low, "all fine"), "switches": ("Switches and plugs on", is_("on"), "all off"),
    "locks": ("Locks not locked", lambda x: x["state"] != "locked", "all locked"), "players": ("Playing", is_("playing"), "all quiet"),
    "fans": ("Fans on", is_("on"), "all off")}


class House:
    """One look at the home. [registries] holds the lists of areas, devices and entities, as Home Assistant sends them."""

    def __init__(self, states: list[dict], exposed: dict, areas=(), devices=(), entities=()):
        self.all = {x["entity_id"]: x for x in states}
        self.shared = sorted(e for e, v in exposed.items() if v.get("conversation") and e in self.all)
        self.areas = {a["area_id"]: one(a["name"]) for a in areas or ()}
        self.devices = {d["id"]: d for d in devices or ()}
        self.entities = {e["entity_id"]: e for e in entities or ()}

    def name(self, e: str) -> str:
        """What the owner called it comes first: Home Assistant understands that, not the longer name it shows on some cards."""
        return one(self.entities.get(e, {}).get("name") or self.all.get(e, {}).get("attributes", {}).get("friendly_name") or e)

    def cls(self, e: str) -> str:
        return self.all.get(e, {}).get("attributes", {}).get("device_class") or ""

    def _device(self, e: str) -> dict:
        return self.devices.get(self.entities.get(e, {}).get("device_id"), {})

    def room(self, e: str) -> str:
        return self.areas.get(self.entities.get(e, {}).get("area_id") or self._device(e).get("area_id"), "")

    def ask_first(self, e: str) -> bool:
        """The owner put the label "Ask first" on it."""
        return "ask_first" in [*(self.entities.get(e, {}).get("labels") or ()), *(self._device(e).get("labels") or ())]

    def kind(self, e: str) -> str:
        d, c = domain(e), self.cls(e)
        if d == "binary_sensor":
            return SENSOR.get(c) or (c or "on/off").replace("_", " ") + " sensor"
        if d == "sensor":
            return f'{c.replace("_", " ")} reading'.strip()
        return COVER.get(c, "cover") if d == "cover" else KIND.get(d, d.replace("_", " "))

    def value(self, e: str) -> str:
        x = self.all[e]
        a, d, s, c = x["attributes"], domain(e), x["state"], self.cls(e)
        if d == "binary_sensor" and c in SAY:
            return SAY[c][s != "on"]
        if d == "weather":
            return f'{s}, {a.get("temperature")} {a.get("temperature_unit", "")}'.strip() + " now"
        if d == "todo":
            return f"{s} items"
        if d == "media_player" and s == "playing" and a.get("media_title"):
            return "playing " + " by ".join(f'"{one(v)}"' for v in (a["media_title"], a.get("media_artist")) if v)
        if d == "light" and s == "on" and a.get("brightness"):
            return f'on, {round(a["brightness"] / 2.55)}%'
        v = one(f'{s} {a.get("unit_of_measurement") or ""}', 90)
        if d in ("input_select", "select") and a.get("options"):
            v += f' (can be {one(", ".join(a["options"]), 200)})'
        if "current_temperature" in a:
            v += f', now {a["current_temperature"]}, set to {a.get("temperature")}'
        return v

    def _group(self, e: str) -> str:
        d, c = domain(e), self.cls(e)
        if d == "binary_sensor":
            return GROUP.get(c, "")
        if d == "cover":
            return "doors" if c in ("garage", "gate", "door") else "windows" if c == "window" else "blinds"
        if d == "sensor":
            return {"battery": "batteries", "temperature": "value", "humidity": "value"}.get(c, "more")
        return {"light": "lights", "switch": "switches", "lock": "locks", "media_player": "players", "climate": "heating",
                "fan": "fans"}.get(d, "")

    def text(self, tools=()) -> str:
        """[tools]: scripts he has as a tool of their own."""
        groups, start, dead, have = collections.defaultdict(list), [], set(), set()
        for e in self.shared:
            if e in tools:
                continue
            if domain(e) in START:
                start.append(self.name(e))
                continue
            have.add(self.cls(e) if domain(e) == "binary_sensor" else domain(e))
            if self.all[e]["state"] in DEAD:
                device = self._device(e)
                dead.add(one(device.get("name_by_user") or device.get("name") or f"{self.name(e)} ({self.kind(e)})"))
                continue
            groups[self._group(e)].append(e)
        counted, rooms, single, more = [], collections.defaultdict(list), [], collections.Counter()
        for g, es in groups.items():
            if len(es) <= MANY or not g:
                single += [f'{self.name(e)} [{self.kind(e)}{", " + self.room(e) if self.room(e) else ""}]: {self.value(e)}' for e in es]
                continue
            if g == "more" and len(es) > 2 * MANY:
                more.update(self.kind(e) for e in es)
                continue
            if g in COUNTS:
                title, bad, none = COUNTS[g]
                names = sorted(self.name(e) for e in es if bad(self.all[e]))
                counted.append(f"{title}: " + (f'{len(names)} of {len(es)}: {", ".join(names)}' if names else f"none of {len(es)}, {none}"))
                if g in ("batteries", "smoke", "water", "people"):
                    continue  # nobody switches these, so the count says it all
            for e in es:
                rooms[self.room(e)].append(self.name(e) if g in COUNTS and g != "heating" else f"{self.name(e)} {self.value(e)}")
        out = []
        if counted:
            out += ["Counted for you, complete:", *sorted(counted), *self._locking_up(groups), ""]
        if rooms:
            out.append("Room by room (lights, plugs, windows and so on not named above are off or closed):")
            out += [f'{r or "No room given"}: {", ".join(sorted(rooms[r]))}' for r in sorted(rooms, key=lambda r: (not r, r))] + [""]
        out += sorted(single)
        if more:
            out.append("There is more, not in this list. Ask home_assistant for it by name: "
                       + ", ".join(f"{k} ({n})" for k, n in sorted(more.items())))
        if start:
            out.append("Things you can start (you cannot know whether what they did still holds): " + ", ".join(sorted(start)))
        if dead:
            out.append("Not answering now, state unknown: " + ", ".join(sorted(dead)))
        missing = [k for k, kinds in WATCH.items() if not have & kinds]
        if missing:
            out.append("Not shared with you, so you cannot know: " + ", ".join(missing))
        return "\n".join(out)

    def _locking_up(self, groups: dict) -> list[str]:
        seen = [g for g in ("locks", "doors", "windows") if groups.get(g)]
        if not seen:
            return []
        loose = [f"{self.name(e)} is {self.value(e)}" for g in seen for e in groups[g] if COUNTS[g][1](self.all[e])]
        silent = [self.name(e) for e in self.shared if self.all[e]["state"] in DEAD and self._group(e) in ("locks", "doors", "windows")]
        loose += [f"{name} does not answer" for name in silent]
        return [f'Locking up ({", ".join(seen)}): ' + ("NOT everything: " + "; ".join(loose) if loose else "everything you can see is locked and closed")]
