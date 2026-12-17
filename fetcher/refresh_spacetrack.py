"""Plan the Space-Track part of an hourly release independently of groups."""
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from build_release import CARRY_FORWARD_KEYS
from fetch_spacetrack import refresh


def verified_previous(previous, assets):
    """Never resurrect an empty or detached entry; retain its true source time."""
    by_name = {a["name"]: a for a in assets}
    valid = {}
    for name in CARRY_FORWARD_KEYS:
        meta = previous.get(name)
        asset = by_name.get(name + ".json")
        if not isinstance(meta, dict) or not asset:
            continue
        sha = meta.get("sha256")
        if not isinstance(sha, str) or not re.fullmatch("[0-9a-f]{64}", sha):
            continue
        if asset.get("digest") and asset["digest"] != "sha256:" + sha:
            continue
        if (meta.get("size_bytes") != asset.get("size")
                or not isinstance(meta.get("record_count"), int)
                or meta["record_count"] <= 0 or asset["size"] <= 2):
            continue
        valid[name] = meta
    return valid


def due(entry, now):
    try:
        fetched = datetime.strptime(entry["fetched_at_utc"], "%Y-%m-%dT%H:%M:%SZ")
    except (KeyError, ValueError, TypeError):
        return True
    age = (now - fetched.replace(tzinfo=timezone.utc)).total_seconds()
    return not 0 <= age < 20 * 3600


def read_json(path, default):
    try:
        value = path.read_text()
        result = json.loads(value)
        if isinstance(result, type(default)):
            return result
    except (OSError, ValueError):
        pass
    return default


def main():
    root = Path(os.environ["RUNNER_TEMP"])
    previous = verified_previous(
        read_json(root / "prev.json", {}), read_json(root / "assets.json", []))
    (root / "verified.json").write_text(json.dumps(previous))
    now = datetime.now(timezone.utc)
    daily = [key for key in ("satcat", "gp_catalogue")
             if os.environ.get("FORCE_DAILY") == "true" or due(previous.get(key), now)]
    slugs = os.environ.get("EMPTY_SLUGS", "").split()
    tasks = ["decays", *daily] + (["gp"] if slugs else [])
    errors = refresh(tasks, slugs)
    (root / "errors.json").write_text(json.dumps(errors))
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print("snapshot=" + str(bool(daily) and not errors).lower(), file=out)
    return 2 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
