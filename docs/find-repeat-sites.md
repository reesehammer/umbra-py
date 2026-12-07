# Repeat-imaged sites

`find_repeat_sites` ranks the tasks Umbra has imaged more than once. Change
tools (`pick_change_interval`, `stack_stats`, `change_composite`,
`narrate_change`, `timescan`) answer what changed at a site. Each of them
needs the site first. Umbra files every pass of an area under one task, so a
site's coverage is how many dated passes share that task. This tool ranks
those sites. No model is called.

`find_repeat_sites` then `pick_change_interval` then `narrate_change` is a
complete chain when no site is known yet. When the name shares words with a
task (`beet piler`), call this or `search_catalog(area=..., fuzzy=True)`
before `semantic=True`.

The MCP tool description is the short form of this page. The same ranking is
what `umbra sites` and the static showcase's featured gallery use, so those
surfaces agree on what "most repeat-imaged" means.

## What the filters do

`bbox`, `intersects`, `place`, `area`, `fuzzy`, `start`, `end`, `products`,
`polarizations`, `min_incidence`, `max_incidence`, and `max_resolution` bound
the **pool** of acquisitions the ranking is computed over. They do not trim a
site's history after it has qualified, except `start` / `end`, which decide
which passes enter the pool at all.

| Argument | Effect |
| --- | --- |
| `bbox` | WGS84 `[min_lon, min_lat, max_lon, max_lat]`. When it is set, `place` is not geocoded. |
| `intersects` | One GeoJSON `Point`, or a `Polygon` or `MultiPolygon`, optionally wrapped in a `Feature`, `FeatureCollection`, or `GeometryCollection`. A point matches footprints that contain it. Several Points are refused. Cannot be combined with `bbox` or `place`. |
| `place` | Free-text name, geocoded to a bbox only when `bbox` is omitted. |
| `area` | Task-name substring. `fuzzy=True` is a deterministic loose match (word order, punctuation, typos). No model. If it matches no task and `bbox`, `intersects`, and `place` are omitted, it is geocoded. |
| `start`, `end` | Inclusive bounds on which passes are counted. ISO date, bare year or month, or a relative expression (`6 months ago`). |
| `products` | Keep passes that expose one of `GEC`, `CSI`, `SIDD`, `SICD`, `CPHD`. Case-insensitive. |
| `polarizations` | Keep passes exposing any listed polarization. Passes missing it are dropped. |
| `min_incidence`, `max_incidence` | Incidence-angle bounds in degrees. Passes missing incidence are dropped. |
| `max_resolution` | Keep passes this fine or finer, in metres. Passes missing resolution are dropped. |

`top` (default 20) is how many sites come back, best first. `min_passes`
(default 2, the minimum a change composite can use) is how deep a series must
be. That depth is the comparable series when `rank_by` is `comparable`, and
raw dated passes otherwise.

## `rank_by`

| Value | Order |
| --- | --- |
| `passes` (default) | Raw dated-pass count. |
| `comparable` | Depth of the largest same-polarization dated subset a change tool can difference. `min_passes` then applies to that subset, so `rank_by="comparable", min_passes=3` keeps only sites whose differenceable series is at least three passes. Prefer this when the next call is `pick_change_interval` or `stack_stats`. It agrees with `passes` when every dated pass of every site shares one polarization. |
| `recency` | Newest dated pass first. A depth order buries a live site under a deeper dormant one. |
| `span` | Longest first-to-last baseline first. |
| `cadence` | Tightest **median** revisit gap first. One long outage does not bury an otherwise regular series. The worst gap stays a filter (`max_revisit_days`), not the sort key. |

`recency`, `span`, and `cadence` still qualify a site with `min_passes` on
**raw** depth, so a temporal order only returns sites with a series worth
ordering. An unknown `rank_by` raises `ValueError`.

## Recency, onset, cadence, baseline

These select whole sites. They do not truncate each series the way `start` /
`end` do. A site that passes keeps its full history inside the pool.

`active_since` keeps sites whose newest pass is on or after that date (still
being collected). `active_before` keeps sites whose newest pass is on or
before that date (a dormant series). Both together are a window on the newest
pass: `active_since <= last <= active_before`. The grammar matches `start` /
`end`, except a bare year or month on `active_before` covers that whole
period (`active_before="2024"` is last imaged on or before 2024-12-31), the
same way `end` does.

`first_since` / `first_before` are the onset pair: they gate the **earliest**
pass. `first_since` keeps series that appeared on or after the date.
`first_before` keeps series first imaged on or before it, and a bare year or
month snaps to the last day of that period. Both together bound the onset.
Onset and recency are independent, so `first_since=X, active_before=Y` finds
series that appeared after X and had gone dormant by Y. Omit either to apply
no bound on that side.

`max_revisit_days` drops a site whose **worst** gap between consecutive
passes exceeds that many days, including a site with fewer than two passes in
the gated series. `median_revisit_days` drops a site whose **median** gap
exceeds the bound, so one long stretch does not fail a site that is usually
imaged often. Set both to require both. A non-positive value raises
`ValueError`.

