"""Tests for the umbra-mcp MCP server (``umbra_py.mcp_server``).

The whole module is skipped when the ``mcp`` extra is not installed, so the
core CI job (which installs only ``[dev]``) never sees it; the all-extras job
installs ``[dev,all,mcp]`` and runs it. Everything here is offline: network is
mocked with ``responses`` and the renderers are patched, so no live catalog
access is required and the suite stays deterministic.
"""

from __future__ import annotations

import asyncio
import copy
import json
import struct
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import requests
import responses

pytest.importorskip("mcp")

from mcp.server.mcpserver import Image  # noqa: E402

from umbra_py import _http  # noqa: E402
from umbra_py import mcp_server as ms  # noqa: E402
from umbra_py.exceptions import (  # noqa: E402
    AssetNotFoundError,
    DownloadError,
    MissingDependencyError,
)
from umbra_py.models import UmbraItem  # noqa: E402

DATA_DIR = Path(__file__).parent / "data"
ITEM_URL = "https://umbra-open-data-catalog.s3.amazonaws.com/x/item.stac.v2.json"
_NOMINATIM = "https://nominatim.openstreetmap.org/search"


@pytest.fixture
def sample_item_dict() -> dict:
    return json.loads((DATA_DIR / "sample_item.json").read_text())


def _with_polarization(base: dict, pol: str) -> dict:
    item = copy.deepcopy(base)
    item["properties"]["sar:polarizations"] = [pol]
    return item


# --------------------------------------------------------------------------
# Server assembly
# --------------------------------------------------------------------------


def test_every_tool_argument_has_a_one_line_description():
    """Callers pick arguments from the schema, not from a wall of prose."""
    server = ms.build_server()
    missing: list[str] = []
    for tool in asyncio.run(server.list_tools()):
        props = tool.input_schema.get("properties") or {}
        for name, prop in props.items():
            description = prop.get("description")
            if not isinstance(description, str) or not description.strip() or "\n" in description:
                missing.append(f"{tool.name}.{name}")
    assert missing == []


def test_area_argument_says_a_task_miss_is_geocoded():
    """The schema text matches the fallback. Names, types, and defaults stay."""
    server = ms.build_server()
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    for name in ("search_catalog", "find_repeat_sites"):
        prop = tools[name].input_schema["properties"]["area"]
        description = prop["description"]
        assert "geocoded" in description
        assert "\n" not in description
        assert prop.get("default") is None


def test_find_repeat_sites_description_stays_short_and_links_the_reference():
    server = ms.build_server()
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    text = tools["find_repeat_sites"].description or ""
    assert len(text) < 4000
    assert "https://umbra-py.space/find-repeat-sites/" in text
    page = Path(__file__).resolve().parents[1] / "docs" / "find-repeat-sites.md"
    nav = (Path(__file__).resolve().parents[1] / "mkdocs.yml").read_text(encoding="utf-8")
    assert page.is_file()
    assert "find-repeat-sites.md" in nav


def test_write_tools_advertise_read_only_false_and_destructive():
    """Local ``download_asset`` can delete a partial sidecar.

    Local ``watch_site`` replaces the stored baseline. A repeat call is not a
    no-op when a partial download can resume or the archive has grown, so
    ``idempotentHint`` stays unset. ``openWorldHint`` stays unset too.
    """
    server = ms.build_server()
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    for name in ("download_asset", "watch_site"):
        annotations = tools[name].annotations
        assert annotations is not None
        assert annotations.read_only_hint is False
        assert annotations.destructive_hint is True
        assert annotations.open_world_hint is None
        assert annotations.idempotent_hint is None
        wire = tools[name].model_dump(by_alias=True, exclude_none=True)
        assert wire["annotations"]["readOnlyHint"] is False
        assert wire["annotations"]["destructiveHint"] is True
        assert "openWorldHint" not in wire["annotations"]
        assert "idempotentHint" not in wire["annotations"]


def test_build_server_registers_expected_surface():
    server = ms.build_server()
    tools = {t.name for t in asyncio.run(server.list_tools())}
    assert tools == {
        "search_catalog",
        "find_repeat_sites",
        "get_item",
        "geocode_place",
        "index_stats",
        "quicklook",
        "change_composite",
        "timescan",
        "stack_stats",
        "stack_provenance",
        "pick_change_interval",
        "download_asset",
        "watch_site",
        "find_similar",
        "find_similar_text",
        "describe_scene",
        "narrate_change",
        "stamp_description",
        "stamp_narration",
    }
    resources = {str(r.uri) for r in asyncio.run(server.list_resources())}
    assert resources == {"umbra://context", "umbra://index/stats"}
    prompts = {p.name for p in asyncio.run(server.list_prompts())}
    assert prompts == {
        "monitor-site",
        "watch-site",
        "quantify-change",
        "find-similar-scenes",
        "describe-scene",
        "narrate-change",
        "survey-region",
        "search-by-description",
    }


def test_context_resource_matches_llm_context():
    from umbra_py import llm_context

    server = ms.build_server()
    content = asyncio.run(server.read_resource("umbra://context"))
    payload = json.loads(list(content)[0].content)
    assert payload == llm_context()


def test_build_server_registers_healthz_http_route():
    server = ms.build_server()
    paths = [route.path for route in server._custom_starlette_routes]
    assert "/healthz" in paths


def test_run_stdio_is_the_default(monkeypatch):
    seen: dict = {}

    class _Stub:
        def run(self, transport: str = "stdio", **kwargs: object) -> None:
            seen["transport"] = transport
            seen["kwargs"] = kwargs

    monkeypatch.setattr(ms, "build_server", lambda: _Stub())
    ms.run()
    assert seen["transport"] == "stdio"
    assert seen["kwargs"] == {}


def test_run_http_uses_streamable_http(monkeypatch):
    import logging

    from umbra_py._mcp_log import _STREAMABLE_HTTP_LOGGER, _StatelessSessionFilter

    seen: dict = {}

    class _Stub:
        def run(self, transport: str = "stdio", **kwargs: object) -> None:
            seen["transport"] = transport
            seen.update(kwargs)

    monkeypatch.setattr(ms, "build_server", lambda: _Stub())
    ms.run(http=True, host="0.0.0.0", port=9999, path="/mcp")
    assert seen["transport"] == "streamable-http"
    assert seen["host"] == "0.0.0.0"
    assert seen["port"] == 9999
    assert seen["streamable_http_path"] == "/mcp"
    assert seen["stateless_http"] is True
    target = logging.getLogger(_STREAMABLE_HTTP_LOGGER)
    assert any(isinstance(item, _StatelessSessionFilter) for item in target.filters)


def test_cli_mcp_http_flag_forwards_bind(monkeypatch):
    from click.testing import CliRunner

    from umbra_py.cli import cli

    seen: dict = {}
    monkeypatch.setattr(ms, "run", lambda **kwargs: seen.update(kwargs))
    result = CliRunner().invoke(cli, ["mcp", "--http", "--host", "0.0.0.0", "--port", "9000"])
    assert result.exit_code == 0, result.output
    assert seen == {"http": True, "host": "0.0.0.0", "port": 9000, "path": "/mcp"}


def test_cli_mcp_http_reads_railway_port_env(monkeypatch):
    from click.testing import CliRunner

    from umbra_py.cli import cli

    seen: dict = {}
    monkeypatch.setattr(ms, "run", lambda **kwargs: seen.update(kwargs))
    monkeypatch.setenv("PORT", "8080")
    result = CliRunner().invoke(cli, ["mcp", "--http"])
    assert result.exit_code == 0, result.output
    assert seen["http"] is True
    assert seen["port"] == 8080


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------


@responses.activate
def test_get_item_returns_context_card(sample_item_dict):
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    card = ms.get_item(ITEM_URL)
    assert card["id"] == sample_item_dict["id"]
    # The card carries the change-detection caveat and the license line — the
    # things a model needs that a human already knows.
    assert "polarization_caveat" in card
    assert card["attribution"]


@responses.activate
def test_geocode_place_tool_returns_bbox(sample_item_dict):
    responses.add(
        responses.GET,
        _NOMINATIM,
        json=[{"boundingbox": ["32.5", "42.0", "-124.4", "-114.1"], "display_name": "California"}],
        status=200,
    )
    out = ms.geocode_place("California")
    assert out["bbox"] == [-124.4, 32.5, -114.1, 42.0]
    assert out["display_name"] == "California"


@responses.activate
def test_search_catalog_geocodes_place_and_returns_cards(sample_item_dict, monkeypatch):
    responses.add(
        responses.GET,
        _NOMINATIM,
        json=[{"boundingbox": ["10.0", "11.0", "-68.0", "-67.0"], "display_name": "Somewhere"}],
        status=200,
    )
    item = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)

    class _FakeCatalog:
        def search(self, **kwargs):
            _FakeCatalog.kwargs = kwargs
            return iter([item])

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    # Force the live path regardless of any local index on the machine.
    out = ms.search_catalog(place="Somewhere", limit=5, local=False)

    assert out["source"] == "live-catalog"
    assert out["count"] == 1
    assert out["resolved_place"] == "Somewhere"
    assert out["resolved_bbox"] == [-68.0, 10.0, -67.0, 11.0]
    assert out["items"][0]["id"] == sample_item_dict["id"]
    # The geocoded bbox is passed through to the deterministic search layer.
    assert _FakeCatalog.kwargs["bbox"] == (-68.0, 10.0, -67.0, 11.0)
    assert _FakeCatalog.kwargs["limit"] == 5
    # place= is the geocoder path already. It does not add the area-fallback mark.
    assert "matched_by" not in out
    assert "hint" not in out


def test_search_catalog_area_hit_adds_nothing(sample_item_dict, monkeypatch):
    """A task-name area= is the same card as before, with no geocode fields."""
    item = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)

    class _FakeCatalog:
        def search(self, **kwargs):
            _FakeCatalog.kwargs = kwargs
            return iter([item])

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())

    def _boom(_query: str):
        raise AssertionError("geocoded a task-name hit")

    monkeypatch.setattr(ms, "_geocode_place", _boom)
    out = ms.search_catalog(area="anywhere", limit=20, local=False)
    assert out["count"] == 1
    assert out["items"][0]["id"] == sample_item_dict["id"]
    assert "matched_by" not in out
    assert "hint" not in out
    assert _FakeCatalog.kwargs["area"] == "anywhere"
    assert _FakeCatalog.kwargs["limit"] == 20


def test_search_catalog_area_with_point_does_not_geocode(monkeypatch):
    """A Point intersects is a footprint, so a task miss is not geocoded."""

    class _Miss:
        def has_matching_task(self, area, *, fuzzy):
            return False

        def search(self, **kwargs):
            _Miss.kwargs = kwargs
            return iter(())

    def _boom(_query: str):
        raise AssertionError("geocoded an area that already had intersects")

    monkeypatch.setattr(ms, "_search_source", lambda *a, **k: (_Miss(), False))
    monkeypatch.setattr(ms, "_geocode_place", _boom)
    out = ms.search_catalog(
        area="Austin",
        intersects={"type": "Point", "coordinates": [0.0, 0.0]},
        local=False,
    )
    assert "hint" not in out
    assert "matched_by" not in out
    assert _Miss.kwargs["area"] == "Austin"
    assert _Miss.kwargs["intersects"][0] == [(0.0, 0.0)]


def test_search_catalog_area_miss_geocodes_and_reports_it(sample_item_dict, monkeypatch):
    item = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)

    class _FakeCatalog:
        def has_matching_task(self, area, *, fuzzy):
            return False

        def search(self, **kwargs):
            _FakeCatalog.kwargs = kwargs
            return iter([item])

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    monkeypatch.setattr(
        ms, "_geocode_place", lambda _query: ((-97.9, 30.1, -97.5, 30.5), "Austin, Texas")
    )
    out = ms.search_catalog(area="Austin", limit=20, local=False)
    assert out["matched_by"] == "geocode"
    assert out["resolved_place"] == "Austin, Texas"
    assert out["resolved_bbox"] == [-97.9, 30.1, -97.5, 30.5]
    assert out["count"] == 1
    assert "hint" not in out
    assert _FakeCatalog.kwargs["area"] is None
    assert _FakeCatalog.kwargs["bbox"] == (-97.9, 30.1, -97.5, 30.5)


def test_search_catalog_area_and_geocode_miss_returns_a_hint(monkeypatch):
    from umbra_py.exceptions import GeocodeError

    class _FakeCatalog:
        def has_matching_task(self, area, *, fuzzy):
            return False

        def search(self, **kwargs):
            raise AssertionError("searched after both misses")

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())

    def _miss(_query: str):
        raise GeocodeError("No place matched 'TSMC'.")

    monkeypatch.setattr(ms, "_geocode_place", _miss)
    out = ms.search_catalog(area="TSMC", local=False)
    assert out["count"] == 0
    assert out["items"] == []
    assert out["hint"] == "no task named TSMC; try place= or bbox="
    assert out["resolved_area"] == "TSMC"
    assert "matched_by" not in out


def test_search_catalog_and_sites_area_geocode_unavailable_is_a_hint(monkeypatch):
    """A busy or unreachable fallback is an empty result, not a tool error."""
    from umbra_py.exceptions import GeocodeError

    class _FakeCatalog:
        def has_matching_task(self, area, *, fuzzy):
            return False

        def search(self, **kwargs):
            raise AssertionError("searched after geocoding was unavailable")

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    messages = (
        "Geocoding is busy on this host; retry in a few seconds.",
        "Could not reach the geocoding service: timed out",
    )
    for message in messages:

        def _down(_query: str, message: str = message) -> tuple:
            raise GeocodeError(message)

        monkeypatch.setattr(ms, "_geocode_place", _down)
        for call in (
            lambda: ms.search_catalog(area="Austin", local=False),
            lambda: ms.find_repeat_sites(area="Austin", local=False),
        ):
            out = call()
            assert out["count"] == 0
            assert out.get("items", out.get("sites")) == []
            assert out["hint"] == "no task named Austin; geocoding was unavailable"
            assert out["resolved_area"] == "Austin"
            assert "matched_by" not in out


def test_find_repeat_sites_area_miss_geocodes(monkeypatch):
    class _FakeCatalog:
        def has_matching_task(self, area, *, fuzzy):
            return False

        def search(self, **kwargs):
            _FakeCatalog.kwargs = kwargs
            return iter([_site_pass("Centerfield", d) for d in (1, 3)])

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    monkeypatch.setattr(
        ms, "_geocode_place", lambda _query: ((-112.1, 39.0, -111.8, 39.3), "Dubai")
    )
    out = ms.find_repeat_sites(area="Dubai", local=False)
    assert out["matched_by"] == "geocode"
    assert out["resolved_place"] == "Dubai"
    assert out["resolved_area"] is None
    assert out["count"] == 1
    assert _FakeCatalog.kwargs["area"] is None
    assert _FakeCatalog.kwargs["bbox"] == (-112.1, 39.0, -111.8, 39.3)


def _site_pass(task, day, *, pols=("VV",), assets=("GEC",)):
    """One dated pass of ``task`` whose href carries the task path coverage groups on."""
    return UmbraItem.from_dict(
        {
            "type": "Feature",
            "id": f"{task}-{day}",
            "bbox": [-112.0, 39.1, -111.9, 39.2],
            "geometry": None,
            "properties": {
                "datetime": f"2024-0{day}-08T00:00:00Z",
                "sar:polarizations": list(pols),
            },
            "assets": {a: {} for a in assets},
        },
        href=f"https://x.s3.amazonaws.com/sar-data/tasks/{task}/t/{day}/i.stac.v2.json",
    )


def test_find_repeat_sites_ranks_the_pool_and_hands_pass_urls_onward(monkeypatch):
    # A deep site (three passes) and a shallow one (one pass); min_passes drops the
    # shallow one, and the ranking is single-sourced with `umbra sites`.
    pool = [_site_pass("Centerfield", d) for d in (1, 3, 6)] + [_site_pass("Lone", 2)]

    class _FakeCatalog:
        def search(self, **kwargs):
            _FakeCatalog.kwargs = kwargs
            return iter(pool)

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    out = ms.find_repeat_sites(area="anywhere", limit=100, local=False)

    assert out["source"] == "live-catalog"
    assert out["count"] == 1  # only Centerfield clears min_passes=2
    site = out["sites"][0]
    assert site["task"] == "Centerfield"
    assert site["passes"] == 3
    # The pass URLs come back oldest-first, ready to hand to pick_change_interval.
    assert len(site["hrefs"]) == 3
    assert site["hrefs"][0].endswith("/t/1/i.stac.v2.json")
    assert site["hrefs"][-1].endswith("/t/6/i.stac.v2.json")
    assert out["attribution"]
    # The pool filters reach the deterministic search layer, uncapped per task so a
    # site's full depth is counted.
    assert _FakeCatalog.kwargs["area"] == "anywhere"
    assert "max_per_task" not in _FakeCatalog.kwargs


