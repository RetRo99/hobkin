"""How things were, so that the last change can be taken back."""
from house import DEAD, House, domain

KEEP = {"light": ("brightness", "effect"), "climate": ("temperature", "target_temp_high", "target_temp_low", "fan_mode", "preset_mode", "humidity"),
        "cover": ("current_position", "current_tilt_position"), "fan": ("percentage", "preset_mode", "oscillating", "direction"),
        "media_player": ("volume_level", "is_volume_muted"), "humidifier": ("humidity", "mode"), "water_heater": ("temperature", "operation_mode"),
        "valve": ("current_position",), "switch": (), "input_boolean": (), "lock": (), "siren": (), "alarm_control_panel": (),
        "input_number": (), "number": (), "select": (), "input_select": ()}
COLOR = {"hs": "hs_color", "xy": "xy_color", "rgb": "rgb_color", "rgbw": "rgbw_color", "rgbww": "rgbww_color", "color_temp": "color_temp_kelvin"}
MOVING = {"opening": "open", "closing": "closed", "locking": "locked", "unlocking": "unlocked"}  # and where that ends
CLOSED = {"lock": ("locked", "lock.lock"), "cover": ("closed", "cover.close_cover"), "valve": ("closed", "valve.close_valve"), "siren": ("off", "siren.turn_off")}


def action(e: str, state: str) -> str:
    """The action that brings a thing back to [state], as the gate knows it."""
    if state.startswith("armed"):
        return "alarm_control_panel.alarm_arm_home"
    closed, act = CLOSED.get(domain(e), ("", ""))
    return act if state == closed else "open"


def look(house: House) -> dict:
    out = {}
    for e in house.shared:
        if (d := domain(e)) in KEEP:
            a = house.all[e]["attributes"]
            keep = [*KEEP[d], COLOR.get(a.get("color_mode"), "")]
            out[e] = {"state": house.all[e]["state"], **{k: a[k] for k in keep if a.get(k) is not None}}
    return out


def differs(a: dict, b: dict) -> bool:
    if a["state"] != b["state"]:
        return True
    if a["state"] == "off":
        return False
    for k in a.keys() | b.keys():
        x, y = a.get(k), b.get(k)
        if x == y:
            continue
        try:  # devices round what they are told
            pairs = zip(x, y) if isinstance(x, (list, tuple)) else [(x, y)]
            if all(abs(p - q) <= (0.02 if k == "volume_level" else max(2, abs(p) * 0.02) if k != "temperature" else 0.1) for p, q in pairs):
                continue
        except TypeError:
            pass
        return True
    return False


class Wish:
    """What one talk changed, however many orders it took."""

    def __init__(self):
        self.before, self.after, self.cannot = {}, {}, set()

    def did(self, before: dict, touched: list[str]):
        for e in touched:
            if e in before:
                self.before.setdefault(e, before[e])
                self.after.pop(e, None)  # known once the device has settled
            else:
                self.cannot.add(e)

    def settled(self, now: dict):
        self.after.update({e: now[e] for e in self.before if e in now})

    def back(self, now: dict) -> tuple[dict, list[str]]:
        """What to set, and what is left alone because somebody changed it since or it does not answer."""
        put, left = {}, []
        for e, was in self.before.items():
            was = {**was, "state": MOVING.get(was["state"], was["state"])}
            is_now = now.get(e, {"state": "unknown"})
            if is_now["state"] in DEAD or was["state"] in DEAD:
                left.append(e)
            elif not differs(was, is_now):
                continue
            elif e in self.after and self.after[e]["state"] not in MOVING and differs(self.after[e], is_now):
                left.append(e)
            else:
                put[e] = was
        return put, left