`min_span_days` / `max_span_days` bound the first-to-last span in days
(`min_span_days <= span <= max_span_days` when both are set). Cadence is the
gap; span is how long the site has been watched at all. A site with no
measurable span is dropped, so the window only admits a confirmed baseline.
A non-positive value raises `ValueError`.

Under `rank_by="comparable"` the cadence and span filters measure the
differenceable subset. Otherwise they measure the whole dated series. They
are independent of `active_since` / `active_before`.

## `limit` and `local`

`limit` (default 500) sizes the pool only for a live open-bucket walk or a
Canopy archive search. There is no index to group over, so a larger `limit`
sees more sites and deeper series and reads more of the archive. `area`
narrows that pool instead.

On a local index the depth is the whole archive: one group-by over every
pass of the task (`CatalogIndex.rank_sites`). `limit` does not apply. A
deeply imaged site is not ranked from whatever the first `limit` rows
happened to be.

`local` matches `search_catalog`. Omit it to use the on-disk index when one
is present, and a live listing otherwise. `local=True` requires the index.
`local=False` forces a live walk. When `UMBRA_CANOPY_TOKEN` is set, the pool
comes from the commercial archive, and `local=True` is an error because that
archive has no local index.

## What comes back

`sites` is best-first. Each record is a site coverage object:

- `task` and place `label`
- `passes`, `first`, `last`, `span_days`
- `min_revisit_days`, `median_revisit_days`, `max_revisit_days` (the last is the longest gap)
- `comparable_min_revisit_days`, `comparable_median_revisit_days`, `comparable_max_revisit_days` for the differenceable subset (they diverge from the raw figures when a cross-polarization pass fills a gap the change tools cannot use)
- union `bbox`, `products`, `polarizations`
- `comparable_polarizations`: the single polarization the `comparable_*` figures use, a subset of `polarizations` when the site is mixed
- `hrefs`: the site's pass STAC URLs, **oldest first**, ready for `pick_change_interval`, `change_composite`, or `stack_stats`

Also `count`, the pool `source`, the resolved `place` / `bbox` / `area`, a
`query` echo of `rank_by`, `top`, `min_passes`, and the recency, onset,
cadence, and baseline bounds as passed, and the attribution line. The record
shape is `site-coverage` in the published JSON schemas.

When `area` is geocoded, the result adds `matched_by` (`geocode`),
`resolved_place`, and `resolved_bbox`. A name Nominatim does not know, or a
geocoder that is busy or unreachable, sets `hint` and returns no sites.
`resolved_area` is the `area` that was tried. A task-name hit adds nothing.

## Find repeat-pass and opposite-look pairs