def test_find_repeat_sites_echoes_the_ranking_and_selection_inputs(monkeypatch):
    # The answer records how it was ranked and filtered, so a chain reads the
    # selection from the result rather than from its own request. Dates are echoed
    # as the raw expressions the caller passed, not the day they resolve to.
    class _FakeCatalog:
        def search(self, **kwargs):
            return iter([_site_pass("Alpha", d) for d in (1, 3, 6)])

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    out = ms.find_repeat_sites(
        local=False,
        rank_by="recency",
        top=5,
        min_passes=3,
        active_since="6 months ago",
        max_revisit_days=45.0,
    )

    query = out["query"]
    assert query["rank_by"] == "recency"
    assert query["top"] == 5
    assert query["min_passes"] == 3
    # The raw expression is preserved verbatim -- "what did I ask for?".
    assert query["active_since"] == "6 months ago"
    assert query["max_revisit_days"] == 45.0
    # Every selection key is present; unset filters echo as null.
    assert query["active_before"] is None
    assert query["first_since"] is None
    assert query["median_revisit_days"] is None
    assert query["min_span_days"] is None
    assert set(query) == {
        "rank_by",
        "top",
        "min_passes",
        "active_since",
        "active_before",
        "first_since",
        "first_before",
        "max_revisit_days",
        "median_revisit_days",
        "min_span_days",
        "max_span_days",
    }


def test_find_repeat_sites_geocodes_place_and_reports_it(monkeypatch):
    monkeypatch.setattr(ms, "_geocode_place", lambda q: ((-68.0, 10.0, -67.0, 11.0), "Somewhere"))

    class _FakeCatalog:
        def search(self, **kwargs):
            _FakeCatalog.kwargs = kwargs
            return iter([_site_pass("Alpha", d) for d in (1, 3)])

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    out = ms.find_repeat_sites(place="Somewhere", local=False)

    assert out["resolved_place"] == "Somewhere"
    assert out["resolved_bbox"] == [-68.0, 10.0, -67.0, 11.0]
    assert _FakeCatalog.kwargs["bbox"] == (-68.0, 10.0, -67.0, 11.0)


def test_find_repeat_sites_rejects_bbox_with_intersects():
    with pytest.raises(ValueError, match="intersects or bbox"):
        ms.find_repeat_sites(bbox=[0, 0, 1, 1], intersects={"type": "Point", "coordinates": [0, 0]})


def test_find_repeat_sites_rank_by_comparable_prefers_the_analysable_series(monkeypatch):
    # Broad: 5 raw passes, only the VV pair differenceable. Deep: 3 passes, all
    # VV. Raw ranking puts Broad first; comparable ranking flips them.
    pool = [
        *[_site_pass("Broad", d, pols=("VV",)) for d in (1, 2)],
        *[_site_pass("Broad", d, pols=("HH",)) for d in (3, 4)],
        _site_pass("Broad", 5, pols=("VH",)),
        *[_site_pass("Deep", d, pols=("VV",)) for d in (6, 7, 8)],
    ]

    class _FakeCatalog:
        def search(self, **kwargs):
            return iter(pool)

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    by_passes = ms.find_repeat_sites(local=False, rank_by="passes")
    assert [s["task"] for s in by_passes["sites"]] == ["Broad", "Deep"]
    by_comparable = ms.find_repeat_sites(local=False, rank_by="comparable")
    assert [s["task"] for s in by_comparable["sites"]] == ["Deep", "Broad"]


def test_find_repeat_sites_rank_by_recency_orders_by_newest_pass(monkeypatch):
    # Deep has more passes but stopped in March; Recent is shallow but imaged into
    # June. The default depth order puts Deep first; recency ranking flips them
    # (the still-active site is the tasking target), while min_passes still gates depth.
    pool = [
        *[_site_pass("Deep", d) for d in (1, 2, 3)],  # newest 2024-03-08
        *[_site_pass("Recent", d) for d in (5, 6)],  # newest 2024-06-08
    ]

    class _FakeCatalog:
        def search(self, **kwargs):
            return iter(pool)

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    by_passes = ms.find_repeat_sites(local=False, rank_by="passes")
    assert [s["task"] for s in by_passes["sites"]] == ["Deep", "Recent"]
    by_recency = ms.find_repeat_sites(local=False, rank_by="recency")
    assert [s["task"] for s in by_recency["sites"]] == ["Recent", "Deep"]


def test_find_repeat_sites_rank_by_cadence_orders_by_typical_revisit(monkeypatch):
    # Deep has more passes but is imaged only quarterly (median gap ~91 days); Tight
    # is shallow but monthly (median gap ~31). The default depth order puts Deep first;
    # cadence ranking flips them (the most-frequently-imaged site heads a monitoring
    # list), reading the median gap the way --median-revisit filters on.
    pool = [
        *[_site_pass("Deep", d) for d in (1, 4, 7, 10)],  # quarterly, median ~91 days
        *[_site_pass("Tight", d) for d in (1, 2)],  # monthly, median ~31 days
    ]

    class _FakeCatalog:
        def search(self, **kwargs):
            return iter(pool)

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    by_passes = ms.find_repeat_sites(local=False, rank_by="passes")
    assert [s["task"] for s in by_passes["sites"]] == ["Deep", "Tight"]
    by_cadence = ms.find_repeat_sites(local=False, rank_by="cadence")
    assert [s["task"] for s in by_cadence["sites"]] == ["Tight", "Deep"]


def test_find_repeat_sites_active_since_filters_to_recent_sites(monkeypatch):
    # Fresh's newest pass is 2024-07-08, Stale's is 2024-03-08 (the _site_pass
    # `day` is the month digit); a cutoff between them keeps only the live site,
    # with its full history intact.
    pool = [
        *[_site_pass("Fresh", d) for d in (5, 6, 7)],
        *[_site_pass("Stale", d) for d in (1, 2, 3)],
    ]

    class _FakeCatalog:
        def search(self, **kwargs):
            return iter(pool)

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    out = ms.find_repeat_sites(local=False, active_since="2024-04-01")
    assert [(s["task"], s["passes"]) for s in out["sites"]] == [("Fresh", 3)]


def test_find_repeat_sites_active_before_filters_to_dormant_sites(monkeypatch):
    # The complement of active_since: a cutoff between the two series' newest passes
    # keeps the dormant site (Stale, newest 2024-03-08), dropping the live one, with
    # its full history intact; with active_since it bounds the newest pass to a window.
    pool = [
        *[_site_pass("Fresh", d) for d in (5, 6, 7)],  # newest 2024-07-08
        *[_site_pass("Stale", d) for d in (1, 2, 3)],  # newest 2024-03-08
    ]

    class _FakeCatalog:
        def search(self, **kwargs):
            return iter(pool)

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    dormant = ms.find_repeat_sites(local=False, active_before="2024-04-01")
    assert [(s["task"], s["passes"]) for s in dormant["sites"]] == [("Stale", 3)]
    window = ms.find_repeat_sites(
        local=False, active_since="2024-04-01", active_before="2024-08-01"
    )
    assert [s["task"] for s in window["sites"]] == ["Fresh"]


def test_find_repeat_sites_first_since_before_filters_by_onset(monkeypatch):
    # The onset (first-seen) twins of the active_* pair, gating each site's earliest
    # pass. Fresh's earliest is 2024-05-08, Stale's is 2024-01-08 (the _site_pass
    # `day` is the month digit).
    pool = [
        *[_site_pass("Fresh", d) for d in (5, 6, 7)],  # first 2024-05-08
        *[_site_pass("Stale", d) for d in (1, 2, 3)],  # first 2024-01-08
    ]

    class _FakeCatalog:
        def search(self, **kwargs):
            return iter(pool)

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    # first_since keeps the newly-appeared series (later onset), with full history.
    newly = ms.find_repeat_sites(local=False, first_since="2024-03-01")
    assert [(s["task"], s["passes"]) for s in newly["sites"]] == [("Fresh", 3)]
    # first_before keeps the long-established one (earlier onset).
    established = ms.find_repeat_sites(local=False, first_before="2024-03-01")
    assert [(s["task"], s["passes"]) for s in established["sites"]] == [("Stale", 3)]
    # Set together they bound the onset to a window.
    window = ms.find_repeat_sites(local=False, first_since="2024-03-01", first_before="2024-06-01")
    assert [s["task"] for s in window["sites"]] == ["Fresh"]


def test_find_repeat_sites_max_revisit_filters_to_reliably_imaged_sites(monkeypatch):
    # Tight is imaged monthly (worst gap ~31 days); Gappy has a half-year hole. A
    # 60-day cadence bound keeps the monitorable site and drops the gappy one.
    pool = [
        *[_site_pass("Tight", m) for m in (1, 2, 3)],  # months Jan/Feb/Mar
        *[_site_pass("Gappy", m) for m in (1, 2, 8)],  # a ~6-month gap to August
    ]

    class _FakeCatalog:
        def search(self, **kwargs):
            return iter(pool)

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    out = ms.find_repeat_sites(local=False, max_revisit_days=60)
    assert [s["task"] for s in out["sites"]] == ["Tight"]


def test_find_repeat_sites_rejects_non_positive_max_revisit():
    with pytest.raises(ValueError, match="max_revisit_days must be positive"):
        ms.find_repeat_sites(max_revisit_days=0, local=False)


def test_find_repeat_sites_median_revisit_filters_to_usually_imaged_sites(monkeypatch):
    # Tight is imaged monthly (median gap ~31 days) but has one half-year outage;
    # Even is imaged every ~3 months (median gap ~91 days). A 60-day typical-cadence
    # bound keeps the usually-frequent Tight and drops Even -- and, being the
    # complement of the worst-case bound, a 100-day worst-gap bound selects the other
    # way (Tight's 184-day hole fails it, Even's steadier cadence passes).
    pool = [
        *[_site_pass("Tight", m) for m in (1, 2, 3, 9)],  # median ~31, worst ~184
        *[_site_pass("Even", m) for m in (1, 4, 7)],  # median ~91, worst ~91
    ]

    class _FakeCatalog:
        def search(self, **kwargs):
            return iter(pool)

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    by_median = ms.find_repeat_sites(local=False, median_revisit_days=60)
    assert [s["task"] for s in by_median["sites"]] == ["Tight"]
    by_max = ms.find_repeat_sites(local=False, max_revisit_days=100)
    assert [s["task"] for s in by_max["sites"]] == ["Even"]


def test_find_repeat_sites_rejects_non_positive_median_revisit():
    with pytest.raises(ValueError, match="median_revisit_days must be positive"):
        ms.find_repeat_sites(median_revisit_days=0, local=False)


def test_find_repeat_sites_min_span_filters_to_long_baseline_sites(monkeypatch):
    # Long spans Jan->Aug (~213 days); Short is confined to Jan->Mar (~60 days). A
    # 120-day baseline bound keeps the long-baseline site and drops the short-window
    # one -- the axis for slow change that needs a long observation window.
    pool = [
        *[_site_pass("Long", m) for m in (1, 4, 8)],  # months Jan/Apr/Aug
        *[_site_pass("Short", m) for m in (1, 2, 3)],  # Jan/Feb/Mar
    ]

    class _FakeCatalog:
        def search(self, **kwargs):
            return iter(pool)

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    out = ms.find_repeat_sites(local=False, min_span_days=120)
    assert [s["task"] for s in out["sites"]] == ["Long"]


def test_find_repeat_sites_rejects_non_positive_min_span():
    with pytest.raises(ValueError, match="min_span_days must be positive"):
        ms.find_repeat_sites(min_span_days=0, local=False)


def test_find_repeat_sites_max_span_filters_to_short_baseline_sites(monkeypatch):
    # The upper twin of min_span: Long spans Jan->Aug (~213 days); Short is confined to
    # Jan->Mar (~60 days). A 120-day ceiling keeps the short-window site and drops the
    # long-baseline one -- the complement selection.
    pool = [
        *[_site_pass("Long", m) for m in (1, 4, 8)],  # months Jan/Apr/Aug
        *[_site_pass("Short", m) for m in (1, 2, 3)],  # Jan/Feb/Mar
    ]

    class _FakeCatalog:
        def search(self, **kwargs):
            return iter(pool)

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    out = ms.find_repeat_sites(local=False, max_span_days=120)
    assert [s["task"] for s in out["sites"]] == ["Short"]


def test_find_repeat_sites_rejects_non_positive_max_span():
    with pytest.raises(ValueError, match="max_span_days must be positive"):
        ms.find_repeat_sites(max_span_days=0, local=False)


def test_find_repeat_sites_rejects_unknown_rank_by():
    with pytest.raises(ValueError, match="rank_by must be one of"):
        ms.find_repeat_sites(rank_by="deepest", local=False)


def test_find_repeat_sites_local_forwards_rank_by_to_rank_sites(tmp_path, monkeypatch):
    from umbra_py.index import CatalogIndex

    db = _build_sites_index(tmp_path, [_site_pass("Alpha", d) for d in (1, 2)])
    monkeypatch.setattr(ms, "default_index_path", lambda: db)
    captured: dict = {}

    def _fake_rank(self, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(CatalogIndex, "rank_sites", _fake_rank)
    ms.find_repeat_sites(local=True, rank_by="comparable")
    assert captured["rank_by"] == "comparable"


def _build_sites_index(tmp_path, pool):
    """Persist hand-built passes into a real CatalogIndex on disk, so the local
    path (which reads SQL, not a patched search) can be exercised."""
    from umbra_py.index import CatalogIndex

    with CatalogIndex(tmp_path / "catalog.db") as idx:
        for item in pool:
            idx.add(item)
    return tmp_path / "catalog.db"


def test_find_repeat_sites_local_ranks_whole_index_not_a_capped_pool(tmp_path, monkeypatch):
    # A deep site whose passes fall outside a `limit`-sized pool ordered by
    # (task, acq_date): the local path must route through CatalogIndex.rank_sites
    # (a GROUP BY task, no pool cap) rather than re-listing `limit` acquisitions,
    # so the deep site is still ranked by all its passes. `limit` is ignored here.
    pool = [
        *[_site_pass("Aaa", d) for d in (1, 2)],
        *[_site_pass("Bbb", d) for d in (3, 4)],
        *[_site_pass("Zzz", d) for d in (5, 6, 7, 8)],
    ]
    db = _build_sites_index(tmp_path, pool)
    monkeypatch.setattr(ms, "default_index_path", lambda: db)

    out = ms.find_repeat_sites(local=True, limit=3)

    assert out["source"] == "local-index"
    # All three sites ranked (limit ignored), the deepest first.
    tasks = [s["task"] for s in out["sites"]]
    assert tasks[0] == "Zzz"
    assert set(tasks) == {"Aaa", "Bbb", "Zzz"}
    assert out["sites"][0]["passes"] == 4


def test_find_repeat_sites_local_forwards_filters_to_rank_sites(tmp_path, monkeypatch):
    # The local path threads geography / task-name / product / SAR filters (and
    # top / min_passes) down to CatalogIndex.rank_sites, and never re-lists a
    # capped pool through search. Centerfield is in the index so this stays a
    # task-name hit (an unmatched area would geocode instead).
    from umbra_py.index import CatalogIndex

    db = _build_sites_index(
        tmp_path, [_site_pass("Alpha", d) for d in (1, 2)] + [_site_pass("Centerfield", 3)]
    )
    monkeypatch.setattr(ms, "default_index_path", lambda: db)
    captured: dict = {}

    def _fake_rank(self, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(CatalogIndex, "rank_sites", _fake_rank)
    out = ms.find_repeat_sites(
        area="Centerfield",
        fuzzy=True,
        products=["GEC"],
        polarizations=["VV"],
        top=5,
        min_passes=3,
        limit=999,
        local=True,
    )

    assert out["source"] == "local-index"
    assert captured["area"] == "Centerfield"
    assert captured["fuzzy"] is True
    assert captured["product_types"] == ["GEC"]
    assert captured["polarizations"] == ["VV"]
    assert captured["top"] == 5
    assert captured["min_passes"] == 3
    # `limit` sizes only the live/token pool -- it is not a rank_sites argument.
    assert "limit" not in captured


def test_search_catalog_local_without_index_errors(monkeypatch, tmp_path):
    monkeypatch.setattr(ms, "default_index_path", lambda: tmp_path / "missing.db")
    with pytest.raises(FileNotFoundError):
        ms.search_catalog(area="anywhere", local=True)


def test_index_stats_absent(monkeypatch, tmp_path):
    monkeypatch.setattr(ms, "default_index_path", lambda: tmp_path / "missing.db")
    out = ms.index_stats()
    assert out["available"] is False
    assert "umbra index fetch" in out["hint"]


# --------------------------------------------------------------------------
# Canopy commercial-archive backend (configured via $UMBRA_CANOPY_TOKEN)
# --------------------------------------------------------------------------


def test_search_catalog_uses_canopy_archive_when_token_set(sample_item_dict, monkeypatch):
    item = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)

    class _FakeArchive:
        def __init__(self, *a, **k):
            _FakeArchive.token = k.get("token")

        def search(self, **kwargs):
            return iter([item])

    monkeypatch.setenv(ms.CANOPY_TOKEN_ENV, "secret-token")
    monkeypatch.setattr(ms, "UmbraCatalog", _FakeArchive)
    # A configured token routes the search to the commercial archive regardless
    # of any local index on the machine (local left unset).
    out = ms.search_catalog(area="anywhere", limit=5)

    assert out["source"] == "canopy-archive"
    assert out["count"] == 1
    assert out["items"][0]["id"] == sample_item_dict["id"]
    # The token is only ever handed to the catalog, never surfaced in the result.
    assert _FakeArchive.token == "secret-token"
    assert "secret-token" not in json.dumps(out)


def test_search_catalog_token_rejects_local_index(monkeypatch):
    monkeypatch.setenv(ms.CANOPY_TOKEN_ENV, "secret-token")
    # The archive is a live STAC API with no local index, so forcing local=True
    # while a token is configured is a deliberate, explained error.
    with pytest.raises(ValueError, match="commercial archive"):
        ms.search_catalog(area="anywhere", local=True)


def test_get_item_looks_up_archive_by_id_with_token(sample_item_dict, monkeypatch):
    item = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)

    class _FakeArchive:
        def __init__(self, *a, **k):
            self.token = k.get("token")

        def get_item(self, item_id):
            return item if item_id == item.id else None

    monkeypatch.setenv(ms.CANOPY_TOKEN_ENV, "secret-token")
    monkeypatch.setattr(ms, "UmbraCatalog", _FakeArchive)
    card = ms.get_item(item.id)
    assert card["id"] == sample_item_dict["id"]


