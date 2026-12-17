# changshuospace-tle-mirror

GitHub Actions–driven mirror of CelesTrak + Space-Track GP/SATCAT data,
scheduled hourly as a rolling **`latest`** Release plus a daily
date-stamped tag for rollback.

The China-side production server (`backend/services/data_puller.py`) pulls
JSON assets from this Release through several CDNs (raw.githubusercontent,
ghproxy, jsdelivr, OSS), so it never has to talk to CelesTrak / Space-Track
directly. Each refresh checks the previous manifest against the release.
The ordinary group refresh stays hourly. For authorized access only,
one daily session after 17:00 UTC fetches SATCAT and the GP catalogue.
Derive recent decays and group supplements locally, never by polling each name.
A shared, non-secret release marker reserves a minimum 24-hour interval before
login. If no marker exists, a run was interrupted or access was refused, the
owner must review account authorization and previous consumption in the daily
window. No manual dispatch bypasses the minimum interval. Prior metadata must
be readable. Do not remove markers or switch identities to retry.

Healthy groups still publish if a required asset is missing. Previous valid
assets keep their original fetched_at_utc. Check manifest.upstream_errors and
the Action outcome. The separate history workflow only inventories retained
assets. Keep all existing day files and the frontier; use already downloaded
official annual archives on the consumer for bulk history.

Policy: https://www.space-track.org/documentation#api-use-guidelines

## Layout

```
.github/workflows/refresh.yml      # cron: 15 * * * *
fetcher/
  constellations.py                # group → CelesTrak slug + name patterns
  fetch_celestrak.py               # GP JSON per group via gp.php?FORMAT=json
  refresh_spacetrack.py            # release validation, scheduling and reporting
  fetch_spacetrack.py              # SATCAT, GP catalogue, decays and GP fallback
  build_release.py                 # write data/<group>.json + manifest.json
  requirements.txt
data/                              # generated (gitignored, only present in releases)
```

## How to deploy

1. Create an empty repo on GitHub, e.g. `your-org/changshuospace-tle-mirror`
2. `git init && git add . && git commit -m "init"` in this folder, then
   `git remote add origin git@github.com:your-org/changshuospace-tle-mirror.git`
   and `git push -u origin main`
3. In GitHub repo Settings → Secrets and variables → Actions, add:
   - `SPACETRACK_USER` — one authorized mirror identity, maintained by its owner.
     Do not reuse it in the emergency collector or rotate identities on refusal.
   - `SPACETRACK_PASS`
4. Settings → Actions → General → Workflow permissions → "Read and write"
   so the workflow can publish Releases.
5. The first cron run (or `Run workflow` from the Actions tab) will publish
   release `latest` with `manifest.json` + per-group JSON assets.

## Output schema

`spacetrack_decision` describes this run only. `REVIEW_REQUIRED`,
`OUTSIDE_WINDOW`, `DAILY_BUDGET`, `METADATA_UNAVAILABLE` and
`RESERVATION_FAILED` all mean **no login sent**. `REFRESH_ATTEMPTED`
means the refresh code ran, not that login or any data query succeeded.
`UNKNOWN` indicates missing decision metadata. `upstream_errors` can carry
earlier failures; it is not a count of new login attempts.

`manifest.json`

```json
{
  "generated_at_utc": "2026-04-23T03:14:00Z",
  "schema_version": 1,
  "groups": {
    "starlink": {
      "url": "https://github.com/<owner>/<repo>/releases/download/latest/starlink.json",
      "sha256": "...",
      "record_count": 5832,
      "fetched_at_utc": "2026-04-23T03:13:51Z",
      "source": "celestrak"
    },
    ...
  },
  "satcat": {
    "url": "...",
    "sha256": "...",
    "record_count": 60123,
    "fetched_at_utc": "...",
    "source": "spacetrack"
  }
}
```

`<group>.json` — array of GP records compatible with Space-Track's
`/basicspacedata/query/class/gp/...` JSON output, i.e. the same shape that
`backend/services/tle_service.py:_store_single_gp_record` already consumes:

```json
[
  {
    "NORAD_CAT_ID": "25544",
    "OBJECT_NAME": "ISS (ZARYA)",
    "TLE_LINE1": "1 25544U ...",
    "TLE_LINE2": "2 25544 ...",
    "EPOCH": "2026-04-23T01:23:45.678901",
    "MEAN_MOTION": "15.49...",
    "INCLINATION": "51.6...",
    "APOAPSIS": "...",
    "PERIAPSIS": "...",
    "ECCENTRICITY": "...",
    "SEMIMAJOR_AXIS": "...",
    "INTLDES": "..."
  }
]
```
