"""Messages to a phone or a speaker."""
import json

from websockets.exceptions import ConnectionClosed


async def send(ws, type_: str, **fields):
    """Without spaces: the speaker looks for the words as they stand here."""
    try:
        await ws.send(json.dumps({"type": type_, **fields}, ensure_ascii=False, separators=(",", ":")))
    except ConnectionClosed:
        pass  # the other side left: the loop that reads from it ends the conversation