def test_get_item_archive_missing_id_raises(monkeypatch):
    class _FakeArchive:
        def __init__(self, *a, **k):
            pass

        def get_item(self, item_id):
            return None

    monkeypatch.setenv(ms.CANOPY_TOKEN_ENV, "secret-token")
    monkeypatch.setattr(ms, "UmbraCatalog", _FakeArchive)
    with pytest.raises(ValueError, match="Canopy commercial archive"):
        ms.get_item("no-such-id")


@responses.activate
def test_get_item_reads_url_directly_even_with_token(sample_item_dict, monkeypatch):
    # With a token set, a bare id hits the archive, but a full URL is still read
    # directly as an open-data sidecar — the "://" escape hatch.
    monkeypatch.setenv(ms.CANOPY_TOKEN_ENV, "secret-token")
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    card = ms.get_item(ITEM_URL)
    assert card["id"] == sample_item_dict["id"]


def test_build_server_instructions_mention_archive_with_token(monkeypatch):
    monkeypatch.setenv(ms.CANOPY_TOKEN_ENV, "secret-token")
    server = ms.build_server()
    assert "canopy-archive" in (server.instructions or "")


def test_build_server_instructions_mention_optional_hosted_keys():
    text = ms.build_server().instructions or ""
    assert "POST /keys" in text
    assert "umbra keys request --email" in text
    assert "429" in text


# --------------------------------------------------------------------------
# Image tools + deterministic guards
# --------------------------------------------------------------------------


@responses.activate
def test_quicklook_returns_image_block(sample_item_dict, monkeypatch):
    from PIL import Image as PILImage

    import umbra_py.viz as viz

    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    monkeypatch.setattr(viz, "quicklook", lambda item, **kw: PILImage.new("RGB", (4, 4), (1, 2, 3)))
    out = ms.quicklook(ITEM_URL)
    assert isinstance(out[0], Image)
    assert ms.ATTRIBUTION in out[1]
    assert '"source":"rendered"' in out[1]


def _tiny_png(width: int = 128, height: int = 128) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height)
    )


@responses.activate
def test_quicklook_prefers_a_baked_preview(sample_item_dict, monkeypatch, tmp_path):
    """``preview="auto"`` (the default) reads the index, so a public host can
    show a scene without streaming a COG."""
    from umbra_py.index import CatalogIndex

    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    baked = _tiny_png()
    db_path = tmp_path / "catalog.db"
    with CatalogIndex(db_path) as index:
        index.add(UmbraItem.from_dict(sample_item_dict, href=ITEM_URL))
        index.commit()
        index.bake_thumbnails(renderer=lambda _item: baked)
        index.commit()
    monkeypatch.setattr(ms, "default_index_path", lambda: db_path)

    def boom(*_a, **_k):
        raise AssertionError("streamed a COG that was already baked")

    import umbra_py.viz as viz

    monkeypatch.setattr(viz, "quicklook", boom)

    out = ms.quicklook(ITEM_URL, max_size=1024)
    assert isinstance(out[0], Image)
    assert "BAKED PREVIEW" in out[1]
    assert "max_size=1024 was ignored" in out[1]
    assert "uvx --from 'umbra-py[mcp]' umbra-mcp" in out[1]
    assert "higher-resolution" in out[1]
    assert '"substituted":true' in out[1]
    assert out[0].data == baked


@responses.activate
def test_quicklook_public_host_refuses_to_stream_a_cog(sample_item_dict, monkeypatch, tmp_path):
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    monkeypatch.setattr(ms, "default_index_path", lambda: tmp_path / "missing.db")
    ms.configure(cog_streaming=False)
    with pytest.raises(ValueError, match="does not proxy"):
        ms.quicklook(ITEM_URL, preview="render")


def test_public_host_refuses_cog_tools():
    ms.configure(cog_streaming=False)
    with pytest.raises(ValueError, match="does not proxy"):
        ms.change_composite(["http://example/a", "http://example/b"])
    with pytest.raises(ValueError, match="does not proxy"):
        ms.stack_stats(["http://example/a", "http://example/b"])
    with pytest.raises(ValueError, match="does not proxy"):
        ms.stack_provenance(["http://example/a", "http://example/b"])
    with pytest.raises(ValueError, match="does not proxy"):
        ms.narrate_change(["http://example/a", "http://example/b"])


def test_search_catalog_invalid_limit_lists_accepted_arguments():
    """A value the schema already rejects names every argument, including ``limit``.

    ``limit`` is the page size. The input schema (names, types, defaults) stays
    the one ``tests/mcp_contract.json`` pins.
    """
    from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
    from pydantic import ValidationError

    contract = json.loads((Path(__file__).parent / "mcp_contract.json").read_text())
    server = ms.build_server()
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    schema = tools["search_catalog"].input_schema
    assert set(schema["properties"]) == set(contract["search_catalog"]["args"])
    assert schema["properties"]["limit"]["default"] == 20
    assert "max_results" not in schema["properties"]
    assert schema.get("additionalProperties") is None

    with pytest.raises(ToolError, match="rejected limit") as bad_limit:
        asyncio.run(server.call_tool("search_catalog", {"limit": "nope"}))
    assert not isinstance(bad_limit.value, UnexpectedToolError)
    assert isinstance(bad_limit.value.__cause__, ValidationError)
    assert any(err["loc"] == ("limit",) for err in bad_limit.value.__cause__.errors())
    limit_text = str(bad_limit.value)
    assert "integer" in limit_text
    assert "Accepted arguments:" in limit_text
    for name in schema["properties"]:
        assert name in limit_text.split("Accepted arguments:", 1)[1]
    assert "The maximum number of cards is limit (integer, default 20)." in limit_text
    assert "Traceback" not in limit_text

    # A schema-valid call still reaches the tool. semantic=True with no area
    # is refused by the function, not by argument validation.
    with pytest.raises(ToolError, match="needs `area`") as semantic:
        asyncio.run(server.call_tool("search_catalog", {"semantic": True}))
    assert "Accepted arguments:" not in str(semantic.value)


def test_search_catalog_ignores_an_unknown_extra_key(monkeypatch):
    """An extra key is dropped. The search runs at the default page size."""
    captured: dict = {}

    class _FakeCatalog:
        def has_matching_task(self, area, *, fuzzy):
            return True

        def search(self, **kwargs):
            captured.update(kwargs)
            return iter([])

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    server = ms.build_server()
    result = asyncio.run(
        server.call_tool(
            "search_catalog",
            {"area": "anywhere", "max_results": 10, "local": False},
        )
    )
    assert not result.is_error
    assert captured["area"] == "anywhere"
    assert captured["limit"] == 20
    assert "max_results" not in captured


def test_public_host_cog_refusals_reach_the_client():
    """Regression: MCP SDK 2 strips anything but ToolError to
    ``Error executing tool <name>`` with the original on ``__cause__`` only.

    Direct calls still raise ``ValueError`` (see
    :func:`test_public_host_refuses_cog_tools`); the registered tool has to
    convert that so the local-server hint survives ``server.call_tool``.
    """
    from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

    ms.configure(cog_streaming=False)
    server = ms.build_server()
    calls = (
        ("change_composite", {"urls": ["http://example/a", "http://example/b"]}),
        ("stack_stats", {"urls": ["http://example/a", "http://example/b"]}),
        ("narrate_change", {"urls": ["http://example/a", "http://example/b"]}),
    )
    for name, arguments in calls:
        with pytest.raises(ToolError, match="does not proxy") as excinfo:
            asyncio.run(server.call_tool(name, arguments))
        assert not isinstance(excinfo.value, UnexpectedToolError), name
        assert "uvx --from 'umbra-py[mcp]' umbra-mcp" in str(excinfo.value)


@responses.activate
def test_image_tools_reach_the_client_as_image_blocks(sample_item_dict, monkeypatch):
    """Regression: the picture has to survive the *server*, not just the function.

    Every test above calls the tool functions directly, so nothing exercised the
    path a client actually takes. Through it, the SDK derives a structured-output
    schema from the ``list[Any]`` return annotation and serializes the result
    against it -- which cannot represent an ``Image``, so every call to the three
    image tools failed with ``ToolError: Unable to serialize unknown type``.
    They are registered without structured output for exactly this reason.
    """
    from PIL import Image as PILImage

    import umbra_py.viz as viz

    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    monkeypatch.setattr(viz, "quicklook", lambda item, **kw: PILImage.new("RGB", (4, 4), (1, 2, 3)))

    server = ms.build_server()
    result = asyncio.run(server.call_tool("quicklook", {"url": ITEM_URL}))

    assert not result.is_error, result.content
    kinds = [type(block).__name__ for block in result.content]
    assert kinds == ["ImageContent", "TextContent"], kinds
    assert ms.ATTRIBUTION in result.content[1].text


def test_json_tools_keep_structured_output():
    """The opt-out is scoped to the image tools: everything answering in JSON
    still advertises an output schema, which is what lets a client parse it."""
    server = ms.build_server()
    schemas = {t.name: t.output_schema for t in asyncio.run(server.list_tools())}

    for name in (
        "quicklook",
        "change_composite",
        "timescan",
        "describe_scene",
        "narrate_change",
    ):
        assert schemas[name] is None, name
    for name in (
        "search_catalog",
        "get_item",
        "stack_stats",
        "stack_provenance",
        "download_asset",
    ):
        assert schemas[name] is not None, name


@responses.activate
def test_change_composite_refuses_mixed_polarization(sample_item_dict):
    vv_url = ITEM_URL
    hh_url = ITEM_URL.replace("item", "item2")
    responses.add(
        responses.GET, vv_url, json=_with_polarization(sample_item_dict, "VV"), status=200
    )
    responses.add(
        responses.GET, hh_url, json=_with_polarization(sample_item_dict, "HH"), status=200
    )
    with pytest.raises(ValueError, match="polarization"):
        ms.change_composite([vv_url, hh_url])


def _without_polarization(base: dict) -> dict:
    item = copy.deepcopy(base)
    item["properties"].pop("sar:polarizations", None)
    return item


@responses.activate
def test_change_composite_warns_when_polarization_unverifiable(sample_item_dict, monkeypatch):
    """A pass with no polarization metadata is not a *visible* mix, so the render
    is not refused -- but same-polarization then can't be verified, so the tool
    rides a structured caution block alongside the picture rather than handing
    back a possibly-suspect composite with no signal."""
    from PIL import Image as PILImage

    import umbra_py.viz as viz

    vv_url = ITEM_URL
    blank_url = ITEM_URL.replace("item", "item2")
    responses.add(
        responses.GET, vv_url, json=_with_polarization(sample_item_dict, "VV"), status=200
    )
    responses.add(
        responses.GET, blank_url, json=_without_polarization(sample_item_dict), status=200
    )
    monkeypatch.setattr(
        viz, "change_composite", lambda items, **kw: PILImage.new("RGB", (4, 4), (1, 2, 3))
    )

    out = ms.change_composite([vv_url, blank_url])

    assert isinstance(out[0], Image)  # the picture still ships
    texts = [b for b in out[1:] if isinstance(b, str)]
    advisory = next(t for t in texts if "could not verify" in t)
    assert "1 of 2" in advisory
    assert out[-1].endswith(ms.ATTRIBUTION)  # the caption (with attribution) stays last


@responses.activate
def test_change_composite_no_advisory_when_polarization_verified(sample_item_dict, monkeypatch):
    """When every pass declares one and the same polarization the composite is
    fully verified, so no caution block is added and the shape is image + caption."""
    from PIL import Image as PILImage

    import umbra_py.viz as viz

    first_url = ITEM_URL
    second_url = ITEM_URL.replace("item", "item2")
    responses.add(
        responses.GET, first_url, json=_with_polarization(sample_item_dict, "VV"), status=200
    )
    responses.add(
        responses.GET, second_url, json=_with_polarization(sample_item_dict, "VV"), status=200
    )
    monkeypatch.setattr(
        viz, "change_composite", lambda items, **kw: PILImage.new("RGB", (4, 4), (1, 2, 3))
    )

    out = ms.change_composite([first_url, second_url])

    assert isinstance(out[0], Image)
    assert len(out) == 2  # image + caption, no advisory
    assert out[1].endswith(ms.ATTRIBUTION)


@responses.activate
def test_stack_stats_measures_the_series_in_numbers(sample_item_dict, monkeypatch):
    """The quantitative counterpart to the render tools: JSON, no model, no image."""
    pytest.importorskip("xarray")
    pytest.importorskip("rasterio")

    from umbra_py import load

    second_url = ITEM_URL.replace("item", "item2")
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    responses.add(responses.GET, second_url, json=sample_item_dict, status=200)

    seen: dict = {}

    def fake_to_stack(items, **kwargs):
        seen.update(kwargs)
        seen["items"] = list(items)
        return _constant_cube()

    monkeypatch.setattr(load, "to_stack", fake_to_stack)
    out = ms.stack_stats([ITEM_URL, second_url], bbox=[1.0, 2.0, 3.0, 4.0])

    # The agent surface asks for the projected grid and the decibel scale, so the
    # areas it reports are equal-area and the deltas are radiometric.
    assert seen["crs"] == "utm"
    assert seen["db"] is True
    assert seen["bbox"] == (1.0, 2.0, 3.0, 4.0)
    assert len(seen["items"]) == 2
    assert out["count"] == 2
    assert out["net_change"]["mean_delta_db"] == pytest.approx(6.0206, abs=0.01)
    assert out["net_change"]["changed_area_km2"] is not None
    assert out["attribution"] == ms.ATTRIBUTION
    assert out["caveats"]


