# Quickstart

The fastest start is the weekly catalog snapshot, then a local search. A live
walk of the public bucket (`UmbraCatalog().search` / `umbra search` without
`--local`) works but is slow — Umbra publishes no STAC API. A community
instance of `umbra serve` restores one; see [Deploy](deploy.md) to point
`pystac-client` at it with no local install.

## Python

```python
from umbra_py import CatalogIndex, download_item, to_xarray

with CatalogIndex.from_release() as index:
    items = list(index.search(area="Centerfield", product_types=["GEC"], limit=3))

for item in items:
    print(item.id, item.datetime, item.available_assets)

first = items[0]
download_item(first, dest_dir="./downloads", assets=["GEC"])

# Stream a downsampled window over HTTP. Requires the [load] extra.
da = to_xarray(first, max_size=1024, db=True)
```

Without the snapshot, the same filters go to the live bucket:

```python
from umbra_py import UmbraCatalog

catalog = UmbraCatalog()
results = catalog.search(
    bbox=(-68.1, 10.4, -67.9, 10.6),
    start="2024-01-01",
    end="2024-12-31",
    product_types=["GEC"],
    limit=10,
)
```

`area=` matches an Umbra task-directory name (the fast path for a named site).
Place-name geocoding is a CLI flag (`umbra search --place "Rotterdam"`), not
an argument to `search()`.

### Geocode a SICD into a map-ready GeoTIFF

```python
from umbra_py import sicd_to_geocoded_cog

# Requires the [convert] extra. dem="auto" fetches Copernicus GLO-30 tiles.
sicd_to_geocoded_cog("scene.nitf", "scene_geocoded.tif", dem="auto")
```

This writes **amplitude** and discards phase. If you need the complex
pixels, download the SICD and stop — see
[Complex products (SICD/CPHD)](guides/complex-downstream.md).

