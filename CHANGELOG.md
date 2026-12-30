# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Entries are user-facing: what a consumer can do now, or what broke. Design
rationale lives in the PR; pre-0.1.0 development history lives in git.

## [Unreleased]

### Fixed
- Read-only SQLite opens build a `file:` URI that Windows can parse
  (`file:///C:/Users/me/catalog.db?mode=ro`), including paths with spaces,
  `#`, `?`, or `%`. UNC paths use an empty authority
  (`file:////server/share/catalog.db`). Thumbnail sidecar counts, thumbnail
  merges, and the search R-tree attach use the same URI, so a drive-letter
  path no longer becomes `file:C%3A/...`.
- The search R-tree sidecar builds on Windows. Flushing the temp file no
  longer fails with `[Errno 9] Bad file descriptor`.
- Showcase, gallery, demo, and PMTiles HTML pages are written as UTF-8, so
  Windows no longer raises `UnicodeEncodeError` on the map and gallery
  symbols those pages contain.
- Local `umbra serve` still answers `HEAD /artifacts/thumbnail/{id}.png`
  with HTTP 405. FastAPI 0.170 / Starlette 1.11 otherwise treat that GET
  route as HEAD-capable; the dedicated empty-body HEAD handler stays
  public-only.
- The replace-crawler canary accepts `assets.thumbnail` on hosted search
  results. From 2026-11-12 the daily check failed because items in the Nepal
  GEC example that have a baked preview also carry that key, which is not a
  product file and is not in the v2 product-key list. The snippets already
  printed valid `assets.gec.href` values. Filename-style v1 keys, a missing
  `gec` asset, and an empty result still fail the check.
- The docs home panel shows `counting_since` in Pacific time, so `2026-11-21T00:24:29Z` reads Nov 20, 2026 on the search total and the top-places heading.
- An unknown or revoked `Bearer umbra_` key on the hosted API spends the anonymous per-IP limit before HTTP 401. A key database that cannot be read leaves anonymous traffic, `/healthz`, and `/livez` up; a keyed request and `POST /keys` return HTTP 503. `umbra keys revoke --created` reports an error when that timestamp matches more than one active key.