@responses.activate
def test_stack_stats_blocks_add_the_spatial_breakdown(sample_item_dict, monkeypatch):
    """The agent asks *where* on the site by passing blocks=N; no model, no image."""
    pytest.importorskip("xarray")
    pytest.importorskip("rasterio")

    from umbra_py import load

    second_url = ITEM_URL.replace("item", "item2")
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    responses.add(responses.GET, second_url, json=sample_item_dict, status=200)
    monkeypatch.setattr(load, "to_stack", lambda items, **kwargs: _constant_cube())

    plain = ms.stack_stats([ITEM_URL, second_url])
    out = ms.stack_stats([ITEM_URL, second_url], blocks=2)

    assert "spatial" not in plain
    spatial = out["spatial"]
    assert (spatial["grid_rows"], len(spatial["blocks"])) == (2, 4)
    assert {b["compass"] for b in spatial["blocks"]} == {
        "northwest",
        "northeast",
        "southwest",
        "southeast",
    }
    # The cube brightens uniformly, so every block reports the same doubling and
    # each carries a lon/lat centre to locate it by.
    for block in spatial["blocks"]:
        assert block["net_change"]["mean_delta_db"] == pytest.approx(6.0206, abs=0.01)
        assert len(block["center_lonlat"]) == 2
    assert spatial["peak_block"]["direction"] == "brighter"


@responses.activate
def test_stack_stats_block_series_is_opt_in_on_the_agent_surface(sample_item_dict, monkeypatch):
    """An agent asks for the whole history only when the shape is the question."""
    pytest.importorskip("xarray")
    pytest.importorskip("rasterio")

    from umbra_py import load

    second_url = ITEM_URL.replace("item", "item2")
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    responses.add(responses.GET, second_url, json=sample_item_dict, status=200)
    monkeypatch.setattr(load, "to_stack", lambda items, **kwargs: _constant_cube())

    urls = [ITEM_URL, second_url]
    # Default off: the payload an agent gets for blocks=N is unchanged.
    assert all("series" not in b for b in ms.stack_stats(urls, blocks=2)["spatial"]["blocks"])

    blocks = ms.stack_stats(urls, blocks=2, block_series=True)["spatial"]["blocks"]
    for block in blocks:
        # Two passes -> the one interval the block's peak was picked from.
        assert block["series"] == [block["peak_interval"]]

    # A series with no grid to hang on is refused rather than silently dropped.
    with pytest.raises(ValueError, match="block_series needs a blocks grid"):
        ms.stack_stats(urls, block_series=True)


@responses.activate
def test_stack_stats_forwards_the_speckle_filter(sample_item_dict, monkeypatch):
    """The correction with the largest effect on a per-cell delta reaches the
    agent surface too -- and it is the *cube* that filters, on the shared grid,
    so it rides through the build rather than the reduction."""
    pytest.importorskip("xarray")
    pytest.importorskip("rasterio")

    from umbra_py import load

    second_url = ITEM_URL.replace("item", "item2")
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    responses.add(responses.GET, second_url, json=sample_item_dict, status=200)

    seen: dict = {}

    def fake_to_stack(items, **kwargs):
        seen.update(kwargs)
        return _constant_cube()

    monkeypatch.setattr(load, "to_stack", fake_to_stack)

    # Off by default: what a filter spends is resolution, so it is asked for.
    ms.stack_stats([ITEM_URL, second_url])
    assert seen["speckle_filter"] is None
    assert seen["speckle_window"] == ms.SPECKLE_WINDOW_DEFAULT

    ms.stack_stats([ITEM_URL, second_url], speckle_filter="lee", speckle_window=7)
    assert (seen["speckle_filter"], seen["speckle_window"]) == ("lee", 7)


@responses.activate
def test_stack_stats_leaves_a_bad_speckle_filter_to_the_one_implementation(sample_item_dict):
    """No second copy of the check on the agent surface: ``to_stack`` validates
    before it opens a source, so a model that invents a filter name gets the
    library's own message and costs no bytes."""
    pytest.importorskip("xarray")
    pytest.importorskip("rasterio")

    second_url = ITEM_URL.replace("item", "item2")
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    responses.add(responses.GET, second_url, json=sample_item_dict, status=200)

    with pytest.raises(ValueError, match="Unknown speckle_filter"):
        ms.stack_stats([ITEM_URL, second_url], speckle_filter="frost")
    with pytest.raises(ValueError, match="odd integer"):
        ms.stack_stats([ITEM_URL, second_url], speckle_filter="boxcar", speckle_window=4)


def _constant_cube():
    """A tiny two-pass dB cube on a projected grid, built without any I/O."""
    np = pytest.importorskip("numpy")
    xr = pytest.importorskip("xarray")

    values = np.stack([np.full((4, 4), 0.0), np.full((4, 4), 6.0206)]).astype("float32")
    return xr.DataArray(
        values,
        dims=("time", "y", "x"),
        coords={
            "time": np.array(
                ["2024-01-08T12:00:00", "2024-02-08T12:00:00"], dtype="datetime64[ns]"
            ),
            "y": [40.0, 30.0, 20.0, 10.0],
            "x": [0.0, 10.0, 20.0, 30.0],
            "item_id": ("time", ["a", "b"]),
        },
        attrs={
            "crs": "EPSG:32633",
            "transform": (10.0, 0.0, 0.0, 0.0, -10.0, 50.0),
            "bounds": (0.0, 0.0, 40.0, 50.0),
            "extent": "intersection",
            "units": "dB",
            "product_type": "GEC",
        },
    )


@responses.activate
def test_stack_stats_refuses_mixed_polarization_and_a_single_pass(sample_item_dict):
    vv_url = ITEM_URL
    hh_url = ITEM_URL.replace("item", "item2")
    responses.add(
        responses.GET, vv_url, json=_with_polarization(sample_item_dict, "VV"), status=200
    )
    responses.add(
        responses.GET, hh_url, json=_with_polarization(sample_item_dict, "HH"), status=200
    )
    with pytest.raises(ValueError, match="polarization"):
        ms.stack_stats([vv_url, hh_url])
    with pytest.raises(ValueError, match="at least two item URLs"):
        ms.stack_stats([vv_url])


@responses.activate
def test_stack_provenance_reports_the_mix_stack_stats_would_refuse(sample_item_dict, monkeypatch):
    """The preflight for ``stack_stats``: a model that hits the provenance
    refusal can ask which passes *do* agree instead of guessing a subset."""
    from umbra_py import load

    second_url = ITEM_URL.replace("item", "item2")
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    responses.add(responses.GET, second_url, json=sample_item_dict, status=200)

    seen: dict = {}
    report = load.StackProvenance(
        asset="GEC",
        groups=(
            load.ProvenanceGroup(
                record={"calibration": "(unrecorded)"},
                item_ids=("a", "b"),
                hrefs=(ITEM_URL, second_url),
            ),
        ),
        unreadable=(),
        shared={},
        refusal="Refusing to stack rasters whose calibration disagrees (...)",
    )

    def fake(items, *, asset="GEC"):
        seen["items"] = list(items)
        seen["asset"] = asset
        return report

    monkeypatch.setattr(load, "stack_provenance", fake)
    out = ms.stack_provenance([ITEM_URL, second_url], asset="CSI")

    assert len(seen["items"]) == 2
    assert seen["asset"] == "CSI"
    # The tool answers with the report's own document -- the same one
    # ``umbra stack --provenance --json`` and ``POST /artifacts/provenance``
    # emit, so a model, a shell and an HTTP client read one schema.
    assert out == report.to_dict()
    assert out["agrees"] is False
    assert out["groups"][0]["hrefs"] == [ITEM_URL, second_url]


@responses.activate
def test_stack_provenance_shares_stack_stats_preconditions(sample_item_dict):
    """Same two refusals as ``stack_stats``, so anything that tool would accept
    is something this one answers for -- a selection that cannot be measured at
    all has no measurement to preflight."""
    vv_url = ITEM_URL
    hh_url = ITEM_URL.replace("item", "item2")
    responses.add(
        responses.GET, vv_url, json=_with_polarization(sample_item_dict, "VV"), status=200
    )
    responses.add(
        responses.GET, hh_url, json=_with_polarization(sample_item_dict, "HH"), status=200
    )
    with pytest.raises(ValueError, match="polarization"):
        ms.stack_provenance([vv_url, hh_url])
    with pytest.raises(ValueError, match="at least two item URLs"):
        ms.stack_provenance([vv_url])


@responses.activate
def test_pick_change_interval_names_the_pair_and_the_urls_to_narrate(sample_item_dict, monkeypatch):
    """The scan half of scan -> narrate on the agent surface: a number picks the
    two passes and hands their URLs straight to ``narrate_change``, no model in
    the selection."""
    from umbra_py import load

    second_url = ITEM_URL.replace("item", "item2")
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    responses.add(responses.GET, second_url, json=sample_item_dict, status=200)

    selection = {
        "index": 1,
        "earlier_id": "a",
        "later_id": "b",
        "changed_fraction": 0.42,
        "false_alarm_fraction": 0.1,
        "excess": 0.32,
        "stands_clear": True,
    }
    seen: dict = {}

    def fake_best(items, **kwargs):
        seen["items"] = list(items)
        seen.update(kwargs)
        # The tool hands back the *items* the selector chose, so the URLs it
        # returns are those items' own hrefs -- the ones the fetch set.
        return {"pair": list(seen["items"]), "selection": selection}

    monkeypatch.setattr(load, "best_change_interval", fake_best)
    out = ms.pick_change_interval([ITEM_URL, second_url])

    # The agent surface scans in the site's UTM zone so the change fractions the
    # pick is made on weigh equal ground.
    assert seen["crs"] == "utm"
    assert len(seen["items"]) == 2
    assert out["selected_interval"] == selection
    assert out["urls"] == [ITEM_URL, second_url]
    assert out["attribution"] == ms.ATTRIBUTION


@responses.activate
def test_pick_change_interval_reports_no_pair_when_the_series_is_flat(
    sample_item_dict, monkeypatch
):
    """A series with no interval clear of the floor is offered no pair rather than
    a false one -- ``None`` and empty ``urls``, not an exception."""
    from umbra_py import load

    second_url = ITEM_URL.replace("item", "item2")
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    responses.add(responses.GET, second_url, json=sample_item_dict, status=200)
    monkeypatch.setattr(load, "best_change_interval", lambda items, **kwargs: None)

    out = ms.pick_change_interval([ITEM_URL, second_url])
    assert out["selected_interval"] is None
    assert out["urls"] == []


@responses.activate
def test_pick_change_interval_shares_stack_stats_preconditions(sample_item_dict):
    """Same two refusals as ``stack_stats`` -- mixed polarization is not one
    measurement, and a lone pass is no series to scan."""
    vv_url = ITEM_URL
    hh_url = ITEM_URL.replace("item", "item2")
    responses.add(
        responses.GET, vv_url, json=_with_polarization(sample_item_dict, "VV"), status=200
    )
    responses.add(
        responses.GET, hh_url, json=_with_polarization(sample_item_dict, "HH"), status=200
    )
    with pytest.raises(ValueError, match="polarization"):
        ms.pick_change_interval([vv_url, hh_url])
    with pytest.raises(ValueError, match="at least two item URLs"):
        ms.pick_change_interval([vv_url])


@responses.activate
def test_download_asset_confirm_gate(sample_item_dict):
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, headers={"Content-Length": "2500000"}, status=200)
    out = ms.download_asset(ITEM_URL, "GEC", confirm=False)
    assert out["confirm_required"] is True
    assert out["bytes"] == 2500000
    assert "confirm=true" in out["hint"]
    assert "mode" not in out
    assert "downloaded" not in out


def _forbid_disk_download(monkeypatch) -> None:
    def boom(*_a, **_k):
        raise AssertionError("public host wrote an asset to disk")

    monkeypatch.setattr("umbra_py.download.download_asset", boom)


def _forbid_asset_get(href: str) -> None:
    def boom(request):
        raise AssertionError(f"public host fetched {request.url}")

    responses.add_callback(responses.GET, href, callback=boom)


def _assert_link_plan(out: dict, *, href: str, asset: str, size: int | None) -> None:
    assert out["mode"] == "link"
    assert out["downloaded"] is False
    assert out["asset"] == asset
    assert out["href"] == href
    assert out["bytes"] == size
    assert isinstance(out["filename"], str) and out["filename"]
    assert "path" not in out
    assert "content" not in out
    assert "content_base64" not in out
    commands = out["how_to_fetch"]
    if ms._public_bucket_https(href):
        assert commands["curl"].startswith("curl -L -C - -o ")
        assert href in commands["curl"]
        assert out["filename"] in commands["curl"]
        assert commands["umbra"].startswith("umbra download ")
        assert "--asset" in commands["umbra"]
        assert "--dest" in commands["umbra"]
        assert asset in commands["umbra"]
        assert "omitted" not in out["note"]
    else:
        assert size is None
        assert commands == {"curl": None, "umbra": None}
        assert "omitted" in out["note"]
    assert "does not write" in out["note"]
    assert "uvx --from 'umbra-py[mcp]' umbra-mcp" in out["note"]


@responses.activate
def test_public_host_confirm_returns_a_link_plan(sample_item_dict, tmp_path, monkeypatch):
    """``confirm=true`` on a public host returns a plan and does not fetch the product."""
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, headers={"Content-Length": "2500000"}, status=200)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)

    out = ms.download_asset(ITEM_URL, "GEC", dest_dir=str(tmp_path), confirm=True)
    _assert_link_plan(out, href=href, asset="GEC", size=2500000)
    assert not any(tmp_path.iterdir())

    server = ms.build_server()
    result = asyncio.run(
        server.call_tool(
            "download_asset",
            {"url": ITEM_URL, "asset": "GEC", "dest_dir": str(tmp_path), "confirm": True},
        )
    )
    assert result.is_error is False
    assert result.structured_content["mode"] == "link"
    assert result.structured_content["downloaded"] is False
    assert result.structured_content["href"] == href
    assert result.structured_content["bytes"] == 2500000
    assert "path" not in result.structured_content
    assert not any(tmp_path.iterdir())


@pytest.mark.parametrize(
    "head",
    [
        pytest.param({"status": 403}, id="403"),
        pytest.param({"body": requests.ConnectionError("unreachable")}, id="connection-error"),
    ],
)
@responses.activate
def test_public_host_link_plan_when_size_is_unknown(sample_item_dict, tmp_path, monkeypatch, head):
    """A failed size check still returns a plan, with ``bytes`` null, and no GET."""
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, **head)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)

    out = ms.download_asset(ITEM_URL, "GEC", dest_dir=str(tmp_path), confirm=True)
    _assert_link_plan(out, href=href, asset="GEC", size=None)
    assert not any(tmp_path.iterdir())

    server = ms.build_server()
    result = asyncio.run(
        server.call_tool(
            "download_asset",
            {"url": ITEM_URL, "asset": "GEC", "dest_dir": str(tmp_path), "confirm": True},
        )
    )
    assert result.is_error is False
    assert result.structured_content["bytes"] is None
    assert result.structured_content["mode"] == "link"


@responses.activate
def test_public_host_link_plan_follows_cog_streaming_env(sample_item_dict, monkeypatch):
    """``UMBRA_MCP_COG_STREAMING=0`` is the same public-host gate as configure(False)."""
    monkeypatch.setenv(ms.COG_STREAMING_ENV, "0")
    ms.configure(cog_streaming=None)
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, headers={"Content-Length": "10"}, status=200)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    out = ms.download_asset(ITEM_URL, "GEC", confirm=True)
    _assert_link_plan(out, href=href, asset="GEC", size=10)


@responses.activate
def test_public_host_download_asset_size_check_still_works(sample_item_dict):
    """``confirm=false`` on the public host still returns the size and the href."""
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, headers={"Content-Length": "2500000"}, status=200)
    ms.configure(cog_streaming=False)
    out = ms.download_asset(ITEM_URL, "GEC", confirm=False)
    assert out == {
        "confirm_required": True,
        "asset": "GEC",
        "url": href,
        "bytes": 2500000,
        "hint": "This asset is 2.5 MB. Call again with confirm=true to download it.",
    }


def _assert_confirm_preview(out: dict, *, asset: str, href: str, size: int | None) -> None:
    if size is None:
        hint = "Size unknown. Call again with confirm=true to download it."
    else:
        hint = f"This asset is {size / 1e6:.1f} MB. Call again with confirm=true to download it."
    assert out == {
        "confirm_required": True,
        "asset": asset,
        "url": href,
        "bytes": size,
        "hint": hint,
    }


def _metadata_item(sample_item_dict: dict, href: str, **fields: object) -> dict:
    item = copy.deepcopy(sample_item_dict)
    asset: dict[str, object] = {
        "href": href,
        "type": "application/json",
        "umbra-py:filename": "scene_METADATA.json",
    }
    asset.update(fields)
    item["assets"]["metadata"] = asset
    return item


def _reject_unregistered(method: str, url: str) -> None:
    def boom(request):
        raise AssertionError(f"public host fetched {request.method} {request.url}")

    responses.add_callback(method, url, callback=boom)


