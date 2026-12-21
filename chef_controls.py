"""Local paper entry control. No web controls and no broker connection."""
import fcntl
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

PATH = Path(__file__).resolve().with_name("brain_kill_switch.json")


def stopped(path=PATH):
    try:
        data = json.loads(Path(path).read_bytes())
        return not isinstance(data, dict) or data.get("killed") is not False
    except (ValueError, OSError, RecursionError):
        return True


@contextmanager
def guard(path=PATH, exclusive=False):
    # Serialize switch changes with the short, durable part of entry decisions.
    with Path(path).with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield stopped(path)


def set_paused(value, path=PATH):
    if type(value) is not bool:
        raise ValueError("Expected a boolean")
    path = Path(path)
    with guard(path, exclusive=True):
        doc = dict(killed=value, updatedAt=datetime.now(timezone.utc).isoformat())
        with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as temp:
            json.dump(doc, temp)
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, path)
    return doc


if __name__ == "__main__":
    if sys.argv[1:] not in (["pause"], ["resume"], ["status"]):
        raise SystemExit("Use pause, resume or status")
    if sys.argv[1] != "status":
        set_paused(sys.argv[1] == "pause")
    print("New Mac paper entries", "PAUSED" if stopped() else "ENABLED")