### Added
- CI runs the core offline test suite on Windows (Python 3.12, no native GIS extras). The install guide and README note that the core Windows install is pure Python and that this suite is tested in CI on Windows.
- Hosted API keys are easier to find. The public STAC landing page says anonymous use is limited and a free key raises that limit, and it links to the [API keys](https://umbra-py.space/hosted-limits/#api-keys) docs and `POST /keys`. Anonymous HTTP 429 responses, and anonymous responses whose `X-RateLimit-Remaining` is at or below 4 (one quarter of the burst of 16), send that docs URL as `Link: rel="help"` beside the existing license link. `GET /keys` explains how to `POST` for a key. The umbra-py client, `umbra keys request`, and the hosted MCP smoke check include `umbra keys request --email` when the hosted API returns 429.
- Documentation now records GEC geolocation bounds, static STAC coverage versus the weekly parquet, a user-side rasterio shift recipe, a stem-to-scene manifest recipe, UniSAR-7M / DINOSAR, and that `to_stack` resamples onto a shared grid. Convert help no longer describes DEM+geoid placement as survey-grade.
- `umbra serve --public` writes one `http_request` JSON line per request. A valid, active API key adds `key_id` (the same 12 hex digits as `umbra keys export`) on that line and on `stac_search`, `mcp_request`, and `mcp_tool`. Anonymous requests and HTTP 401s (unknown, revoked, or malformed keys) omit `key_id`. The token and the email are not logged.
- `umbra keys export` includes `key_id` (the first 12 hex digits of the key hash) in CSV and JSON. `umbra keys revoke --key-id` revokes that one key, so two keys created for the same email in the same second can be revoked separately. An unknown id exits with an error.
- **Optional API keys on `umbra serve --public`.** `POST /keys` takes JSON
  (email required; name, organization, and intended use optional) and
  returns the secret once. `umbra keys request --email` does the same from
  the CLI. The host stores a SHA-256 in `api-keys.db` beside the catalog
  index. Send the key as `Authorization: Bearer umbra_...`. A valid key is
  limited to 600 requests per minute with a burst of 64. In-flight stays at
  8, the same as anonymous traffic (120 per minute, burst 16). Any other
  `Authorization` value stays on that per-IP limit. An unknown or revoked
  `umbra_` key is HTTP 401. An email may hold 3 active keys. A network (an
  IPv4 address or an IPv6 `/64`) may hold 25. `umbra keys revoke` and
  `export` manage keys on the host; `export` is CSV or JSON and does not
  include the hash or the secret. Sign-up is limited per network. Email is
  not verified. An anonymous HTTP 429 points at `POST /keys`. Set
  `UMBRA_API_KEY` and the hosted smoke client sends it.
- **`GET /stats` is a cached usage counter on `umbra serve --public`.**
  It counts the first page of a successful `GET`/`POST /search` (a later
  `token` or `offset` is the same search) and the MCP search tools
  `search_catalog`, `find_repeat_sites`, `find_similar`,
  `find_similar_text`, and `watch_site` since `counting_since` (zero when
  the counter first starts; probes, health checks, errors, smoke traffic
  — including the replace-crawler canary — and metadata tools are left
  out) and reports the loaded index size plus a top-places list. A local
  `umbra serve` does not mount the route or write the file. The docs home
  page reads `https://api.umbra-py.space/stats` and labels the total and
  the top-places list with the counter's start date from `counting_since`
  (for example Nov 20, 2026), using that date when the field is absent.
  The README carries a PyPI downloads badge. The totals are written beside
  the catalog index
  so a redeploy keeps them. Uptime and a 30-day 5xx count are not in this
  document: the process does not store them.
- **A bulk GEC download for an area and a date range.** The
  replace-your-crawler page shows `umbra index fetch`,
  `umbra search --local` (`--bbox`, `--start`, `--end`, `--product GEC`),
  and `umbra download --asset GEC`, the same filters on
  `CatalogIndex.search` and `download_item`, and a stdlib loop over the
  hosted `GET /search` that follows `next` and fetches `assets.gec.href`
  from the public bucket. The hosted cap is 120 requests per minute; a
  catalog-sized pull belongs on the local index. The download reference
  links there.
- **FastSAR 0.2.0 CPHD can feed `umbra convert`.** The complex-products
  guide shows finding a public Umbra CPHD, letting FastSAR `process_cphd`
  form it into a slant-plane SICD, and geocoding that file with
  `umbra convert` / `sicd_to_geocoded_cog` to a north-up amplitude COG.
  FastSAR forms the image. umbra-py does not, and the COG discards phase.
- **Where open-data state vectors live is documented for downstream
  processors.** The complex-products guide names the SICD fields
  (`Position/ARPPoly`, `SCPCOA` `ARPPos` / `ARPVel`) and the CPHD fields
  (per-vector `PVP` `TxPos` / `RcvPos` / `SRPPos`, and
  `ReferenceGeometry/Monostatic` `ARPPos` / `ARPVel`), notes that the GEC
  `*.stac.v2.json` sidecar has scene-centre angles and no trajectory, and
  shows a metadata-only read with `read_sicd_xml`. On five public collects
  the sidecar's squint properties are one signed angle written three ways,
  and that angle is not equal to the slant-plane or the ground-plane angle
  computed from the matching SICD.
- **The hosted API (`umbra serve --public`) serves baked thumbnails.**
  `GET /artifacts/thumbnail/{item_id}.png` reads the PNG already in the local
  sidecar (no bucket fetch, no on-demand render). Search and item responses
  on that host add `assets.thumbnail` when a bake exists. An item with no
  bake has no thumbnail asset. On-demand `/artifacts/quicklook` and the other
  artifact routes stay off. A local `umbra serve` does not add the asset.
- **`area` on `GET`/`POST /search` and `/sites` falls back to place geocoding**
  when it matches no Umbra task name and the request has no bbox or
  intersects geometry. The response adds `matched_by: geocode` with the
  resolved place name and bbox. A name Nominatim does not know is HTTP 200
  with an empty result and `hint` `no task named X; try place= or bbox=`.
  When geocoding is busy or Nominatim is unreachable, that same empty
  HTTP 200 carries `hint` `no task named X; geocoding was unavailable`
  (not HTTP 503). `search_catalog` and `find_repeat_sites` add the same
  fields, and on that miss `resolved_area` is the `area` that was tried,
  without changing tool names, arguments, or defaults. Those tools' `area`
  argument descriptions say a task miss is geocoded. On the public host
  a full quick outbound pool is that same unavailable hint, not a tool
  error, and a live catalog's task-name check uses the long outbound pool
  (an index check does not). A task-name hit is unchanged. The resolved
  box is cached in-process (the same LRU and a ten-minute memory of names
  that do not resolve) on local `umbra serve` and on the public host, so
  a next link does not call Nominatim again. On the public host that
  cache is the same gate as `place=` (one in-flight Nominatim call, a
  one-second gap, at most five waiters). A cached name does not take a
  quick outbound permit. `GET`/`POST /search` keeps the fallback's
  Nominatim wait and HTTP timeout inside half the request deadline, so a
  slow geocode is the unavailable hint rather than HTTP 503.
- **One JSON line per MCP tool call** (`msg` `mcp_tool`). It records the
  tool, duration, `ok` or the error class, a result count when the reply
  already has one, client name and version, and session id. Arguments are
  key names plus `limit`, a short `collection` token, and whether `bbox` or
  `place` was set; the client network on that line is a hash of the same
  `client_ip` the HTTP lines record (on the public host, `X-Real-IP` or the
  trusted `X-Forwarded-For` hop), at the IPv4 `/24` or IPv6 `/64`.
  The SDK `Tool '<name>' failed` line is kept, with the message text replaced
  by `<redacted>`.

### Fixed
- **`find_similar_text` refuses a missing scene-embedding index.** The call
  returns a tool error that the index is not available on this server. On
  the public host it says to run a local
  `uvx --from 'umbra-py[mcp]' umbra-mcp` beside an index from
  `umbra embed build`, or to use `search_catalog`. It no longer surfaces
  as an unexpected exception.
- **`search_catalog` names the arguments it accepts when a value fails validation.**
  A `limit` that is not an integer comes back as a tool error listing the
  accepted names. The page size argument is `limit` (integer, default 20).
  An unknown key is still ignored, and the search runs at that default.
  Tool names, argument names, defaults, and the input schema are unchanged.
- **`HEAD /artifacts/thumbnail/{item_id}.png` on the hosted API matches GET.**
  A link checker gets 200 with `Content-Type: image/png`, the PNG's
  `Content-Length`, `Cache-Control: public, max-age=86400`, and the same CORS
  headers, and no body. An unknown or unbaked id is 404 with no
  `Cache-Control`, and a missing catalog is 503. The request counts once
  toward the same rate limit as GET.
- **A bounding-box search uses an R-tree sidecar.** `umbra serve --public`
  builds `catalog.rtree.db` beside the index before `/healthz` reports ready,
  and a tight box, a deep page, or a product filter such as `GEC` is answered
  from it; a wide first page keeps the ordered index scan that stops after
  that page, and the exact footprint overlap still decides the hit. The sidecar is rebuilt
  when the catalog snapshot (`/healthz`'s `snapshot`, or the file's size and
  mtime when none is recorded) or its item count changes. `catalog.db` is not
  modified; if the sidecar cannot be built, search returns the same items
  without it.
- **The map explorer shows a "No preview" tile when a scene has no thumbnail.**
  With `umbra demo --server-url` (the hosted map's detail panel), a thumbnail
  that 404s swaps to a same-size "No preview" tile and is not followed by a
  quicklook request.

### Security
- **`stac-geoparquet` requires 0.9.1 or newer.** That release no longer
  depends on `orjson`. `orjson` 3.13.0, still the newest release, is affected
  by PYSEC-2026-4403, PYSEC-2026-4404, PYSEC-2026-4405, and PYSEC-2026-4406,
  and no patched `orjson` is on PyPI. The `[export]` extra does not install it.
- **Map pages pin CDN scripts and stylesheets with Subresource Integrity**
  (`leaflet@1.9.4`, `leaflet.markercluster@1.5.3`, `maplibre-gl@4.7.1`,
  `pmtiles@3.2.1`; the `geotiff.js` digest is now always applied) and send a
  Content-Security-Policy for unpkg, the OpenStreetMap tile hosts, and the
  Umbra open-data bucket. `umbra serve` sends `X-Content-Type-Options: nosniff`
  and `Referrer-Policy: strict-origin-when-cross-origin` on every response
  (OpenStreetMap refuses a tile request that sends no Referer). A `stac_href`
  that is not http(s) is not turned into a link.
- **`umbra index fetch` checks the published snapshot.** The weekly workflow
  uploads `catalog.sha256` and attests the `catalog.db` digest. A fetch verifies
  `catalog.db` when the manifest is present, and warns and continues when it is
  missing (HTTP 403, 404, or 410). Index URLs (`--url`, including
  `UMBRA_INDEX_URL`) must be https unless `--insecure-url` or
  `UMBRA_INSECURE_INDEX_URL=1`. A downloaded snapshot is opened read-only with
  SQLite's defensive settings; triggers and unexpected objects are rejected.
- **Downloads no longer trust the filename in an asset URL.** The basename is
  percent-decoded once; a leading dot, a control character, or a backslash is
  refused, and the file must stay inside the destination directory.
  `umbra download --max-bytes` caps a transfer. Local MCP
  `download_asset(confirm=true)` keeps `dest_dir`. When
  `UMBRA_MCP_DOWNLOAD_ROOT` is set, a path outside that directory is refused.

### Changed
- **The hosted API rate limit allows a short burst and says when to retry.**
  `umbra serve --public` counts with a per-IP token bucket: sustained 120
  requests/min, burst 16 (`PUBLIC_RATE_BURST`). A handful of parallel calls
  is allowed while the bucket has tokens; traffic that stays above 120/min
  still gets HTTP 429. The 429 carries `Retry-After` (seconds until a token
  is free) and a JSON body that states the sustained rate and the burst, and
  points a bulk caller at `umbra index fetch`. One client may hold 8 catalog
  reads at once (`PUBLIC_CLIENT_CONCURRENCY`). The read past that cap is the
  same 429, including `Retry-After`. The process-wide cap stays
  `UMBRA_DB_CONCURRENCY` (default 4). A read that finds every slot taken
  waits up to `UMBRA_DB_ACQUIRE_TIMEOUT` (default 3 seconds) for one to free,
  and at most twice that concurrency may be waiting; a further read is HTTP
  503 at once. A wait that times out is the same 503, with `Retry-After` and
  the pacing hint. A catalog read that hits its deadline is that 503 as well.
- **`GET /search` accepts a URL-encoded GeoJSON `intersects`.** `Point`,
  `Polygon`, and `MultiPolygon` are accepted; a point matches footprints that
  contain it, on `/search`, `/sites`, `--intersects`, and `search_catalog`.
  Malformed JSON or any other geometry is HTTP 400. An unknown collection such as
  `umbra-gec` names the only collection, `umbra-open-data`, and the product
  filter (`product_types=GEC` on `/search`, `products=GEC` on `search_catalog`).
- **MCP listings name the project site, and each tool argument says what it does.**
  `server.json` sets `websiteUrl` to https://umbra-py.space and a 48×48 PNG
  icon (the docs favicon). Argument descriptions are one line.
  `find_repeat_sites` points at https://umbra-py.space/find-repeat-sites/ for
  the long reference. `download_asset` and `watch_site` set `readOnlyHint`
  false and `destructiveHint` true, because a local call can replace a
  partial download or a stored watch baseline.
- **`umbra serve --public` rate-limits the client IP and caps how hard one caller can search.**
  The limiter ignores `Authorization` and reads `X-Real-IP` (the rightmost
  `UMBRA_TRUSTED_PROXY_HOPS` of `X-Forwarded-For` is the fallback; IPv6 keys are a
  `/64`); each client may hold eight catalog reads, and a timed-out read interrupts SQLite.
  Public `/search` pages are at most 500 items, MCP `search_catalog` at most 100
  (with a `note` when clamped), bodies over 1 MiB are HTTP 413, and a malformed
  public `POST /search` is HTTP 400.
  STAC links use optional `UMBRA_PUBLIC_BASE_URL` when it is an `http(s)://host`
  origin, otherwise the edge's `X-Forwarded-Proto` and host, and `GET /mcp/`
  keeps that https scheme. Public `geocode_place` caches names and misses,
  calls Nominatim about once a second, and fails fast when the whole wait
  would exceed a few seconds. Local `umbra serve` and local MCP are unchanged.
- **The public host does not write the catalog or reveal its path.**
  `watch_site` on `umbra serve --public` reports the current matches as new,
  stores nothing (`note`), caps `new_items` at 50 (`new_total` is the full
  count), and caps the watch name at 128 characters. Request paths open the
  index read-only. `index_stats` and `umbra://index/stats` set `path` to null,
  and public-host errors omit filesystem paths. A local server still persists
  watch state and still reports the path.
- **The STAC API landing page points a full-catalog scan at the weekly snapshot.**
  `GET /` names `umbra index fetch` and the published `catalog.db` URL, and
  links that file with `rel: alternate`. `catalog.sha256` is the checksum
  beside that file. `umbra index fetch` checks it when the manifest is
  present, and warns and continues when the manifest is missing.
- **Container builds pin `python:3.12-slim` by digest** on Amazon ECR Public.
  The hosted image installs `.[mcp,viz,serve]` from `deploy/requirements.txt`
  with hash checking. Hatchling comes from `deploy/build-requirements.txt`
  the same way, and this package is installed with `--no-deps` and
  `--no-build-isolation`. Regenerate each file with the command in its header.
- **`requests` requires 2.33.0 or newer.** That release fixes PYSEC-2023-74,
  PYSEC-2026-1873, PYSEC-2026-1872, and PYSEC-2026-2275. It supports Python
  3.10 and newer, the same floor as umbra-py.
- **Workflow credentials stay on the steps that use them.** The weekly
  catalog publish redeploys the hosted API from a job whose token can only
  read the repository. `RAILWAY_TOKEN` is set on the redeploy and confirm
  steps, and the embedding key is not on the crawl. GitHub Actions are
  pinned to commit SHAs, and `mcp-publisher` is downloaded at v1.8.6 after
  a sha256 check.
- **Hosted `download_asset` preview (`confirm=false`) only checks size against Umbra's public bucket**
  and never follows redirects. A href outside that bucket is not requested;
  `bytes` is the STAC `file:size` or `size`, or null.
- **Citation metadata uses the Zenodo concept DOI**
  `10.5281/zenodo.23676715`. Cite all versions with that DOI; it resolves to
  the latest archived release.
- **Hosted `download_asset(confirm=true)` returns a link plan** instead of
  an error: a direct public URL. `how_to_fetch` includes `curl` and
  `umbra download` when that URL is https on Umbra's public bucket.
  Otherwise those two commands are null, `bytes` is null, and the note
  says the commands were omitted. The hosted server never transfers files.
  A 404 or 410 on an allowlisted size check raises, and `bytes` is null
  when that size can't be read.
- **Hosted item tools only read the catalog index or Umbra's public bucket.**
  On the public host, `get_item`, `quicklook`, `download_asset`,
  `describe_scene`, and the other item-URL tools accept an index id, a
  product filename, an acquisition stem, or an https URL on the open-data
  bucket. Anything else is refused before a request. Those JSON reads do
  not follow redirects, stop at about 2 MB, and share a 10 second deadline.
  A busy public host returns an error instead of starting another item read.
- **A hosted size check that cannot start still returns the download plan.**
  `download_asset(confirm=true)` sets `bytes` to null when the public host
  is already at its limit of quick requests. A live catalog walk keeps the
  retrying HTTP session, so a transient S3 failure is retried, and that
  walk does not take a permit a geocode or a single item read needs.

### Docs
- **Optional hosted API keys are documented for callers.** The
  [quickstart](docs/quickstart.md#get-an-api-key-optional) shows `POST /keys`
  and `umbra keys request --email` (the secret is shown once). The
  [MCP page](docs/mcp.md) shows `Authorization: Bearer umbra_...` on a
  Streamable HTTP `url` and `headers` entry, which raises the limit from
  120 to 600 requests per minute (burst 64).
  [Hosted limits](docs/hosted-limits.md#api-keys) says a lost secret cannot
  be recovered (at most 3 active keys per email) and that only the hosted
  smoke script reads `UMBRA_API_KEY`.
- **Open SICDs usually do carry a `Radiometric` block.** The docs and
  docstrings said open SICDs generally ship without one, so calibration and
  `--noise-model measured` would usually refuse. In a random sample of 240
  canonical open SICDs (60 per acquisition year, 2023 to 2026, index built
  2026-11-30, read 2026-12-02), 235 had an RCS scale factor and 234 an
  absolute noise polynomial; the 5 with no scale factor were all from 2023.
  [Limitations](docs/guides/limitations.md#radiometry-on-the-open-archive),
  the quickstart, the convert and chips references, the README, and the
  `convert`, `preflight`, `exceptions` and `umbra convert` docstrings now say
  so. Refusal behavior is unchanged: a product without the metadata still
  refuses. Docstring and comment changes only.
- **SICD to native-grid intensity.** [Complex SICD/CPHD](docs/guides/complex-downstream.md#sicd-to-native-grid-intensity-for-flowt-and-similar-models)
  shows how umbra-py finds and downloads a SICD and a short sarpy snippet
  writes float32 `|z|^2` on the native grid as a `.npy`, the input
  [flowt-despeckler](https://github.com/W-H-Mitchell/flowt-despeckler)
  wants. It says `umbra convert` and `sicd_to_amplitude_geotiff` are the
  wrong path, and that umbra-py does not despeckle or load SICD pixels into
  xarray. [Used in research](docs/guides/research.md#flowt) contrasts this
  with the ProSR amplitude path.
- **Measure a point target in a SICD.** [Complex SICD/CPHD](docs/guides/complex-downstream.md#measure-a-point-target-in-a-sicd)
  shows how umbra-py finds and downloads a SICD and sarpy plus numpy measure
  a point target's peak, -3 dB widths, PSLR, ISLR, and (when the SICD carries
  `RCSSFPoly`) RCS. It says umbra-py does not read SICD pixels into xarray or
  measure targets itself, and that the RCS is not validated against a
  reference reflector. Checked 2026-12-02 on two open SICDs.
- **A geometry-matched validation set.** [Replace your crawler](docs/replace-crawler.md#pull-a-geometry-matched-validation-set)
  filters polarization, incidence, and resolution server side and orbit
  direction, look side, mode, and squint client side (a `query` on
  `sat:orbit_state`, `sar:observation_direction`, or `sar:instrument_mode` is
  HTTP 400), and writes a CSV of the geometry and GEC / SICD hrefs. On the
  2026-11-30 index one filter set gave 368 scenes on both the hosted API and
  `CatalogIndex`.
- **Is my area covered?** The [quickstart](docs/quickstart.md#is-my-area-covered)
  adds a curl, CLI, and Python check with the padding rule and a
  nearest-open-scene fallback, and
  [Limitations](docs/guides/limitations.md#zero-scenes-is-a-normal-answer)
  says an empty result is usually the true answer on a sparse archive.
- **Repeat-pass and opposite-look pairs.** [Repeat-imaged sites](docs/find-repeat-sites.md#find-repeat-pass-and-opposite-look-pairs)
  lists the canonical GEC items of one task through `POST /search` (or
  `CatalogIndex.search`), reads `sat:orbit_state`,
  `sar:observation_direction`, and `view:incidence_angle` from each item,
  drops items missing them, and labels bbox-overlapping pairs OSLS, ODLD,
  OSLD, or ODLS with Δθ. Orbit and look side are not search filters. On
  2026-11-27 Centerfield gave 38 items, 36 usable, and 630 pairs. The pairs
  are metadata candidates; umbra-py does not coregister them.
- **A scene manifest from a city list.** [Replace your crawler](docs/replace-crawler.md#reproduce-a-datasets-umbra-scenes-from-a-city-list)
  geocodes place names at one request per second, pads a Nominatim box
  under 0.05° by 0.08°, searches canonical GEC, keeps Spotlight in Python,
  and writes `manifest.json` / `manifest.csv` with item IDs, GEC hrefs, the
  index `built_at`, and the CC BY 4.0 and Umbra copyright lines. It says a
  live search is not a bit-identical copy of a published dataset.
  [Limitations](docs/guides/limitations.md) links it from the Nominatim
  rectangle note.
- **Datasets built on Umbra open data.** [Used in research](docs/guides/research.md#datasets-built-on-umbra-open-data)
  adds MOVR-SAR, OpenEarthMap-SAR, BRIGHT, and OpenEarth-OVS44 next to
  ProSR.
- **A provider-shaped search against the hosted API.** [Replace your crawler](docs/replace-crawler.md#use-umbra-py-as-a-provider-backend)
  shows a plain `requests` adapter (`bbox`, UTC `datetime`,
  `collections=umbra-open-data`, `product_types=GEC`, `canonical=true`) that
  follows the `rel=next` GET href, reads the public `assets.gec.href`, and
  keeps the STAC feature so `assets.thumbnail.href` is available. The browser
  example on that page renders the thumbnail. Snapshot figures there are the
  index built 2026-11-16 (17,230 items, acquisitions through 2026-11-12,
  14,400 thumbnails), checked 2026-11-23.
- **Browser `GET /search`.** [Replace your crawler](docs/replace-crawler.md#from-a-browser)
  shows a `fetch()` of `https://api.umbra-py.space/search`
  (`collections=umbra-open-data`, `bbox` or a URL-encoded `intersects` point,
  `datetime`, `product_types=GEC`, `canonical=true`). Open data is published
  in batches: as of the 2026-11-16 snapshot the newest acquisition is
  2026-11-12. The archive is a curated site list, so a search for the last
  few days is often empty. The
  preflight cache is `Access-Control-Max-Age: 600`
  ([Hosted API limits](docs/hosted-limits.md#cors)).

## [0.1.4] — 2026-10-26

Hosted MCP is in the registry, and the six core tools keep their names
through 0.x. Republished collects stay indexed and can collapse to one
canonical copy. Baked previews move to `item_thumbnails` (index schema v8).

### Upgrading

The published `catalog.db` snapshot is index schema v8. v7 added
`items.canonical`. v8 moved baked previews into the `item_thumbnails`
table. umbra-py 0.1.3 reads only up to schema v6, so `umbra index fetch`
on 0.1.3 fails against current snapshots. Upgrade to 0.1.4.

0.1.4 migrates a local index from schema v0 through v7 to v8 in place.
The migration is one-way: it stamps schema v8, and 0.1.3 cannot read the
file afterward.

Relocating baked thumbnails in a large self-built index (more than 64 MiB
of inline previews) does not run during open. `umbra serve` finishes that
move on a background thread after it is listening. The copy commits eight
rows at a time and checkpoints the write-ahead log so freed pages are
reused. It still needs temporary extra disk for about one batch, not a
second copy of the whole preview payload.

### Added
- **The MCP registry lists the hosted server.** `server.json` keeps the stdio
  PyPI package and adds a `streamable-http` remote at
  `https://api.umbra-py.space/mcp`. The host needs no auth, so the remote
  has no headers. Registry clients that only keep remotes can discover it.
- **MCP stable core.** `search_catalog`, `get_item`, `quicklook`,
  `download_asset`, `geocode_place`, and `index_stats` keep their names and
  existing arguments through 0.x ([Stable tools](docs/mcp.md#stable-tools)).
  The server reports its package version, and read-only tools set
  `readOnlyHint`. `tools/list` is checked for those six names after the
  weekly index redeploy and on the 15-minute hosted health probe.
- **Republished captures stay in the index and are linked.** The same collect
  under `sar-data/task-data/` and `sar-data/tasks/<campaign>/` is one group
  when the datetimes are within 60 seconds. Every item gains
  `umbra-py:canonical`; grouped items also gain `umbra-py:canonical_id`,
  `umbra-py:duplicate_ids`, `umbra-py:duplicate_confidence`, and
  `rel: canonical` / `rel: related` links (sidecar URLs in the index and
  parquet; the API rewrites them to its item route). `GET`/`POST /search` and
  `search_catalog(canonical=True)` can keep the canonical copy. Item counts
  are unchanged; `unique_captures` counts canonical rows.
- **Optional agent plugin for the hosted umbra MCP.**
  `integrations/agent-plugin/umbra-sar/` is a portable plugin (MCP config plus
  a short skill) that searches, previews, and opens Umbra open SAR (CC BY 4.0)
  through `https://api.umbra-py.space/mcp`, limited to the core tools. Claude
  Code installs it with `/plugin marketplace add reesehammer/umbra-py`.

### Fixed
- **A catalog-read deadline is a 503 on Python 3.10.** `asyncio.wait_for`
  raises `asyncio.TimeoutError` there, a different class from the builtin
  `TimeoutError`. `/healthz` and search now answer 503 when that deadline
  fires, instead of a 500.
- **Stateless MCP no longer logs `Terminating session: None` on every
  request.** The line comes from the `mcp` Streamable HTTP transport, which
  tears down a session-less transport after each call. The line is kept only
  when that logger is at DEBUG; otherwise it is dropped, including when the
  handler level is NOTSET. A real session id, and errors on that logger, keep
  their level.
- **`/healthz` keeps a single cached readiness document.** A new snapshot or
  UTC day replaces the previous entry.
- **Hosted `/healthz` and `/search` no longer read every preview image.**
  Baked quicklooks now live in `item_thumbnails`, not in the `items` row ahead
  of `datetime_suspect`, `created`, `published`, and `canonical`. Opening an
  existing index moves them in place (no catalog rebuild). `/search` stops
  after `LIMIT` rows using an index on that sort, and `/healthz` reuses one
  result per snapshot instead of calling `COUNT(thumbnail)` on every probe.
  A catalog read that overruns its deadline, or that cannot start because
  other reads are still running, returns 503. `GET /livez` does no catalog
  I/O; Railway's deploy check uses it. If the event loop stays silent past
  a grace period, the process exits so the platform can restart it.
- **The external health probe waits 60s and names a timeout.** The GitHub
  Actions check of `https://api.umbra-py.space/healthz` no longer treats a
  ~25s cold read as "no status". A failure issue is assigned to and mentions
  @reesehammer, and a client timeout says it is a timeout.
- **CI image builds survive ECR Public pull limits.** The Docker workflow
  retries `public.ecr.aws/docker/library/python:3.12-slim` when the registry
  returns 429 `Data limit exceeded`. If those retries still fail, that job
  builds from `mirror.gcr.io/library/python:3.12-slim`. Dockerfiles unchanged;
  Railway builds `deploy/Dockerfile.mcp`, so production is unaffected.
- **`download_asset(confirm=true)` is refused on the public host.** When COG
  streaming is off (`umbra serve --public`), confirming a download no longer
  writes the file onto the server. The tool error includes the asset URL, its
  size in bytes, and tells you to download it locally or run
  `uvx --from 'umbra-py[mcp]' umbra-mcp` and call `download_asset` there.
  If that size cannot be read, the same refusal says the size is unknown.
  `confirm=false` still returns the size.

## [0.1.3] — 2026-10-15

The catalog index covers the open bucket (named tasks, UUID `task-data/`,
legacy collects, and `open-data/`) and the weekly snapshot validates what it
keeps. STAC search and the geoparquet export use asset schema v2. The public
host states its limits, probes `/healthz`, and serves baked previews. This
release was not archived. Zenodo's GitHub integration is enabled for 0.1.4,
which will be the first archived release. No concept DOI had been minted.

### Added
- **Cite umbra-py.** `.zenodo.json` is the metadata Zenodo copies from a
  GitHub release. The README and [Citing](docs/citing.md) give a BibTeX
  entry and a DOI badge using a placeholder DOI until
  that release mints a concept DOI, and they quote Umbra's required
  notice: `SAR-derived data © [YEAR] Umbra Lab, Inc.`
- **Replace your crawler.** [docs/replace-crawler.md](docs/replace-crawler.md)
  is three short programs — plain `GET /search`, `pystac-client`, and DuckDB
  over the weekly `umbra-open-data.parquet` — that list GEC hrefs for a bbox.
  A daily Replace-crawler canary runs those same files against
  https://api.umbra-py.space. The API already serves asset schema v2
  (`gec`, `sicd`, …, filename on `umbra-py:filename`). The DuckDB check waits
  until the published parquet carries that schema.
- **Hosted API limits and an external uptime probe.** [Hosted API limits](docs/hosted-limits.md)
  states the best-effort 99% monthly uptime (no SLA), the 120 requests per
  60-second sliding window, the 10,000 `limit` ceiling, the CORS policy, and
  the `catalog-index` release as the bulk or outage fallback. A GitHub Actions
  workflow probes `https://api.umbra-py.space/healthz` every 15 minutes (HTTP
  200, `degraded: false`, and latency) and appends each result to
  `healthz.jsonl` on the `monitoring` branch. Three consecutive failures open
  or update an issue. An uptime percentage is withheld until that file covers
  7 days.
- **Stale index alert.** `/healthz` sets `stale: true` when `built_at` is
  missing or more than 9 days old. The same probe opens or updates an issue.
  The STAC collection and the geoparquet file metadata carry
  `umbra-py:built_at` and `umbra-py:snapshot` next to `umbra-py:asset_schema`.
  The collection `updated` field is that build date at midnight UTC.
- **Coverage report states the 99% bar.** `coverage.json` / `coverage.md`
  already break indexed vs bucket acquisitions down by prefix and product, and
  list quarantined rows with reasons plus the duplicate count. The report now
  also records whether `pct_indexable` meets the 99% publication bar.
- **Look up an acquisition by filename or stem.** `umbra info`, `umbra download`,
  and the MCP `get_item` tool accept a GEC/SICD filename
  (`2025-05-17-17-43-46_UMBRA-08_GEC.tif`) or an acquisition stem
  (`2025-05-17-17-43-46_UMBRA-08`) in addition to a STAC JSON URL. The name is
  resolved through the local catalog index, matching the stem against asset
  hrefs under `sar-data/tasks/`, `sar-data/task-data/`, and `open-data/`. An
  unknown name is an error; more than one match lists the candidate STAC URLs.
- **`datetime_suspect` on index build.** A kept acquisition whose datetime is
  after `properties.created` (or after `built_at` when `created` is missing)
  is flagged and left out of `umbra index info`'s `end`, `rank_by=recency`,
  and other latest-pass selections. The datetime is not rewritten. `end` stays
  the newest plausible acquisition. `datetime_suspect_count` is how many rows
  are flagged, and `quarantined_future_count` is how many source rows the build
  removed for a datetime more than a day ahead (the upstream 2035–2036 items),
  so those drops stay visible.
- **Index `created` and `published` times.** Catalog index schema version 6
  adds nullable `items.created` (STAC `properties.created` when the sidecar
  has it; legacy `_METADATA.json` collects leave it empty) and
  `items.published` (the sidecar's S3 `LastModified`, taken from the
  `ListObjectsV2` page the crawl already fetches). `umbra serve` `/search`
  and item responses pass `created` through as `properties.created` and
  `published` as `properties["umbra-py:published"]`. The geoparquet export
  carries the same fields. `created` minus `datetime` is the lag until
  Umbra generated the STAC record, not delivery latency; `published` is when
  the object appeared in the public bucket. Open data is a curated,
  batch-published subset.
- **Index validation on `umbra index build`.** The weekly snapshot drops
  duplicate ids (latest `updated`, otherwise datetime, then the most assets)
  and quarantines items dated before 2018-01-01 or more than a day ahead,
  items with a missing or invalid footprint, and items with no public HTTPS
  asset href or any `prod-prod-processed` href. Those rows are listed in the
  coverage report and in `index-validation.json` on the `catalog-index`
  release. `umbra index validate` re-checks the index and parquet and exits
  non-zero if a violation remains.
- **One JSON log line per STAC `/search`.** `umbra serve` (plain, `--mcp`,
  and `--public`) logs each `GET` or `POST /search` to stdout: client IP,
  User-Agent, HTTP method, path, status, duration, and the `bbox`,
  `datetime`, `limit`, `collections`, and `sortby` query parameters when
  the client sent them. A `POST` also logs the JSON body's key names
  (`body_keys`) and never the values. The same bare-JSON logger as
  `POST /mcp` is now configured for every `umbra serve`, not only when
  MCP is mounted.
- **Legacy and `open-data/` collects in the open-bucket walk.**
  `umbra index build` (and the weekly snapshot) now indexes 2023 to 2024
  collects that ship only `<stem>_METADATA.json`, flat `tasks/ad hoc/<site>/`
  files, sidecars misplaced in a `<stem>.stac.v2/` folder, and the
  `open-data/` root. Legacy items get a stable minted id (uuid5 of
  `umbra:collect_id`), not an Umbra id; every walked item carries
  `umbra-py:products`, `umbra-py:cphd_sicd_pair` and `umbra-py:layout`.
- **`umbra index coverage`.** Measures what share of the bucket's
  acquisitions an index covers, by prefix, sidecar layout and product;
  `--json` / `--markdown` write the report and `--min-pct` exits non-zero
  below a threshold.
- **`umbra index fetch --if-changed`.** Refreshes a local index only when the
  published snapshot's ETag changed (one `HEAD` otherwise), validates the
  download, refuses one under half the current size unless `--force`, and
  swaps it in atomically; failures raise `IndexRefreshError`. `/healthz` adds
  `ids` (distinct item ids), `built_at` and `snapshot`.
- **`sar-data/task-data/` in the open-bucket walk.** `UmbraCatalog.search`
  (and therefore `umbra index build` / the weekly snapshot) lists UUID
  collects under `sar-data/task-data/` after the named `sar-data/tasks/`
  tree. Place / bbox search can now find CPHD that was only published in
  that tree. `umbra download <stac-url> --asset CPHD` reconstructs the
  public filename from the sidecar stem, so a STAC key whose processing
  timestamp differs from the on-disk `*_CPHD.cphd` still hits the object.
- **CPHD for GPU backprojection.**
  [`docs/guides/complex-downstream.md`](docs/guides/complex-downstream.md)
  adds a MatX `sarbp`-shaped recipe: `--product CPHD` by place/bbox,
  HEAD the size (often 10–30+ GiB), download, stop. umbra-py does not
  form the image. Limitations and the CPHD product blurb say so.
- **CPHD + SICD pair for image formers.**
  [`docs/guides/complex-downstream.md`](docs/guides/complex-downstream.md)
  shows a place or bbox search, a size check, and
  `umbra download <item> --asset CPHD --asset SICD` from one collect,
  then handing both files to a former such as FastSAR
  `read_cphd(..., sicd=)`. umbra-py finds and downloads the pair.
- **Complex SICD/CPHD handoff guide.** New
  [`docs/guides/complex-downstream.md`](docs/guides/complex-downstream.md)
  for phase-preserving downstream processors: open Umbra SICD is
  RGAZIM/PFA (not Capella RGZERO); fetch the index, search
  `--product SICD` / `CPHD`, size-check with HTTP `HEAD`, download, and
  stop. `umbra convert` writes amplitude only. Limitations and product-type
  blurbs say so.
- **ISR / research cookbook.** New `examples/09_isr_training_set.ipynb` walks
  CatalogIndex search (VV / incidence filters) → size-check → chips for an
  Umbra open-data training set, with a [Used in research](https://umbra-py.space/guides/research/)
  guide citing ProSR. README chips callout points at SR / ATR-style benchmarks.
- **Connect Claude (MCP) docs.** Copy-paste recipes for Claude Desktop and
  Claude Code against `https://api.umbra-py.space/mcp`, plus local `uvx`
  stdio. Claude Code needs `"type": "http"` (or `claude mcp add --transport
  http`); Desktop uses the `url` JSON. Linked from Home, README, and Deploy.
- **MCP reading kits, no server vision key.** On a host without
  `ANTHROPIC_API_KEY` / `OPENROUTER_API_KEY` / `OPENAI_API_KEY` (including
  the public community instance), `describe_scene` returns the quicklook PNG
  plus the packaged SAR-literacy prompt and JSON schema so the *client's*
  already-running model does the reading. `narrate_change` does the same
  with the change composite and the per-block dB grid, on a host that is
  allowed to stream COGs. A local stdio server with a user-supplied key
  still calls a vision model itself. The public host never holds a key.
- **`stamp_description` / `stamp_narration` MCP tools.** After a reading kit,
  these validate the JSON, stamp CC-BY and AI provenance, and (for a baked
  preview) append a deterministic size caveat. Unstamped prose is not
  pipeline output.
- **One JSON log line per `POST /mcp`.** `umbra serve --mcp` / `--public`
  logs the client IP, User-Agent, `mcp-protocol-version`, JSON-RPC method,
  status and duration to stdout, plus `clientInfo` on `initialize` and the
  tool name and argument key names (never values) on `tools/call`.

### Changed
- **Breaking: STAC asset schema v2.** `umbra serve` (`/search`,
  `/collections/{id}/items`) and `umbra index export` key assets as `gec`,
  `csi`, `sidd`, `csi_sidd`, `sicd`, `cphd`, `metadata`, `stac_metadata`, and
  `di_gif` instead of the product filename. A second file of the same product
  is `gec_2`, `gec_3`, … (filename order; the canonical `*_GEC.tif` /
  `*_CPHD.cphd` name keeps the bare key). The filename is `title` when the
  asset had none, and always `umbra-py:filename`. `umbra-py:products` stays
  the uppercase list (`GEC`, …) lined up with those keys. The collection and
  the parquet metadata record `umbra-py:asset_schema: 2`. Migrate by reading
  the stable key, or pass `GEC` / `gec` / the filename to `asset_href`; v1
  filename keys are not served alongside v2.
- **Container builds pull official Python from ECR Public.** `deploy/Dockerfile`
  and `deploy/Dockerfile.mcp` default to
  `public.ecr.aws/docker/library/python:3.12-slim` (the same official
  `python:3.12-slim` tag) so CI and Railway are not blocked by anonymous
  Docker Hub pulls. Override the registry with `--build-arg PYTHON_IMAGE=...`.
- **Published user manual lives in `docs/`.** `docs_src/` is gone; mkdocs
  `docs_dir` is `docs/`. Maintainer `STRATEGY.md` and `TODO.md` moved to
  `.github/`. JSON contracts stay at `docs/schemas/` (unchanged path, still
  packaged in the wheel).
- **Docker files live under `deploy/`.** `Dockerfile`, `Dockerfile.mcp`,
  `docker-entrypoint.sh`, and `docker-compose.yml` moved out of the repo root.
  `railway.toml` stays at the root (default Railway discovery) with
  `dockerfilePath = "deploy/Dockerfile.mcp"`. Image build context stays the
  repository root (`docker build -f deploy/Dockerfile … .` /
  `docker compose -f deploy/docker-compose.yml up`).
- **Published catalog thumbnails are 512 px.** The weekly `catalog.thumbs.db`
  bake (`umbra index bake-thumbnails --size 512`) is large enough to read a
  scene in an MCP client. `bake_thumbnails` upgrades a smaller recorded
  bake, so the bump from 128 px actually replaces the old sidecar. MCP
  captions still say when `max_size` was ignored and that a local
  `uvx --from 'umbra-py[mcp]' umbra-mcp` server can stream a higher-
  resolution GeoTIFF (typically 1024 px), or you can download the GEC
  href from `get_item`.
- **Baked MCP previews say when `max_size` was ignored.** A catalog
  thumbnail is no longer captioned as a quiet "baked" substitute: the
  caption leads with `BAKED PREVIEW`, names that `max_size` was ignored
  when the cache is smaller than requested, and includes a JSON `image`
  record (`source`, `width`, `height`, `requested_max_size`, `substituted`).
- **`get_item` / `quicklook` / `describe_scene` prefer the catalog index.**
  Re-fetching the live STAC sidecar made those tools disagree with
  `search_catalog` (different GEC filenames, extra product types, `s3://`
  hrefs). When the index has the href, every tool uses that snapshot.
- **Public MCP `quicklook` serves baked catalog previews.** `preview="auto"`
  (the default) reads `catalog.thumbs.db` so the community host can show a
  scene without proxying Umbra GeoTIFFs. Tools that must stream COGs
  (`change_composite`, `timescan`, `stack_stats`, `stack_provenance`,
  `pick_change_interval`, `narrate_change`, `find_similar`) refuse on
  `umbra serve --public` with a local-server hint. The image entrypoint
  fetches the published thumbnail sidecar on first boot next to the index.
- **MCP search prefers fuzzy / `find_repeat_sites` over `semantic=True`.**
  A query that shares words with a task name (`"beet piler"`) is a
  deterministic `fuzzy=True` match; `semantic=True` is only for
  descriptions that share no tokens, and says so when the embedding index
  or key is missing.
- **Document the public community STAC/MCP host.** Deploy, README, and the
  docs homepage now use `https://api.umbra-py.space/` instead of Railway
  placeholders. Self-host / operator Railway instructions are unchanged.
- **Changelog is a user-facing delta, not a development diary.** The 0.1.0
  section keeps the public-release summary; pre-release per-PR history is
  in git. New entries are 1–3 sentences naming the public surface.

### Fixed
- **Download selection accepts schema v2 keys.** `asset_href`,
  `download_asset` / `download_item`, `umbra download --asset`, and the MCP
  `download_asset` tool accept a v2 key (`gec`, `gec_2`, `csi_sidd`,
  `file_tif`), a product type in any case, or the original filename,
  including when the stored item still has filename or uppercase keys. A
  missing name lists those v2 keys. The MCP tool's `url` also accepts a
  filename or acquisition stem, resolved like `get_item`.
- **Coverage no longer counts intentional drops as gaps.** `umbra index coverage` and the weekly 99% gate omit acquisitions named as deduped duplicates or quarantined rows in `index-validation.json` (or the validation record stored on the index). `totals.pct_indexable` is indexed acquisitions over that expected set. A sidecar the report does not name still fails the gate.
- **Weekly thumbnail bakes accumulate, and the preview floor is the merged count.** The publish workflow restores a cached thumbnail seed, bakes up to 2400 new previews, and saves the seed for the next run. The guard compares previews whose id or href is in the current index with `.github/thumbnail-preview-floor.json` (3355), `/healthz`, and any published sidecar, and may publish a seed when the release has no sidecar. The server still will not replace a larger local `catalog.thumbs.db`.
- **`umbra index validate` no longer loads the whole catalog into memory.**
  The weekly publish was killed a couple of minutes into that step (runner
  shutdown, "The operation was canceled") because the check held every index
  row and the entire geoparquet table. Duplicate ids are counted with SQL
  and an `id`-only parquet read, and rows are checked a batch at a time.
  Quarantine rules and the `index-validation.json` / `.md` reports are unchanged.
- **Published thumbnails fit GitHub's 2 GiB release-asset limit.** The weekly
  sidecar passed that limit and `gh release upload --clobber` deleted the
  previous `catalog.thumbs.db` before GitHub rejected the replacement
  (`size must be less than 2147483648`), so the asset 404'd. The workflow now
  uploads `catalog.thumbs.manifest.json` and `catalog.thumbs.db.partNNN.<sha>`
  parts under 1.5 GiB, checks that each asset is on the release, and fails
  the job if that upload's assets are missing. `umbra index fetch-thumbnails`
  (and the container entrypoint) reads the manifest and reassembles
  `catalog.thumbs.db`. A release that still has only the single file keeps
  working.
- **A smaller thumbnail sidecar is not published.** The weekly bake warns
  when the `catalog-index` release has no sidecar to re-import, and the upload
  compares the new preview count with the manifest's `previews` field (or the
  legacy asset), the live `/healthz` `thumbnails.count`, and
  `.github/thumbnail-preview-floor.json`. A lower count skips the thumbnail
  upload and leaves the previous assets in place while the catalog index still
  publishes. `umbra index fetch-thumbnails --if-changed` refuses to replace a
  local `catalog.thumbs.db` with one that has fewer previews.
- **`POST /search` page links keep the request.** `next` and `prev` are
  `POST /search` with the original JSON body and `token` set once (replaced,
  not added again). The previous links were `GET /search?token=N` with no
  body, so the next page dropped `limit`, `collections`, and the other
  filters and used the default limit of 10. Search order is task, acquisition
  date, datetime, then id, so two passes that share a timestamp do not swap
  at a page boundary.
- **GET search page links keep one `token` and the rest of the query.**
  `next` and `prev` on `GET /search` and `GET /collections/{collection}/items`
  replace any `token` already in the query instead of appending another, and
  keep `bbox`, `datetime`, `collections`, `limit`, `ids`, `intersects`, and
  the other parameters. A `prev` link is included when the page is not the
  first.
- **`GET /collections` no longer scans baked thumbnails for its time span.**
  The extent comes from `CatalogIndex.temporal_extent()`, the same start and
  end as `stats()` without reading thumbnail blobs, and is reused until the
  index file changes.
- **`umbra download` accepts a legacy `_METADATA.json` URL.** Commands that
  take a sidecar URL (`download`, `info`, `quicklook`, and the rest) used to
  parse a 2023 to 2024 `<stem>_METADATA.json` as STAC and fail with `Item ''
  has no asset 'SICD'`. Those URLs now use the same synthesis as `umbra
  index build`, so the collect's CPHD, SICD, and GEC siblings are assets.
- **A full volume no longer breaks the boot refresh or the index.**
  `umbra index fetch --if-changed` and `fetch-thumbnails --if-changed` remove
  stale `.next` / `.next.part` / `.merge` leftovers and check free space before
  each download and merge. A step that does not fit is skipped with an
  `InsufficientSpaceError` line, and the current files are kept. The thumbnail
  merge writes a copy that replaces `catalog.db` only after it passes
  `quick_check`, and an unreadable index is re-fetched even when its snapshot is
  current. `/healthz` adds `thumbnails` and `degraded` (still `200`) and returns
  `503` only when the index cannot be opened; see `docs/deploy.md`, "Volume
  sizing".
- **The hosted API is redeployed onto the whole weekly snapshot.** The
  publish workflow now redeploys Railway after both `catalog.db` and
  `catalog.thumbs.db` are released, confirms `/healthz` `snapshot` matches the
  released `catalog.db` ETag, and warns in the job summary when `RAILWAY_TOKEN`
  is unset instead of silently skipping.
- **The Docker / Railway image no longer serves its first index forever.** The
  entrypoint fetched the snapshot only when `catalog.db` was missing, so a
  persistent `/data` volume pinned the hosted API to its first boot. It now
  runs `umbra index fetch --if-changed` on every boot and keeps serving the
  existing index if the refresh fails.
- **The image's baked previews refresh too.** `catalog.thumbs.db` was also
  fetched only when missing, and a refreshed `catalog.db` lost its merged
  previews. The entrypoint now runs the new
  `umbra index fetch-thumbnails --if-changed` on every boot: it downloads a
  changed sidecar and re-merges it whenever the sidecar or the index changed.
  If the check fails, the existing sidecar is kept and merged.
- **`/healthz` `snapshot` is the bare ETag.** It read `"\"0x...\""` (the raw
  header's quotes); quotes and a weak `W/` prefix are now stripped, and
  existing recorded state still compares as the same snapshot.
- **Public MCP COG refusals reach the client.** Tools that refuse to proxy
  Umbra GeoTIFFs on `umbra serve --public` (`change_composite`, `timescan`,
  `stack_stats`, `narrate_change`) used to arrive as
  `Error executing tool <name>` with the local-server hint left on the
  server. Anticipated `ValueError` / `UmbraError` now surface as MCP
  `ToolError`, so the client sees why the tool refused.
- **`umbra serve --public` accepts MCP requests addressed to a public
  hostname.** The MCP SDK auto-installs a localhost-only DNS-rebinding Host
  allowlist when `streamable_http_app()` is left at `host=127.0.0.1`, so
  `POST https://api.umbra-py.space/mcp` returned `421 Invalid Host header`
  while STAC on the same process answered 200. Public mode now disables that
  check (the reverse proxy already owns Host). Local `umbra serve --mcp`
  keeps the localhost allowlist.
- **`download_asset` with an empty item id says what to do.** The MCP tool
  used to answer `Item '' has no asset 'SICD'`; an empty or blank id now
  fails up front with "An item id is required ...; call search_catalog first."

## [0.1.2] — 2026-09-02

Hosted community STAC API next to MCP. Umbra still ships no search API;
`umbra serve --public` is that layer on one URL (STAC at `/search`, MCP at
`/mcp`). Railway start, volume, and extras bugs that kept the public
instance from booting are fixed. Listings name the gap.

### Added
- **Hosted community STAC API on the same Railway URL as MCP
  (`umbra serve --public`).** One process serves STAC search
  (`/search`, `/collections`, `/sites`, `/docs`) and Streamable HTTP MCP
  (`POST /mcp`). Public-instance guardrails: artifacts off (clients stream
  asset hrefs from Umbra S3 themselves), a per-client rate limit (120/min,
  `429` + `Retry-After`), CC-BY license headers on every response, uvicorn
  proxy headers so the cap sees real clients, and a refuse of `--live`,
  `--artifacts`, `--narrate`, `UMBRA_CANOPY_TOKEN`, and model API keys.
  `railway.toml` / `Dockerfile.mcp` start `serve --public`. Pair with the
  static showcase at `https://umbra-py.space/showcase/`.
- **`umbra mcp --http`: Streamable HTTP transport for a hosted MCP server.**
  stdio stays the default (`umbra-mcp` / Claude Desktop / `uvx`). `--http`
  serves the same tools at `POST /mcp` with `GET /healthz` for orchestrators.
  `$PORT` / `$UMBRA_PORT` / `$UMBRA_HOST` bind a container; Railway's
  `railway.toml` + `Dockerfile.mcp` fetch the catalog index then listen
  on `$PORT`. Stateless HTTP is on (no sticky sessions).
  The `umbra-mcp` console script still takes no argv, so a client that
  appends the package identifier keeps working.

### Changed
- **Public one-liners name the gap, not just the toolkit.** PyPI / docs /
  GitHub / MCP-registry descriptions now lead with "Umbra ships no search
  API" and the community STAC API + MCP, instead of "a local STAC API via
  `umbra serve`". The MCP registry blurb is still ≤100 characters.
- **Dev extra now requires ruff 0.16.** Ruff 0.16 formats fenced code
  blocks inside Markdown, which the previous `<0.16` cap was there to
  keep off CI. The pin is now `ruff>=0.16,<0.17` and the
  `examples/*.md` snippets are reformatted against that formatter.
  Replaces Dependabot #240, which lifted the cap without the reformat
  and failed `ruff format --check`.

### Fixed
- **Railway `umbra serve --public` no longer dies for want of FastAPI.**
  `Dockerfile.mcp` installed extras from `ARG UMBRA_EXTRAS`, so a dashboard
  build-arg left over from the MCP-only host (`mcp,viz`) overrode the new
  default and shipped an image without `[serve]`. The public Dockerfile now
  hardcodes `pip install ".[mcp,viz,serve]"`.
- **Railway Volume at `/data` is writable by the image user.** A Railway
  Volume is root-owned and hides the image's `chown`, so first boot failed
  with `PermissionError: '/data/umbra-py'` and fell back to a live S3 walk.
  The entrypoint now `chown`s `/data` as root and drops to `umbra` (uid
  10001) before `umbra index fetch`.
- **Railway Metal builder: drop the Dockerfile `VOLUME` instruction.** The
  builder rejects `VOLUME ["/data"]` (`use Railway Volumes`) even when a
  Railway Volume is already mounted at `/data`. `/data` stays a normal
  directory the image user owns; mount it at run time.
- **Railway first deploy no longer execs a missing `mcp` binary.** Railway's
  start command replaces the image `ENTRYPOINT` in exec form, so
  `startCommand = "mcp"` never reached the entrypoint. `railway.toml` now
  wraps `/usr/local/bin/docker-entrypoint.sh mcp`, and `Dockerfile.mcp`
  bakes `UMBRA_EXTRAS=mcp,viz` so a first boot needs no UI build-arg and
  no `/data` volume (the published index is ~17 MB). Generate a public
  `*.up.railway.app` domain — `.railway.internal` is private mesh DNS.

## [0.1.1] — 2026-08-21

PyPI long-description refresh. No runtime change.

### Changed
- Dropped the README **What's next** section (maintainer launch notes: Umbra
  outreach, registry listings, Zenodo). Contributing stays under Community.
  GitHub already had this via #242; this tag is what PyPI reads.

## [0.1.0] — 2026-08-21

First public release. Umbra publishes a 17+ TB open SAR archive with no search
API; this package is the search, preview, load, and convert layer over it.

**Discover.** `UmbraCatalog.search` walks the public S3 bucket with date
pruning, task-name (`area=` / `--fuzzy`) matching, bbox / polygon /
polarization / incidence / resolution filters, and a Canopy token path that
reuses the same interface. `CatalogIndex` + `umbra index fetch` serve a
weekly SQLite / stac-geoparquet / PMTiles snapshot so repeat search is local.
`umbra sites` ranks the most repeat-imaged tasks.

**Preview.** Range-request quicklooks, a full-res tile viewer, HTML galleries,
Folium footprint / timeline / swipe maps, change and timescan composites, a
stdlib `umbra demo` explorer, and a static Pages showcase.

**Load.** `to_xarray` / `to_geotiff` stream a GEC window into xarray or a
file. `to_stack` / `stack_stats` / `umbra stack` co-register a series onto
one grid (eager or lazy/chunked) and reduce it to JSON, with provenance
refusal when conversions disagree and an exact speckle detection floor.

**Convert / chips.** `sicd_to_geocoded_cog` / `umbra convert` geocode a SICD
(flat-earth or DEM, optional RTC, calibration, noise subtraction, speckle
filter, `--clip-bbox`). `umbra preflight` reads SICD XML over HTTP before a
download. `umbra chips` cuts georeferenced ML tiles with a manifest.

**Serve / agents.** `umbra serve` is a read-only STAC API over the index.
`umbra-mcp` (plus LangChain / LlamaIndex wrappers) exposes the same
deterministic callables. `umbra ask` / `describe` / `embed` / `change
--narrate` call a model only when asked. Every `--json` shape has a schema
in `docs/schemas/`.

What this is not: an InSAR / coherence toolbox; a hosted public API; a
live-verified Canopy client; a MultiRTC replacement. See
`docs_src/guides/limitations.md`.

This tag is the first public cut. Pre-release commits are in git.

[Unreleased]: https://github.com/reesehammer/umbra-py/compare/v0.1.4...HEAD
[0.1.4]: https://github.com/reesehammer/umbra-py/releases/tag/v0.1.4
[0.1.3]: https://github.com/reesehammer/umbra-py/releases/tag/v0.1.3
[0.1.2]: https://github.com/reesehammer/umbra-py/releases/tag/v0.1.2
[0.1.1]: https://github.com/reesehammer/umbra-py/releases/tag/v0.1.1
[0.1.0]: https://github.com/reesehammer/umbra-py/releases/tag/v0.1.0