def _forbid_retrying_head(monkeypatch) -> None:
    """A HEAD through ``default_session`` would retry and follow a caller's redirects."""
    real_default = _http.default_session

    def guarded():
        session = real_default()
        original = session.request

        def request(method, url, *args, **kwargs):
            if str(method).upper() == "HEAD":
                raise AssertionError(f"retrying session HEAD {url}")
            return original(method, url, *args, **kwargs)

        session.request = request
        return session

    monkeypatch.setattr(_http, "default_session", guarded)


def _record_requests_head(monkeypatch) -> list[dict]:
    seen: list[dict] = []
    real_head = requests.head

    def head(url, **kwargs):
        seen.append({"url": url, "kwargs": dict(kwargs)})
        return real_head(url, **kwargs)

    monkeypatch.setattr(requests, "head", head)
    return seen


@pytest.mark.parametrize(
    ("href", "fields", "size"),
    [
        ("http://127.0.0.1/x", {"file:size": 2_500_000}, 2_500_000),
        ("http://127.0.0.1/x", {}, None),
        ("https://evil.example/secret.json", {"size": 7}, 7),
        ("https://evil.example/secret.json", {}, None),
        (
            "https://user@umbra-open-data-catalog.s3.amazonaws.com/x.json",
            {"file:size": 3},
            3,
        ),
        (
            "https://user:pass@umbra-open-data-catalog.s3.amazonaws.com/x.json",
            {},
            None,
        ),
        (
            "http://umbra-open-data-catalog.s3.amazonaws.com/sar-data/x.json",
            {"file:size": 12},
            12,
        ),
        ("http://127.0.0.1/x", {"file:size": True}, None),
    ],
)
@responses.activate
def test_public_confirm_false_does_not_request_a_foreign_href(
    sample_item_dict, monkeypatch, href, fields, size
):
    """A non-bucket href is not HEADed. ``bytes`` is the STAC size, or null."""
    item = _metadata_item(sample_item_dict, href, **fields)
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    _reject_unregistered(responses.HEAD, href)
    _reject_unregistered(responses.GET, href)
    _forbid_retrying_head(monkeypatch)
    heads = _record_requests_head(monkeypatch)
    ms.configure(cog_streaming=False)

    out = ms.download_asset(ITEM_URL, "metadata", confirm=False)
    _assert_confirm_preview(out, asset="metadata", href=href, size=size)
    assert heads == []
    assert all(call.request.url != href for call in responses.calls)


@responses.activate
def test_public_confirm_false_respects_the_cog_streaming_env(sample_item_dict, monkeypatch):
    """``UMBRA_MCP_COG_STREAMING=0`` is the same preview gate as configure(False)."""
    monkeypatch.setenv(ms.COG_STREAMING_ENV, "0")
    ms.configure(cog_streaming=None)
    href = "http://127.0.0.1/x"
    item = _metadata_item(sample_item_dict, href)
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    _reject_unregistered(responses.HEAD, href)
    _forbid_retrying_head(monkeypatch)

    out = ms.download_asset(ITEM_URL, "metadata", confirm=False)
    _assert_confirm_preview(out, asset="metadata", href=href, size=None)


@responses.activate
def test_public_confirm_false_heads_a_bucket_href_without_redirects(sample_item_dict, monkeypatch):
    """An allowlisted href is HEADed once, with no retries and no redirect following.

    A recorded STAC size does not skip the check: ``confirm=false`` reports
    the HEAD ``Content-Length``.
    """
    item = copy.deepcopy(sample_item_dict)
    item["assets"]["GEC"]["file:size"] = 1
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    href = UmbraItem.from_dict(item, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, headers={"Content-Length": "2500000"}, status=200)
    _forbid_retrying_head(monkeypatch)
    heads = _record_requests_head(monkeypatch)
    ms.configure(cog_streaming=False)

    out = ms.download_asset(ITEM_URL, "GEC", confirm=False)
    _assert_confirm_preview(out, asset="GEC", href=href, size=2_500_000)
    assert heads == [
        {
            "url": href,
            "kwargs": {"allow_redirects": False, "timeout": _http.DEFAULT_TIMEOUT},
        }
    ]
    head_urls = [call.request.url for call in responses.calls if call.request.method == "HEAD"]
    assert head_urls == [href]


@responses.activate
def test_public_confirm_false_null_size_when_content_length_is_unusable(
    sample_item_dict, monkeypatch
):
    """A non-numeric ``Content-Length`` is null. The preview does not raise."""
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, headers={"Content-Length": "nope"}, status=200)
    _forbid_retrying_head(monkeypatch)
    ms.configure(cog_streaming=False)

    out = ms.download_asset(ITEM_URL, "GEC", confirm=False)
    _assert_confirm_preview(out, asset="GEC", href=href, size=None)


@pytest.mark.parametrize("status", [404, 410])
@responses.activate
def test_public_confirm_false_missing_object_raises(sample_item_dict, monkeypatch, status):
    """A 404 or 410 raises ``requests.HTTPError``. A STAC size does not hide it."""
    item = copy.deepcopy(sample_item_dict)
    item["assets"]["GEC"]["file:size"] = 100
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    href = UmbraItem.from_dict(item, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, status=status)
    _forbid_retrying_head(monkeypatch)
    _reject_unregistered(responses.GET, href)
    ms.configure(cog_streaming=False)

    with pytest.raises(requests.HTTPError) as exc_info:
        ms.download_asset(ITEM_URL, "GEC", confirm=False)
    assert exc_info.value.response is not None
    assert exc_info.value.response.status_code == status


@pytest.mark.parametrize("status", [403, 500])
@responses.activate
def test_public_confirm_false_other_http_errors_still_raise(sample_item_dict, monkeypatch, status):
    """A non-redirect failure still raises, and a 500 is not retried."""
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, status=status)
    _forbid_retrying_head(monkeypatch)
    ms.configure(cog_streaming=False)

    with pytest.raises(requests.HTTPError) as exc_info:
        ms.download_asset(ITEM_URL, "GEC", confirm=False)
    assert exc_info.value.response is not None
    assert exc_info.value.response.status_code == status
    head_urls = [call.request.url for call in responses.calls if call.request.method == "HEAD"]
    assert head_urls == [href]


@responses.activate
def test_public_confirm_false_network_error_still_raises(sample_item_dict, monkeypatch):
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, body=requests.ConnectionError("unreachable"))
    _forbid_retrying_head(monkeypatch)
    ms.configure(cog_streaming=False)

    with pytest.raises(requests.ConnectionError):
        ms.download_asset(ITEM_URL, "GEC", confirm=False)


@responses.activate
def test_public_confirm_false_redirect_leaves_size_null(sample_item_dict, monkeypatch):
    """A 302 is not followed. ``bytes`` is null even when STAC recorded a size."""
    href = "https://umbra-open-data-catalog.s3.amazonaws.com/x/scene_METADATA.json"
    target = "http://127.0.0.1/secret.json"
    item = _metadata_item(sample_item_dict, href, **{"file:size": 999})
    responses.add(responses.GET, ITEM_URL, json=item, status=200)

    def redirect(_request):
        return (302, {"Location": target, "Content-Length": "4"}, b"")

    responses.add_callback(responses.HEAD, href, callback=redirect)
    _reject_unregistered(responses.HEAD, target)
    _reject_unregistered(responses.GET, target)
    _forbid_retrying_head(monkeypatch)
    heads = _record_requests_head(monkeypatch)
    ms.configure(cog_streaming=False)

    out = ms.download_asset(ITEM_URL, "metadata", confirm=False)
    _assert_confirm_preview(out, asset="metadata", href=href, size=None)
    assert heads == [
        {
            "url": href,
            "kwargs": {"allow_redirects": False, "timeout": _http.DEFAULT_TIMEOUT},
        }
    ]
    assert all(target not in call.request.url for call in responses.calls)
    assert all("127.0.0.1" not in call.request.url for call in responses.calls)


@responses.activate
def test_local_confirm_false_still_follows_redirects(sample_item_dict, monkeypatch):
    """Off the public host, ``confirm=false`` still HEADs any href and follows redirects."""
    monkeypatch.delenv(ms.COG_STREAMING_ENV, raising=False)
    ms.configure(cog_streaming=None)
    href = "http://127.0.0.1/x"
    target = "http://127.0.0.1/final"
    item = _metadata_item(sample_item_dict, href, **{"file:size": 1})
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    responses.add(responses.HEAD, href, status=302, headers={"Location": target})
    responses.add(responses.HEAD, target, headers={"Content-Length": "55"}, status=200)

    seen: list[dict] = []
    real_default = _http.default_session

    def tracking():
        session = real_default()
        original = session.head

        def head(url, **kwargs):
            seen.append({"url": url, "kwargs": dict(kwargs)})
            return original(url, **kwargs)

        session.head = head
        return session

    monkeypatch.setattr(_http, "default_session", tracking)

    def boom(*_args, **_kwargs):
        raise AssertionError("local confirm=false used requests.head")

    monkeypatch.setattr(requests, "head", boom)

    out = ms.download_asset(ITEM_URL, "metadata", confirm=False)
    _assert_confirm_preview(out, asset="metadata", href=href, size=55)
    assert seen == [
        {
            "url": href,
            "kwargs": {"allow_redirects": True, "timeout": _http.DEFAULT_TIMEOUT},
        }
    ]
    head_urls = [call.request.url for call in responses.calls if call.request.method == "HEAD"]
    assert head_urls == [href, target]


@responses.activate
def test_local_confirm_false_still_raises_on_a_bad_content_length(sample_item_dict, monkeypatch):
    """The local preview still parses ``Content-Length`` with ``int``."""
    monkeypatch.delenv(ms.COG_STREAMING_ENV, raising=False)
    ms.configure(cog_streaming=None)
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, headers={"Content-Length": "nope"}, status=200)

    with pytest.raises(ValueError):
        ms.download_asset(ITEM_URL, "GEC", confirm=False)


@responses.activate
def test_download_asset_confirm_still_downloads_off_the_public_host(
    sample_item_dict, tmp_path, monkeypatch
):
    """A local or stdio server (COG streaming allowed) still downloads on confirm."""
    monkeypatch.delenv(ms.COG_STREAMING_ENV, raising=False)
    monkeypatch.delenv("UMBRA_MCP_DOWNLOAD_ROOT", raising=False)
    ms.configure(cog_streaming=None)
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href("GEC")
    body = b"gec-bytes"
    responses.add(
        responses.GET,
        href,
        body=body,
        status=200,
        headers={"Content-Length": str(len(body))},
    )
    out = ms.download_asset(ITEM_URL, "GEC", dest_dir=str(tmp_path), confirm=True)
    assert out["asset"] == "GEC"
    assert out["bytes"] == len(body)
    assert Path(out["path"]).read_bytes() == body
    assert Path(out["path"]).parent == tmp_path
    assert "mode" not in out
    assert "downloaded" not in out


def _public_item(sample_item_dict, assets=None):
    item = copy.deepcopy(sample_item_dict)
    if assets is not None:
        item["assets"] = assets
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    return item


def _register_https_metadata(sample_item_dict, **fields) -> str:
    """Serve the sample item with its metadata href upgraded to https.

    The published sample records that sidecar as ``http://``. The public host
    only HEADs https on the open bucket, so a size check has to use that form.
    """
    item = copy.deepcopy(sample_item_dict)
    asset = item["assets"]["metadata"]
    href = asset["href"]
    if href.startswith("http://"):
        href = "https://" + href[len("http://") :]
    asset["href"] = href
    asset.update(fields)
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    return href


@responses.activate
def test_public_host_head_content_length_is_the_size(sample_item_dict, monkeypatch):
    """No STAC size: bytes is the allowlisted HEAD Content-Length, and there is no GET."""
    href = _register_https_metadata(sample_item_dict)
    responses.add(responses.HEAD, href, headers={"Content-Length": "4096"}, status=200)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)
    out = ms.download_asset(ITEM_URL, "metadata", confirm=True)
    _assert_link_plan(out, href=href, asset="metadata", size=4096)


@responses.activate
def test_public_host_missing_content_length_leaves_bytes_null(sample_item_dict, monkeypatch):
    """A 200 HEAD with no Content-Length leaves bytes null and does not GET."""
    href = _register_https_metadata(sample_item_dict)
    responses.add(responses.HEAD, href, status=200)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)
    out = ms.download_asset(ITEM_URL, "metadata", confirm=True)
    _assert_link_plan(out, href=href, asset="metadata", size=None)


@pytest.mark.parametrize("asset", ["GEC", "SICD", "SIDD", "CPHD"])
@responses.activate
def test_public_host_product_size_comes_from_head(sample_item_dict, monkeypatch, asset):
    _public_item(sample_item_dict)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href(asset)
    responses.add(responses.HEAD, href, headers={"Content-Length": "10"}, status=200)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)
    out = ms.download_asset(ITEM_URL, asset, confirm=True)
    _assert_link_plan(out, href=href, asset=asset, size=10)


@responses.activate
def test_public_host_uses_stac_size_and_skips_head(sample_item_dict, monkeypatch):
    """A recorded STAC size is bytes. The host does not HEAD to reconcile it."""
    item = copy.deepcopy(sample_item_dict)
    item["assets"]["GEC"]["file:size"] = 4242
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    href = UmbraItem.from_dict(item, href=ITEM_URL).asset_href("GEC")

    def boom(request):
        raise AssertionError(f"public host fetched {request.url}")

    responses.add_callback(responses.HEAD, href, callback=boom)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)
    out = ms.download_asset(ITEM_URL, "GEC", confirm=True)
    _assert_link_plan(out, href=href, asset="GEC", size=4242)


@responses.activate
def test_public_host_ignores_a_boolean_stac_size(sample_item_dict, monkeypatch):
    href = _register_https_metadata(sample_item_dict, **{"file:size": True})
    responses.add(responses.HEAD, href, status=200)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)
    out = ms.download_asset(ITEM_URL, "metadata", confirm=True)
    _assert_link_plan(out, href=href, asset="metadata", size=None)


@pytest.mark.parametrize("status", [404, 410])
@responses.activate
def test_public_host_missing_object_raises(sample_item_dict, monkeypatch, status):
    """A 404 or 410 from HEAD raises, the same way confirm=false does."""
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, status=status)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)
    with pytest.raises(requests.HTTPError):
        ms.download_asset(ITEM_URL, "GEC", confirm=True)


@pytest.mark.parametrize(
    "href",
    [
        "http://127.0.0.1/secret.json",
        "https://evil.example/secret.json",
        "https://user@umbra-open-data-catalog.s3.amazonaws.com/x.json",
        "http://umbra-open-data-catalog.s3.amazonaws.com/x.json",
        "https://s3.us-west-2.amazonaws.com/other-bucket/x.json",
    ],
)
@responses.activate
def test_public_host_does_not_fetch_a_foreign_href(sample_item_dict, monkeypatch, href):
    """A non-bucket href is not requested. Commands and bytes are null."""
    item = copy.deepcopy(sample_item_dict)
    item["assets"]["metadata"] = {
        "href": href,
        "type": "application/json",
        "file:size": 12,
        "umbra-py:filename": "scene_METADATA.json",
    }
    responses.add(responses.GET, ITEM_URL, json=item, status=200)

    def boom(request):
        raise AssertionError(f"public host fetched {request.url}")

    responses.add_callback(responses.HEAD, href, callback=boom)
    responses.add_callback(responses.GET, href, callback=boom)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)

    out = ms.download_asset(ITEM_URL, "metadata", confirm=True)
    _assert_link_plan(out, href=href, asset="metadata", size=None)


@responses.activate
def test_public_host_foreign_href_without_a_size_is_null(sample_item_dict, monkeypatch):
    """No STAC size and a non-bucket href: do not HEAD, and bytes is null."""
    href = "http://127.0.0.1/scene_METADATA.json"
    item = copy.deepcopy(sample_item_dict)
    item["assets"]["metadata"] = {
        "href": href,
        "type": "application/json",
        "umbra-py:filename": "scene_METADATA.json",
    }
    responses.add(responses.GET, ITEM_URL, json=item, status=200)

    def boom(request):
        raise AssertionError(f"public host fetched {request.url}")

    responses.add_callback(responses.HEAD, href, callback=boom)
    responses.add_callback(responses.GET, href, callback=boom)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)
    out = ms.download_asset(ITEM_URL, "metadata", confirm=True)
    _assert_link_plan(out, href=href, asset="metadata", size=None)


