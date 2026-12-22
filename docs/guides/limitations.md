# Limitations

Honest bounds on what v0.1.0 will and will not do. Silent errors are easy in
SAR; this page is the list of things the library refuses, approximates, or
has not yet checked on real products.

## Not an InSAR toolbox

`SICD` and `CPHD` are classified and downloadable. That is the whole
phase-preserving path in umbra-py: **search, size-check, download, stop.**

`CPHD` is compensated phase history for **formation elsewhere** (a GPU
backprojector, a custom former, sarpy). umbra-py does not form an image
from it and does not run backprojection. `umbra convert` does not read
CPHD. A former that writes a SICD can be geocoded afterwards; that step
still detects amplitude and drops phase.
[FastSAR 0.2.0](https://github.com/saulpingerman/FastSAR) `process_cphd` is
one such former — see
[Complex products (SICD/CPHD)](complex-downstream.md).

`umbra convert` detects **amplitude** from SICD and writes a geocoded
GeoTIFF — the phase is discarded. There is no interferogram, no
coherence, no perpendicular-baseline filter, and no PFA → range-Doppler
rewrite.

Open Umbra SICDs are **spotlight / RGAZIM / Polar Format (PFA)**, not
Capella-style RGZERO stripmap. A processor that only ingests RGZERO should
reject them. If you need the complex pixels, download the SICD (or CPHD)
and hand it to [sarpy](https://github.com/ngageoint/sarpy) or another
downstream tool — see [Complex products (SICD/CPHD)](complex-downstream.md).

## Radiometry on the open archive

Most of Umbra's **open** SICDs from 2023 onward carry a `Radiometric` block:
RCS, sigma0, beta0 and gamma0 scale factors and an absolute noise polynomial.
A minority of early 2023 products do not. In a random sample of 240 canonical
open SICDs (60 per acquisition year, 2023 to 2026, from the index built
2026-11-30, read 2026-12-02 with `preflight.sicd_capabilities`), 235 had an
RCS scale factor and 234 an absolute noise polynomial; the 5 with no scale
factor at all were all acquired in 2023. Ask the product with `umbra preflight`
or `sicd_calibration_types` before relying on it. The sample is not a census.

- `--calibrate sigma0|beta0|gamma0|rcs` **refuses** when the product cannot
  support it. It does not invent a scale factor.
- `--noise-model measured` **refuses** when there is no `ABSOLUTE` `NoisePoly`.
- `--noise-model estimated` / `estimated-range` infer a floor from the
  scene's dark tail. The arithmetic is tested on synthetic data. Open SICDs
  that state an absolute floor are the product to compare them against
  (`umbra convert --noise-check`); this page does not report such a
  comparison.

A published `GEC` is already a geocoded GeoTIFF. Its pixels are relative
amplitude, not a calibrated backscatter coefficient. Open GEC is 8-bit
display-scaled data with a floor at DN 1. Most open GECs tag nodata 0, but
not all: in a 99-scene canonical sample from the index built 15 Dec 2026,
93 had `nodata 0` and 6 had no nodata tag set. Mask nodata before a
threshold or a statistic, and use SICD or CSI when dynamic range matters.

## GEC geolocation

Umbra states 8 m CE90 absolute positional accuracy for its products
(Umbra Product Guide / UP42). NASA's CSDA Umbra SAR Quality Assessment
Report (Rev 001, effective 9 Feb 2026) measured corner reflectors on
2024–2025 Spotlight SICD scenes at Rosamond and Oklahoma and reported an
absolute location error of about 16.4 m ± 13.6 m (5.3 m ± 4.6 m range,
14.6 m ± 13.7 m azimuth), with some errors exceeding 50 m, and rated
geometric performance "basic". That is a measurement of those scenes;
your scene may differ.

A GEC is "Geocoded Ellipsoid Corrected to WGS-84": the SICD projected
onto a single flat height plane, not terrain-corrected. On the 3 Mar 2023
Newcastle scene (`33e5c1c8-9b5f-56e4-b316-a7e30f99b464`), the published
GEC matches `umbra convert`'s default flat projection to under 1 m.

At steep (near-nadir) incidence, a height error magnifies into a
cross-track (range) position shift. At 25.9° incidence, 1 m of height
error shifts a pixel by about 2.1 m (`cot(incidence)`) along range, so
relief or a reference-height offset shows up as a cross-track shift.
Flatter incidence angles are much less sensitive.

umbra-py reads and downloads the GEC. It does not correct, register,
coregister, or validate geolocation. To shift one scene against a
reference you trust (for example OSM roads or another image), use the
rasterio recipe in
[Replace your crawler](../replace-crawler.md#hand-a-gec-to-rasterio-for-a-user-side-shift).

`umbra convert --dem auto --geoid auto` re-geocodes a SICD onto a DEM
using the SICD's own geometry. On the Newcastle scene that moved the
image about 80 m relative to the published GEC, without ground-truth
validation — check against a reference before relying on it.

Open GECs are rotated rasters: 99 of 99 sampled canonical GECs from the
15 Dec 2026 index had non-zero affine rotation terms, not north-up.

## Search is a crawl unless you fetch the index

There is no STAC API on the open bucket. `UmbraCatalog.search` paginates S3
listings and is slow on an unconstrained query — that is why
`umbra index fetch` / `CatalogIndex.from_release()` exist, and why the
community `umbra serve --public` host exists (see [Deploy](../deploy.md)).
Prefer `--local` for anything you will run more than once.

`area=` on the library and the CLI is a task-directory name, not a geocoded
place. `--place` geocodes via Nominatim to a **rectangle**, so it can include
nearby ground outside the named place. `GET`/`POST /search` and `/sites` (and
the MCP tools `search_catalog` and `find_repeat_sites`) fall back to that
geocoder when `area=` matches no task name and no bbox or polygon was given.
The response then says `matched_by: geocode`. A name Nominatim does not know
is an empty result with `hint` `no task named X; try place= or bbox=`. When
the geocoder is busy or unreachable, that same empty result (HTTP 200 on
`/search` and `/sites`) carries `hint` `no task named X; geocoding was unavailable`.
A task-name hit is unchanged. The resolved box is cached in-process, including
on a local `umbra serve`, so the next page does not call Nominatim again.
The rectangle for a small town or a landmark can also be too small to touch
any footprint; pad it and pass `bbox`
([city-list manifest](../replace-crawler.md#reproduce-a-datasets-umbra-scenes-from-a-city-list)).

The index is what Umbra has published, rebuilt weekly. `umbra index info`
(and `index_stats`) report `built_at` and `end`, the newest plausible
acquisition. As of 2026-10-14 the published snapshot was built 2026-10-08
and its newest plausible acquisition is 2026-09-13 (Nepal disaster coverage).
Umbra open data arrives in irregular batches. A gap of weeks between that
acquisition and today is normal, and it is not an umbra-py lag.

A few upstream items carry impossible future dates (a `task-data` collect
dated 2036-07-24, and others in 2035). `umbra index build` quarantines a
datetime before 2018-01-01 or more than a day after the build and reports
how many in `quarantined_future_count` — those rows are not in the index.
A datetime that is after the item's own `properties.created`, or after
`built_at` when `created` is missing, but still inside that window is kept,
flagged `datetime_suspect`, and left out of `end`, `rank_by=recency`, and
other latest-pass selections. The datetime is not rewritten.

## Open-data timestamps are not delivery latency

The catalog index (schema version 6) stores two times beside `datetime`,
the acquisition time:

- `created` is STAC `properties.created` when the sidecar has it. Legacy
  `_METADATA.json` collects do not. `created` minus `datetime` is the lag
  until Umbra generated the STAC record, not tasking delivery latency.
- `published` is the S3 `LastModified` of the sidecar object. The crawl
  already sees it in `ListObjectsV2`, so filling it costs no extra request.
  It is when that object appeared in the public bucket.

Open data is a curated, batch-published subset. A task's collects can land
in the bucket together, weeks after they were acquired. Neither field is a
commercial delivery-latency measurement. `umbra serve` passes `created`
through as `properties.created` and `published` as
`properties["umbra-py:published"]`.

## Zero scenes is a normal answer

A search that returns nothing is usually the true answer, not a broken query.
The archive is tasking-driven and published in irregular batches: on the index
built 2026-11-30, 17,280 scenes from 11,785 unique captures over about 3.9
years, which is sparse. It does not follow cities. For example, no open scene
touches the Hermosillo, Mexico box -111.15,28.915,-110.79,29.275, and the
nearest is about 208 km away (checked 2026-12-02).

Before concluding there is no coverage, check these things:

- **The box.** Pad a town-sized Nominatim box to about 0.08 degrees. The hosted
  `area=` geocode fallback and `--place` use the raw rectangle and do not pad
  it (Centerfield, Utah returns 0 raw and 204 scenes padded).
- **The product.** GEC and SICD are both present for most scenes, so a GEC
  filter rarely hides a scene that a SICD filter would show.
- **The index date.** `/healthz` reports `built_at`; the archive grows in
  batches.
- **Ambiguous place names.** Bare hosted `area=Dartmouth` geocodes to
  Dartmouth College, New Hampshire, and returns 0 scenes.
  `area=Dartmouth, Devon` (or `Dartmouth, UK`) resolves to Dartmouth, Devon
  and returns the two items for the 1 Jul 2025 collect. Add a region or
  country, or pass an explicit `bbox`. `umbra search --place` uses the same
  Nominatim hit.

If it is still zero, [Is my area covered?](../quickstart.md#is-my-area-covered)
finds the nearest open scene. umbra-py cannot task a collect. Umbra's
commercial archive is separate (`umbra search --token`, see the next section), and other free SAR sources are outside this project.

## Canopy is the same interface, not a live-verified client

`UmbraCatalog(token=...)` / `umbra search --token` posts to Canopy's STAC
API. The client is built to the STAC API standard and tested against a
mock. Request/response shapes have not been confirmed against the live
API; `product_types` and `area` are still applied client-side.

## Convert is a toolkit, not MultiRTC

Terrain orthorectification, four RTC models (including a plane-wave
image-space "facet" approximation of Small 2011), speckle filters, and
clipping all ship. They are exercised offline with fakes and synthetic
arrays. They have not been cross-checked against
[MultiRTC](https://github.com/MultiSAR/MultiRTC). Over extreme relief, or
when you need a survey-grade RTC product, compare before you publish numbers.

## Community STAC API, not an Umbra product

Umbra's open catalog is still a static tree with no official search API.
`umbra serve --public` ([https://api.umbra-py.space/](https://api.umbra-py.space/))
is an unofficial community instance: STAC search + MCP on one URL,
on-demand artifact routes off so this host does not proxy rasters, a
per-client rate limit, and CC-BY license headers.
Product `href`s point at Umbra's public bucket — stream them yourself.
Baked thumbnails are the exception: `GET /artifacts/thumbnail/{item_id}.png`
serves a PNG already on the host, and an item with a bake advertises it as
`assets.thumbnail`. An item with no bake has no thumbnail; show a
placeholder. See [Hosted API limits](../hosted-limits.md).
A browser `fetch()` of `GET /search` is
[From a browser](../replace-crawler.md#from-a-browser); open data is published
in batches, so a last-7-days or last-30-days query is usually empty.
Do not set a Canopy token or a model key on that instance. See
[Deploy](../deploy.md).

## AI is opt-in and never implicit

`umbra ask`, `describe`, `embed`, and `change --narrate` call a model only
when you invoke them and have configured a key. Model output is re-validated
or provenance-stamped; it never becomes a coordinate, URL, or filter on its
own. The core search / download / render path never calls a model.

## What to read next

- [Complex products (SICD/CPHD)](complex-downstream.md) — phase-preserving
  handoff: index → search → HEAD → download → stop.
- [Quickstart](../quickstart.md) — the five-minute path (GEC / convert).
- [Install](../install.md) — which extra you need.
- [`.github/TODO.md`](https://github.com/reesehammer/umbra-py/blob/main/.github/TODO.md)
  — follow-ons that were scoped out of merged PRs on purpose.
