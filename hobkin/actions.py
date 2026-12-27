"""The owner's own scripts and actions as tools. Home Assistant describes their fields, so nothing about a home is in the code."""
import asyncio
import json
import logging

from gate import CLOSES, ids, members, opens
from house import domain, one

SLOW_S = 120
TWICE_S = 2.2  # a script that asks for a second, confirmed call wants this long between the two
DOORS = ("lock", "cover", "valve", "alarm_control_panel", "siren")
TOUCH = (*DOORS, "switch", "light", "button", "input_button", "input_boolean", "scene", "automation", "homeassistant", "group", "mqtt", "hassio",
         "shell_command", "python_script", "rest_command")  # only inside a script, where it can be looked at
running: set = set()
log = logging.getLogger("hobkin")


def _field(f: dict) -> dict:
    kind, how = next(iter((f.get("selector") or {"text": {}}).items()))
    how = how or {}
    p = {"type": {"number": "NUMBER", "boolean": "BOOLEAN"}.get(kind, "STRING"), "description": one(f.get("description") or f.get("name") or "", 400)}
    if kind == "select":
        p["enum"] = [str(o["value"] if isinstance(o, dict) else o) for o in how.get("options", [])]
        if how.get("multiple"):
            return {"type": "ARRAY", "items": {"type": "STRING", "enum": p["enum"]}, "description": p["description"]}
    if kind == "time":
        p["description"] += " (HH:MM:SS)"
    return p


class Actions:
    """[listed]: one action in each line, for example "script.clean_rooms slow" or "remote.send_command entity_id=remote.tv".
    Slow ones may take a while, he talks meanwhile. What is given with = is always sent so, and he does not see it."""

    def __init__(self, listed: str):
        rows = [r.split() for r in listed.splitlines() if "." in r]
        self.fixed = {r[0].replace(".", "_"): dict(w.split("=", 1) for w in r[1:] if "=" in w) for r in rows}
        self.slow = {r[0].replace(".", "_") for r in rows if "slow" in r[1:]}
        self.named = {r[0].replace(".", "_"): r[0] for r in rows}
        self.known: dict = {}

    async def tools(self, home) -> list[dict]:
        if not self.named:
            return []
        services = (await home.asks({"type": "get_services"}))[0] or {}
        out = []
        for tool, action in self.named.items():
            d, _, name = action.partition(".")
            s = services.get(d, {}).get(name)
            if d in TOUCH or action in ("script.turn_on", "script.toggle", "script.turn_off", "script.reload"):
                log.warning("%s is not allowed as a tool. Put it into a script and list that.", action)
                continue
            if s is None:
                log.warning("%s is in the settings, but Home Assistant does not know it", action)
                continue
            self.known[tool] = s
            fields = {k: f for k, f in s.get("fields", {}).items() if "fields" not in f and k not in self.fixed[tool] and k != "confirmed"}
            t = {"name": tool, "description": " ".join((s.get("description") or s.get("name") or action).split())[:1000]}
            if fields:
                t["parameters"] = {"type": "OBJECT", "properties": {k: _field(f) for k, f in fields.items()},
                                   "required": [k for k, f in fields.items() if f.get("required")]}
            if tool in self.slow:
                t["behavior"] = "NON_BLOCKING"
            out.append(t)
        return out

    async def run(self, hands, tool: str, args: dict) -> str:
        action = self.named[tool]
        d, _, name = action.partition(".")
        data = {k: v for k, v in args.items() if v not in (None, "") and k != "confirmed"} | self.fixed[tool]
        need = await self._need(hands, action, "confirmed" in self.known[tool].get("fields", {}))
        if why := await hands.refused(need, f"{action} {json.dumps(data, sort_keys=True)}"):
            return why

        async def go():
            if "confirmed" in self.known[tool].get("fields", {}):  # it was agreed to already, so it gets both calls it wants
                await self._call(hands.home, d, name, {**data, "confirmed": False}, tool)
                await asyncio.sleep(TWICE_S)
                return await self._call(hands.home, d, name, {**data, "confirmed": True}, tool)
            return await self._call(hands.home, d, name, data, tool)
        running.add(job := asyncio.ensure_future(go()))
        job.add_done_callback(running.discard)
        return await asyncio.shield(job)  # whoever ends the talk does not end the script

    async def _need(self, hands, action: str, asks: bool) -> dict | None:
        """The owner chose the script, so it may hold steps nobody can read. Any step that could open something still counts."""
        if domain(action) != "script":
            return None
        house = await hands.home.look()
        inside = await hands.inside(house)(action) or []
        doors = await self._opens(hands, house, action, set())
        asks = asks or house.ask_first(action) or any(opens(house, x, act) for act, es in inside for x in members(house, es))
        return {"verb": "run", "name": house.name(action), **({} if doors else {"soft": [action]})} if doors or asks else None

    async def _opens(self, hands, house, script: str, seen: set) -> bool:
        if script in seen:
            return False
        seen.add(script)
        found = (await hands.home.asks({"type": "script/config", "entity_id": script}))[0]
        for step in _steps(((found or {}).get("config") or {}).get("sequence")):
            act = str(step.get("action") or step.get("service") or f'{step.get("domain", "")}.{step.get("type", "")}')
            if domain(act) in DOORS and act not in CLOSES:
                return True
            parts = [step, *(p for p in (step.get("data"), step.get("target")) if isinstance(p, dict))]
            target = {k: ids(p[k]) for k in ("entity_id", "device_id", "area_id", "floor_id", "label_id") for p in parts if p.get(k)}
            target = {k: [i for i in v if "{" not in i] for k, v in target.items()}
            for e in [*await hands.targets(target), *([act] if domain(act) == "script" else [])]:
                if domain(e) == "script" and e in house.all and await self._opens(hands, house, e, seen):
                    return True
                if any(opens(house, x, act, labels=False) for x in members(house, [e])):
                    return True
        return False

    async def _call(self, home, d: str, name: str, data: dict, tool: str) -> str:
        answers = bool(self.known[tool].get("response"))
        r = await home.service(d, name, data, answer=answers, wait=SLOW_S if tool in self.slow else 30)
        if not answers:
            return "done"
        r = r or {}
        return str(r.get("result") or r.get("message") or (json.dumps(r, ensure_ascii=False)[:1500] if r else "done"))


def _steps(x):
    """Every step at any depth, also in branches."""
    if isinstance(x, dict):
        yield x
    for v in x.values() if isinstance(x, dict) else x if isinstance(x, list) else ():
        yield from _steps(v)
