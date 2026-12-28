# umbra-py

**Search, preview, load, and convert [Umbra](https://umbra.space/open-data/)
open SAR data.**

[![PyPI downloads](https://img.shields.io/pypi/dm/umbra-py)](https://pypi.org/project/umbra-py/)

Umbra publishes 16–25 cm SAR as **CC BY 4.0** open data, but **no search
API** — only a static STAC tree on S3. `umbra-py` is that layer, so the
archive feels as approachable as Sentinel-1 or Landsat. A community STAC
API (`umbra serve`) and MCP server sit on the same host.

!!! tip "Try it now — no install"
    Browse and search the whole open archive from your browser in the
    **[live showcase](https://umbra-py.space/showcase/)**: a
    zoomable whole-catalog map and an
    interactive explorer, hosted on GitHub Pages, no account or download
    required. Build your own with [`umbra showcase`](cli.md).

!!! note "Status"
    **v0.1.4.** Discovery, download, xarray loading,
    SICD → geocoded COG, change composites, chips, a STAC API
    (`umbra serve`, hosted at [https://api.umbra-py.space/](https://api.umbra-py.space/)),
    and an MCP server all ship.
    This is not an InSAR toolbox — see [limitations](guides/limitations.md).
    The weekly index reflects what Umbra has published: as of 2026-12-28,
    `built_at` 2026-12-28, 17,321 items, newest acquisition 2026-12-14.
    Not affiliated with Umbra Lab, Inc.

<div id="umbra-usage" hidden>
<p id="umbra-usage-lead">Searches served since <time id="umbra-usage-since" datetime="2026-11-20">Nov 20, 2026</time>: <strong id="umbra-usage-count"></strong></p>
</div>

## What it gives you

- **Discovery** — search Umbra's 17+ TB static STAC catalog by area, date, and
  product type, by place name, or by polygon — no search API required. Build a
  local SQLite index (or fetch the prebuilt weekly snapshot) for near-instant
  offline repeats.
- **Download** — resume-safe HTTPS downloads with integrity verification.
- **Convert** — turn a complex SICD product into a map-ready, geocoded
  cloud-optimized GeoTIFF (`umbra convert`). **Amplitude only** — phase is
  discarded. Optional DEM terrain orthorectification, geoid correction, and
  radiometric terrain flattening. For phase-preserving SICD/CPHD download,
  see [Complex products](guides/complex-downstream.md).
- **Load** — read a clipped/decimated scene straight into `xarray`.
- **Visualize** — interactive Folium maps, HTML thumbnail galleries, full-res
  browser viewers, before/after swipes, change composites, and time scans.
- **ML prep** — cut scenes into georeferenced training chips with metadata.
- **AI-native surfaces** — an MCP server (`umbra-mcp`), a read-only STAC API
  (`umbra serve`, hosted at [https://api.umbra-py.space/](https://api.umbra-py.space/)), native LangChain /
  LlamaIndex tools, plus model-backed natural-language search, scene
  description, and visual similarity.

## Next steps

- [Install](install.md) the right extras for what you need.
- Work through the [Quickstart](quickstart.md).
- Listing the open-data bucket yourself? [Replace your crawler](replace-crawler.md)
  covers index provenance, coverage, validation, and freshness.
- Explore the [example notebooks](guides/notebooks.md).
- Need phase? [Complex products (SICD/CPHD)](guides/complex-downstream.md)
  — download and stop; convert discards phase.
- See how open Umbra data shows up in [research](guides/research.md) (ProSR-inspired ISR cookbook).
- Cite the software and attribute the imagery: [Citing](citing.md).
- Connect [Claude Desktop or Claude Code](mcp.md) to the hosted MCP.
- Read the [hosted API limits](hosted-limits.md): best-effort uptime, the
  rate limit, page size, CORS, and the release fallback. Anonymous use of
  the hosted API is limited; a free key raises that limit. Request one with
  `POST /keys` or `umbra keys request --email you@example.com`
  ([API keys](hosted-limits.md#api-keys)).
- Reach for the [CLI reference](cli.md) or the API reference in the sidebar.

## License & attribution

`umbra-py` is Apache-2.0. Umbra's open imagery is licensed **CC BY 4.0**.
The copyright notice Umbra requires, and a BibTeX entry for the software,
are on [Citing](citing.md). This is an independent, unofficial toolkit and
is not affiliated with or endorsed by Umbra Lab, Inc.
