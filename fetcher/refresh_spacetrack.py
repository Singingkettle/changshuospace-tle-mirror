"""Plan the Space-Track part of an hourly release independently of groups."""
import json
import os
import re
import subprocess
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


def read_json(path, default):
    try:
        value = path.read_text()
        result = json.loads(value)
        if isinstance(result, type(default)):
            return result
    except (OSError, ValueError):
        pass
    return default


# A single, serialized publisher. Reserve BEFORE login, including failed runs.
# The marker is intentionally outside data/ and contains no identity material.
MARKER = "spacetrack-budget.json"
PRODUCTS = ("satcat", "gp_catalogue", "decays")


def _stamp(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def _reserve(root, now):
    marker = root / MARKER
    marker.write_text(json.dumps({"reserved_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}))
    subprocess.run(["gh", "release", "upload", "latest", str(marker), "--clobber"],
                   check=True, timeout=60, capture_output=True)


def _now():
    return datetime.now(timezone.utc)


def run_daily(root, prior, assets, previous, slugs):
    now = _now()
    errors = dict(prior.get("upstream_errors") or {})
    marker = next((a for a in assets if a.get("name") == MARKER), None)
    reviewed = os.environ.get("REVIEWED") == "true"
    if not prior or not assets:
        return {"refresh": "REFRESH_FAILED"}, False, "METADATA_UNAVAILABLE"
    try:
        last = _stamp(marker["created_at"]) if marker else None
        generated = _stamp(prior["generated_at_utc"])
        # An interrupted upload may have spent the budget even if no new
        # manifest was published. Require review before resuming.
        if last and last > generated:
            errors["refresh"] = "REFRESH_FAILED"
        if not marker or any(e in ("AUTH_REJECTED", "SESSION_FAILED", "REFRESH_FAILED")
                             for e in errors.values()):
            if not reviewed:
                return errors or {"refresh": "REFRESH_FAILED"}, False, "REVIEW_REQUIRED"
        dates = [_stamp(e["fetched_at_utc"]) for k, e in previous.items() if k in PRODUCTS]
        if last:
            dates.append(last)
        if now.hour < 17 or now.minute in (0, 30):
            return errors, False, "OUTSIDE_WINDOW"
        if any((now - t).total_seconds() < 86400 for t in dates):
            return errors, False, "DAILY_BUDGET"
    except (KeyError, TypeError, ValueError):
        return {"refresh": "REFRESH_FAILED"}, False, "METADATA_UNAVAILABLE"
    try:
        _reserve(root, now)
    except (OSError, subprocess.SubprocessError):
        return {"refresh": "REFRESH_FAILED"}, False, "RESERVATION_FAILED"
    errors = refresh(["satcat", "gp_catalogue"], slugs)
    if "satcat" in errors:
        errors["decays"] = errors["satcat"]
    return errors, not errors, "REFRESH_ATTEMPTED"


def main():
    root = Path(os.environ["RUNNER_TEMP"])
    prior = read_json(root / "prev.json", {})
    assets = read_json(root / "assets.json", [])
    previous = verified_previous(prior, assets)
    (root / "verified.json").write_text(json.dumps(previous))
    slugs = os.environ.get("EMPTY_SLUGS", "").split()
    errors, snapshot, decision = run_daily(root, prior, assets, previous, slugs)
    print(f"[spacetrack] current run: {decision}")
    if decision != "REFRESH_ATTEMPTED":
        print("[spacetrack] no login sent; earlier source errors may be retained")
    (root / "errors.json").write_text(json.dumps(errors))
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print("decision=" + decision, file=out)
        print("snapshot=" + str(snapshot).lower(), file=out)
    return 2 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
