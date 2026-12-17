"""
Pull from Space-Track.org as fallback / SATCAT primary.

Modes:
  * `python fetch_spacetrack.py gp_catalogue` — on-orbit catalogue
  * `python fetch_spacetrack.py satcat` — full SATCAT JSON (1×/day)
  * `python fetch_spacetrack.py decays` — SATCAT rows for objects decayed
    within the last DECAY_WINDOW_DAYS (small payload, safe to run hourly).
    This is the ONLY feed that carries authoritative decay dates: the GP
    queries below intentionally filter `decay_date/null-val` (per the
    Space-Track "propagable ephemerides" best practice), so without this
    asset decayed objects silently vanish from the mirror and downstream
    DBs never learn they re-entered.
  * `python fetch_spacetrack.py gp <slug> [<slug> ...]` — query GP class for
    constellations CelesTrak couldn't cover (rare; only used when
    fetch_celestrak.py wrote a 0-record file).

Credentials come from `SPACETRACK_USER` / `SPACETRACK_PASS` env vars
(supplied as GitHub Actions repository secrets). Single account, used at
most a few times per cycle, well under the 30 req/min limit.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Dict, List

import requests

from constellations import CONSTELLATIONS
from tle_synthesizer import fill_missing_tle_lines

from spacetrack_session import BASE_URL, login, logout as _logout

TIMEOUT = 180
USER_AGENT = "changshuospace-tle-mirror/1 (+https://github.com)"

DATA_DIR = Path(__file__).resolve().parent.parent / "data"

# Look-back window for the `decays` mode. 45 days overlaps generously with
# the hourly cadence, so a few missed cycles never lose a re-entry.
DECAY_WINDOW_DAYS = 45


def _login():
    return login(USER_AGENT)


class QueryFailed(RuntimeError):
    """Only stable, non-sensitive codes may be emitted to the manifest."""


def _query(session: requests.Session, path: str) -> List[Dict]:
    try:
        response = session.get(BASE_URL + path, timeout=TIMEOUT)
    except requests.RequestException:
        raise QueryFailed("TRANSPORT") from None
    if response.status_code in (401, 403):
        raise QueryFailed("AUTH_REJECTED")
    if response.status_code == 429:
        raise QueryFailed("RATE_LIMITED")
    if response.status_code != 200:
        raise QueryFailed("QUERY_FAILED")
    try:
        rows = response.json()
    except ValueError:
        raise QueryFailed("INVALID_RESPONSE") from None
    if not isinstance(rows, list) or not all(
        isinstance(row, dict) and str(row.get("NORAD_CAT_ID")).isdigit() for row in rows
    ):
        raise QueryFailed("INVALID_RESPONSE")
    return rows


def fetch_satcat(session: requests.Session) -> List[Dict]:
    path = ("/basicspacedata/query/class/satcat/orderby/NORAD_CAT_ID%20asc/"
            "format/json")
    print("[spacetrack] fetching full SATCAT...")
    data = _query(session, path)
    print(f"[spacetrack] satcat -> {len(data)} records")
    return data


def fetch_recent_decays(session: requests.Session) -> List[Dict]:
    """SATCAT records of objects that decayed in the last N days.

    A single cheap request (typically a few hundred rows), so running it
    on every hourly cycle stays far below the 30 req/min / 300 req/hr
    limits. The DECAY field of the satcat class is the authoritative
    re-entry date per https://www.space-track.org/documentation#api.
    """
    path = (f"/basicspacedata/query/class/satcat/"
            f"DECAY/%3Enow-{DECAY_WINDOW_DAYS}/"
            f"orderby/DECAY%20desc/format/json")
    print(f"[spacetrack] fetching decays (last {DECAY_WINDOW_DAYS} days)...")
    data = _query(session, path)
    print(f"[spacetrack] decays -> {len(data)} records")
    return data


def fetch_gp_catalogue(session: requests.Session) -> List[Dict]:
    """Latest GP for EVERY on-orbit object, not just the configured groups.

    Why this exists. The live path is CelesTrak-group-based and therefore
    structurally capped: the 31 groups sum to ~13.6k objects, while the
    catalogue holds ~24.5k on orbit. Measured on the consumer side
    2026-08-08: of 33,247 objects flagged active, only 13,821 (41.6%) had a
    TLE inside 7 days — ROCKET BODY 0 of 2,205, DEBRIS 21 of 12,046. Anything
    rendering or propagating the other 19,426 was using elements over a week
    old, and SGP4 error grows roughly 1-3 km/day.

    One request. `decay_date/null-val` follows Space-Track's documented
    guidance to retrieve only propagable ephemerides for on-orbit objects,
    and `epoch/>now-30` bounds it further. Ordering by EPOCH desc and keeping
    the first row per NORAD gives the newest elset per object.

    This does NOT replace the group fetches: those carry the constellation
    membership the consumer keys on. It is a superset published alongside
    them, so the consumer can refresh objects no group claims.
    """
    path = (
        "/basicspacedata/query/class/gp/decay_date/null-val/"
        "epoch/%3Enow-30/orderby/EPOCH%20desc/format/json"
    )
    print("[spacetrack] fetching FULL on-orbit GP catalogue...")
    recs = _query(session, path)
    by_norad: Dict[int, Dict] = {}
    for r in recs:
        nid = r.get("NORAD_CAT_ID")
        if nid and int(nid) not in by_norad:
            by_norad[int(nid)] = r
    print(f"[spacetrack] gp catalogue -> {len(by_norad)} objects "
          f"(from {len(recs)} rows)")
    return list(by_norad.values())


def fetch_gp_for_slug(session: requests.Session, slug: str) -> List[Dict]:
    conf = CONSTELLATIONS.get(slug)
    if not conf:
        print(f"[spacetrack] unknown slug {slug}", file=sys.stderr)
        return []
    patterns = conf.get("patterns") or [slug.upper()]
    by_norad: Dict[int, Dict] = {}
    for pattern in patterns:
        # latest GP per object: orderby EPOCH desc + group by NORAD_CAT_ID.
        # decay_date/null-val + epoch/>now-30 follow the documented best
        # practice ("only retrieve propagable ephemerides for on-orbit
        # objects") and keep the query cheap for the server.
        path = (
            f"/basicspacedata/query/class/gp/OBJECT_NAME/~~{pattern}/"
            f"decay_date/null-val/epoch/%3Enow-30/"
            f"orderby/EPOCH%20desc/format/json"
        )
        recs = _query(session, path)
        for r in recs:
            nid = r.get("NORAD_CAT_ID")
            if nid and int(nid) not in by_norad:
                by_norad[int(nid)] = r
        time.sleep(2)  # be polite, well under 30/min
    print(f"[spacetrack] gp {slug} -> {len(by_norad)} records")
    return list(by_norad.values())


def _merge_groups(session, slugs):
    for slug in slugs:
        records = fetch_gp_for_slug(session, slug)
        if not records:
            continue
        # Merge with whatever CelesTrak already wrote — Space-Track
        # adds satellites missing from CelesTrak (e.g. very recent
        # yinhe / lynk launches). Dedup by NORAD_CAT_ID, ST wins
        # because its TLEs are usually more recent.
        target = DATA_DIR / f"{slug}.json"
        merged: Dict[int, Dict] = {}
        if target.exists():
            try:
                existing = json.loads(target.read_text() or "[]")
                for r in existing:
                    nid = r.get("NORAD_CAT_ID")
                    if nid:
                        merged[int(nid)] = r
            except (OSError, json.JSONDecodeError):
                pass
        for r in records:
            nid = r.get("NORAD_CAT_ID")
            if nid:
                merged[int(nid)] = r
        merged_records = list(merged.values())
        # Fill in TLE_LINE1/2 for OMM-only records (very recent
        # launches whose plain TLE strings haven't been published).
        merged_records, filled = fill_missing_tle_lines(merged_records)
        if filled:
            print(f"[spacetrack] {slug}: synthesised TLE lines for "
                  f"{filled} OMM-only records")
        target.write_text(
            json.dumps(merged_records, ensure_ascii=False,
                       separators=(",", ":"))
        )
        print(f"[spacetrack] merged {slug}: {len(merged_records)} total")


FETCHERS = {
    "satcat": fetch_satcat,
    "gp_catalogue": fetch_gp_catalogue,
    "decays": fetch_recent_decays,
}


def refresh(tasks, slugs):
    """One session per release. Keep failures separate from empty groups."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    session = _login()
    if not session:
        return dict.fromkeys(tasks, "SESSION_FAILED")
    errors = {}
    try:
        for index, task in enumerate(tasks):
            try:
                if task == "gp":
                    _merge_groups(session, slugs)
                    continue
                records = FETCHERS[task](session)
                if not records:
                    raise QueryFailed("EMPTY")
                target = DATA_DIR / f"{task}.json"
                tmp = target.with_suffix(".tmp")
                tmp.write_text(json.dumps(records, ensure_ascii=False, separators=(",", ":")))
                tmp.replace(target)
            except QueryFailed as exc:
                code = str(exc)
                print(f"[spacetrack] {task}: {code}", file=sys.stderr)
                errors[task] = code
                if code in ("AUTH_REJECTED", "RATE_LIMITED", "INVALID_RESPONSE"):
                    errors.update(dict.fromkeys(tasks[index + 1:], code))
                    break
    finally:
        _logout(session)
    return errors


def main() -> int:
    args = sys.argv[1:]
    if not args or args[0] not in (*FETCHERS, "gp") or args == ["gp"]:
        print("usage: fetch_spacetrack.py satcat | decays | gp_catalogue "
              "| gp <slug> [<slug> ...]", file=sys.stderr)
        return 1
    return 2 if refresh(args[:1], args[1:]) else 0


if __name__ == "__main__":
    sys.exit(main())