@responses.activate
def test_public_host_does_not_follow_a_bucket_redirect(sample_item_dict, monkeypatch):
    """A 302 from the bucket is not followed. bytes stays null."""
    href = "https://umbra-open-data-catalog.s3.amazonaws.com/x/scene_METADATA.json"
    target = "http://127.0.0.1/secret.json"
    item = copy.deepcopy(sample_item_dict)
    item["assets"]["metadata"] = {
        "href": href,
        "type": "application/json",
        "umbra-py:filename": "scene_METADATA.json",
    }
    responses.add(responses.GET, ITEM_URL, json=item, status=200)

    def redirect(_request):
        return (302, {"Location": target, "Content-Length": "4"}, b"")

    responses.add_callback(responses.HEAD, href, callback=redirect)
    responses.add_callback(responses.GET, href, callback=redirect)
    responses.add(responses.GET, target, body=b"nope", status=200)
    responses.add(responses.HEAD, target, status=200)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)

    out = ms.download_asset(ITEM_URL, "metadata", confirm=True)
    _assert_link_plan(out, href=href, asset="metadata", size=None)
    assert all("127.0.0.1" not in call.request.url for call in responses.calls)


@responses.activate
def test_public_host_heads_a_path_style_bucket_url(sample_item_dict, monkeypatch):
    """Catalog-built path-style URLs are on the allowlist, so HEAD may read the size."""
    href = "https://s3.us-west-2.amazonaws.com/umbra-open-data-catalog/sar-data/tasks/x/meta.json"
    item = copy.deepcopy(sample_item_dict)
    item["assets"]["metadata"] = {
        "href": href,
        "type": "application/json",
        "umbra-py:filename": "scene_METADATA.json",
    }
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    responses.add(responses.HEAD, href, headers={"Content-Length": "18"}, status=200)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)
    out = ms.download_asset(ITEM_URL, "metadata", confirm=True)
    _assert_link_plan(out, href=href, asset="metadata", size=18)


@responses.activate
def test_public_host_filename_is_a_basename(sample_item_dict, monkeypatch):
    """``umbra-py:filename`` cannot put ``../`` into the curl command."""
    item = copy.deepcopy(sample_item_dict)
    item["assets"]["GEC"]["umbra-py:filename"] = "../../.bashrc"
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    href = UmbraItem.from_dict(item, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, headers={"Content-Length": "10"}, status=200)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)

    out = ms.download_asset(ITEM_URL, "GEC", confirm=True)
    assert out["filename"] == href.rstrip("/").split("/")[-1]
    assert ".bashrc" not in out["filename"]
    assert "../" not in out["how_to_fetch"]["curl"]
    assert ".bashrc" not in out["how_to_fetch"]["curl"]


@responses.activate
def test_public_host_unsafe_filename_falls_back_to_the_href(sample_item_dict, monkeypatch):
    item = copy.deepcopy(sample_item_dict)
    item["assets"]["GEC"]["umbra-py:filename"] = "..\\..\\"
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    href = UmbraItem.from_dict(item, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, headers={"Content-Length": "10"}, status=200)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)

    out = ms.download_asset(ITEM_URL, "GEC", confirm=True)
    assert out["filename"] == href.rstrip("/").split("/")[-1]
    assert ".." not in out["filename"]
    assert ".." not in out["how_to_fetch"]["curl"]


def test_public_bucket_https_matches_emitted_hosts():
    virtual = "https://umbra-open-data-catalog.s3.amazonaws.com/sar-data/a.tif"
    regional = "https://umbra-open-data-catalog.s3.us-west-2.amazonaws.com/sar-data/a.tif"
    path_style = "https://s3.us-west-2.amazonaws.com/umbra-open-data-catalog/sar-data/a.tif"
    assert ms._public_bucket_https(virtual)
    assert ms._public_bucket_https(regional)
    assert ms._public_bucket_https(path_style)
    assert not ms._public_bucket_https(
        "https://s3.us-west-2.amazonaws.com/umbra-open-data-catalog/../other/a.tif"
    )
    assert not ms._public_bucket_https("https://s3.amazonaws.com/umbra-open-data-catalog/a.tif")


@pytest.mark.parametrize(
    ("href", "allowed"),
    [
        ("https://umbra-open-data-catalog.s3.amazonaws.com.evil.com/x", False),
        ("https://umbra-open-data-catalog.s3.amazonaws.com:8443/x", False),
        ("https://umbra-open-data-catalog.s3.amazonaws.com\\@evil.com/x", False),
        (
            "https://s3.us-west-2.amazonaws.com/umbra-open-data-catalog/%2e%2e/other/a",
            False,
        ),
        (
            "https://s3.us-west-2.amazonaws.com/umbra-open-data-catalog%2f..%2fother/a",
            False,
        ),
        ("https://umbra-open-data-catalog.s3.amazonaws%2ecom/x", False),
        ("https://umbra-open-data-catalog.s3.amazonaws.com:abc/x", False),
        ("https://[::1/", False),
        ("https://umbra-open-data-catalog.s3.amazonaws.com:443/x", True),
        ("https://UMBRA-OPEN-DATA-CATALOG.S3.AMAZONAWS.COM/sar-data/a.tif", True),
        ("https://umbra-open-data-catalog.s3.amazonaws.com./sar-data/a.tif", True),
    ],
)
def test_public_bucket_https_rejects_lookalikes(href, allowed):
    assert ms._public_bucket_https(href) is allowed


@responses.activate
def test_public_host_missing_href_is_still_an_error(sample_item_dict, monkeypatch):
    item = copy.deepcopy(sample_item_dict)
    item["assets"] = {"metadata": {"href": "", "type": "application/json"}}
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)
    with pytest.raises(ValueError, match="No public HTTP"):
        ms.download_asset(ITEM_URL, "metadata", confirm=True)


@responses.activate
def test_public_host_small_file_reports_its_head_size(sample_item_dict, monkeypatch):
    """A small non-product file is still a link. The host does not GET it."""
    href = "https://umbra-open-data-catalog.s3.amazonaws.com/x/notes.txt"
    item = copy.deepcopy(sample_item_dict)
    item["assets"]["notes"] = {
        "href": href,
        "type": "text/plain",
        "umbra-py:filename": "notes.txt",
    }
    responses.add(responses.GET, ITEM_URL, json=item, status=200)
    responses.add(responses.HEAD, href, headers={"Content-Length": "4"}, status=200)
    _forbid_asset_get(href)
    _forbid_disk_download(monkeypatch)
    ms.configure(cog_streaming=False)
    out = ms.download_asset(ITEM_URL, "notes.txt", confirm=True)
    assert out["mode"] == "link"
    assert out["downloaded"] is False
    assert out["bytes"] == 4


@responses.activate
def test_download_asset_confines_dest_only_when_the_root_is_set(
    sample_item_dict, tmp_path, monkeypatch
):
    monkeypatch.delenv(ms.COG_STREAMING_ENV, raising=False)
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv("UMBRA_MCP_DOWNLOAD_ROOT", str(root))
    ms.configure(cog_streaming=None)
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    with pytest.raises(DownloadError, match="UMBRA_MCP_DOWNLOAD_ROOT"):
        ms.download_asset(ITEM_URL, "GEC", dest_dir=str(tmp_path / "elsewhere"), confirm=True)


@pytest.mark.parametrize("url", ["", "   ", None])
def test_download_asset_rejects_a_missing_item_id(url):
    """Regression: an empty id reached ``asset_href`` as ``Item '' has no asset 'SICD'``."""
    with pytest.raises(ValueError, match="item id is required.*call search_catalog first"):
        ms.download_asset(url, "SICD")


def test_download_asset_empty_id_reaches_the_client():
    from mcp.server.mcpserver.exceptions import ToolError

    server = ms.build_server()
    with pytest.raises(ToolError, match="item id is required"):
        asyncio.run(server.call_tool("download_asset", {"url": "", "asset": "SICD"}))


def test_download_asset_tool_describes_v2_keys_and_filename_urls():
    server = ms.build_server()
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    desc = tools["download_asset"].description
    assert "gec_2" in desc
    assert "csi_sidd" in desc
    assert "file_tif" in desc
    assert "umbra-py:filename" in desc
    assert "acquisition stem" in desc
    assert "mode" in desc and "link" in desc
    assert "inline" not in desc.lower()
    assert "uvx --from 'umbra-py[mcp]' umbra-mcp" in desc
    assert "confirm=False" in desc or "confirm=false" in desc
    assert "does not follow redirects" in desc


@responses.activate
def test_download_asset_accepts_a_v2_key_on_an_uppercase_item(sample_item_dict):
    """The stored sidecar keys the file ``GEC``. The API's ``gec`` still selects it."""
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    href = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL).asset_href("GEC")
    responses.add(responses.HEAD, href, headers={"Content-Length": "2500000"}, status=200)
    out = ms.download_asset(ITEM_URL, "gec", confirm=False)
    assert out["confirm_required"] is True
    assert out["asset"] == "gec"
    assert out["url"] == href


@responses.activate
def test_download_asset_missing_key_lists_v2_keys(sample_item_dict):
    from mcp.server.mcpserver.exceptions import ToolError

    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    with pytest.raises(AssetNotFoundError, match=r"Available: gec, sidd, sicd, cphd, metadata\."):
        ms.download_asset(ITEM_URL, "gec_2")

    server = ms.build_server()
    with pytest.raises(ToolError, match=r"Available: gec, sidd, sicd, cphd, metadata"):
        asyncio.run(server.call_tool("download_asset", {"url": ITEM_URL, "asset": "nope"}))


# --------------------------------------------------------------------------
# watch_site — the standing-analyst delta, over MCP
# --------------------------------------------------------------------------


def _fake_catalog(items):
    """A minimal live-catalog stand-in returning ``items`` from ``search``."""

    class _FakeCatalog:
        def search(self, **kwargs):
            return iter(list(items))

    return _FakeCatalog()


def test_watch_site_reports_only_new_items(sample_item_dict, monkeypatch, tmp_path):
    # State persists in the local index at the default path; point it at a temp
    # dir so the test never touches a real user index.
    monkeypatch.setattr(ms, "default_index_path", lambda: tmp_path / "catalog.db")

    first = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)
    second_dict = copy.deepcopy(sample_item_dict)
    second_dict["id"] = sample_item_dict["id"] + "-2"
    second_url = ITEM_URL.replace("item", "item2")
    second = UmbraItem.from_dict(second_dict, href=second_url)

    # First check: live source has one pass; it is new (first run reports all).
    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _fake_catalog([first]))
    out1 = ms.watch_site(area="anywhere", local=False)
    assert out1["source"] == "live-catalog"
    assert out1["first_run"] is True
    assert out1["new_count"] == 1
    assert out1["new_items"][0]["id"] == first.id
    assert out1["attribution"]

    # Second check, same query: the source now has both passes, but only the
    # second is new — the first was already reported and state persisted.
    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _fake_catalog([first, second]))
    out2 = ms.watch_site(area="anywhere", local=False)
    assert out2["first_run"] is False
    assert out2["new_count"] == 1
    assert out2["new_items"][0]["id"] == second.id
    assert out2["total_seen"] == 2

    # Idempotent: an immediate re-run with no newly published data reports zero.
    out3 = ms.watch_site(area="anywhere", local=False)
    assert out3["new_count"] == 0
    assert out3["total_seen"] == 2


def test_watch_site_reset_reestablishes_baseline(sample_item_dict, monkeypatch, tmp_path):
    monkeypatch.setattr(ms, "default_index_path", lambda: tmp_path / "catalog.db")
    item = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)
    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _fake_catalog([item]))

    ms.watch_site(area="anywhere", local=False)
    # Without reset the same pass is not new again...
    assert ms.watch_site(area="anywhere", local=False)["new_count"] == 0
    # ...but reset re-reports it as a fresh baseline.
    out = ms.watch_site(area="anywhere", local=False, reset=True)
    assert out["first_run"] is True
    assert out["new_count"] == 1


@responses.activate
def test_watch_site_geocodes_place(sample_item_dict, monkeypatch, tmp_path):
    monkeypatch.setattr(ms, "default_index_path", lambda: tmp_path / "catalog.db")
    responses.add(
        responses.GET,
        _NOMINATIM,
        json=[{"boundingbox": ["10.0", "11.0", "-68.0", "-67.0"], "display_name": "Somewhere"}],
        status=200,
    )
    item = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)

    captured = {}

    class _FakeCatalog:
        def search(self, **kwargs):
            captured.update(kwargs)
            return iter([item])

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())
    out = ms.watch_site(place="Somewhere", local=False)
    assert out["resolved_place"] == "Somewhere"
    assert out["resolved_bbox"] == [-68.0, 10.0, -67.0, 11.0]
    # The geocoded bbox reaches the deterministic search layer.
    assert captured["bbox"] == (-68.0, 10.0, -67.0, 11.0)


# --------------------------------------------------------------------------
# find_similar / find_similar_text — visual similarity search over MCP (C5)
#
# Fully offline: the embedder and renderer are deterministic stand-ins (never a
# model call), so the whole scene-embedding path is exercised without the
# [ai]/[viz] extras or the network — the same boundary the CLI embed tests hold.
# --------------------------------------------------------------------------


def _stub_image_embedder(images):
    """Deterministic image embedder: a 3-vector derived from the PNG bytes, so
    identical inputs map to identical vectors and distinct ones stay distinct."""
    return [[float(len(b)), float(sum(b) % 100), 1.0] for b in images]


def _build_scene_index(path, items):
    """Build a scene-embedding index at ``path`` from ``items`` with the stub
    embedder and a render that stands in for the quicklook (item id as bytes)."""
    from umbra_py import embed as emb

    with emb.SceneEmbeddingIndex(path) as index:
        index.build(
            items,
            embedder=_stub_image_embedder,
            render=lambda it: it.id.encode(),
            model="stub",
        )


def _patch_scene_index(monkeypatch, path):
    """Point the embed layer at ``path`` and stub out the model/render calls."""
    from umbra_py import embed as emb

    monkeypatch.setattr(emb, "default_scene_embed_path", lambda *a, **k: path)
    monkeypatch.setattr(emb, "default_image_embedder", lambda **k: _stub_image_embedder)
    monkeypatch.setattr(emb, "default_text_embedder", lambda **k: lambda q: [[7.0, 3.0, 1.0]])
    monkeypatch.setattr(emb, "_render_quicklook_asset", lambda it, **k: it.id.encode())


@responses.activate
def test_find_similar_returns_matches_and_excludes_self(sample_item_dict, monkeypatch, tmp_path):
    path = tmp_path / "catalog.embed.db"
    first = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)
    second_dict = copy.deepcopy(sample_item_dict)
    second_dict["id"] = sample_item_dict["id"] + "-2"
    second_url = ITEM_URL.replace("item", "item2")
    second = UmbraItem.from_dict(second_dict, href=second_url)
    _build_scene_index(path, [first, second])

    _patch_scene_index(monkeypatch, path)
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)

    out = ms.find_similar(ITEM_URL)
    assert out["query"] == {"kind": "image", "item_id": first.id, "asset": "GEC"}
    assert out["model"] == "stub"
    assert out["attribution"]
    # The query item is excluded from its own results; only the other scene ranks.
    ids = [m["item_id"] for m in out["matches"]]
    assert ids == [second.id]
    assert out["matches"][0]["href"] == second_url  # hand-off pointer for get_item/quicklook


def test_find_similar_without_index_errors(monkeypatch, tmp_path):
    from umbra_py import embed as emb

    missing = tmp_path / "missing.embed.db"
    monkeypatch.setattr(emb, "default_scene_embed_path", lambda *a, **k: missing)
    with pytest.raises(FileNotFoundError, match="umbra embed build"):
        ms.find_similar(ITEM_URL)


def test_find_similar_text_ranks_stored_scenes(sample_item_dict, monkeypatch, tmp_path):
    path = tmp_path / "catalog.embed.db"
    first = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)
    second_dict = copy.deepcopy(sample_item_dict)
    second_dict["id"] = sample_item_dict["id"] + "-2"
    second = UmbraItem.from_dict(second_dict, href=ITEM_URL.replace("item", "item2"))
    _build_scene_index(path, [first, second])

    _patch_scene_index(monkeypatch, path)
    out = ms.find_similar_text("ships at a berth")
    assert out["query"] == {"kind": "text", "text": "ships at a berth"}
    assert out["count"] == 2  # text query has no self to exclude; ranks every stored scene
    assert out["model"] == "stub"
    assert {m["item_id"] for m in out["matches"]} == {first.id, second.id}