A site from `find_repeat_sites` or `/sites` is one task. Inside that task,
two passes can share an orbit direction and look side, or image the same
ground from the other orbit or the other side. Registration benchmarks
such as [MOVR-SAR](guides/research.md#movr-sar) sort scene pairs that way. This
section lists candidate GEC pairs from item metadata and labels them.
umbra-py does not coregister or register the pairs, form images, or do
InSAR. GEC is projected onto the WGS 84 ellipsoid, not terrain-corrected, so
two scenes of the same ground still need a registration step before
pixel-level comparison.

Each item carries `sat:orbit_state` (`ascending` / `descending`) and
`sar:observation_direction` (`left` / `right`) in its properties, next to
`view:incidence_angle`. They are not search filters: a `/search` query on
either property is HTTP 400, and `CatalogIndex.search` has no argument for
them. Read them from each result. Not every item has both; drop the ones
that do not.

| Category | Orbit | Look side | Illumination | Δθ |
| --- | --- | --- | --- | --- |
| `OSLS` | same | same | same direction | \|θ1 − θ2\| |
| `ODLD` | different | different | same direction | \|θ1 − θ2\| |
| `OSLD` | same | different | opposite | θ1 + θ2 |
| `ODLS` | different | same | opposite | θ1 + θ2 |

θ is each scene's `view:incidence_angle`, a scene-level value. A pair is kept
when the intersection of the two bboxes covers at least 20% of the smaller
scene, the same prescreen the MOVR-SAR paper uses for Umbra. If you are
assembling a benchmark, the paper also lets each scene join at most one pair
per category, which cuts near-duplicates.

The program asks the hosted API for every canonical GEC item in the
Centerfield task (`area`, `product_types`, `canonical` on `POST /search`),
follows `next`, and waits out `Retry-After` on HTTP 429. The host allows
120 requests per minute per client, with a burst of 16
([Hosted API limits](hosted-limits.md)).

```python
import time
from collections import Counter
from itertools import combinations

import requests

SEARCH = "https://api.umbra-py.space/search"
MIN_OVERLAP = 0.20  # of the smaller scene, as in the MOVR-SAR prescreen

session = requests.Session()
session.headers.update({"User-Agent": "my-pair-finder/1.0 (you@example.org)"})


def collect(area):
    body = {"area": area, "product_types": ["GEC"], "canonical": True, "limit": 500}
    features = []
    while body:
        response = session.post(SEARCH, json=body, timeout=60)
        if response.status_code == 429:
            time.sleep(int(response.headers.get("Retry-After") or 2))
            continue
        response.raise_for_status()
        page = response.json()
        features.extend(page.get("features", []))
        body = next(
            (link.get("body") for link in page.get("links", []) if link.get("rel") == "next"),
            None,
        )
    return features


def bbox_area(b):
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def overlap_fraction(a, b):
    inter = (max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3]))
    smaller = min(bbox_area(a), bbox_area(b))
    return bbox_area(inter) / smaller if smaller else 0.0


def category(a, b):
    orbit = "OS" if a["orbit"] == b["orbit"] else "OD"
    look = "LS" if a["look"] == b["look"] else "LD"
    return orbit + look


def delta_theta(a, b, cat):
    # Same-direction illumination (OSLS, ODLD): |θ1 − θ2|. Opposite (OSLD, ODLS): θ1 + θ2.
    if cat in ("OSLS", "ODLD"):
        return abs(a["inc"] - b["inc"])
    return a["inc"] + b["inc"]


features = collect("Centerfield")
scenes = []
for f in features:
    p = f["properties"]
    scene = {
        "id": f["id"],
        "date": p["datetime"][:10],
        "orbit": p.get("sat:orbit_state"),
        "look": p.get("sar:observation_direction"),
        "inc": p.get("view:incidence_angle"),
        "bbox": f.get("bbox"),
        "gec": (f.get("assets") or {}).get("gec", {}).get("href"),
    }
    if None in (scene["orbit"], scene["look"], scene["inc"], scene["bbox"]):
        continue  # drop items missing orbit, look side, incidence, or bbox
    scenes.append(scene)

pairs = []
for a, b in combinations(scenes, 2):
    frac = overlap_fraction(a["bbox"], b["bbox"])
    if frac >= MIN_OVERLAP:
        cat = category(a, b)
        pairs.append((cat, delta_theta(a, b, cat), frac, a, b))

print(f"{len(features)} canonical GEC items, {len(scenes)} with orbit and look side")
print(dict(Counter((s["orbit"], s["look"]) for s in scenes)))
print(dict(sorted(Counter(p[0] for p in pairs).items())), "total", len(pairs))
shown = set()
for cat, dt, frac, a, b in sorted(pairs, key=lambda p: (p[0], p[1], p[3]["date"])):
    if cat not in shown:  # one example per category, smallest Δθ first
        shown.add(cat)
        print(f"{cat} Δθ={dt:.1f}° overlap={frac:.0%} {a['date']} + {b['date']}")
```

Run 2026-11-27 against the hosted API (index built 2026-11-23):

```text
38 canonical GEC items, 36 with orbit and look side
{('ascending', 'left'): 15, ('descending', 'right'): 6, ('descending', 'left'): 10, ('ascending', 'right'): 5}
{'ODLD': 140, 'ODLS': 180, 'OSLD': 135, 'OSLS': 175} total 630
ODLD Δθ=0.0° overlap=100% 2023-06-07 + 2023-07-25
ODLS Δθ=50.1° overlap=100% 2024-06-04 + 2024-09-10
OSLD Δθ=58.4° overlap=100% 2024-09-10 + 2025-07-09
OSLS Δθ=0.0° overlap=100% 2023-07-18 + 2023-07-25
```

The two dropped Centerfield items have look side and incidence but no
`sat:orbit_state` in the index. The counts grow as Umbra publishes more
passes of the task.

Offline, the same items come from the local index.
`CatalogIndex.from_release()` downloads the weekly snapshot and opens it;
after `umbra index fetch`, `CatalogIndex()` opens that file without
downloading again. `CatalogIndex.search` yields `UmbraItem`s; `properties` is the same STAC
dictionary, `bbox` is the footprint box, and `asset_href("GEC")` is the
public GEC URL. Then run the same pairing loop over `scenes`.

```python
from umbra_py import CatalogIndex

with CatalogIndex.from_release() as index:
    items = list(index.search(area="Centerfield", product_types=["GEC"], canonical=True))

scenes = []
for item in items:
    p = item.properties
    scene = {
        "id": item.id,
        "date": p["datetime"][:10],
        "orbit": p.get("sat:orbit_state"),
        "look": p.get("sar:observation_direction"),
        "inc": p.get("view:incidence_angle"),
        "bbox": item.bbox,
        "gec": item.asset_href("GEC"),
    }
    if None in (scene["orbit"], scene["look"], scene["inc"], scene["bbox"]):
        continue
    scenes.append(scene)
```

On 2026-11-27 this gave the same 38 items, 36 scenes, and 630 pairs on the
index built 2026-11-23 and on the one built 2026-11-09.

The MCP `search_catalog` and `get_item` cards are compact and do not include
orbit direction or look side. Use `/search` or `CatalogIndex` for this
recipe. To fetch the GEC files of the pairs you keep, see
[Download the GEC GeoTIFFs](replace-crawler.md#download-the-gec-geotiffs).
Umbra open imagery is CC BY 4.0; keep the line *Contains Umbra open data,
licensed under CC BY 4.0.* ([Citing](citing.md)).
