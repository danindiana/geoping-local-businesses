# geoping-local-businesses

API-key-free local business geofence scanner.

```
geofence → OSM/Overpass businesses → homepage ping → ranked CSV + Markdown
```

No API keys required. Uses OpenStreetMap/Overpass (one query per run) and light
single-page HTTP checks. Stdlib only — no dependencies beyond Python 3.10+.

---

## Quick start

```bash
python3 geoping_local_businesses.py \
  --lat 30.2672 \
  --lon -97.7431 \
  --radius-m 8000 \
  --preset b2b \
  --target leads \
  --filter-res \
  --max-http 80 \
  --verbose
```

Outputs:
```
geoping_scan_b2b_leads_<timestamp>.csv
geoping_scan_b2b_leads_<timestamp>.md
```

---

## Presets

| Preset | What it queries |
|--------|----------------|
| `b2b` | Offices, crafts, trades, banks, clinics, industrial |
| `trades` | Crafts, hardware, car repair, construction, architects |
| `professional` | Offices, medical, dental, veterinary, banks |
| `all` | Shops, offices, crafts, amenities, hotels |

## Scoring targets

| Target | Optimises for |
|--------|--------------|
| `leads` | Ranked prospect list / cold outreach |
| `doc_rescue` | Businesses likely needing manuals or document cleanup |
| `web_audit` | Businesses with website pain signals |
| `career_scan` | Companies likely to post jobs |

---

## Key flags

```
--lat / --lon        Origin coordinates (required)
--radius-m           Search radius, metres (default: 8000, max: 50000)
--preset             Category filter (b2b / trades / professional / all)
--target             Scoring angle (leads / doc_rescue / web_audit / career_scan)
--max-http           Max homepage fetches per run (default: 80)
--delay              Seconds between fetches (default: 1.0)
--filter-res         Drop residential apartment/leasing-office entries before scoring
--dns-only           DNS-check only; skip all HTTP fetches (fast mode)
--no-http            Same as --dns-only (kept for backward compat)
--summary-top        Rows in Markdown top-candidate table (default: 40)
--out-prefix         Output filename prefix (default: geoping_scan)
--verbose            Print per-fetch progress to stderr
```

Run `--help` for the full reference with examples.

---

## Domain hijack detection

After each homepage fetch the title is checked against patterns for:

- Gambling / lottery spam (multilingual: toto, togel, judi, casino, slot, …)
- Parked / for-sale domains (GoDaddy, Sedo, Afternic, HugeDomains, …)
- Adult content

When a match is found and the title shares no significant words with the
business name, the business is flagged:

- `hijack_signal` CSV column — the matched text
- `lead_angle` prefixed with `DOMAIN HIJACKED: '…'`
- `+35` added to `lead_score`

Hijacked entries are also called out in the Markdown summary header.

---

## Residential filter (`--filter-res`)

The `professional` and `b2b` presets pull in apartment leasing offices tagged
`office:yes` in OSM. These score artificially high (Cloudflare 403 ≈ "website
pain") but are not B2B leads.

`--filter-res` drops any entry whose name matches residential tokens
(apartment, apartments, leasing office, loft, residences, condos, …) or whose
`category_value` is `residential` / `apartment`. Typically removes 10–20
entries per 8 km run.

---

## Output columns (CSV)

| Column | Description |
|--------|-------------|
| `lead_score` | Composite score (higher = stronger lead) |
| `name` | Business name from OSM |
| `category_key` / `category_value` | OSM tag (office:yes, craft:hvac, …) |
| `lead_angle` | Human-readable reason for score |
| `distance_m` | Metres from origin |
| `address` | Assembled from OSM addr:* tags |
| `phone` | From OSM contact:phone / phone |
| `email` | From OSM contact:email / email |
| `homepage_email` | Email scraped from fetched homepage |
| `website` | Normalised URL from OSM |
| `domain` | Bare domain (www stripped) |
| `dns_ok` | `ok` / `fail` — DNS resolution result |
| `hijack_signal` | Matched hijack text, or empty |
| `http_status` | HTTP status code or `ERR:<type>` |
| `final_url` | URL after redirects |
| `homepage_title` | `<title>` text from homepage |
| `lat` / `lon` | Centroid from OSM |
| `osm_type` / `osm_id` | OSM element identity (use for dedup) |
| `tags_json` | Full OSM tags as JSON |

---

## Ethics / rate limits

- One Overpass query per run.
- At most one homepage fetch per business, with configurable delay (default 1 s).
- Does **not** crawl entire websites — first 256 KB only.
- User-agent string identifies the tool and purpose.

---

## Merging multiple runs

Runs with different presets overlap. Dedupe on `(osm_type, osm_id)` as primary
key and `(name_lower, phone)` as secondary, keeping the highest-scored row:

```python
import csv, glob

rows = []
for path in glob.glob("geoping_scan_*_leads_*.csv"):
    with open(path, newline="", encoding="utf-8") as f:
        rows.extend(list(csv.DictReader(f)))

seen, merged = {}, []
for r in rows:
    key = f"{r['osm_type']}:{r['osm_id']}"
    if key not in seen or int(r['lead_score']) > int(seen[key]['lead_score']):
        seen[key] = r
merged = sorted(seen.values(), key=lambda r: -int(r['lead_score']))
```