def test_find_similar_text_without_index_errors(monkeypatch, tmp_path):
    from umbra_py import embed as emb

    missing = tmp_path / "missing.embed.db"
    monkeypatch.setattr(emb, "default_scene_embed_path", lambda *a, **k: missing)
    with pytest.raises(ValueError, match="umbra embed build") as excinfo:
        ms.find_similar_text("a flooded field")
    message = str(excinfo.value)
    assert "not available" in message
    assert str(missing) in message


def test_find_similar_text_without_index_reaches_the_client(monkeypatch, tmp_path):
    """A missing scene index is a tool error, not an unexpected exception.

    MCP SDK 2 keeps the text of a ``ToolError`` and drops anything else to
    ``Error executing tool find_similar_text``. The public host has no
    embedding index and must say so, without the filesystem path.
    """
    from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError

    from umbra_py import embed as emb

    missing = tmp_path / "missing.embed.db"
    monkeypatch.setattr(emb, "default_scene_embed_path", lambda *a, **k: missing)
    ms.configure(cog_streaming=False)
    server = ms.build_server()
    with pytest.raises(ToolError, match="not available on this server") as excinfo:
        asyncio.run(server.call_tool("find_similar_text", {"query": "a flooded field"}))
    assert not isinstance(excinfo.value, UnexpectedToolError)
    message = str(excinfo.value)
    assert "umbra embed build" in message
    assert "uvx --from 'umbra-py[mcp]' umbra-mcp" in message
    assert "search_catalog" in message
    assert str(missing) not in message
    assert "Traceback" not in message


# --------------------------------------------------------------------------
# search_catalog semantic mode — task-name aliasing by meaning over MCP (C1)
#
# Fully offline: the query embedder is a deterministic bag-of-concepts stand-in
# (never a model call), so the whole describe-a-site path is exercised without an
# [ai] key or the network — the same boundary the CLI semantic tests hold.
# --------------------------------------------------------------------------

# A tiny concept embedder so "grain storage north dakota" lands near the label
# "Beet Piler - ND" (both touch the agriculture/storage/dakota concepts) while an
# unrelated label ("Port of Long Beach") does not — the aliasing a real embedder
# buys, made deterministic. Mirrors tests/test_semantic.py's concept embedder.
_SEM_CONCEPTS = ["agriculture", "storage", "dakota", "coast", "port"]
_SEM_WORDS = {
    "grain": ["agriculture"],
    "beet": ["agriculture"],
    "storage": ["storage"],
    "piler": ["storage", "agriculture"],
    "north": ["dakota"],
    "dakota": ["dakota"],
    "nd": ["dakota"],
    "port": ["port", "coast"],
    "beach": ["coast"],
}
_SEM_TOKENS = __import__("re").compile(r"[a-z0-9]+")


def _sem_vector(text: str) -> list[float]:
    weights = dict.fromkeys(_SEM_CONCEPTS, 0.0)
    for token in _SEM_TOKENS.findall(text.lower()):
        for concept in _SEM_WORDS.get(token, []):
            weights[concept] += 1.0
    return [weights[c] for c in _SEM_CONCEPTS]


def _concept_embedder(texts):
    return [_sem_vector(t) for t in texts]


def _build_semantic_index(path, tasks):
    from umbra_py import semantic as sem

    with sem.SemanticTaskIndex(path) as index:
        index.build(embedder=_concept_embedder, task_names=tasks, model="stub")


def _patch_semantic_index(monkeypatch, path):
    """Point the semantic layer at ``path`` and stub the (injectable) embedder."""
    from umbra_py import semantic as sem

    monkeypatch.setattr(sem, "default_semantic_path", lambda *a, **k: path)
    monkeypatch.setattr(sem, "default_embedder", lambda **k: _concept_embedder)


_SEM_TASKS = ["Beet Piler - ND", "Port of Long Beach"]


@responses.activate
def test_search_catalog_semantic_resolves_description_and_searches(
    sample_item_dict, monkeypatch, tmp_path
):
    path = tmp_path / "catalog.semantic.db"
    _build_semantic_index(path, _SEM_TASKS)
    _patch_semantic_index(monkeypatch, path)

    item = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)

    class _FakeCatalog:
        def search(self, **kwargs):
            _FakeCatalog.kwargs = kwargs
            return iter([item])

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *a, **k: _FakeCatalog())

    out = ms.search_catalog(area="grain storage north dakota", semantic=True, local=False)

    # The description resolved by meaning to the agricultural-storage task, not
    # the coastal one it shares no concept with.
    assert out["resolved_area"] == "Beet Piler - ND"
    assert out["semantic_matches"][0]["task"] == "Beet Piler - ND"
    assert {m["task"] for m in out["semantic_matches"]} <= set(_SEM_TASKS)
    assert out["count"] == 1
    assert out["source"] == "live-catalog"
    # The resolved exact task name is searched literally (no fuzzy widening).
    assert _FakeCatalog.kwargs["area"] == "Beet Piler - ND"
    assert _FakeCatalog.kwargs["fuzzy"] is False


def test_search_catalog_semantic_no_match_returns_empty_audit_trail(monkeypatch, tmp_path):
    path = tmp_path / "catalog.semantic.db"
    _build_semantic_index(path, _SEM_TASKS)
    _patch_semantic_index(monkeypatch, path)

    # A query touching no shared concept has an all-zero vector (cosine 0.0 to
    # every task); a positive min_score then drops them all, so no unfiltered
    # catalog search runs and the (empty) audit trail is reported instead.
    out = ms.search_catalog(area="unmatched vocabulary", semantic=True, min_score=0.1)

    assert out["count"] == 0
    assert out["source"] == "semantic-index"
    assert out["resolved_area"] is None
    assert out["semantic_matches"] == []


def test_search_catalog_semantic_without_index_errors(monkeypatch, tmp_path):
    from umbra_py import semantic as sem

    missing = tmp_path / "missing.semantic.db"
    monkeypatch.setattr(sem, "default_semantic_path", lambda *a, **k: missing)
    with pytest.raises(FileNotFoundError, match="umbra semantic build"):
        ms.search_catalog(area="grain storage north dakota", semantic=True)


def test_search_catalog_semantic_requires_area(monkeypatch, tmp_path):
    path = tmp_path / "catalog.semantic.db"
    _build_semantic_index(path, _SEM_TASKS)
    _patch_semantic_index(monkeypatch, path)
    with pytest.raises(ValueError, match="needs `area`"):
        ms.search_catalog(semantic=True)


def test_search_catalog_semantic_and_fuzzy_mutually_exclusive():
    with pytest.raises(ValueError, match="not both"):
        ms.search_catalog(area="grain storage", semantic=True, fuzzy=True)


def test_search_catalog_semantic_missing_key_errors(monkeypatch, tmp_path):
    # With no stubbed embedder, default_embedder raises the [ai]-setup error, so
    # the tool never reaches a model implicitly.
    path = tmp_path / "catalog.semantic.db"
    _build_semantic_index(path, _SEM_TASKS)
    from umbra_py import semantic as sem

    monkeypatch.setattr(sem, "default_semantic_path", lambda *a, **k: path)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(MissingDependencyError):
        ms.search_catalog(area="grain storage north dakota", semantic=True)


# --------------------------------------------------------------------------
# describe_scene — a SAR-literate VLM reading of one scene over MCP (C2)
#
# Fully offline: the describer (the model call) and the render are deterministic
# stand-ins, so the whole read-a-scene path is exercised without the [ai]/[viz]
# extras or the network — the same injectable boundary the CLI describe tests
# hold. This is the one MCP tool that consults a model; the stubs prove the
# deterministic edges (prompt build + parse boundary + provenance stamp) work
# without one.
# --------------------------------------------------------------------------


@responses.activate
def test_describe_scene_returns_validated_reading(sample_item_dict, monkeypatch):
    import umbra_py.describe  # noqa: F401  (ensure the submodule is imported)

    # ``from umbra_py import describe`` is the function; patch the real module's
    # globals (the render + the model call) via sys.modules, as test_describe does.
    dsc = sys.modules["umbra_py.describe"]

    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    # Stand in for the render (no viz extra / no COG stream) and the model call
    # (no network / no key): the describer echoes a well-formed JSON reading.
    monkeypatch.setattr(dsc, "render_quicklook_png", lambda item, **kw: b"png-bytes")

    captured = {}

    def _fake_describer(*, model=None):
        def describer(messages):
            captured["messages"] = messages
            return json.dumps(
                {
                    "summary": "A bright grid of buildings beside a dark smooth river.",
                    "observed_features": ["bright building grid", "dark river"],
                    "confidence": "medium",
                    "caveats": ["the dark patch could be shadow, not water"],
                }
            )

        return describer

    monkeypatch.setattr(dsc, "default_describer", _fake_describer)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    out = ms.describe_scene(ITEM_URL, preview="render")
    assert out["item_id"] == sample_item_dict["id"]
    assert out["summary"].startswith("A bright grid")
    assert out["observed_features"] == ["bright building grid", "dark river"]
    assert out["confidence"] == "medium"
    # Provenance and attribution are stamped deterministically, never by the model.
    assert out["attribution"]
    assert out["provenance"]
    # The model was shown the rendered picture and the metadata card, not asked to
    # invent them: the prompt carries the PNG bytes and the item's context.
    assert captured["messages"]["image_png"] == b"png-bytes"
    assert sample_item_dict["id"] in captured["messages"]["user"]


@responses.activate
def test_describe_scene_without_key_returns_a_reading_kit(sample_item_dict, monkeypatch):
    """No server key → the client's model reads the picture. Never a setup error."""
    import umbra_py.describe  # noqa: F401  (ensure the submodule is imported)

    dsc = sys.modules["umbra_py.describe"]

    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    monkeypatch.setattr(dsc, "render_quicklook_png", lambda item, **kw: b"png-bytes")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    out = ms.describe_scene(ITEM_URL, preview="render")
    assert isinstance(out[0], Image)
    assert "stamp_description" in out[1]
    assert "unvalidated" in out[1]
    assert "summary" in out[1]
    assert sample_item_dict["id"] in out[1]
    assert ms.AI_PROVENANCE in out[1]
    assert "YOU are the vision" not in out[1]


def test_stamp_description_validates_and_stamps():
    out = ms.stamp_description(
        {
            "summary": "A bright grid of buildings beside a dark river.",
            "observed_features": ["building grid"],
            "confidence": "medium",
            "caveats": [],
        },
        item_id="scene-1",
        asset="GEC",
        image={
            "source": "baked",
            "asset": "GEC",
            "width": 128,
            "height": 128,
            "requested_max_size": 1024,
            "db": True,
        },
    )
    assert out["summary"].startswith("A bright grid")
    assert out["item_id"] == "scene-1"
    assert out["attribution"]
    assert out["provenance"]
    assert out["model"] == "client-kit"
    assert out["image"]["source"] == "baked"
    assert out["image"]["width"] == 128
    assert any("128x128 px preview" in c for c in out["caveats"])


def test_stamp_description_rejects_an_empty_summary():
    with pytest.raises(Exception, match="summary"):
        ms.stamp_description({"summary": "  "})


@responses.activate
def test_get_item_prefers_the_catalog_index_snapshot(sample_item_dict, monkeypatch, tmp_path):
    """Live sidecars can grow extra assets or different GEC filenames; search
    already answered from the index, so get_item must not contradict it."""
    from umbra_py.index import CatalogIndex

    indexed = copy.deepcopy(sample_item_dict)
    live = copy.deepcopy(sample_item_dict)
    live["assets"]["GEC"]["href"] = indexed["assets"]["GEC"]["href"].replace("02-10-11", "02-10-19")
    db_path = tmp_path / "catalog.db"
    with CatalogIndex(db_path) as index:
        index.add(UmbraItem.from_dict(indexed, href=ITEM_URL))
        index.commit()
    monkeypatch.setattr(ms, "default_index_path", lambda: db_path)
    responses.add(responses.GET, ITEM_URL, json=live, status=200)

    card = ms.get_item(ITEM_URL)
    gec = next(p for p in card["products"] if p["type"] == "GEC")
    assert "02-10-11" in gec["url"]
    assert "02-10-19" not in gec["url"]


