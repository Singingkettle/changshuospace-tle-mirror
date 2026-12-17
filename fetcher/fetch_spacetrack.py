"""One GP catalogue, one SATCAT. Subsets are always derived locally."""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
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


def recent_decays(rows):
    """Select the same rolling window without a second SATCAT query."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=DECAY_WINDOW_DAYS)).date()
    selected = []
    for row in rows:
        date = row.get("DECAY")
        if not date:
            continue
        try:
            if datetime.strptime(date[:10], "%Y-%m-%d").date() >= cutoff:
                selected.append(row)
        except (TypeError, ValueError):
            raise QueryFailed("INVALID_RESPONSE") from None
    return sorted(selected, key=lambda r: r["DECAY"], reverse=True)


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
    and `epoch/>now-10` bounds it further. Ordering by EPOCH desc and keeping
    the first row per NORAD gives the newest elset per object.

    This does NOT replace the group fetches: those carry the constellation
    membership the consumer keys on. It is a superset published alongside
    them, so the consumer can refresh objects no group claims.
    """
    path = (
        "/basicspacedata/query/class/gp/decay_date/null-val/"
        "epoch/%3Enow-10/orderby/EPOCH%20desc/format/json"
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


def _merge_groups(catalogue, slugs):
    for slug in slugs:
        if slug not in CONSTELLATIONS:
            continue
        patterns = CONSTELLATIONS[slug].get("patterns") or [slug.upper()]
        records = [row for row in catalogue
                   if any(p in (row.get("OBJECT_NAME") or "").upper() for p in patterns)]
        if not records:
            continue
        # Merge with whatever CelesTrak already wrote — Space-Track
        # adds satellites missing from CelesTrak (e.g. very recent
        # yinhe / lynk launches). Dedup by NORAD_CAT_ID and keep the newer epoch.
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
            if nid and (r.get("EPOCH") or "") >= (merged.get(int(nid), {}).get("EPOCH") or ""):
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

}


def _publish(task, records):
    if not records:
        raise QueryFailed("EMPTY")
    target = DATA_DIR / f"{task}.json"
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(records, ensure_ascii=False, separators=(",", ":")))
    tmp.replace(target)


def refresh(tasks, slugs):
    """Called only by the release planner after a durable time reservation."""
    if not tasks:
        return {}
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    session = _login()
    if not session:
        return dict.fromkeys(tasks, "SESSION_FAILED")
    errors = {}
    try:
        for index, task in enumerate(tasks):
            try:
                records = FETCHERS[task](session)
                _publish(task, records)
                if task == "satcat":
                    try:
                        _publish("decays", recent_decays(records))
                    except QueryFailed as exc:
                        errors["decays"] = str(exc)
                elif task == "gp_catalogue":
                    _merge_groups(records, slugs)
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