Most open SICDs from 2023 onward carry a `Radiometric` block, so
`calibration=` and a measured noise floor usually work. A minority of early
2023 products do not, and those refuse rather than invent numbers. Ask the
product first with `umbra preflight` or `sicd_calibration_types`. See
[limitations](guides/limitations.md#radiometry-on-the-open-archive).

## Is my area covered?

Umbra's open archive is a curated list of sites, not wall-to-wall coverage, so
the first question is often whether anything touches your box. One call to the
hosted search answers it. `0 scene(s)` means no open-data footprint touches
the box:

```bash
curl -sG https://api.umbra-py.space/search \
  --data-urlencode "bbox=-111.15,28.915,-110.79,29.275" \
  --data-urlencode "product_types=GEC" --data-urlencode "canonical=true" \
  --data-urlencode "limit=1" \
  | python3 -c "import json,sys; print(len(json.load(sys.stdin)['features']), 'scene(s)')"
```

`limit=1` keeps the call cheap, and the response has no total, so a count
above one needs the `next` links or the local index. Offline, after
`umbra index fetch`:

```bash
umbra search --local --bbox -111.15,28.915,-110.79,29.275 --product GEC --limit 1
```

`--bbox` is west, south, east, north. `--place` geocodes with Nominatim to a
rectangle and does not pad it, so for a town, an airport, or a landmark pass a
padded `--bbox` instead
([Limitations](guides/limitations.md#zero-scenes-is-a-normal-answer)). This
program pads a small box the same way, and when the answer is zero it widens
the box to find the nearest open scene:

```python
import math
import sys

import requests

from umbra_py import geocode_place

HOST = "https://api.umbra-py.space"
MIN_SIDE, PAD = 0.05, 0.08  # degrees; pad a sliver of a box, as in the city-list recipe

session = requests.Session()
session.headers.update({"User-Agent": "my-coverage-check/1.0 (you@example.org)"})


def pad_if_small(b):
    west, south, east, north = b
    if min(east - west, north - south) >= MIN_SIDE:
        return b
    return (west - PAD, south - PAD, east + PAD, north + PAD)


def scenes(b):
    params = {
        "bbox": ",".join(f"{v:.5f}" for v in b),
        "product_types": "GEC",
        "canonical": "true",
        "limit": 500,
    }
    response = session.get(f"{HOST}/search", params=params, timeout=30)
    response.raise_for_status()
    return response.json()["features"]


def km(lon1, lat1, lon2, lat2):
    dlat, dlon = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dlat / 2) ** 2
    a += math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlon / 2) ** 2
    return 12742 * math.asin(math.sqrt(a))


def vertices(geometry):
    coords = geometry["coordinates"]
    while isinstance(coords[0][0], list):
        coords = [point for part in coords for point in part]
    return coords


def check(b):
    b = pad_if_small(b)
    found = scenes(b)
    if found:
        days = sorted(f["properties"]["datetime"][:10] for f in found)
        return f"{len(found)} canonical GEC scenes, {days[0]} to {days[-1]}"
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    for ring in (0.5, 1, 2, 5, 10):  # degrees of padding around the box
        near = scenes((b[0] - ring, b[1] - ring, b[2] + ring, b[3] + ring))
        if near:
            dist, feature = min(
                (min(km(cx, cy, x, y) for x, y, *_ in vertices(f["geometry"])), f) for f in near
            )
            return (
                f"0 scenes in the box. Nearest open scene is about {dist:.0f} km away "
                f"({feature['properties']['datetime'][:10]}, id {feature['id']})."
            )
    return "0 scenes in the box or within 10 degrees."


if sys.argv[1] == "--bbox":
    box = tuple(float(v) for v in sys.argv[2].split(","))
else:
    box = geocode_place(sys.argv[1])[0]
print(check(box))
```

Run 2026-12-02 against the hosted API (index built 2026-11-30). Hermosillo is
`python coverage.py "Hermosillo, Sonora, Mexico"`, and the Hermosillo
`--bbox` above gave the same answer:

```text
Hermosillo, Sonora, Mexico  0 scenes in the box. Nearest open scene is about 208 km away (2025-04-23, id 671886f3-a3fa-40a6-8553-ecfcfd02d18b).
Centerfield, Utah, USA      204 canonical GEC scenes, 2023-05-08 to 2025-11-05
Haneda, Japan               31 canonical GEC scenes, 2024-02-27 to 2026-11-24
```

Centerfield returns 0 unpadded, and 204 once the program pads its tiny
Nominatim box. Distance is to the nearest footprint vertex, so treat it as
approximate. `umbra-py` reads only Umbra's open data.

## Command line

```bash
# Fastest start: weekly snapshot, then search it offline.
umbra index fetch
umbra index info
umbra search --local --area Centerfield --product GEC --limit 3

# Preview a site as a contact sheet (needs [viz]).
umbra gallery --local --area Centerfield --limit 6 --out gallery.html --db

# Live walk (no snapshot) — slower.
umbra search --bbox -68.1,10.4,-67.9,10.6 --start 2024-01-01 --product GEC

# Place name (geocoded via OpenStreetMap). Mutually exclusive with --bbox.
umbra search --place "Port of Rotterdam" --limit 5

# Inspect / download / render one acquisition by its STAC JSON URL.
umbra info https://example.com/item.stac.v2.json
umbra download https://example.com/item.stac.v2.json --asset GEC --dest ./downloads
umbra quicklook https://example.com/item.stac.v2.json --out scene.png --db

# After `umbra index fetch`, info and download also take a GEC/SICD filename
# or the acquisition stem. The index resolves it across sar-data/tasks/,
# sar-data/task-data/, and open-data/.
umbra info 2025-05-17-17-43-46_UMBRA-08_GEC.tif
umbra download 2025-05-17-17-43-46_UMBRA-08 --asset GEC --dest ./downloads
```

See the [CLI reference](cli.md) for every command and flag, the
[example notebooks](guides/notebooks.md) for end-to-end walkthroughs, and
[limitations](guides/limitations.md) for what this library does not do.

## Get an API key (optional)

Anonymous calls to the hosted API (`https://api.umbra-py.space`) are limited
to 120 requests per minute (burst 16). A key is optional. `POST /keys`
returns the secret once:

```bash
curl -sS -X POST https://api.umbra-py.space/keys \
  -H 'content-type: application/json' \
  -d '{"email":"you@example.com"}'
```

The same request from the CLI:

```bash
umbra keys request --email you@example.com
```

The secret is shown only once and cannot be recovered. Send it on later
calls as `Authorization: Bearer umbra_...`:

```bash
curl -sG https://api.umbra-py.space/search \
  -H 'Authorization: Bearer umbra_...' \
  --data-urlencode 'limit=1'
```

That header raises the limit to 600 requests per minute (burst 64). See
[API keys](hosted-limits.md#api-keys).