@responses.activate
def test_describe_scene_reads_the_servers_baked_preview(sample_item_dict, monkeypatch, tmp_path):
    """``preview="auto"`` describes from the index this server already holds, so a
    hosted reading costs no COG range read per call."""
    import umbra_py.describe  # noqa: F401  (ensure the submodule is imported)
    from umbra_py.index import CatalogIndex

    dsc = sys.modules["umbra_py.describe"]
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)

    # A 128 px PNG header is enough for the size to be readable without Pillow.
    baked = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 128, 128)
    db_path = tmp_path / "catalog.db"
    with CatalogIndex(db_path) as index:
        index.add(UmbraItem.from_dict(sample_item_dict, href=ITEM_URL))
        index.commit()
        index.bake_thumbnails(renderer=lambda _item: baked)
        index.commit()
    monkeypatch.setattr(ms, "default_index_path", lambda: db_path)

    def boom(*_a, **_k):  # streaming a picture the server already has is the bug
        raise AssertionError("rendered a quicklook that was already baked")

    monkeypatch.setattr(dsc, "render_quicklook_png", boom)
    monkeypatch.setattr(
        dsc, "default_describer", lambda **k: lambda m: json.dumps({"summary": "A quiet river."})
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    out = ms.describe_scene(ITEM_URL, preview="auto")
    assert out["summary"] == "A quiet river."
    assert out["image"]["source"] == "baked"
    assert out["image"]["width"] == 128
    # The reading says the picture was smaller than the render it stood in for.
    assert any("128x128 px preview" in caveat for caveat in out["caveats"])


# --------------------------------------------------------------------------
# narrate_change — a number-grounded VLM reading of *change* over MCP (C2)
#
# The sibling of describe_scene: it composites two passes, computes the
# deterministic per-block dB grid, and has a model narrate only the change the
# numbers support. Fully offline — the render (which normally streams the COGs
# and needs the viz extra) and the model call are deterministic stand-ins, so
# the whole path (fetch → render+grid → prompt → parse → provenance stamp) runs
# with no [ai]/[viz] extra and no network.
# --------------------------------------------------------------------------


def _two_pass_urls(sample_item_dict):
    """Two same-polarization passes of one site, registered with ``responses``."""
    first_url = ITEM_URL
    second_url = ITEM_URL.replace("item", "item2")
    first = _with_polarization(sample_item_dict, "VV")
    second = _with_polarization(sample_item_dict, "VV")
    second["id"] = sample_item_dict["id"] + "-2"
    responses.add(responses.GET, first_url, json=first, status=200)
    responses.add(responses.GET, second_url, json=second, status=200)
    return first_url, second_url


@responses.activate
def test_narrate_change_returns_validated_narration(sample_item_dict, monkeypatch):
    import umbra_py.narrate  # noqa: F401  (ensure the submodule is imported)

    # ``from umbra_py import narrate`` is the function; patch the real module's
    # globals (the render + the model call) via sys.modules, as narrate.py's own
    # tests do, so the whole path runs with no viz extra and no key.
    nar = sys.modules["umbra_py.narrate"]

    first_url, second_url = _two_pass_urls(sample_item_dict)

    # Stand in for the render (no viz extra / no COG stream): return the composite
    # PNG bytes plus a deterministic dB-change grid the narration is grounded in.
    stats = nar.ChangeStats(
        grid_rows=2,
        grid_cols=2,
        change_threshold_db=3.0,
        bounds=(0.0, 0.0, 1.0, 1.0),
        blocks=[],
        scene_mean_abs_delta_db=4.2,
        scene_changed_fraction=0.3,
        peak_compass="northwest",
        peak_direction="brightened",
        peak_mean_delta_db=6.5,
    )
    monkeypatch.setattr(nar, "render_change_png", lambda items, **kw: (b"png-bytes", stats))

    captured = {}

    def _fake_narrator(*, model=None):
        def narrator(messages):
            captured["messages"] = messages
            return json.dumps(
                {
                    "summary": "The northwest corner brightened by several dB between passes.",
                    "changes": ["northwest block brightened ~6.5 dB"],
                    "confidence": "medium",
                    "caveats": ["one polarization only; speckle may inflate small blocks"],
                }
            )

        return narrator

    monkeypatch.setattr(nar, "default_narrator", _fake_narrator)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")

    out = ms.narrate_change([first_url, second_url])
    assert out["summary"].startswith("The northwest corner brightened")
    assert out["changes"] == ["northwest block brightened ~6.5 dB"]
    assert out["confidence"] == "medium"
    # The item ids of both passes are recorded deterministically.
    assert out["item_ids"] == [sample_item_dict["id"], sample_item_dict["id"] + "-2"]
    # The narration is grounded in — and carries — the deterministic dB grid.
    assert out["change_stats"]["peak_compass"] == "northwest"
    assert out["change_stats"]["scene_mean_abs_delta_db"] == 4.2
    # Provenance and attribution are stamped deterministically, never by the model.
    assert out["attribution"]
    assert out["provenance"]
    # The model was shown the rendered composite and the numeric grid, not asked
    # to invent them: the prompt carries the PNG bytes and the change numbers.
    assert captured["messages"]["image_png"] == b"png-bytes"
    assert "northwest" in captured["messages"]["user"]


@responses.activate
def test_narrate_change_refuses_mixed_polarization(sample_item_dict):
    vv_url = ITEM_URL
    hh_url = ITEM_URL.replace("item", "item2")
    responses.add(
        responses.GET, vv_url, json=_with_polarization(sample_item_dict, "VV"), status=200
    )
    responses.add(
        responses.GET, hh_url, json=_with_polarization(sample_item_dict, "HH"), status=200
    )
    # Mixed polarizations are not comparable, so change narration is refused before
    # any render or model call — the same guard change_composite holds.
    with pytest.raises(ValueError, match="polarization"):
        ms.narrate_change([vv_url, hh_url])


@responses.activate
def test_narrate_change_without_key_returns_a_reading_kit(sample_item_dict, monkeypatch):
    import umbra_py.narrate  # noqa: F401  (ensure the submodule is imported)

    nar = sys.modules["umbra_py.narrate"]

    first_url, second_url = _two_pass_urls(sample_item_dict)
    stats = nar.ChangeStats(
        grid_rows=1, grid_cols=1, change_threshold_db=3.0, bounds=(0.0, 0.0, 1.0, 1.0)
    )
    monkeypatch.setattr(nar, "render_change_png", lambda items, **kw: (b"png-bytes", stats))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    out = ms.narrate_change([first_url, second_url])
    assert isinstance(out[0], Image)
    assert "stamp_narration" in out[1]
    assert "unvalidated" in out[1]
    assert "changes" in out[1]
    assert ms.AI_PROVENANCE in out[1]
    assert "YOU are the vision" not in out[1]


# --- public-host item fetch: index or bucket, and a network slot ---------------


@contextmanager
def _local_listener():
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(f"GET {self.path}")
            body = b'{"secret":"internal"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self):
            hits.append(f"HEAD {self.path}")
            self.send_response(200)
            self.send_header("Content-Length", "4")
            self.end_headers()

        def log_message(self, _format, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}", hits
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def _fill_public_net():
    held = 0
    while ms._PUBLIC_NET.acquire(blocking=False):
        held += 1
    return held


def _drain_public_net(held: int) -> None:
    for _ in range(held):
        ms._PUBLIC_NET.release()


def _fill_long_net():
    held = 0
    while ms._PUBLIC_NET_LONG.acquire(blocking=False):
        held += 1
    return held


def _drain_long_net(held: int) -> None:
    for _ in range(held):
        ms._PUBLIC_NET_LONG.release()


def test_public_item_tools_do_not_request_a_foreign_url(tmp_path, monkeypatch):
    """get_item, quicklook, download, describe, and a composite make no request."""
    monkeypatch.setattr(ms, "default_index_path", lambda: tmp_path / "missing.db")
    ms.configure(cog_streaming=False)
    with _local_listener() as (base, hits):
        url = base + "/item.json"
        for call in (
            lambda: ms.get_item(url),
            lambda: ms.quicklook(url),
            lambda: ms.download_asset(url, "GEC"),
            lambda: ms.describe_scene(url),
            lambda: ms.change_composite([url, url]),
        ):
            with pytest.raises(ValueError):
                call()
        assert hits == []


def test_public_index_id_filename_and_stem_need_no_network(tmp_path, monkeypatch, sample_item_dict):
    """An index hit is served with the network slot already full."""
    from umbra_py.index import CatalogIndex

    item = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)
    db = tmp_path / "catalog.db"
    with CatalogIndex(db) as index:
        index.add(item)
    monkeypatch.setenv("UMBRA_INDEX_DB", str(db))
    monkeypatch.delenv(ms.CANOPY_TOKEN_ENV, raising=False)
    ms.configure(cog_streaming=False)
    held = _fill_public_net()
    try:
        stem = "2024-01-01-02-10-11_UMBRA-04"
        assert ms.get_item(item.id)["id"] == item.id
        assert ms.get_item(stem)["id"] == item.id
        assert ms.get_item(f"{stem}_GEC.tif")["id"] == item.id
        # Resolved from the index, then refused because there is no baked
        # preview. A fetch would have said the network slot was full.
        with pytest.raises(ValueError, match="does not proxy"):
            ms.quicklook(item.id)
    finally:
        _drain_public_net(held)


@responses.activate
def test_public_bucket_url_is_still_fetched(sample_item_dict, tmp_path, monkeypatch):
    monkeypatch.setattr(ms, "default_index_path", lambda: tmp_path / "missing.db")
    responses.add(responses.GET, ITEM_URL, json=sample_item_dict, status=200)
    ms.configure(cog_streaming=False)
    card = ms.get_item(ITEM_URL)
    assert card["id"] == sample_item_dict["id"]


@responses.activate
def test_local_get_item_still_fetches_an_arbitrary_url(sample_item_dict, tmp_path, monkeypatch):
    monkeypatch.setattr(ms, "default_index_path", lambda: tmp_path / "missing.db")
    url = "https://evil.example/item.stac.v2.json"
    responses.add(responses.GET, url, json=sample_item_dict, status=200)
    card = ms.get_item(url)
    assert card["id"] == sample_item_dict["id"]


@responses.activate
def test_public_full_network_slot_errors_before_the_request(
    sample_item_dict, tmp_path, monkeypatch
):
    monkeypatch.setattr(ms, "default_index_path", lambda: tmp_path / "missing.db")

    def boom(request):
        raise AssertionError(f"public host fetched {request.url}")

    responses.add_callback(responses.GET, ITEM_URL, callback=boom)
    ms.configure(cog_streaming=False)
    held = _fill_public_net()
    try:
        with pytest.raises(ValueError, match="limit of network requests"):
            ms.get_item(ITEM_URL)
    finally:
        _drain_public_net(held)


def test_get_item_with_a_token_calls_the_archive_when_streaming_is_off(
    sample_item_dict, monkeypatch
):
    """``umbra serve --public`` refuses the token. ``get_item`` itself does not."""
    item = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)

    class _FakeArchive:
        def __init__(self, *args, **kwargs):
            self.token = kwargs.get("token")

        def get_item(self, item_id):
            return item if item_id == item.id else None

    monkeypatch.setenv(ms.CANOPY_TOKEN_ENV, "secret-token")
    monkeypatch.setattr(ms, "UmbraCatalog", _FakeArchive)
    ms.configure(cog_streaming=False)
    assert ms.get_item(item.id)["id"] == item.id


def test_public_index_search_runs_when_the_network_slot_is_full(
    tmp_path, monkeypatch, sample_item_dict
):
    """GeoD's search is index-backed and must not wait on the network cap."""
    from umbra_py.index import CatalogIndex

    item = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)
    db = tmp_path / "catalog.db"
    with CatalogIndex(db) as index:
        index.add(item)
    monkeypatch.setenv("UMBRA_INDEX_DB", str(db))
    monkeypatch.delenv(ms.CANOPY_TOKEN_ENV, raising=False)
    ms.configure(cog_streaming=False)
    held = _fill_public_net()
    try:
        out = ms.search_catalog(local=True, limit=5)
    finally:
        _drain_public_net(held)
    assert out["source"] == "local-index"
    assert out["count"] == 1


def test_public_geocode_fails_fast_when_the_network_slot_is_full(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("geocoded while the public host was full")

    monkeypatch.setattr(ms, "_geocode_place", boom)
    ms.configure(cog_streaming=False)
    held = _fill_public_net()
    try:
        with pytest.raises(ValueError, match="limit of network requests"):
            ms.geocode_place("Austin")
    finally:
        _drain_public_net(held)


def test_public_geocode_still_runs_for_one_caller(monkeypatch):
    monkeypatch.setattr(ms, "_geocode_place", lambda _query: ((0.0, 0.0, 1.0, 1.0), "Austin"))
    ms.configure(cog_streaming=False)
    out = ms.geocode_place("Austin")
    assert out["display_name"] == "Austin"
    assert out["bbox"] == [0.0, 0.0, 1.0, 1.0]


def test_full_long_pool_does_not_block_a_quick_geocode(monkeypatch):
    monkeypatch.setattr(ms, "_geocode_place", lambda _query: ((0.0, 0.0, 1.0, 1.0), "Austin"))
    ms.configure(cog_streaming=False)
    held = _fill_long_net()
    assert held == ms._PUBLIC_NET_LONG_LIMIT
    try:
        out = ms.geocode_place("Austin")
    finally:
        _drain_long_net(held)
    assert out["display_name"] == "Austin"


def test_full_long_pool_rejects_a_live_search(tmp_path, monkeypatch):
    class _FakeCatalog:
        def search(self, **kwargs):
            raise AssertionError("walked while the long pool was full")

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *args, **kwargs: _FakeCatalog())
    monkeypatch.setattr(ms, "default_index_path", lambda: tmp_path / "missing.db")
    monkeypatch.delenv(ms.CANOPY_TOKEN_ENV, raising=False)
    ms.configure(cog_streaming=False)
    held = _fill_long_net()
    try:
        with pytest.raises(ms.PublicHostBusy, match="limit of network requests"):
            ms.search_catalog(local=False, limit=1)
    finally:
        _drain_long_net(held)


def _free_long_permits() -> int:
    got = 0
    while ms._PUBLIC_NET_LONG.acquire(blocking=False):
        got += 1
    for _ in range(got):
        ms._PUBLIC_NET_LONG.release()
    return got


def test_public_area_geocode_full_quick_pool_is_a_hint(monkeypatch):
    """A full quick pool is the unavailable hint, not a tool error."""

    class _Miss:
        def has_matching_task(self, area, *, fuzzy):
            return False

        def search(self, **kwargs):
            raise AssertionError("searched after the quick pool was full")

    def boom(*_args, **_kwargs):
        raise AssertionError("geocoded while the quick pool was full")

    monkeypatch.setattr(ms, "_search_source", lambda *a, **k: (_Miss(), False))
    monkeypatch.setattr(ms, "_geocode_place", boom)
    ms.configure(cog_streaming=False)
    held = _fill_public_net()
    try:
        for call in (
            lambda: ms.search_catalog(area="Austin", local=False),
            lambda: ms.find_repeat_sites(area="Austin", local=False),
        ):
            out = call()
            assert out["count"] == 0
            assert out.get("items", out.get("sites")) == []
            assert out["hint"] == "no task named Austin; geocoding was unavailable"
            assert out["resolved_area"] == "Austin"
            assert "matched_by" not in out
    finally:
        _drain_public_net(held)


def test_public_area_cache_hit_skips_a_full_quick_pool(monkeypatch):
    """A warm cache answers with every quick permit held. A miss does too."""
    from umbra_py import geocode
    from umbra_py.exceptions import GeocodeError

    class _Miss:
        def has_matching_task(self, area, *, fuzzy):
            return False

        def search(self, **kwargs):
            return iter(())

    calls: list[str] = []

    def fake(query: str, **_kwargs: object):
        calls.append(query)
        if query == "Zzz":
            raise GeocodeError("No place matched 'Zzz'.")
        return ((0.0, 0.0, 1.0, 1.0), query)

    monkeypatch.setattr(geocode, "geocode_place", fake)
    monkeypatch.setattr(ms, "_search_source", lambda *a, **k: (_Miss(), False))
    ms.configure(cog_streaming=False)
    geocode._public_geocode.clear()
    try:
        first = ms.search_catalog(area="Austin", local=False)
        assert first["matched_by"] == "geocode"
        assert calls == ["Austin"]
        held = _fill_public_net()
        try:
            again = ms.search_catalog(area="Austin", local=False)
            sites = ms.find_repeat_sites(area="Austin", local=False)
        finally:
            _drain_public_net(held)
        assert again["matched_by"] == "geocode"
        assert again["resolved_place"] == "Austin"
        assert again["resolved_bbox"] == [0.0, 0.0, 1.0, 1.0]
        assert "hint" not in again
        assert sites["matched_by"] == "geocode"
        assert calls == ["Austin"]

        missed = ms.search_catalog(area="Zzz", local=False)
        assert missed["hint"] == "no task named Zzz; try place= or bbox="
        held = _fill_public_net()
        try:
            again_miss = ms.search_catalog(area="Zzz", local=False)
            sites_miss = ms.find_repeat_sites(area="Zzz", local=False)
        finally:
            _drain_public_net(held)
        assert again_miss["hint"] == "no task named Zzz; try place= or bbox="
        assert sites_miss["hint"] == "no task named Zzz; try place= or bbox="
        assert calls == ["Austin", "Zzz"]
    finally:
        geocode._public_geocode.clear()


def test_public_live_area_probe_holds_the_long_slot(monkeypatch):
    """A live catalog's task-name check holds one long permit while it runs."""
    seen: list[int] = []

    class _Live:
        def has_matching_task(self, area, *, fuzzy):
            seen.append(_free_long_permits())
            return False

        def search(self, **kwargs):
            return iter(())

    monkeypatch.setattr(ms, "_geocode_place", lambda _query: ((0.0, 0.0, 1.0, 1.0), "Austin"))
    monkeypatch.setattr(ms, "_search_source", lambda *a, **k: (_Live(), False))
    ms.configure(cog_streaming=False)
    assert ms.search_catalog(area="Austin", local=False)["matched_by"] == "geocode"
    assert ms.find_repeat_sites(area="Austin", local=False)["matched_by"] == "geocode"
    assert seen == [ms._PUBLIC_NET_LONG_LIMIT - 1, ms._PUBLIC_NET_LONG_LIMIT - 1]


def test_public_index_area_probe_does_not_take_a_long_slot(tmp_path, monkeypatch):
    """An index task-name check is SQL, so a full long pool does not block it."""
    from umbra_py.index import CatalogIndex

    db = tmp_path / "catalog.db"
    CatalogIndex(db).close()
    monkeypatch.setenv("UMBRA_INDEX_DB", str(db))
    monkeypatch.delenv(ms.CANOPY_TOKEN_ENV, raising=False)
    monkeypatch.setattr(ms, "_geocode_place", lambda _query: ((0.0, 0.0, 1.0, 1.0), "Austin"))
    ms.configure(cog_streaming=False)
    held = _fill_long_net()
    try:
        search = ms.search_catalog(area="Austin", local=True)
        sites = ms.find_repeat_sites(area="Austin", local=True)
    finally:
        _drain_long_net(held)
    assert search["matched_by"] == "geocode"
    assert sites["matched_by"] == "geocode"


def test_full_quick_pool_does_not_block_a_live_search(tmp_path, monkeypatch):
    class _FakeCatalog:
        def search(self, **kwargs):
            return iter([])

    monkeypatch.setattr(ms, "UmbraCatalog", lambda *args, **kwargs: _FakeCatalog())
    monkeypatch.setattr(ms, "default_index_path", lambda: tmp_path / "missing.db")
    monkeypatch.delenv(ms.CANOPY_TOKEN_ENV, raising=False)
    ms.configure(cog_streaming=False)
    held = _fill_public_net()
    try:
        out = ms.search_catalog(local=False, limit=1)
    finally:
        _drain_public_net(held)
    assert out["source"] == "live-catalog"
    assert out["count"] == 0


@responses.activate
def test_public_confirm_true_returns_a_plan_when_the_size_slot_is_busy(
    sample_item_dict, tmp_path, monkeypatch
):
    """A full quick pool leaves ``bytes`` null and still returns the link plan."""
    from umbra_py.index import CatalogIndex

    item = UmbraItem.from_dict(sample_item_dict, href=ITEM_URL)
    db = tmp_path / "catalog.db"
    with CatalogIndex(db) as index:
        index.add(item)
    monkeypatch.setenv("UMBRA_INDEX_DB", str(db))
    href = item.asset_href("GEC")

    def boom(request):
        raise AssertionError(f"public host fetched {request.url}")

    responses.add_callback(responses.HEAD, href, callback=boom)
    ms.configure(cog_streaming=False)
    held = _fill_public_net()
    try:
        out = ms.download_asset(ITEM_URL, "GEC", confirm=True)
    finally:
        _drain_public_net(held)
    _assert_link_plan(out, href=href, asset="GEC", size=None)
