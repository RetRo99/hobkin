"""Decides in code, never by the AI, which orders need a press on a real button first."""
from house import House, domain

DOORS = ("garage", "gate", "door", "window")
WORDS = ("door", "gate", "garage", "lock", "alarm", "opener", "vrata", "garaž", "ključ", "tür", "tor ", "porte", "portail", "serrure",
         "deur", "poort", "slot", "porta", "cancello", "puerta", "portón", "cerradura", "portão", "fechadura", "drzwi", "brama",
         "zamek")  # the last net, for a plain switch that opens something
READS = ("HassGetState", "HassClimateGetTemperature", "HassGetWeather", "HassGetCurrentTime", "HassGetCurrentDate")
NO_TARGET_NEEDED = (*READS, "HassNevermind", "HassShoppingListAddItem", "HassListAddItem", "HassListCompleteItem", "HassListRemoveItem",
                    "HassShoppingListCompleteItem", "HassVacuumStart", "HassVacuumReturnToBase", "HassVacuumCleanArea",
                    "HassMediaPause", "HassMediaUnpause", "HassMediaNext", "HassMediaPrevious", "HassSetVolume",
                    "HassSetVolumeRelative", "HassMediaPlayerMute", "HassMediaPlayerUnmute", "HassMediaSearchAndPlay", "HassLightSet",
                    "HassClimateSetTemperature", "HassFanSetSpeed")
QUIET = ("notify", "persistent_notification", "timer", "logbook", "input_text", "input_number", "input_datetime", "input_select",
         "counter", "tts", "system_log")  # nothing moves
CLOSES = ("lock.lock", "cover.close_cover", "cover.close_cover_tilt", "cover.stop_cover", "valve.close_valve", "alarm_control_panel.alarm_arm_away",
          "alarm_control_panel.alarm_arm_home", "alarm_control_panel.alarm_arm_night", "siren.turn_off")
PASSIVE = {"delay", "wait_template", "wait_for_trigger", "condition", "variables", "stop", "set_conversation_response"}
NESTED = ("then", "else", "default", "sequence", "parallel")


def as_list(v) -> list:
    return v if isinstance(v, list) else [] if v is None else [v]


def ids(v) -> list[str]:
    """One id, a list, or several in one string with commas: Home Assistant takes all three."""
    return [i.strip() for x in as_list(v) for i in str(x).split(",")]


def calls(steps) -> list[tuple[str, dict]] | None:
    """Every (action, target) a script can reach, whichever branch it takes. None as soon as one step cannot be read."""
    out = []
    for step in as_list(steps):
        if not isinstance(step, dict):
            return None
        act = step.get("action") or step.get("service")
        if act:
            target = {**(step.get("data") or {}), **(step.get("target") or {}), **({"entity_id": step["entity_id"]} if step.get("entity_id") else {})}
            target = {k: ids(v) for k, v in target.items() if k in ("entity_id", "device_id", "area_id", "floor_id", "label_id")}
            if any("{" in str(v) for v in [act, *target.values()]):  # a template: known only when it runs
                return None
            out.append((act, target))
            continue
        if step.get("scene"):
            out.append(("scene.turn_on", {"entity_id": [step["scene"]]}))
            continue
        branches = [step[k] for k in NESTED if k in step] + [c.get("sequence") for c in as_list(step.get("choose"))]
        if isinstance(step.get("repeat"), dict):
            branches.append(step["repeat"].get("sequence"))
        if not branches and not PASSIVE & set(step):
            return None
        for b in branches:
            inner = calls(b)
            if inner is None:
                return None
            out += inner
    return out


def members(house: House, entities) -> set[str]:
    """Groups opened up, so that a garage door cannot hide among the shutters."""
    out, todo = set(), list(entities)
    while todo:
        e = todo.pop()
        if e not in out:
            out.add(e)
            if domain(e) != "scene":
                todo += as_list(house.all.get(e, {}).get("attributes", {}).get("entity_id"))
    return out


def opens(house: House, e: str, act: str, labels: bool = True) -> str:
    """The word for the button when doing [act] to this thing could let somebody in, or the owner wants to be asked. Else empty."""
    if labels and house.ask_first(e):
        return "do"
    if act in CLOSES:
        return ""
    d = domain(e)
    if d == "lock":
        return "unlock"
    if d == "alarm_control_panel":
        return "disarm"
    if d in ("valve", "siren") or d == "cover" and house.cls(e) in (*DOORS, ""):  # without a kind it may be a garage
        return "open"
    if d in ("switch", "input_boolean", "button", "input_button") and any(w in f"{e} {house.name(e)} ".lower() for w in WORDS):
        return "do"
    return ""


def spoken_action(intent: str, e: str) -> str:
    """Home Assistant reports unlocking as "turn off" and opening as "turn on"."""
    return {("HassTurnOn", "lock"): "lock.lock", ("HassTurnOff", "cover"): "cover.close_cover",
            ("HassTurnOff", "valve"): "valve.close_valve", ("HassTurnOff", "siren"): "siren.turn_off"}.get((intent, domain(e)), intent)


async def judge(house: House, dry: dict | None, text: str, reads) -> dict | None:
    """
    What the button must say before this order, or None when it may simply be done. [dry] is what Home Assistant says it would
    do. [reads] gives, for a script or scene, a list of (action, entities), or None when that cannot be known.
    "soft" is there when nothing but the owner's label asks: then a speaker, which has no button, may take a spoken yes.
    """
    order = {"verb": "do", "name": text}
    if not dry:
        return order  # it could not say, so a person has to
    intent, targets = (dry.get("intent") or {}).get("name", ""), list(dry.get("targets") or {})
    if intent in READS or not targets and intent in NO_TARGET_NEEDED:
        return None
    if not targets:
        return order
    found: dict[str, list[str]] = {}
    soft, hard = [], False
    for e in members(house, targets):
        if domain(e) not in ("script", "scene", "automation"):
            if verb := opens(house, e, spoken_action(intent, e)):
                found.setdefault(verb, []).append(house.name(e))
                soft.append(e)
                hard |= bool(opens(house, e, spoken_action(intent, e), labels=False))
            continue
        inside = None if domain(e) == "automation" else await reads(e)
        if house.ask_first(e) or inside is None or any(opens(house, x, act) for act, es in inside for x in members(house, es)):
            found.setdefault("run", []).append(house.name(e))
            soft.append(e)
            hard |= inside is None or any(opens(house, x, act, labels=False) for act, es in inside for x in members(house, es))
    if not found:
        return None
    agreed = {} if hard else {"soft": sorted(soft)}
    if len(found) > 1 or "do" in found:
        return order | agreed
    verb, names = next(iter(found.items()))
    return {"verb": verb, "name": ", ".join(sorted(names))} | agreed
