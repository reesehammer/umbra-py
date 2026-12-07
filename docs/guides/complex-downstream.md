# Complex SICD/CPHD for downstream processors

This page is for people who need **phase** — a SICD or CPHD as input to
sarpy, isce3, a GPU backprojector, a custom former, or any other
processor outside umbra-py.

umbra-py already **searches and downloads** those products. It does **not**
re-form Polar Format geometry, load a complex array, or build an
interferogram. The rest of the docs lean toward `GEC` and `umbra convert`
because those are the map-ready, amplitude paths. Convert **detects
amplitude and discards phase**. If you need the complex pixels, download
and stop.

## Open Umbra SICD is RGAZIM / PFA

Umbra's published open SICDs are **spotlight** products on an **RGAZIM**
(range-azimuth) grid, formed with the **Polar Format Algorithm (PFA)**.

That is a different class from Capella open-data **stripmap** SICDs, which
are typically **RGZERO** / RMA-INCA — the geometry range-Doppler engines
(including isce3's) already speak. A converter that only ingests RGZERO
should **reject** an Umbra open SICD, not silently treat PFA as
zero-Doppler.

umbra-py does not rewrite PFA into range-Doppler. It will not grow a
Capella client. Fetch the NITF here; geometry conversion belongs in the
processor that will use it.

## SICD vs CPHD

**SICD** is a focused complex image in the radar slant plane (NITF).
**CPHD** is compensated phase history *before* image formation. umbra-py
classifies and downloads both. It does not form an image from CPHD, and
`umbra convert` does not read CPHD.

SICD and CPHD carry the sensor trajectory. See
[State vectors](#state-vectors).

## State vectors

SICD and CPHD carry an ECEF trajectory. The GEC `*.stac.v2.json` sidecar
carries scene-centre angles. `read_sicd_xml` reads a SICD's XML over HTTP
range requests and returns the document. umbra-py does not parse a CPHD,
and reading either product's metadata does not form an image.

Checked on 2026-11-12 against five public collects (the stems in the table
below) and the CPHDs of two of them. All five SICDs are SICD 1.3.0
(`urn:SICD:1.3.0`). Both CPHDs start `CPHD/1.1.0`.

### SICD

The trajectory is inside the NITF.

- `Position/ARPPoly` is an X, Y, Z polynomial in time. On these five files
  each axis is degree 5 (`order1="5"`, `Coef` with `exponent1` 0 through
  5). At `SCPCOA/SCPTime`, the polynomial and its first two derivatives
  reproduce `ARPPos`, `ARPVel`, and `ARPAcc` (residuals under
  3×10⁻⁸ m and 5×10⁻⁶ m/s).
- `SCPCOA` is the aperture-centre state: `ARPPos`, `ARPVel`, `ARPAcc`,
  plus `DopplerConeAng`, `GrazeAng`, `IncidenceAng`, `AzimAng`, and
  `SlantRange`.
- The same `Position` block also has `GRPPoly`, `TxAPCPoly`, and
  `RcvAPC/RcvAPCPoly`.
- `CollectionInfo` parameter `collect_id` equals the sidecar property
  `umbra:collect_id`. On these five, `ephemeris_source` is
  `POST_PASS_SMOOTHED`.

### CPHD

On `2025-07-15-06-10-12_UMBRA-08` and `2024-09-07-17-26-59_UMBRA-08`:

- The XML `PVP` block declares per-vector `TxPos`, `TxVel`, `RcvPos`,
  `RcvVel`, and `SRPPos`, each `X=F8;Y=F8;Z=F8`. The samples are in the
  binary PVP block.
- `ReferenceGeometry/Monostatic` has one `ARPPos` and one `ARPVel`. On the
  2025-07-15 collect those values match the SICD `SCPCOA` vectors.

`download_item(item, dest_dir="./cphd", assets=["CPHD"])` and
`umbra download <sidecar-url> --asset CPHD --dest ./cphd` fetch the file.
Nothing in umbra-py reads the PVP block.

### GEC sidecar

On these five collects the JSON next to the GeoTIFF is the
`*.stac.v2.json` sidecar. `view:azimuth`, `view:incidence_angle`,
`umbra:grazing_angle_degrees`, and `umbra:slant_range_meters` equal
`SCPCOA` `AzimAng`, `IncidenceAng`, `GrazeAng`, and `SlantRange`.
`sat:orbit_state` is `ascending` or `descending`. A walk of every key
found no position polynomial and no velocity vector. A sibling
`*_METADATA.json` and `*_STAC-METADATA.json` returned HTTP 404.

The three squint properties are a separate field, covered below.

### Reading the SICD XML

`read_sicd_xml(src)` takes the NITF URL or a local path. It returns
`(xml, bytes_read, product_bytes)`. `session` is optional and
keyword-only. No `umbra` command prints this XML.

`item.asset_href("SICD")` is the public NITF. The sidecar may also list a
`*_SICD_MM.xml`, which becomes asset `sicd_2`. On the 2025-07-15 collect
that href stayed on `s3://prod-prod-processed-sar-data/...`, and the open
bucket returned 404 for the filename and for `<stem>_SICD.xml`. Pass the
NITF to `read_sicd_xml`.

`CatalogIndex.search` and `UmbraCatalog.search` take `product_types=`
(the CLI flag is `--product`), `area=` (`--area`, the task-directory
name; for a `task-data` collect that is `umbra:task_id`), and `limit=`.
They have no `collect_id` argument, and `umbra search` has no
`--collect-id` flag. The id is `properties["umbra:collect_id"]`.
`canonical=True` is a keyword of those two `search` methods.
`umbra search` has no `--canonical` flag. `place=` is not a `search`
argument; `--place` is CLI-only, as in the recipe below.

```python
from xml.etree import ElementTree

from umbra_py import CatalogIndex, read_sicd_xml

with CatalogIndex.from_release() as index:
    hits = [
        item
        for item in index.search(area=task_id, product_types=["SICD"], limit=20)
        if item.properties.get("umbra:collect_id") == collect_id
    ]

xml, nbytes, product_bytes = read_sicd_xml(hits[0].asset_href("SICD"))
root = ElementTree.fromstring(xml)
ns = {"s": "urn:SICD:1.3.0"}
arp_x = root.findtext("s:SCPCOA/s:ARPPos/s:X", namespaces=ns)
```

On these five NITFs the call transferred 34,589–35,955 bytes. The
products are 1.02–11.34 GB. `umbra download --asset SICD` and
`download_item(..., assets=["SICD"])` fetch the whole NITF.
`download_url(..., max_bytes=)` and `umbra download --max-bytes` cap a
transfer that starts at byte 0. `read_sicd_xml` is the call that locates
the XML from the NITF header. `umbra preflight` reads the same XML and
reports calibration, noise level, and SCPCOA look geometry. It does not
return `ARPPoly`.

### Sidecar squint

Each sidecar has:

- `umbra:squint_angle_exploitation_degrees`, signed
- `umbra:squint_angle_degrees_off_broadside`, its absolute value
- `umbra:squint_angle_engineering_degrees`

On these five sidecars, and on 400 SICD items from five date windows of
the community search API the same day, the off-broadside value is the
absolute value of the exploitation angle, with no exception. The
engineering angle is `90 + exploitation` when `sar:observation_direction`
is `right`, and `exploitation - 90` when it is `left`. On right-looking
`2023-11-09-05-12-02_UMBRA-05`, exploitation is -57.465° and engineering
is 32.535°. On left-looking `2024-09-07-17-26-59_UMBRA-08`, exploitation
is +57.512° and engineering is -32.488°.

Two angles computed from the matching SICD:

- **Slant plane.** `|DopplerConeAng - 90°|`. On these files
  `DopplerConeAng` equals the angle between `ARPVel` and the vector from
  `ARPPos` to `GeoData/SCP/ECF`.
- **Ground plane.** In the WGS 84 geodetic east-north plane at that
  scene-centre point, the clockwise angle from the horizontal part of
  `ARPVel` to the horizontal part of `(scene-centre ECF - ARPPos)`,
  wrapped to ±180°. The table is the absolute difference between that
  angle and the nearer of +90° and -90°.

| Collect | Look | Slant ° | Ground ° | Sidecar off-broadside ° |
| --- | --- | ---: | ---: | ---: |
| `2024-02-09-05-34-49_UMBRA-07` | left | 0.000017 | 0.037 | 0.063 |
| `2024-12-27-16-42-10_UMBRA-09` | right | 0.000005 | 0.010 | 0.105 |
| `2025-07-15-06-10-12_UMBRA-08` | right | 1.630 | 3.509 | 3.867 |
| `2024-09-07-17-26-59_UMBRA-08` | left | 15.185 | 57.333 | 57.512 |
| `2023-11-09-05-12-02_UMBRA-05` | right | 23.936 | 57.549 | 57.465 |

The sidecar value and the slant-plane angle differ on every row. On the
two largest squints the slant-plane angle is 15.185° and 23.936° where
the sidecar says 57.512° and 57.465°. The ground-plane angle is 0.179°
and 0.084° from the sidecar on those two rows, and 0.358° from it on the
3.867° row. On the two near-broadside rows both computed angles are under
0.04° and the sidecar value is 0.063° and 0.105°. These five collects do
not identify the sidecar field with either angle.

## Recipe: index → search → size → download → stop

Do not crawl S3 for a repeat search. Do not convert.

```bash
# 1. Weekly catalog snapshot (skip the live S3 walk).
umbra index fetch

# 2. Find complex products. --product is repeatable.
#    --place geocodes via Nominatim to a *rectangle* (mutually exclusive
#    with --bbox) and can include nearby ground outside the named place.
#    --area is an Umbra task-directory name (fast for a known site).
umbra sites --local --product SICD --place "Sunny Isles Beach" --top 5
umbra search --local --product SICD --place "Sunny Isles Beach" --limit 5
umbra search --local --product SICD --product CPHD --area Centerfield --limit 5
umbra search --local --product SICD --bbox -80.15,25.90,-80.10,25.95 --limit 5

# 3. Size-check before fetching. Open SICDs are often multi-GB NITFs.
#    There is no `umbra` HEAD verb: take the `url` line from search
#    (the STAC sidecar) and HEAD the asset href, or use the Python
#    sketch below.

# 4. Download the complex product. --asset is repeatable; default is every
#    product present — pass SICD or CPHD explicitly.
umbra download https://example.com/item.stac.v2.json --asset SICD --dest ./sicd

# 5. Stop. Do *not* run `umbra convert` if you need phase.
```

`--local` reads the snapshot. Omit it only if you intend to walk the live
bucket (slow). `--place` and `--bbox` cannot be combined; `--intersects`
is the polygon alternative to the rectangle.

## Python

`CatalogIndex.search` has no `place=` argument — that flag is CLI-only.
Geocode to a bbox, or pass `area=` / `bbox=` directly.

```python
import requests
from umbra_py import CatalogIndex, download_item, geocode_place

bbox, name = geocode_place("Sunny Isles Beach")  # Nominatim rectangle
print(name, bbox)

with CatalogIndex.from_release() as index:
    items = list(index.search(bbox=bbox, product_types=["SICD"], limit=5))

for item in items:
    href = item.asset_href("SICD")
    head = requests.head(href, allow_redirects=True, timeout=60)
    head.raise_for_status()
    nbytes = int(head.headers["Content-Length"])
    print(item.id, f"{nbytes / 1e9:.1f} GB")

# Multi-GB NITFs: download only after the size check.
assert items, "no SICD in this box — try area= or a wider place"
download_item(items[0], dest_dir="./sicd", assets=["SICD"])
```

Swap `"SICD"` for `"CPHD"` when you want phase history. After
`download_item`, umbra-py is done.

## CPHD for GPU backprojection (e.g. MatX `sarbp`)

CPHD is compensated phase history **before** image formation. GPU / research
formers (NVIDIA [MatX `examples/sarbp`](https://github.com/NVIDIA/MatX/tree/main/examples/sarbp)
is one) need that file, not a geocoded amplitude GeoTIFF.

umbra-py's job ends when a `.cphd` is on disk. It does **not** form the
image, run backprojection, convert CPHD to `.sarbp`, or choose pulses /
aperture / precision. `umbra convert` does not read CPHD.

Open CPHD is often **10–30+ GiB**. Size-check before pulling. `--place`
geocodes via Nominatim to a **rectangle**, so it can include nearby ground
outside the named site; use `--bbox` / `--intersects` for a tight AOI.
Do not treat one STAC id or S3 key as the forever demo file — collects
move, the weekly index lags, and several CPHDs can sit near the same
airport.

The open bucket has two trees: named campaigns under `sar-data/tasks/`
and UUID collects under `sar-data/task-data/`. Place / bbox search covers
both. `--area` matches a task-directory name (a label or a UUID), not a
geocoded place.

```bash
# Weekly snapshot (skip the live S3 walk — task-data/ is thousands of
# UUID directories).
umbra index fetch

# Illustration place only. --place is a Nominatim rectangle.
umbra search --local --product CPHD \
  --place "Hartsfield-Jackson Atlanta International Airport" --limit 5
# or:
# umbra search --local --product CPHD --bbox -84.47,33.61,-84.39,33.67 --limit 5

# HEAD the CPHD asset href from search (no `umbra head` verb) before
# fetching tens of GiB.

# Download only CPHD. Do NOT run `umbra convert`.
umbra download <stac-item-url> --asset CPHD --dest ./cphd
```

Prefer `--local` after `index fetch`. If a known open collect is missing
from the snapshot, omit `--local` (a live walk of `task-data/` is slow)
or refresh the snapshot.

```python
import requests
from umbra_py import CatalogIndex, download_item, geocode_place

bbox, name = geocode_place("Hartsfield-Jackson Atlanta International Airport")
print(name, bbox)

with CatalogIndex.from_release() as index:
    items = list(index.search(bbox=bbox, product_types=["CPHD"], limit=5))

assert items, "no CPHD in this box — try a wider place, --area, or omit --local"
href = items[0].asset_href("CPHD")
head = requests.head(href, allow_redirects=True, timeout=60)
head.raise_for_status()
nbytes = int(head.headers["Content-Length"])
print(items[0].id, f"{nbytes / (1024**3):.1f} GiB")

# Multi-tens-of-GiB: download only after the size check.
download_item(items[0], dest_dir="./cphd", assets=["CPHD"])
# stop — hand the .cphd to the former (MatX: cphd_to_sarbp_input.py → sarbp)
```

MCP is the same verbs: `search_catalog(place=…, products=["CPHD"])` then
`download_asset(…, asset="CPHD", confirm=False)` to size-check,
`confirm=True` to pull.

Then the former, unchanged. For MatX `sarbp`:

```bash
python cphd_to_sarbp_input.py ./cphd/*.cphd --image-size 8192 --aperture-angle 1.0 -o input_8k.sarbp
./examples/sarbp input_8k.sarbp -o output_image.raw
```

## CPHD + SICD pair for image formers (e.g. FastSAR)

Some formers need both files from **one** collect: the CPHD phase history
and the vendor SICD grid.
[FastSAR](https://github.com/saulpingerman/FastSAR) reads that pair with
`fastsar.io.read_cphd(..., sicd=)`. umbra-py searches the catalog and
downloads the two assets. FastSAR forms the image. FastSAR 0.2.0 can also
form from the CPHD alone — see the next section.

Search by place or by bbox, then check sizes. Open CPHD is large (often
multi-GiB, sometimes tens of GiB), and the SICD next to it is large too.
`--place` is a Nominatim rectangle and cannot be combined with `--bbox`.
`--product CPHD` keeps collects that expose phase history; the `assets`
line on a hit should also list `SICD` before you download the pair.
`--product` is "any of these", so repeating it does not require both.

```bash
umbra index fetch

# --place is a Nominatim rectangle. --bbox is min_lon,min_lat,max_lon,max_lat.
umbra search --local --product CPHD --place "Panama Canal" --limit 5
# umbra search --local --product CPHD --bbox -79.61,8.95,-79.55,9.00 --limit 5

# No `umbra head` verb. `umbra info <url> --json` lists each product `url`;
# HEAD those (Content-Length) before fetching.

# One item, both products. <item-url> is the `url` line from search:
# a *.stac.v2.json sidecar or a legacy *_METADATA.json.
# --asset is repeatable; name both so the default does not pull every product.
umbra download <item-url> --asset CPHD --asset SICD --dest ./pair
```

```python
import fastsar

col = fastsar.io.read_cphd("pair/..._CPHD.cphd", sicd="pair/..._SICD.nitf")
# FastSAR forms the image from col. umbra-py finished at the download.
```

The library call for the same pair is
`download_item(item, dest_dir="./pair", assets=["CPHD", "SICD"])`.

## CPHD to a north-up COG (FastSAR 0.2.0, then umbra convert)

[FastSAR 0.2.0](https://pypi.org/project/fastsar/0.2.0/)
([source](https://github.com/saulpingerman/FastSAR)) forms an image from a
frequency-domain CPHD and writes a SICD or a SIDD. `process_cphd` is that
one call. It does not need sarpy. Umbra spotlight CPHD is one of the
collections it is checked against. umbra-py does not form the image, run
backprojection, or preserve phase through the step below.

```python
import fastsar

fastsar.process_cphd("scene_CPHD.cphd", "scene_SICD.nitf")
```

The default product is a complex **slant-plane** SICD (`Grid.Type` PLANE,
`ImagePlane` SLANT), not Umbra's published RGAZIM / PFA SICD. Options
(area, plane, autofocus, weighting) are FastSAR's; see its
[product options](https://github.com/saulpingerman/FastSAR/blob/v0.2.0/docs/product-options.md).
Install FastSAR beside umbra-py (`pip install fastsar`). It is not an
umbra-py extra.

`umbra convert` does not read the CPHD. It reads the SICD FastSAR just
wrote. The default command calls `sicd_to_geocoded_cog`: amplitude only,
phase discarded, north-up EPSG:4326 cloud-optimized GeoTIFF, flat-earth HAE.
That is not an interferogram. `--calibrate` and `--noise-model measured`
still need a `Radiometric` block; `sicd_calibration_types()` says whether
the file has one (the SICD formed in the check below had none).

```bash
umbra convert scene_SICD.nitf scene_geocoded.tif
```

Checked with FastSAR 0.2.0 on one public Umbra spotlight CPHD (the search
below). `process_cphd` wrote a slant-plane SICD, and the default
`umbra convert` wrote an EPSG:4326 COG whose footprint covers that collect.
Pixels outside the slant image are nodata. The GeoTIFF carries
`Contains Umbra open data, licensed under CC BY 4.0.` A figure made from it
still needs the year notice in [Citing](../citing.md)
(`SAR-derived data © [YEAR] Umbra Lab, Inc.`).

Open CPHD ranges from about a tenth of a gigabyte to tens of gigabytes.
`--place` is a Nominatim rectangle and cannot be combined with `--bbox`.
`--start` / `--end` prune by acquisition date. Size-check the CPHD href
before downloading; there is no `umbra head` verb.

```bash
umbra index fetch

# Illustration only. This day returned two CPHDs (about 140 MB and 540 MB).
umbra search --local --product CPHD \
  --place "Tanna Island, Vanuatu" --start 2023-09-11 --end 2023-09-11 --limit 5

# HEAD the CPHD url from `umbra info <item-url> --json` (Content-Length).

# A missing ./cphd is written as a file. Create the directory first.
mkdir -p ./cphd
umbra download <item-url> --asset CPHD --dest ./cphd

# FastSAR forms the image. umbra-py does not.
python -c 'import fastsar; from pathlib import Path; fastsar.process_cphd(next(Path("./cphd").glob("*.cphd")), "scene_SICD.nitf")'

# Amplitude COG. Phase is discarded.
umbra convert scene_SICD.nitf scene_geocoded.tif
```

```python
import fastsar
from pathlib import Path

from umbra_py import CatalogIndex, download_item, geocode_place, sicd_to_geocoded_cog

bbox, name = geocode_place("Tanna Island, Vanuatu")
print(name, bbox)

with CatalogIndex.from_release() as index:
    items = list(
        index.search(
            bbox=bbox,
            product_types=["CPHD"],
            start="2023-09-11",
            end="2023-09-11",
            limit=5,
        )
    )

assert items, "no CPHD in this box — widen the date or the place"
Path("./cphd").mkdir(parents=True, exist_ok=True)
downloaded = download_item(items[0], dest_dir="./cphd", assets=["CPHD"])
fastsar.process_cphd(downloaded[0], "scene_SICD.nitf")  # FastSAR writes the SICD
sicd_to_geocoded_cog("scene_SICD.nitf", "scene_geocoded.tif")  # amplitude only
```

## Measure a point target in a SICD

A corner reflector, a transponder, or any bright isolated scatterer can be
measured in an Umbra SICD: its peak, the -3 dB impulse-response width in
range and cross-range, the sidelobe ratios, and a radar cross-section. umbra-py
finds, size-checks, and downloads the SICD (the recipe above). It does not
read SICD pixels into xarray (`to_xarray` is for GEC rasters), has no
point-target tool, and does not form or register images. [sarpy](https://github.com/ngageoint/sarpy)
reads the complex pixels and numpy does the measuring.

Use the SICD, not the GEC. Open GEC is 8-bit and display-scaled with a floor
at DN 1 ([Limitations](limitations.md#radiometry-on-the-open-archive)), so a
bright target compresses and its sidelobes cannot be read. Open SICDs range
from about 0.1 GB to over 20 GB (a sample of 80 canonical SICDs had a median
near 2 GB), so size-check first.

The program takes the SICD path, finds the brightest pixel (or a `row, col`
you pass), cuts a 64-pixel chip around the local maximum, zero-pads its
spectrum 16 times to read sub-pixel positions, and reports:

- `irw_*_m`: the -3 dB width along range and cross-range, in metres, next to
  the width the SICD states in `Grid.*.ImpRespWid`.
- `pslr_*_db`: the peak sidelobe ratio, the highest sidelobe outside the first
  nulls relative to the peak.
- `islr_*_db`: a one-dimensional integrated sidelobe ratio along the same cut,
  the power outside the first nulls over the power inside them. It depends on
  the chip size.
- `rcs_dbsm`: the pixel's power times the SICD's own `Radiometric.RCSSFPoly`,
  only when the SICD carries that polynomial (most open SICDs from 2023 onward
  do; see [Limitations](limitations.md#radiometry-on-the-open-archive)).

The brightest pixel in a scene is often an extended scatterer, not a point
target. When you know where the reflector is, pass its pixel, or turn its
latitude and longitude into a pixel with `pixel_at`, which uses the SICD's own
ground-to-image projection.

```python
"""Measure a point target in an Umbra SICD: peak, -3 dB width, PSLR, ISLR, RCS.

umbra-py finds and downloads the SICD; sarpy reads it; numpy measures it.
"""

import sys

import numpy as np
from sarpy.io.complex.converter import open_complex

HALF = 32  # chip half-width, pixels
UP = 16  # FFT zero-pad factor for sub-pixel measurement


def upsample(chip, up):
    n0, n1 = chip.shape
    spec = np.fft.fftshift(np.fft.fft2(chip))
    padded = np.zeros((n0 * up, n1 * up), complex)
    s0, s1 = (n0 * up - n0) // 2, (n1 * up - n1) // 2
    padded[s0 : s0 + n0, s1 : s1 + n1] = spec
    return np.fft.ifft2(np.fft.ifftshift(padded)) * up * up


def width_3db(cut_db, step):
    """Full width, in the units of `step`, where the main lobe is within 3 dB of the peak."""
    k = int(np.argmax(cut_db))
    level = cut_db[k] - 3.0
    lo = k
    while lo > 0 and cut_db[lo] > level:
        lo -= 1
    hi = k
    while hi < len(cut_db) - 1 and cut_db[hi] > level:
        hi += 1

    def crossing(a, b):
        return a + (level - cut_db[a]) / (cut_db[b] - cut_db[a]) * (b - a)

    return (crossing(hi, hi - 1) - crossing(lo, lo + 1)) * step


def main_lobe_edges(cut_db):
    """Indices of the first null on each side of the peak."""
    k = int(np.argmax(cut_db))
    edges = []
    for sign in (-1, 1):
        i = k
        while 0 < i < len(cut_db) - 1 and cut_db[i + sign] < cut_db[i]:
            i += sign
        edges.append(i)
    return edges


def pslr_islr_db(cut_db):
    """Peak sidelobe ratio and 1-D integrated sidelobe ratio of one cut, in dB."""
    k = int(np.argmax(cut_db))
    lo, hi = main_lobe_edges(cut_db)
    power = 10 ** (cut_db / 10)
    side = np.concatenate([power[:lo], power[hi + 1 :]])
    if side.size == 0:
        return np.nan, np.nan
    pslr = 10 * np.log10(side.max() / power[k])
    islr = 10 * np.log10(side.sum() / power[lo : hi + 1].sum())
    return pslr, islr


def measure(path, row=None, col=None):
    reader = open_complex(path)
    sicd = reader.get_sicds_as_tuple()[0]
    nr, nc = reader.get_data_size_as_tuple()[0]
    if row is None:  # brightest pixel of a decimated look at the whole scene
        step = max(1, max(nr, nc) // 2048)
        amp = np.abs(reader[0:nr:step, 0:nc:step, 0])
        r0, c0 = np.unravel_index(np.argmax(amp), amp.shape)
        row, col = r0 * step, c0 * step
    r0, c0 = max(0, row - 4), max(0, col - 4)
    win = np.abs(reader[r0 : min(nr, row + 5), c0 : min(nc, col + 5), 0])
    dr, dc = np.unravel_index(np.argmax(win), win.shape)
    row, col = r0 + dr, c0 + dc
    rs, cs = max(0, row - HALF), max(0, col - HALF)
    chip = np.asarray(reader[rs : min(nr, row + HALF), cs : min(nc, col + HALF), 0])
    db = 20 * np.log10(np.abs(upsample(chip, UP)) + 1e-12)
    pr, pc = np.unravel_index(np.argmax(db), db.shape)
    pslr_r, islr_r = pslr_islr_db(db[:, pc])
    pslr_c, islr_c = pslr_islr_db(db[pr, :])
    out = {
        "pixel": (int(row), int(col)),
        "irw_range_m": width_3db(db[:, pc], sicd.Grid.Row.SS / UP),
        "irw_cross_range_m": width_3db(db[pr, :], sicd.Grid.Col.SS / UP),
        "pslr_range_db": float(pslr_r),
        "pslr_cross_range_db": float(pslr_c),
        "islr_range_db": float(islr_r),
        "islr_cross_range_db": float(islr_c),
        "sicd_row_impresp_m": sicd.Grid.Row.ImpRespWid,
        "sicd_col_impresp_m": sicd.Grid.Col.ImpRespWid,
    }
    llh = sicd.project_image_to_ground_geo((float(row), float(col)))
    out["lat_lon_hae"] = tuple(float(x) for x in llh)
    rad = sicd.Radiometric
    if rad is not None and rad.RCSSFPoly is not None:  # absolute RCS only if the SICD says how
        x = (row - sicd.ImageData.SCPPixel.Row) * sicd.Grid.Row.SS
        y = (col - sicd.ImageData.SCPPixel.Col) * sicd.Grid.Col.SS
        peak_power = float(np.abs(chip).max() ** 2)
        out["rcs_dbsm"] = float(10 * np.log10(rad.RCSSFPoly(x, y) * peak_power))
    return out


def pixel_at(path, lat, lon, hae=None):
    """Fractional (row, col) of a ground point, from the SICD's own projection."""
    sicd = open_complex(path).get_sicds_as_tuple()[0]
    hae = sicd.GeoData.SCP.LLH.HAE if hae is None else hae
    row, col = sicd.project_ground_to_image_geo([lat, lon, hae])[0]
    return float(row), float(col)


if __name__ == "__main__":
    for key, value in measure(sys.argv[1]).items():
        print(f"{key:>22}: {value}")
```

Checked 2026-12-02 on two open SICDs, `2023-10-25-15-20-01_UMBRA-05` (127 MB)
and `2023-09-22-01-49-50_UMBRA-04` (192 MB), at a point-like scatterer found
by screening local maxima whose widths matched the SICD's stated widths:

| SICD | -3 dB width, range / cross-range | SICD states | PSLR, range / cross-range | RCS |
| --- | --- | --- | --- | --- |
| `UMBRA-05` pixel (3035, 133) | 1.076 m / 1.428 m | 1.082 m / 1.410 m | -11.7 dB / -13.1 dB | 33.6 dBsm |
| `UMBRA-04` pixel (1450, 3541) | 0.608 m / 1.051 m | 0.608 m / 1.091 m | -13.3 dB / -9.6 dB | 20.1 dBsm |

A synthetic uniform-spectrum response at 80% of the band measured a 1.109
pixel width against the exact 1.1075, and a -13.26 dB sidelobe, the textbook
value for uniform weighting. `pixel_at` on the peak's own latitude and
longitude returned the peak pixel to within 0.001 pixel. These checks show that the
code measures a point response correctly. They are not a statistic about
Umbra's impulse response, and the RCS arithmetic is the SICD's standard use of
`RCSSFPoly`, not a validation against a reference reflector: an absolute RCS
is only as good as the metadata behind it. `sarkit.sicd.NitfReader` also
opens these files if you prefer it to sarpy.

## SICD to native-grid intensity (for flowt and similar models)

Some despecklers and other single-look models want linear intensity
(`|SLC|^2`) on the product's own slant-plane grid, as a float32 `.npy`.
[flowt-despeckler](https://github.com/W-H-Mitchell/flowt-despeckler)
(MIT License) is one of them. It rejects Umbra GEC, any geocoded or
multilooked product, amplitude, and dB. umbra-py finds, size-checks, and
downloads the SICD (the recipe above). It does not read SICD pixels into
xarray (`to_xarray` is for GEC rasters), has no intensity-`.npy` writer,
and does not despeckle. [sarpy](https://github.com/ngageoint/sarpy) reads
the complex pixels and numpy writes `|z|^2`.

Do not run `umbra convert` or `sicd_to_geocoded_cog` first: those geocode
and write amplitude, which correlates the speckle. `sicd_to_amplitude_geotiff`
/ `umbra convert --slant-plane` stay in the slant plane, but they write
`|z|` or dB, not `|z|^2`, and the file is a GeoTIFF, not the `.npy` the
loader reads. Open GEC is 8-bit, display-scaled, and resampled
([Limitations](limitations.md#radiometry-on-the-open-archive)).

The open archive has named spotlight SICD campaigns at Melbourne
(Australia, not Melbourne, Florida, which has no open scenes), Panama, and
Kourou. `area=Melbourne` matches the task folder; `area=Melbourne, Florida`
is a geocode and returns nothing. A bbox around the same ground can include
later UUID collects, some of them 2-look. When `sar:looks_azimuth` is
present and greater than 1, skip the item: flowt treats every input as one
look. Legacy sidecars often omit the field; treat a missing value as
probably single-look, and check a flat patch if it matters. No published
scene ids, so these named stacks are not claimed to be the scenes used to
train or test the model. Open SICDs can be large (named Melbourne and
Kourou samples were under 1 GB; some Panama City SICDs exceeded 10 GB), so
size-check first.

```bash
# Named campaign. This is not Melbourne, Florida (0 scenes).
curl -sG https://api.umbra-py.space/search \
  --data-urlencode "area=Melbourne" \
  --data-urlencode "product_types=SICD" --data-urlencode "canonical=true" \
  --data-urlencode "limit=5"

# CLI, after umbra index fetch
umbra search --local --area Melbourne --product SICD --limit 5
umbra download <item-url> --asset SICD --dest ./sicd --max-bytes 2000000000
```

```python
import requests
from umbra_py import CatalogIndex

session = requests.Session()
session.headers.update({"User-Agent": "my-intensity-prep/1.0 (you@example.org)"})

# After `umbra index fetch`, CatalogIndex() opens the local snapshot.
# CatalogIndex.from_release() downloads that snapshot first.
with CatalogIndex.from_release() as index:
    items = list(index.search(area="Melbourne", product_types=["SICD"], canonical=True, limit=5))
# Skip 2-look items when the field is present
items = [it for it in items if it.properties.get("sar:looks_azimuth") in (None, 1, 1.0)]
href = items[0].asset_href("SICD")
nbytes = int(session.head(href, timeout=30).headers["Content-Length"])
print(items[0].id, f"{nbytes / 1e9:.2f} GB")
```

`download_item(items[0], dest_dir="./sicd", assets=["SICD"], max_bytes=2000000000)`
writes the NITF after that size check. `--max-bytes` is the same cap on
`umbra download`.

Then write the intensity array. `window` is an optional
`(row, col, height, width)` crop on the native grid. `calibration` is
optional: flowt accepts any linear scale, so raw `|z|^2` is enough. Most
open SICDs from 2023 onward carry the scale-factor polynomials
([Limitations](limitations.md#radiometry-on-the-open-archive)).

```python
"""SICD to native-grid linear intensity for flowt (or any |SLC|^2 model).

umbra-py finds, size-checks and downloads; sarpy reads; numpy writes |z|^2.
Do not geocode, multilook, or run umbra convert first.
"""

import numpy as np
from sarpy.io.complex.converter import open_complex


def sicd_to_intensity(path, window=None, calibration=None):
    """Return a float32 array of linear intensity on the SICD's own grid.

    window is (row, col, height, width) in pixels, or None for the whole scene.
    calibration is None (raw |z|^2) or one of "sigma0", "beta0", "gamma0", "rcs".
    flowt accepts any linear scale; raw |z|^2 is enough.
    """
    reader = open_complex(path)
    sicd = reader.get_sicds_as_tuple()[0]
    nr, nc = reader.get_data_size_as_tuple()[0]
    if window is None:
        r0, c0, h, w = 0, 0, nr, nc
    else:
        r0, c0, h, w = window
    z = np.asarray(reader[r0 : r0 + h, c0 : c0 + w])
    intensity = (np.abs(z).astype(np.float64) ** 2).astype(np.float32)
    if calibration is not None:
        attr = {
            "sigma0": "SigmaZeroSFPoly",
            "beta0": "BetaZeroSFPoly",
            "gamma0": "GammaZeroSFPoly",
            "rcs": "RCSSFPoly",
        }[calibration]
        rad = sicd.Radiometric
        if rad is None or getattr(rad, attr, None) is None:
            raise SystemExit(f"this SICD cannot be calibrated to {calibration}")
        rows, cols = np.arange(r0, r0 + h), np.arange(c0, c0 + w)
        rr, cc = np.meshgrid(rows, cols, indexing="ij")
        x = (rr - sicd.ImageData.SCPPixel.Row) * sicd.Grid.Row.SS
        y = (cc - sicd.ImageData.SCPPixel.Col) * sicd.Grid.Col.SS
        intensity = (intensity * np.asarray(getattr(rad, attr)(x, y))).astype(np.float32)
    return intensity


# intensity = sicd_to_intensity("scene_SICD.nitf")
# np.save("intensity.npy", intensity)
```

Checked 2026-12-07 on the open SICD `2023-10-25-15-20-01_UMBRA-05` (127 MB,
3675 x 4312, `RE32F_IM32F`, RGAZIM, slant-plane, uniform weighting). The
full array was a C-contiguous float32 `.npy` (63.4 MB); every pixel was
`> 0`; the median was 8.59 and the max was 2.92e5. All four calibrations
(sigma0, beta0, gamma0, rcs) were present. A `--window 1600,1600,256,256`
tile bit-matched the same window of the full array. Optional sigma0 on
that tile had a median of 0.0305 (about -15.2 dB). A 256-pixel tile of a
second SICD, `2023-09-22-01-49-50_UMBRA-04`, converted the same way.
Hosted `GET /search?area=Melbourne&product_types=SICD&canonical=true` on
the index built 2026-11-30 returned the named-task hits (no geocode
fallback) and a SICD href.

Keep the line *Contains Umbra open data, licensed under CC BY 4.0.*
([Citing](../citing.md)).

## After download

- **[sarpy](https://github.com/ngageoint/sarpy)** — reference SICD / CPHD
  reader. [sarkit](https://github.com/ValkyrieSystems/sarkit) reads SICD too.
  A point-target measurement with either is
  [above](#measure-a-point-target-in-a-sicd); a native-grid intensity
  `.npy` is
  [above](#sicd-to-native-grid-intensity-for-flowt-and-similar-models).
  Calibrated numbers are only as good as the file's `Radiometric` metadata.
- **GPU backprojection (not in umbra-py).** NVIDIA
  [MatX `sar_bp` / `sarbp`](https://github.com/NVIDIA/MatX/tree/main/examples/sarbp)
  forms an image from CPHD on the GPU after a sarpy-based
  `cphd_to_sarbp_input.py` conversion. umbra-py only gets the `.cphd` onto
  disk.
- **CPHD + SICD pair (not in umbra-py).**
  [FastSAR](https://github.com/saulpingerman/FastSAR)
  `read_cphd(..., sicd=)` reads both files from one collect. umbra-py
  downloads that pair; FastSAR forms the image. FastSAR 0.2.0
  `process_cphd` forms from the CPHD alone and writes a SICD;
  `umbra convert` can then geocode amplitude (phase discarded).
- **PFA → range-Doppler (not in umbra-py).** Piyush S. Agram, [*Modifying
  Range-Doppler geometry frameworks to process Spotlight SAR imagery in
  Polar Format*](https://arxiv.org/abs/2503.07889) (2025), with public
  proof-of-concept code at
  [piyushrpt/PFA2RDAgeometry](https://github.com/piyushrpt/PFA2RDAgeometry),
  validated on an Umbra SICD.
- **[isce3](https://github.com/isce-framework/isce3)** — no SICD reader
  today; its geometry is range-Doppler, not PFA. Ingest of these files is
  that project's problem, not a convert flag here.

## Related

- [Limitations](limitations.md) — convert is amplitude; this is not an
  InSAR toolbox.
- [Convert](../reference/convert.md) — the amplitude / geocode path, when
  you *do* want a map-ready GeoTIFF.
- [Notebook 07](notebooks.md) — SICD → amplitude GeoTIFF (phase discarded).
- [Used in research](research.md) — ISR / amplitude chips, and a
  native-grid intensity path for models such as flowt; a different product
  from a complex stack.
