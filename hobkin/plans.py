"""What the home will do by itself tonight, and which of it may rest. Plain code, no AI."""
import datetime

from gate import as_list, calls
from house import domain

COMFORT = {"light.turn_off": "lights", "media_player.turn_off": "music and tv", "media_player.media_stop": "music and tv",
           "media_player.media_pause": "music and tv", "vacuum.start": "robot", "vacuum.clean_area": "robot",
           "climate.set_temperature": "heating", "climate.turn_off": "heating", "climate.set_preset_mode": "heating",
           "climate.set_hvac_mode": "heating", "cover.close_cover": "blinds", "fan.turn_off": "fans"}
HARMLESS = ("notify", "persistent_notification", "logbook", "timer", "counter", "system_log")


def seconds(v) -> float:
    if isinstance(v, dict):
        return sum(float(v.get(k, 0)) * m for k, m in (("hours", 3600), ("minutes", 60), ("seconds", 1)))
    if isinstance(v, (int, float)):
        return v
    v = str(v)
    return (-1 if v.startswith("-") else 1) * sum(float(p) * m for p, m in zip(v.strip("+-").split(":"), (3600, 60, 1)))


def when(config: dict, now: datetime.datetime, until: datetime.datetime, state) -> tuple[list[datetime.datetime], bool, bool]:
    """The times it starts between now and [until]; whether stillness starts it; whether only those two can. [now] is home time."""
    hits, still, pure = [], False, True
    for t in as_list(config.get("triggers") or config.get("trigger")):
        kind = t.get("trigger") or t.get("platform")
        if kind == "time":
            for at in as_list(t.get("at")):
                at = str(at.get("entity_id") if isinstance(at, dict) else at)
                try:
                    clock = datetime.time.fromisoformat(state(at) if "." in at else at)
                except (ValueError, TypeError):
                    pure = False
                    continue
                for day in (0, 1):
                    hits.append(datetime.datetime.combine(now.date() + datetime.timedelta(day), clock, now.tzinfo))
        elif kind == "sun":
            up = state("sun.sun:next_" + ("setting" if t.get("event") == "sunset" else "rising"))
            if up:
                at = datetime.datetime.fromisoformat(up).astimezone(now.tzinfo) + datetime.timedelta(seconds=seconds(t.get("offset", 0)))
                hits += [at, at - datetime.timedelta(1)]
        elif kind == "state" and t.get("for") and str(t.get("to")) == "off":
            still = True
        else:
            pure = False
    for c in as_list(config.get("conditions") or config.get("condition")):
        if isinstance(c, dict) and c.get("condition") == "time" and c.get("weekday"):
            hits = [h for h in hits if h.strftime("%a").lower() in as_list(c["weekday"])]
    return sorted(h for h in hits if now < h <= until), still, pure


def sort(config: dict, now, until, state) -> dict | None:
    """What an automation does tonight, and whether it may rest: only if it is pure comfort and runs by the clock alone."""
    hits, still, pure = when(config, now, until, state)
    if not hits and not still:
        return None
    does = calls(config.get("actions") or config.get("action"))
    if does is None:
        return {"at": hits, "rest": False, "what": set(), "targets": []}
    does = [(a, t) for a, t in does if domain(a) not in HARMLESS]
    if not does:
        return None
    return {"at": hits, "rest": pure and all(a in COMFORT for a, _ in does), "what": {COMFORT.get(a, a) for a, _ in does}, "targets": does}
