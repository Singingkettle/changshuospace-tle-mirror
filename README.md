# changshuospace-tle-mirror

GitHub Actions publishes hourly CelesTrak groups and public JCAT status.
The server owns Space-Track access. This workflow never receives Space-Track
credentials, performs a login, or carries forward Space-Track products.
Previously published files are not deleted by this change. The separate
history workflow inventories retained files only. Preserve previous rate
reservations and historical data when changing collectors.

Policy: https://www.space-track.org/documentation#api-use-guidelines

## Layout

```
.github/workflows/refresh.yml      # cron: 15 * * * *
fetcher/
  constellations.py                # group → CelesTrak slug + name patterns
  fetch_celestrak.py               # GP JSON per group via gp.php?FORMAT=json
  build_release.py                 # write data/<group>.json + manifest.json
  requirements.txt
data/                              # generated (gitignored, only present in releases)
```

## How to deploy

1. Create an empty repo on GitHub, e.g. `your-org/changshuospace-tle-mirror`
2. `git init && git add . && git commit -m "init"` in this folder, then
   `git remote add origin git@github.com:your-org/changshuospace-tle-mirror.git`
   and `git push -u origin main`
3. No external data-provider secrets are required.
4. Settings → Actions → General → Workflow permissions → "Read and write"
   so the workflow can publish Releases.
5. The first cron run (or `Run workflow` from the Actions tab) will publish
   release `latest` with `manifest.json` + per-group JSON assets.

## Output schema

The `SERVER_MANAGED` flag states that the publisher does not own these
products. It does not authorize downstream network requests.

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
  "spacetrack_decision": "SERVER_MANAGED"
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
