"""Tests for the umbra STAC API façade (``umbra_py.serve``).

The whole module is skipped when the ``serve`` extra (FastAPI) is not
installed, so the core CI job never sees it; the all-extras job installs
``[dev,all,mcp,serve]`` and runs it. Everything here is offline: the API is
driven with FastAPI's in-process ``TestClient`` against a temporary
:class:`~umbra_py.CatalogIndex`, so no live catalog access is required and the
suite stays deterministic. The pure STAC document builders are also tested
directly, without a running server.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from umbra_py import serve  # noqa: E402
from umbra_py.exceptions import GeocodeError  # noqa: E402
from umbra_py.index import CatalogIndex, _sqlite_ro_uri  # noqa: E402
from umbra_py.models import UmbraItem  # noqa: E402

DATA_DIR = Path(__file__).parent / "data"
COLLECTION = serve.COLLECTION_ID


@pytest.fixture
def sample_item_dict() -> dict:
    return json.loads((DATA_DIR / "sample_item.json").read_text())


def _href(idx: int) -> str:
    return (
        "https://umbra-open-data-catalog.s3.amazonaws.com/sar-data/tasks/"
        f"Testville/2024-01-0{idx + 1}-00-00-00_UMBRA-0{idx + 1}/x{idx}.stac.v2.json"
    )


@pytest.fixture
def index_path(tmp_path, sample_item_dict) -> Path:
    """A temp index holding three dated copies of the sample item."""
    path = tmp_path / "catalog.db"
    with CatalogIndex(path) as idx:
        for i in range(3):
            doc = copy.deepcopy(sample_item_dict)
            doc["id"] = f"item-{i}"
            idx.add(UmbraItem.from_dict(doc, href=_href(i)))
    return path


@pytest.fixture
def client(index_path) -> TestClient:
    return TestClient(serve.build_app(index_path))


# --------------------------------------------------------------------------
# Pure document builders (no server needed)
# --------------------------------------------------------------------------


def test_landing_page_is_a_conformant_catalog():
    page = serve.landing_page("http://localhost:8000/")
    assert page["type"] == "Catalog"
    assert page["stac_version"] == serve.STAC_VERSION
    assert set(serve.CONFORMANCE_CLASSES) <= set(page["conformsTo"])
    rels = {link["rel"] for link in page["links"]}
    assert {"self", "root", "conformance", "data", "search", "service-desc"} <= rels
    # No trailing double-slash from base_url normalisation.
    assert all("//collections" not in link["href"] for link in page["links"])
    assert "mcp" not in rels
    assert "Unofficial community instance" not in page["description"]


def test_landing_page_public_advertises_mcp_and_community_note():
    page = serve.landing_page("http://localhost:8000/", mcp=True, public=True)
    assert "Unofficial community instance" in page["description"]
    mcp_link = next(link for link in page["links"] if link["rel"] == "mcp")
    assert mcp_link["href"] == "http://localhost:8000/mcp"
    assert mcp_link["method"] == "POST"
    rels = {link["rel"] for link in page["links"]}
    assert "thumbnail" not in rels
    assert "quicklook" not in rels


def test_landing_page_public_points_at_optional_api_keys():
    page = serve.landing_page("http://localhost:8000/", mcp=True, public=True)
    assert "Anonymous use is limited" in page["description"]
    assert "free API key raises that limit" in page["description"]
    assert "POST /keys" in page["description"]
    help_link = next(link for link in page["links"] if link["rel"] == "help")
    assert help_link["href"] == serve.KEY_DOCS_URL
    assert help_link["href"] == "https://umbra-py.space/hosted-limits/#api-keys"
    local = serve.landing_page("http://localhost:8000/")
    assert "POST /keys" not in local["description"]
    assert all(link["rel"] != "help" for link in local["links"])
    rels = [link["rel"] for link in page["links"]]
    assert rels.count("service-doc") == 1


def test_collection_carries_license_and_temporal_extent():
    coll = serve.collection("http://localhost:8000", temporal=("2023-01-01", "2024-06-01"))
    assert coll["id"] == COLLECTION
    assert coll["license"] == "CC-BY-4.0"
    assert coll["extent"]["temporal"]["interval"] == [["2023-01-01", "2024-06-01"]]
    assert coll["extent"]["spatial"]["bbox"] == [[-180.0, -90.0, 180.0, 90.0]]
    # No build stamp on a caller that does not have one. Asset schema is
    # independent of that stamp.
    assert coll["umbra-py:asset_schema"] == 2
    assert "umbra-py:built_at" not in coll
    assert "umbra-py:snapshot" not in coll
    assert "updated" not in coll


def test_collection_stamps_built_at_and_snapshot():
    coll = serve.collection(
        "http://localhost:8000",
        built_at="2026-10-08",
        snapshot="0xabc",
    )
    assert coll["umbra-py:asset_schema"] == 2
    assert coll["umbra-py:built_at"] == "2026-10-08"
    assert coll["umbra-py:snapshot"] == "0xabc"
    assert coll["updated"] == "2026-10-08T00:00:00Z"
    assert serve._collection_updated("2026-10-08T06:17:00Z") == "2026-10-08T06:17:00Z"


def test_item_to_stac_stamps_collection_and_rewrites_links(sample_item_dict):
    item = UmbraItem.from_dict(sample_item_dict, href=_href(0))
    feature = serve.item_to_stac(item, "http://localhost:8000")
    assert feature["type"] == "Feature"
    assert feature["collection"] == COLLECTION
    self_link = next(link for link in feature["links"] if link["rel"] == "self")
    assert self_link["href"].endswith(f"/collections/{COLLECTION}/items/{item.id}")
    # The original static-catalog relative links are replaced, not appended.
    assert {link["rel"] for link in feature["links"]} == {"self", "root", "parent", "collection"}


def test_item_to_stac_passes_created_and_published(sample_item_dict):
    """created stays the STAC property; published is umbra-py:published."""
    from datetime import datetime, timezone

    item = UmbraItem.from_dict(sample_item_dict, href=_href(0))
    feature = serve.item_to_stac(item, "http://x")
    assert feature["properties"]["created"] == sample_item_dict["properties"]["created"]
    assert "umbra-py:published" not in feature["properties"]
    item.published = datetime(2024, 1, 8, 21, 55, tzinfo=timezone.utc)
    feature = serve.item_to_stac(item, "http://x")
    assert feature["properties"]["umbra-py:published"] == "2024-01-08T21:55:00Z"
    assert feature["properties"]["created"] == sample_item_dict["properties"]["created"]


def test_search_and_item_pass_created_and_published(tmp_path, sample_item_dict):
    """/search and the item route both expose the two timestamps."""
    from datetime import datetime, timezone

    doc = copy.deepcopy(sample_item_dict)
    doc["id"] = "item-ts"
    item = UmbraItem.from_dict(doc, href=_href(0))
    item.published = datetime(2024, 1, 8, 21, 55, tzinfo=timezone.utc)
    path = tmp_path / "catalog.db"
    with CatalogIndex(path) as idx:
        idx.add(item)
    client = TestClient(serve.build_app(path))
    searched = client.get("/search?limit=1").json()["features"][0]
    fetched = client.get(f"/collections/{COLLECTION}/items/item-ts").json()
    created = sample_item_dict["properties"]["created"]
    for feature in (searched, fetched):
        assert feature["properties"]["created"] == created
        assert feature["properties"]["umbra-py:published"] == "2024-01-08T21:55:00Z"


def test_item_to_stac_surfaces_baked_place(sample_item_dict):
    """A baked `.place` (from `umbra index bake`) is surfaced as the namespaced
    `umbra:place` property, so a STAC client shows a real place name."""
    item = UmbraItem.from_dict(sample_item_dict, href=_href(0))
    # Absent by default (a live-walk item carries no baked label).
    assert "umbra:place" not in serve.item_to_stac(item, "http://x")["properties"]
    item.place = "Reykjavík, Iceland"
    feature = serve.item_to_stac(item, "http://x")
    assert feature["properties"]["umbra:place"] == "Reykjavík, Iceland"


def test_parse_bbox_accepts_2d_and_3d():
    assert serve.parse_bbox("1,2,3,4") == (1.0, 2.0, 3.0, 4.0)
    assert serve.parse_bbox("1,2,5,3,4,6") == (1.0, 2.0, 3.0, 4.0)  # z dropped
    assert serve.parse_bbox(None) is None
    with pytest.raises(ValueError):
        serve.parse_bbox("1,2,3")


def test_parse_datetime_handles_instants_and_intervals():
    from datetime import date

    assert serve.parse_datetime(None) == (None, None)
    assert serve.parse_datetime("2024-01-01") == (date(2024, 1, 1), date(2024, 1, 1))
    assert serve.parse_datetime("2024-01-01/2024-02-01") == (date(2024, 1, 1), date(2024, 2, 1))
    assert serve.parse_datetime("2024-01-01/..") == (date(2024, 1, 1), None)
    assert serve.parse_datetime("../2024-02-01") == (None, date(2024, 2, 1))
    # RFC3339 datetimes are accepted (the index prunes on date).
    assert serve.parse_datetime("2024-01-01T12:00:00Z")[0] == date(2024, 1, 1)


def test_parse_product_types_normalises_and_validates():
    assert serve.parse_product_types(None) is None
    assert serve.parse_product_types("") is None
    assert serve.parse_product_types("gec, sicd") == ["GEC", "SICD"]
    assert serve.parse_product_types(["Cphd"]) == ["CPHD"]
    with pytest.raises(ValueError):
        serve.parse_product_types("GEC,NOPE")


def test_parse_polarizations_normalises():
    assert serve.parse_polarizations(None) is None
    assert serve.parse_polarizations("") is None
    assert serve.parse_polarizations("vv, vh") == ["VV", "VH"]
    assert serve.parse_polarizations(["Hh"]) == ["HH"]
    with pytest.raises(ValueError):
        serve.parse_polarizations(5)


def test_parse_query_maps_extension_to_index_filters():
    assert serve.parse_query(None) == serve.QueryFilters()
    assert serve.parse_query({}) == serve.QueryFilters()
    # Both the operator form and the bare-value shorthand are accepted.
    assert serve.parse_query({"product_types": {"in": ["gec"]}}).product_types == ["GEC"]
    assert serve.parse_query({"product_types": "sicd"}).product_types == ["SICD"]
    assert serve.parse_query({"area": {"like": "Beet"}}).area == "Beet"
    assert serve.parse_query({"area": "Beet"}).area == "Beet"
    # An unknown property or operator is a hard error, never a silent drop.
    with pytest.raises(ValueError):
        serve.parse_query({"datetime": {"gte": "2024"}})
    with pytest.raises(ValueError):
        serve.parse_query({"area": {"gt": "Beet"}})
    with pytest.raises(ValueError):
        serve.parse_query("not-an-object")


def test_parse_query_maps_sar_acquisition_properties():
    # Polarizations: operator form, bare list/string, all upper-cased.
    assert serve.parse_query({"sar:polarizations": {"in": ["vv", "vh"]}}).polarizations == [
        "VV",
        "VH",
    ]
    assert serve.parse_query({"sar:polarizations": "hh"}).polarizations == ["HH"]
    # Incidence: a gte/lte range, either or both bounds.
    q = serve.parse_query({"view:incidence_angle": {"gte": 20, "lte": 40}})
    assert (q.min_incidence, q.max_incidence) == (20.0, 40.0)
    q = serve.parse_query({"view:incidence_angle": {"lte": 40}})
    assert (q.min_incidence, q.max_incidence) == (None, 40.0)
    # Resolution: an lte bound, or a bare-number shorthand for it.
    assert serve.parse_query({"sar:resolution": {"lte": 0.5}}).max_resolution == 0.5
    assert serve.parse_query({"sar:resolution": 0.5}).max_resolution == 0.5
    # Several filters compose in one query object.
    q = serve.parse_query(
        {
            "product_types": {"in": ["GEC"]},
            "sar:polarizations": {"in": ["VV"]},
            "view:incidence_angle": {"gte": 30},
            "sar:resolution": {"lte": 1.0},
        }
    )
    assert q.product_types == ["GEC"]
    assert q.polarizations == ["VV"]
    assert q.min_incidence == 30.0
    assert q.max_resolution == 1.0


def test_parse_query_rejects_bad_sar_operators_and_values():
    # A range property needs an object with gte/lte, not a bare value or eq.
    with pytest.raises(ValueError):
        serve.parse_query({"view:incidence_angle": 30})
    with pytest.raises(ValueError):
        serve.parse_query({"view:incidence_angle": {"eq": 30}})
    with pytest.raises(ValueError):
        serve.parse_query({"view:incidence_angle": {}})
    # Resolution only supports lte; a non-numeric value is a hard error.
    with pytest.raises(ValueError):
        serve.parse_query({"sar:resolution": {"gte": 0.5}})
    with pytest.raises(ValueError):
        serve.parse_query({"view:incidence_angle": {"gte": "wide"}})
    with pytest.raises(ValueError):
        serve.parse_query({"sar:resolution": "fine"})


# --------------------------------------------------------------------------
# API endpoints (in-process TestClient)
# --------------------------------------------------------------------------


def test_landing_and_conformance_endpoints(client):
    assert client.get("/").json()["type"] == "Catalog"
    body = client.get("/conformance").json()
    assert set(serve.CONFORMANCE_CLASSES) <= set(body["conformsTo"])


def test_healthz_reports_ready_index_with_item_count(client):
    # The container/orchestration health probe: 200 + a ready index carrying the
    # fixture's three acquisitions.
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["ready"] is True
    assert body["backend"] == "index"
    assert body["items"] == 3


def test_healthz_is_served_only_after_the_spatial_index_is_built(index_path):
    """Startup builds the R-tree sidecar before the app accepts /healthz.

    A published snapshot has no tree inside it. The lifespan writes
    ``catalog.rtree.db`` and only then does the socket serve readiness.
    ``catalog.db`` is unchanged, including on the public read-only path.
    """
    import hashlib
    import sqlite3

    from umbra_py.index import CatalogIndex, default_rtree_path

    before = hashlib.sha256(Path(index_path).read_bytes()).hexdigest()
    with TestClient(serve.build_app(index_path, public=True)) as client:
        assert hashlib.sha256(Path(index_path).read_bytes()).hexdigest() == before
        sidecar = default_rtree_path(index_path)
        assert sidecar.is_file()
        ready = sqlite3.connect(_sqlite_ro_uri(index_path), uri=True)
        try:
            names = {row[0] for row in ready.execute("SELECT name FROM sqlite_master")}
        finally:
            ready.close()
        assert "items_rtree" not in names
        resp = client.get("/healthz")
        assert resp.status_code == 200
        assert resp.json()["ready"] is True
        search = client.get(
            "/search",
            params={"bbox": "-180,-90,180,90", "product_types": "GEC", "limit": 10},
        )
        assert search.status_code == 200
        assert search.json()["context"]["returned"] == 3
        with CatalogIndex(index_path, readonly=True) as idx:
            assert idx._spatial_ready
            seen: list[str] = []
            idx._conn.set_trace_callback(seen.append)
            list(idx.search(bbox=(-180, -90, 180, 90), product_types=["GEC"], limit=10))
            idx._conn.set_trace_callback(None)
        assert any("spatial.items_rtree" in sql for sql in seen)


def test_local_serve_does_not_build_the_rtree(index_path):
    """A non-public server never attaches the sidecar, so it does not build one."""
    from umbra_py.index import default_rtree_path

    with TestClient(serve.build_app(index_path)) as client:
        assert client.get("/healthz").status_code == 200
    assert not default_rtree_path(index_path).exists()


def test_healthz_reports_freshness_fields(index_path, monkeypatch):
    # PRD P1-1/P1-4: distinct ids, build date and the snapshot identity let an
    # outside monitor tell a stale hosted index from a current one. `stale` is
    # the same comparison the probe makes, against a fixed UTC day so the
    # assertion does not move with the calendar.
    import json as _json
    from datetime import date

    from umbra_py import health_monitor
    from umbra_py.index import CatalogIndex, snapshot_state_path

    monkeypatch.setattr(health_monitor, "utc_today", lambda: date(2026, 10, 15))
    with CatalogIndex(index_path) as idx:
        idx.set_meta("built_at", "2026-10-06")  # exactly 9 days: still fresh
    snapshot_state_path(index_path).write_text(_json.dumps({"etag": '"v1"'}))
    body = TestClient(serve.build_app(index_path)).get("/healthz").json()
    assert body["ids"] == 3
    assert body["built_at"] == "2026-10-06"
    assert body["snapshot"] == "v1"
    assert body["stale"] is False

    with CatalogIndex(index_path) as idx:
        idx.set_meta("built_at", "2026-10-05")  # 10 days
    body = TestClient(serve.build_app(index_path)).get("/healthz").json()
    assert body["built_at"] == "2026-10-05"
    assert body["stale"] is True
    coll = TestClient(serve.build_app(index_path)).get(f"/collections/{COLLECTION}").json()
    assert coll["umbra-py:asset_schema"] == 2
    assert coll["umbra-py:built_at"] == "2026-10-05"
    assert coll["umbra-py:snapshot"] == "v1"
    assert coll["updated"] == "2026-10-05T00:00:00Z"


@pytest.mark.parametrize("stored", ['"0x8DE1"', 'W/"0x8DE1"', "0x8DE1"])
def test_healthz_snapshot_has_no_etag_quotes(index_path, stored):
    # State written before normalization kept the raw header's quotes.
    import json as _json

    from umbra_py.index import snapshot_state_path

    snapshot_state_path(index_path).write_text(_json.dumps({"etag": stored}))
    body = TestClient(serve.build_app(index_path)).get("/healthz").json()
    assert body["snapshot"] == "0x8DE1"


def _sidecar_state(index_path, etag: str) -> None:
    import json as _json

    from umbra_py.index import default_thumbs_path, snapshot_state_path

    sidecar = default_thumbs_path(index_path)
    sidecar.write_bytes(b"")
    snapshot_state_path(sidecar).write_text(_json.dumps({"etag": etag}))


def test_healthz_without_a_build_date_is_stale(client):
    body = client.get("/healthz").json()
    assert body["ready"] is True
    assert "built_at" not in body
    assert body["stale"] is True


def test_cors_middleware_uses_the_published_policy(index_path):
    app = serve.build_app(index_path)
    cors = [layer for layer in app.user_middleware if layer.cls.__name__ == "CORSMiddleware"]
    assert len(cors) == 1
    assert cors[0].kwargs["allow_origins"] == list(serve.CORS_ALLOW_ORIGINS)
    assert cors[0].kwargs["allow_methods"] == list(serve.CORS_ALLOW_METHODS)
    assert cors[0].kwargs["allow_headers"] == list(serve.CORS_ALLOW_HEADERS)
    assert cors[0].kwargs["expose_headers"] == list(serve.CORS_EXPOSE_HEADERS)


def test_healthz_reports_no_thumbnails_without_a_sidecar(client):
    body = client.get("/healthz").json()
    assert body["thumbnails"] == {
        "count": 0,
        "snapshot": None,
        "sidecar_snapshot": None,
        "merged": False,
    }
    assert body["degraded"] is False


def test_healthz_reports_merged_thumbnails(index_path):
    from umbra_py.index import THUMBS_SNAPSHOT_META_KEY

    with CatalogIndex(index_path) as idx:
        idx.bake_thumbnails(lambda item: b"png")
        idx.set_meta(THUMBS_SNAPSHOT_META_KEY, "t1")
    _sidecar_state(index_path, '"t1"')
    resp = TestClient(serve.build_app(index_path)).get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["thumbnails"] == {
        "count": 3,
        "snapshot": "t1",
        "sidecar_snapshot": "t1",
        "merged": True,
    }
    assert body["degraded"] is False and body["status"] == "ok"


def test_healthz_is_degraded_but_200_when_the_sidecar_was_not_merged(index_path):
    # The incident: the boot downloaded a new sidecar, the merge hit a full disk,
    # and the index serves on without it. That is degraded, not down.
    from umbra_py.index import THUMBS_SNAPSHOT_META_KEY

    with CatalogIndex(index_path) as idx:
        idx.set_meta(THUMBS_SNAPSHOT_META_KEY, "t1")
    _sidecar_state(index_path, "t2")
    resp = TestClient(serve.build_app(index_path)).get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ready"] is True and body["items"] == 3
    assert body["degraded"] is True
    assert body["thumbnails"]["merged"] is False
    assert body["thumbnails"]["snapshot"] == "t1"
    assert body["thumbnails"]["sidecar_snapshot"] == "t2"


def test_healthz_is_503_only_when_the_index_cannot_be_opened(tmp_path):
    path = tmp_path / "catalog.db"
    path.write_bytes(b"\0" * 8192)  # what a volume that filled mid-write can leave
    client = TestClient(serve.build_app(path), raise_server_exceptions=False)
    resp = client.get("/healthz")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "error" and body["ready"] is False
    assert "DatabaseError" in body["error"]


def test_healthz_is_alive_but_not_ready_without_an_index(tmp_path):
    # First-boot / missing-index: the server is up (200) but reports not-ready,
    # so a readiness probe holds traffic until the index fetch lands.
    app = serve.build_app(tmp_path / "absent.db")
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "starting"
    assert body["ready"] is False
    assert "items" not in body


def test_healthz_ready_in_live_mode(tmp_path):
    # Live mode has no local index but can serve, so the probe is ready without
    # touching S3 (no walk happens until an actual /search).
    app = serve.build_app(tmp_path / "unused.db", live=True)
    client = TestClient(app)
    body = client.get("/healthz").json()
    assert body["ready"] is True
    assert body["backend"] == "live"


def test_health_document_builder_shapes():
    ready = serve.health_document(backend="index", ready=True, items=42)
    assert ready == {
        "status": "ok",
        "backend": "index",
        "ready": True,
        "stac_version": serve.STAC_VERSION,
        "items": 42,
    }
    starting = serve.health_document(backend="index", ready=False)
    assert starting["status"] == "starting" and "items" not in starting


def test_collections_endpoint_lists_the_single_collection(client):
    body = client.get("/collections").json()
    ids = [c["id"] for c in body["collections"]]
    assert ids == [COLLECTION]
    assert client.get(f"/collections/{COLLECTION}").json()["id"] == COLLECTION
    assert client.get("/collections/does-not-exist").status_code == 404


def test_items_endpoint_returns_geojson_featurecollection(client):
    resp = client.get(f"/collections/{COLLECTION}/items")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/geo+json")
    body = resp.json()
    assert body["type"] == "FeatureCollection"
    assert len(body["features"]) == 3
    assert all(f["collection"] == COLLECTION for f in body["features"])


def test_single_item_by_id(client):
    resp = client.get(f"/collections/{COLLECTION}/items/item-1")
    assert resp.status_code == 200
    assert resp.json()["id"] == "item-1"
    assert client.get(f"/collections/{COLLECTION}/items/nope").status_code == 404


def test_get_one_uses_keyed_lookup_for_an_index(index_path):
    # A CatalogIndex source resolves the item through its keyed get(), not a scan.
    with CatalogIndex(index_path) as idx:
        item = serve.get_one(idx, "item-2")
        assert item is not None and item.id == "item-2"
        assert serve.get_one(idx, "missing") is None


def test_get_one_falls_back_to_search_for_a_listing_source(sample_item_dict):
    # A source that only lists (like the live UmbraCatalog) is filtered by id.
    class _ListingSource:
        def __init__(self, items):
            self._items = items

        def search(self, **kwargs):
            limit = kwargs.get("limit")
            out = list(self._items)
            return out[:limit] if limit is not None else out

    items = []
    for i in range(3):
        doc = copy.deepcopy(sample_item_dict)
        doc["id"] = f"item-{i}"
        items.append(UmbraItem.from_dict(doc, href=_href(i)))
    source = _ListingSource(items)
    assert serve.get_one(source, "item-2").id == "item-2"
    assert serve.get_one(source, "missing") is None


def test_search_filters_by_bbox(client):
    hit = client.get("/search?bbox=-69,10,-67,11").json()
    assert len(hit["features"]) == 3
    miss = client.get("/search?bbox=0,0,1,1").json()
    assert miss["features"] == []


def test_search_filters_by_datetime(client):
    hit = client.get("/search?datetime=2024-01-01/2024-01-31").json()
    assert len(hit["features"]) == 3
    miss = client.get("/search?datetime=2025-01-01/2025-12-31").json()
    assert miss["features"] == []


def test_search_filters_by_ids(client):
    body = client.get("/search?ids=item-0,item-2").json()
    assert {f["id"] for f in body["features"]} == {"item-0", "item-2"}


def test_search_paginates_with_next_link(client):
    page1 = client.get("/search?limit=2").json()
    assert len(page1["features"]) == 2
    next_links = [link for link in page1["links"] if link["rel"] == "next"]
    assert next_links, "expected a next link when more results remain"
    # Follow it (strip the test host prefix to a relative path).
    href = next_links[0]["href"].replace("http://testserver", "")
    page2 = client.get(href).json()
    assert len(page2["features"]) == 1
    assert not [link for link in page2["links"] if link["rel"] == "next"]


def _token_values(href: str) -> list[str]:
    return parse_qs(urlparse(href).query).get("token", [])


def test_href_with_token_replaces_every_existing_token():
    # Page 40 of the old builder carried token=1&token=2&...&token=39.
    href = "https://api.example/search?limit=10&" + "&".join(f"token={i}" for i in range(1, 40))
    out = serve._href_with_token(href, 40)
    query = parse_qs(urlparse(out).query)
    assert query["token"] == ["40"]
    assert query["limit"] == ["10"]
    assert out.count("token=") == 1


def test_search_pagination_replaces_token_across_pages(client):
    """Following next several times keeps exactly one token and the right page.

    The request already has two ``token`` parameters. The server reads the
    last one (offset 0). Each next link must replace them, not append a third,
    and still walk the three items in order. ``prev`` does the same on the
    way back.
    """
    href = "/search?limit=1&bbox=-69,10,-67,11&token=5&token=0"
    ids: list[str] = []
    next_seen = 0
    body: dict | None = None
    for _ in range(6):
        body = client.get(href).json()
        assert len(body["features"]) == 1
        ids.append(body["features"][0]["id"])
        prevs = [link for link in body["links"] if link["rel"] == "prev"]
        if len(ids) == 1:
            assert prevs == []
        else:
            assert len(prevs) == 1
            prev_query = parse_qs(urlparse(prevs[0]["href"]).query)
            assert prev_query["token"] == [str(len(ids) - 2)]
            assert prev_query["bbox"] == ["-69,10,-67,11"]
            assert prev_query["limit"] == ["1"]
        nxt = [link for link in body["links"] if link["rel"] == "next"]
        if not nxt:
            break
        next_seen += 1
        raw = nxt[0]["href"]
        query = parse_qs(urlparse(raw).query)
        assert query["token"] == [str(len(ids))]
        assert query["bbox"] == ["-69,10,-67,11"]
        assert query["limit"] == ["1"]
        assert raw.count("token=") == 1
        href = raw.replace("http://testserver", "")
    assert ids == ["item-0", "item-1", "item-2"]
    assert next_seen == 2
    assert body is not None
    # Walk prev from the last page back to the first; still one token each.
    back = [body["features"][0]["id"]]
    for _ in range(4):
        prevs = [link for link in body["links"] if link["rel"] == "prev"]
        if not prevs:
            break
        raw = prevs[0]["href"]
        assert _token_values(raw) == [str(len(ids) - len(back) - 1)]
        assert raw.count("token=") == 1
        body = client.get(raw.replace("http://testserver", "")).json()
        back.append(body["features"][0]["id"])
    assert back == ["item-2", "item-1", "item-0"]


def _assert_post_page_link(link: dict, original: dict, token: int) -> None:
    """A POST page link is POST /search with the original body and one token."""
    assert link["method"] == "POST"
    assert link.get("merge") is not True
    parts = urlparse(link["href"])
    assert parts.path == "/search"
    assert parts.query == ""
    assert "token=" not in link["href"]
    body = link["body"]
    assert [key for key in body if key == "token"] == ["token"]
    assert body["token"] == token
    assert isinstance(body["token"], int) and not isinstance(body["token"], bool)
    assert json.dumps(body).count('"token"') == 1
    assert set(body) == set(original) | {"token"}
    for key, value in original.items():
        if key == "token":
            continue
        assert body[key] == value


def test_body_with_token_replaces_and_does_not_append():
    original = {
        "limit": 2,
        "token": 0,
        "bbox": [-69, 10, -67, 11],
        "collections": ["umbra-open-data"],
    }
    page = serve._body_with_token(original, 4)
    assert page["token"] == 4
    assert page["limit"] == 2
    assert page["collections"] == ["umbra-open-data"]
    assert [key for key in page if key == "token"] == ["token"]
    assert original["token"] == 0
    again = serve._body_with_token(page, 6)
    assert again["token"] == 6
    assert [key for key in again if key == "token"] == ["token"]


def test_post_search_pagination_replaces_token(client):
    """POST page links carry the JSON body. Query-string tokens do not leak."""
    original = {"limit": 1, "token": 0, "bbox": [-69, 10, -67, 11]}
    resp = client.post(
        "/search?limit=1&bbox=-69,10,-67,11&token=4&token=0",
        json=original,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert [f["id"] for f in body["features"]] == ["item-0"]
    assert [link for link in body["links"] if link["rel"] == "prev"] == []
    nxt = next(link for link in body["links"] if link["rel"] == "next")
    _assert_post_page_link(nxt, original, 1)

    ids = ["item-0"]
    current = nxt["body"]
    href = nxt["href"].replace("http://testserver", "")
    for _ in range(5):
        page = client.post(href, json=current).json()
        ids.append(page["features"][0]["id"])
        links = [link for link in page["links"] if link["rel"] == "next"]
        if not links:
            break
        _assert_post_page_link(links[0], original, len(ids))
        current = links[0]["body"]
        href = links[0]["href"].replace("http://testserver", "")
    assert ids == ["item-0", "item-1", "item-2"]

    # A later page's prev link replaces token; the URL's token=9 is not the cursor.
    mid = client.post("/search?limit=1&token=9", json={"limit": 1, "token": 1}).json()
    assert mid["features"][0]["id"] == "item-1"
    prev = next(link for link in mid["links"] if link["rel"] == "prev")
    nxt = next(link for link in mid["links"] if link["rel"] == "next")
    _assert_post_page_link(prev, {"limit": 1, "token": 1}, 0)
    _assert_post_page_link(nxt, {"limit": 1, "token": 1}, 2)


def _paging_href(task: str, day: str, tag: str) -> str:
    return (
        "https://umbra-open-data-catalog.s3.amazonaws.com/sar-data/tasks/"
        f"{task}/{day}-00-00-00_UMBRA-{tag}/x.stac.v2.json"
    )


# Same task and acquisition date, so order is datetime then id. Href tags are
# chosen so a href tiebreaker would disagree (h1 < h2 puts id-d before id-c;
# id order and the timestamp tie put id-c first). Decoys fail exactly one filter.
_PAGING_ROWS = [
    ("id-b", "Harbor", "2024-06-01", "10:00:00", "h7", "keep"),
    ("id-a", "Harbor", "2024-06-01", "11:00:00", "h6", "keep"),
    ("id-d", "Harbor", "2024-06-01", "12:00:00", "h1", "keep"),
    ("id-c", "Harbor", "2024-06-01", "12:00:00", "h2", "keep"),
    ("id-f", "Harbor", "2024-06-01", "13:00:00", "h5", "keep"),
    ("id-e", "Harbor", "2024-06-01", "14:00:00", "h4", "keep"),
    ("id-g", "Harbor", "2024-06-01", "15:00:00", "h3", "keep"),
    ("id-x", "Harbor", "2024-06-01", "16:00:00", "hx", "extra"),
    ("id-far", "Harbor", "2024-06-01", "09:00:00", "hf", "far"),
    ("id-inland", "Inland", "2024-06-01", "10:30:00", "hi", "inland"),
    ("id-old", "Harbor", "2024-01-15", "08:00:00", "ho", "old"),
    ("id-nogeoc", "Harbor", "2024-06-01", "12:30:00", "hn", "nogeoc"),
]
_SEARCH_ORDER = ["id-b", "id-a", "id-c", "id-d", "id-f", "id-e", "id-g"]
_ITEMS_ORDER = [*_SEARCH_ORDER, "id-x"]
_PAGING_LIMIT = 2
_PAGING_BBOX = [-69, 10, -67, 11]
_PAGING_POLYGON = {
    "type": "Polygon",
    "coordinates": [[[-69, 10], [-67, 10], [-67, 11], [-69, 11], [-69, 10]]],
}


@pytest.fixture
def paging_client(tmp_path, sample_item_dict) -> TestClient:
    path = tmp_path / "paging.db"
    with CatalogIndex(path) as idx:
        for item_id, task, day, clock, tag, kind in _PAGING_ROWS:
            doc = copy.deepcopy(sample_item_dict)
            doc["id"] = item_id
            doc["properties"]["datetime"] = f"{day}T{clock}Z"
            if kind == "far":
                doc["bbox"] = [0.0, 0.0, 1.0, 1.0]
                doc["geometry"] = {
                    "type": "Polygon",
                    "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
                }
            if kind == "nogeoc":
                doc["assets"] = {"metadata": doc["assets"]["metadata"]}
            idx.add(UmbraItem.from_dict(doc, href=_paging_href(task, day, tag)))
    return TestClient(serve.build_app(path))


def _feature_ids(page: dict) -> list[str]:
    return [feature["id"] for feature in page["features"]]


def _assert_page_sizes(pages: list[dict], limit: int) -> None:
    assert len(pages) >= 3
    for page in pages[:-1]:
        assert len(page["features"]) == limit
    assert 0 < len(pages[-1]["features"]) <= limit


def _post_search_body() -> dict:
    kept = {item_id for item_id, *_rest in _PAGING_ROWS if item_id != "id-x"}
    return {
        "limit": _PAGING_LIMIT,
        "bbox": list(_PAGING_BBOX),
        "datetime": "2024-06-01/2024-06-01",
        "collections": [COLLECTION],
        "ids": [item_id for item_id, *_rest in _PAGING_ROWS if item_id in kept],
        "area": "Harbor",
        "product_types": ["GEC"],
        "fuzzy": False,
    }


def _walk_post(client: TestClient, original: dict) -> list[dict]:
    href = "/search"
    current = original
    pages: list[dict] = []
    for _ in range(12):
        resp = client.post(href, json=current)
        assert resp.status_code == 200, resp.text
        page = resp.json()
        pages.append(page)
        offset = int(current.get("token") or 0)
        prevs = [link for link in page["links"] if link["rel"] == "prev"]
        nxt = [link for link in page["links"] if link["rel"] == "next"]
        if offset == 0:
            assert prevs == []
        else:
            assert len(prevs) == 1
            _assert_post_page_link(prevs[0], original, max(0, offset - original["limit"]))
        if not nxt:
            break
        assert len(nxt) == 1
        _assert_post_page_link(nxt[0], original, offset + original["limit"])
        href = nxt[0]["href"].replace("http://testserver", "")
        current = nxt[0]["body"]
    else:
        raise AssertionError("POST /search paging did not finish")
    return pages


def _walk_post_back(client: TestClient, page: dict, original: dict) -> list[list[str]]:
    back = [_feature_ids(page)]
    for _ in range(12):
        prevs = [link for link in page["links"] if link["rel"] == "prev"]
        if not prevs:
            break
        _assert_post_page_link(prevs[0], original, prevs[0]["body"]["token"])
        href = prevs[0]["href"].replace("http://testserver", "")
        page = client.post(href, json=prevs[0]["body"]).json()
        back.append(_feature_ids(page))
    else:
        raise AssertionError("POST /search prev walk did not finish")
    return back


def test_post_search_paging_keeps_filters_over_pages(paging_client):
    """POST next/prev follow the body, one token, and cover the filtered set once."""
    original = _post_search_body()
    pages = _walk_post(paging_client, original)
    got = [item_id for page in pages for item_id in _feature_ids(page)]
    _assert_page_sizes(pages, original["limit"])
    assert got == _SEARCH_ORDER
    assert len(got) == len(set(got))
    unpaged = {key: value for key, value in original.items() if key != "token"}
    unpaged["limit"] = 100
    full = _feature_ids(paging_client.post("/search", json=unpaged).json())
    assert got == full
    back = _walk_post_back(paging_client, pages[-1], original)
    assert back == [_feature_ids(page) for page in reversed(pages)]


def _query_of(href: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(href).query, keep_blank_values=True)


def _assert_get_page_link(link: dict, original: dict[str, list[str]], token: int, path: str):
    assert link["method"] == "GET"
    assert "body" not in link
    href = link["href"]
    assert href.count("token=") == 1
    assert urlparse(href).path == path
    query = _query_of(href)
    assert query["token"] == [str(token)]
    assert set(query) == (set(original) - {"token"}) | {"token"}
    for key, values in original.items():
        if key == "token":
            continue
        assert query[key] == values


def _walk_get(client: TestClient, first_href: str) -> list[dict]:
    path = urlparse(first_href).path
    original = _query_of(first_href)
    limit = int(original["limit"][0])
    href = first_href
    pages: list[dict] = []
    for _ in range(12):
        resp = client.get(href)
        assert resp.status_code == 200, resp.text
        page = resp.json()
        pages.append(page)
        offset = int(_query_of(href).get("token", ["0"])[-1])
        prevs = [link for link in page["links"] if link["rel"] == "prev"]
        nxt = [link for link in page["links"] if link["rel"] == "next"]
        if offset == 0:
            assert prevs == []
        else:
            assert len(prevs) == 1
            _assert_get_page_link(prevs[0], original, max(0, offset - limit), path)
        if not nxt:
            break
        assert len(nxt) == 1
        _assert_get_page_link(nxt[0], original, offset + limit, path)
        href = nxt[0]["href"].replace("http://testserver", "")
    else:
        raise AssertionError("GET paging did not finish")
    return pages


def _walk_get_back(client: TestClient, page: dict, original: dict, path: str) -> list[list[str]]:
    back = [_feature_ids(page)]
    for _ in range(12):
        prevs = [link for link in page["links"] if link["rel"] == "prev"]
        if not prevs:
            break
        token = int(_query_of(prevs[0]["href"])["token"][0])
        _assert_get_page_link(prevs[0], original, token, path)
        page = client.get(prevs[0]["href"].replace("http://testserver", "")).json()
        back.append(_feature_ids(page))
    else:
        raise AssertionError("GET prev walk did not finish")
    return back


def _assert_get_pages(client: TestClient, url: str, expected: list[str]) -> None:
    first = client.get(url)
    assert first.status_code == 200, first.text
    request_url = str(first.request.url).replace("http://testserver", "")
    pages = _walk_get(client, request_url)
    got = [item_id for page in pages for item_id in _feature_ids(page)]
    _assert_page_sizes(pages, int(_query_of(request_url)["limit"][0]))
    assert got == expected
    assert len(got) == len(set(got))
    back = _walk_get_back(client, pages[-1], _query_of(request_url), urlparse(request_url).path)
    assert back == [_feature_ids(page) for page in reversed(pages)]


def test_get_search_paging_keeps_filters_over_pages(paging_client):
    """GET /search next/prev keep every query param and one token."""
    ids = ",".join(item_id for item_id, *_rest in _PAGING_ROWS if item_id != "id-x")
    common = {
        "limit": str(_PAGING_LIMIT),
        "datetime": "2024-06-01/2024-06-01",
        "collections": COLLECTION,
        "ids": ids,
        "area": "Harbor",
        "product_types": "GEC",
        "fuzzy": "false",
    }
    intersects = {
        **common,
        "intersects": json.dumps(_PAGING_POLYGON, separators=(",", ":")),
    }
    _assert_get_pages(paging_client, "/search?" + urlencode(intersects), _SEARCH_ORDER)
    bbox = {**common, "bbox": "-69,10,-67,11"}
    _assert_get_pages(paging_client, "/search?" + urlencode(bbox), _SEARCH_ORDER)


def test_get_items_paging_keeps_filters_over_pages(paging_client):
    """GET /collections/{id}/items next/prev keep the query and one token."""
    url = (
        f"/collections/{COLLECTION}/items?limit={_PAGING_LIMIT}"
        "&bbox=-69,10,-67,11&datetime=2024-06-01/2024-06-01"
        "&area=Harbor&product_types=GEC"
    )
    _assert_get_pages(paging_client, url, _ITEMS_ORDER)


def test_collections_reuses_temporal_extent(client, index_path, monkeypatch):
    calls = {"n": 0}
    real = CatalogIndex.temporal_extent

    def wrapped(self):
        calls["n"] += 1
        return real(self)

    monkeypatch.setattr(CatalogIndex, "temporal_extent", wrapped)
    first = client.get("/collections").json()["collections"][0]["extent"]["temporal"]
    second = client.get(f"/collections/{COLLECTION}").json()["extent"]["temporal"]
    assert first == second
    assert calls["n"] == 1
    st = index_path.stat()
    os.utime(index_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    client.get("/collections")
    assert calls["n"] == 2


def test_post_search_matches_get_search(client):
    resp = client.post("/search", json={"bbox": [-69, 10, -67, 11], "limit": 5})
    assert resp.status_code == 200
    assert len(resp.json()["features"]) == 3


def test_search_rejects_unknown_collection(client):
    resp = client.post("/search", json={"collections": ["sentinel-1"]})
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "sentinel-1" in detail
    assert "umbra-open-data" in detail
    assert "product_types" in detail

    gec = client.get("/search?collections=umbra-gec")
    assert gec.status_code == 400
    text = gec.json()["detail"]
    assert "umbra-gec" in text
    assert "umbra-open-data" in text
    assert "GEC is a product filter; pass product_types=GEC." in text

    # The product type used as a collection id gets the same pointer.
    bare = client.post("/search", json={"collections": ["GEC"]})
    assert bare.status_code == 400
    assert "product_types=GEC" in bare.json()["detail"]

    mixed = client.get("/search?collections=umbra-open-data,umbra-gec")
    assert mixed.status_code == 400
    assert "umbra-gec" in mixed.json()["detail"]

    ok = client.get("/search?collections=umbra-open-data&limit=1")
    assert ok.status_code == 200


def test_unknown_collection_with_area_does_not_geocode(client, monkeypatch):
    """An unknown collection is a 400 before area fallback geocodes."""

    def _boom(_query: str, **_kwargs: object):
        raise AssertionError("geocoded a request with an unknown collection")

    monkeypatch.setattr("umbra_py.geocode.geocode_place", _boom)
    resp = client.get("/search", params={"collections": "umbra-gec", "area": "Austin"})
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "umbra-gec" in detail
    assert "umbra-open-data" in detail
    assert "product_types=GEC" in detail

    path = client.get("/collections/umbra-gec")
    assert path.status_code == 404
    assert "product_types=GEC" in path.json()["detail"]
    assert "umbra-open-data" in path.json()["detail"]


def test_bad_bbox_is_a_client_error(client):
    assert client.get("/search?bbox=1,2,3").status_code == 400


def test_conformance_advertises_query_extension(client):
    conforms = client.get("/conformance").json()["conformsTo"]
    assert "https://api.stacspec.org/v1.0.0/item-search#query" in conforms


def test_search_filters_by_product_types(client):
    # The sample items carry GEC/SICD/SIDD/CPHD assets but no CSI.
    assert client.get("/search?product_types=GEC").json()["context"]["returned"] == 3
    assert client.get("/search?product_types=CSI").json()["context"]["returned"] == 0


def test_search_rejects_unknown_product_type(client):
    resp = client.get("/search?product_types=BOGUS")
    assert resp.status_code == 400
    assert "BOGUS" in resp.json()["detail"]


def test_search_filters_by_area(client, monkeypatch):
    # The fixture files every item under the "Testville" task. A hit is the
    # same document as before this fallback existed.
    hit = client.get("/search?area=Testville").json()
    assert hit["context"]["returned"] == 3
    assert "matched_by" not in hit
    assert "hint" not in hit
    assert "resolved_place" not in hit

    def _no_geocode(_query: str, **_kwargs: object):
        raise GeocodeError("No place matched 'Nowhere'.")

    monkeypatch.setattr("umbra_py.geocode.geocode_place", _no_geocode)
    miss = client.get("/search?area=Nowhere")
    assert miss.status_code == 200
    body = miss.json()
    assert body["context"]["returned"] == 0
    assert body["features"] == []
    assert body["hint"] == "no task named Nowhere; try place= or bbox="
    assert "matched_by" not in body
    # Fuzzy widens a lowercased token to the same task, and still does not geocode.
    fuzzy = client.get("/search?area=testville&fuzzy=true").json()
    assert fuzzy["context"]["returned"] == 3
    assert "matched_by" not in fuzzy


_AUSTIN_BBOX = (-69.0, 10.0, -67.0, 11.0)


def _geocode_austin(query: str, **_kwargs: object):
    return (_AUSTIN_BBOX, f"{query}, Texas, United States")


def test_search_area_miss_geocodes_the_footprint(client, monkeypatch):
    """A place name in area= searches the geocoded box and says so."""
    monkeypatch.setattr("umbra_py.geocode.geocode_place", _geocode_austin)
    resp = client.get("/search?area=Austin")
    assert resp.status_code == 200
    body = resp.json()
    assert body["matched_by"] == "geocode"
    assert body["resolved_place"] == "Austin, Texas, United States"
    assert body["resolved_bbox"] == list(_AUSTIN_BBOX)
    assert body["context"]["returned"] == 3
    assert "hint" not in body

    posted = client.post("/search", json={"area": "Austin", "limit": 10})
    assert posted.status_code == 200
    posted_body = posted.json()
    assert posted_body["matched_by"] == "geocode"
    assert posted_body["context"]["returned"] == 3


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", "/search"), ("post", "/search"), ("get", "/sites"), ("post", "/sites")],
)
@pytest.mark.parametrize(
    "message",
    [
        "Geocoding is busy on this host; retry in a few seconds.",
        "Could not reach the geocoding service: timed out",
    ],
)
def test_area_geocode_unavailable_is_an_empty_200(client, monkeypatch, method, path, message):
    """A busy or unreachable fallback is HTTP 200 with the empty result and a hint."""

    def _down(_query: str, **_kwargs: object):
        raise GeocodeError(message)

    monkeypatch.setattr("umbra_py.geocode.geocode_place", _down)
    if method == "get":
        resp = client.get(f"{path}?area=Austin")
    else:
        resp = client.post(path, json={"area": "Austin"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["hint"] == "no task named Austin; geocoding was unavailable"
    assert "matched_by" not in body
    if path == "/search":
        assert body["features"] == []
        assert body["context"]["returned"] == 0
    else:
        assert body["sites"] == []
        assert body["resolved_area"] == "Austin"


def test_search_area_with_bbox_does_not_geocode(client, monkeypatch):
    """An explicit footprint keeps area as a task filter."""

    def _boom(_query: str):
        raise AssertionError("geocoded an area that already had a bbox")

    monkeypatch.setattr("umbra_py.geocode.geocode_place", _boom)
    resp = client.get("/search?area=Nowhere&bbox=0,0,1,1")
    assert resp.status_code == 200
    body = resp.json()
    assert body["context"]["returned"] == 0
    assert "hint" not in body
    assert "matched_by" not in body


def test_area_with_intersects_does_not_geocode(client, monkeypatch):
    """A Point intersects is a footprint, so area stays a task filter."""

    def _boom(_query: str, **_kwargs: object):
        raise AssertionError("geocoded an area that already had intersects")

    monkeypatch.setattr("umbra_py.geocode.geocode_place", _boom)
    point = '{"type":"Point","coordinates":[0,0]}'
    got = client.get("/search", params={"area": "Nowhere", "intersects": point})
    assert got.status_code == 200
    assert "hint" not in got.json()
    assert "matched_by" not in got.json()
    posted = client.post(
        "/search",
        json={"area": "Nowhere", "intersects": {"type": "Point", "coordinates": [0, 0]}},
    )
    assert posted.status_code == 200
    assert "hint" not in posted.json()
    assert "matched_by" not in posted.json()
    sites = client.get("/sites", params={"area": "Nowhere", "intersects": point})
    assert sites.status_code == 200
    assert "hint" not in sites.json()
    assert "matched_by" not in sites.json()


def test_items_area_does_not_geocode(client, monkeypatch):
    """The collection items route is still a task filter only."""

    def _boom(_query: str):
        raise AssertionError("geocoded /collections items")

    monkeypatch.setattr("umbra_py.geocode.geocode_place", _boom)
    path = f"/collections/{COLLECTION}/items?area=Nowhere"
    resp = client.get(path)
    assert resp.status_code == 200
    assert resp.json()["context"]["returned"] == 0


def test_sites_area_miss_geocodes_and_a_double_miss_hints(sites_client, monkeypatch):
    monkeypatch.setattr("umbra_py.geocode.geocode_place", _geocode_austin)
    hit = sites_client.get("/sites?area=Austin")
    assert hit.status_code == 200
    body = hit.json()
    assert body["matched_by"] == "geocode"
    assert body["resolved_place"] == "Austin, Texas, United States"
    assert body["resolved_bbox"] == list(_AUSTIN_BBOX)
    assert body["resolved_area"] is None
    assert [site["task"] for site in body["sites"]] == ["Alpha", "Beta"]

    posted = sites_client.post("/sites", json={"area": "Austin"})
    assert posted.status_code == 200
    assert posted.json()["matched_by"] == "geocode"

    def _miss(_query: str, **_kwargs: object):
        raise GeocodeError("No place matched 'NotAPlace'.")

    monkeypatch.setattr("umbra_py.geocode.geocode_place", _miss)
    missed = sites_client.get("/sites?area=NotAPlace")
    assert missed.status_code == 200
    missed_body = missed.json()
    assert missed_body["sites"] == []
    assert missed_body["hint"] == "no task named NotAPlace; try place= or bbox="
    assert missed_body["resolved_area"] == "NotAPlace"
    assert "matched_by" not in missed_body


def test_public_area_geocode_is_cached(index_path, tmp_path, monkeypatch):
    """The public host remembers a place and does not call Nominatim twice."""
    pytest.importorskip("mcp")
    calls: list[str] = []

    def _once(query: str, **_kwargs: object):
        calls.append(query)
        return (_AUSTIN_BBOX, "Austin, Texas, United States")

    monkeypatch.setattr("umbra_py.geocode.geocode_place", _once)
    from umbra_py.geocode import _public_geocode

    _public_geocode.clear()
    app = serve.build_app(index_path, public=True, rate_limit=0, cache_dir=tmp_path / "art")
    try:
        with TestClient(app) as public:
            first = public.get("/search?area=Austin")
            second = public.get("/search?area=Austin")
    finally:
        from umbra_py import mcp_server as ms

        ms.configure(cog_streaming=None)
        _public_geocode.clear()
    assert first.status_code == 200
    assert first.json()["matched_by"] == "geocode"
    assert second.json()["matched_by"] == "geocode"
    assert calls == ["Austin"]


def test_local_area_geocode_is_reused_by_the_next_link(client, monkeypatch):
    """Following next does not call Nominatim again, and the link still says area=."""
    calls: list[str] = []

    def _once(query: str, **_kwargs: object):
        calls.append(query)
        return (_AUSTIN_BBOX, "Austin, Texas, United States")

    monkeypatch.setattr("umbra_py.geocode.geocode_place", _once)
    page1 = client.get("/search?area=Austin&limit=1")
    assert page1.status_code == 200
    body = page1.json()
    assert body["matched_by"] == "geocode"
    nxt = next(link for link in body["links"] if link["rel"] == "next")
    assert "area=Austin" in nxt["href"]
    assert "bbox=" not in nxt["href"]
    href = nxt["href"].replace("http://testserver", "")
    page2 = client.get(href)
    assert page2.status_code == 200
    assert page2.json()["matched_by"] == "geocode"
    assert page2.json()["resolved_bbox"] == list(_AUSTIN_BBOX)
    assert calls == ["Austin"]

    posted = client.post("/search", json={"area": "Austin", "limit": 1})
    post_body = posted.json()
    post_next = next(link for link in post_body["links"] if link["rel"] == "next")
    assert post_next["body"]["area"] == "Austin"
    assert "bbox" not in post_next["body"]
    assert post_next["href"].rstrip("/").endswith("/search")
    again = client.post(post_next["href"].replace("http://testserver", ""), json=post_next["body"])
    assert again.status_code == 200
    assert again.json()["matched_by"] == "geocode"
    assert calls == ["Austin"]


def test_local_area_geocode_remembers_a_miss(client, monkeypatch):
    calls: list[str] = []

    def _miss(query: str, **_kwargs: object):
        calls.append(query)
        raise GeocodeError(f"No place matched {query!r}.")

    monkeypatch.setattr("umbra_py.geocode.geocode_place", _miss)
    first = client.get("/search?area=Nowhere")
    second = client.get("/search?area=Nowhere")
    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["hint"] == "no task named Nowhere; try place= or bbox="
    assert second.json()["hint"] == first.json()["hint"]
    assert calls == ["Nowhere"]


def test_public_area_gate_busy_is_an_empty_200(index_path, tmp_path, monkeypatch):
    """The shared gate's waiter cap and lock timeout stay HTTP 200 on the fallback."""
    pytest.importorskip("mcp")
    from umbra_py.geocode import _GEOCODE_MAX_WAIT_S, _public_geocode

    def _boom(_query: str):
        raise AssertionError("called Nominatim while the gate was busy")

    monkeypatch.setattr("umbra_py.geocode.geocode_place", _boom)
    _public_geocode.clear()
    network = _public_geocode._network
    app = serve.build_app(index_path, public=True, rate_limit=0, cache_dir=tmp_path / "art")
    try:
        _public_geocode._waiters = 5
        with TestClient(app) as public:
            capped = public.get("/search?area=Austin")
            assert capped.status_code == 200
            assert capped.json()["features"] == []
            assert capped.json()["hint"] == "no task named Austin; geocoding was unavailable"
            _public_geocode.clear()

            class _TimedOut:
                def acquire(self, timeout: float = -1) -> bool:
                    assert 0 < timeout <= _GEOCODE_MAX_WAIT_S
                    return False

                def release(self) -> None:
                    raise AssertionError("the lock was not acquired")

            _public_geocode._network = _TimedOut()  # type: ignore[assignment]
            locked = public.get("/search?area=Austin")
            assert locked.status_code == 200
            assert locked.json()["hint"] == "no task named Austin; geocoding was unavailable"
            posted = public.post("/search", json={"area": "Lyon"})
            assert posted.status_code == 200
            assert posted.json()["hint"] == "no task named Lyon; geocoding was unavailable"
    finally:
        _public_geocode._network = network
        _public_geocode.clear()
        from umbra_py import mcp_server as ms

        ms.configure(cog_streaming=None)


def test_search_slow_area_geocode_is_an_empty_200(index_path, tmp_path, monkeypatch):
    """A Nominatim call that would outlast /search's deadline is a hint, not a 503."""
    pytest.importorskip("mcp")
    from umbra_py.geocode import _public_geocode

    monkeypatch.setenv("UMBRA_REQUEST_TIMEOUT_S", "2")
    seen: list[float] = []

    def _slow(query: str, **kwargs: object):
        raw = kwargs.get("timeout", 10.0)
        timeout = raw if isinstance(raw, (int, float)) else 10.0
        seen.append(float(timeout))
        time.sleep(timeout)
        raise GeocodeError("Could not reach the geocoding service: timed out")

    monkeypatch.setattr("umbra_py.geocode.geocode_place", _slow)
    _public_geocode.clear()
    app = serve.build_app(index_path, public=True, rate_limit=0, cache_dir=tmp_path / "art")
    try:
        with TestClient(app) as public:
            # The uncapped gate would sleep this gap, then spend its 10s HTTP timeout.
            _public_geocode._next_at = time.monotonic() + 0.2
            got = public.get("/search?area=Austin")
            posted = public.post("/search", json={"area": "Lyon"})
    finally:
        _public_geocode.clear()
        from umbra_py import mcp_server as ms

        ms.configure(cog_streaming=None)
    assert got.status_code == 200
    assert got.json()["features"] == []
    assert got.json()["hint"] == "no task named Austin; geocoding was unavailable"
    assert "deadline" not in got.json().get("message", "")
    assert posted.status_code == 200
    assert posted.json()["hint"] == "no task named Lyon; geocoding was unavailable"
    assert seen
    assert all(timeout < 1.0 for timeout in seen)


def test_items_endpoint_filters_by_product_types(client):
    path = f"/collections/{COLLECTION}/items?product_types=GEC"
    assert client.get(path).json()["context"]["returned"] == 3
    path = f"/collections/{COLLECTION}/items?product_types=CSI"
    assert client.get(path).json()["context"]["returned"] == 0


def test_search_query_params_survive_pagination(client):
    page1 = client.get("/search?product_types=GEC&limit=2").json()
    next_link = next(link for link in page1["links"] if link["rel"] == "next")
    assert "product_types=GEC" in next_link["href"]
    href = next_link["href"].replace("http://testserver", "")
    page2 = client.get(href).json()
    assert page2["context"]["returned"] == 1


def test_post_search_query_extension(client):
    # Operator form, bare-list form and top-level fields all reach the index.
    assert (
        client.post("/search", json={"query": {"product_types": {"in": ["GEC"]}}}).json()[
            "context"
        ]["returned"]
        == 3
    )
    assert (
        client.post("/search", json={"query": {"product_types": ["CSI"]}}).json()["context"][
            "returned"
        ]
        == 0
    )
    assert (
        client.post("/search", json={"query": {"area": {"like": "Testville"}}}).json()["context"][
            "returned"
        ]
        == 3
    )
    assert (
        client.post("/search", json={"product_types": ["GEC"], "area": "Testville"}).json()[
            "context"
        ]["returned"]
        == 3
    )


def test_post_search_rejects_bad_query(client):
    assert client.post("/search", json={"query": {"nope": "x"}}).status_code == 400
    assert client.post("/search", json={"query": {"area": {"gt": "x"}}}).status_code == 400
    assert client.post("/search", json={"product_types": ["BOGUS"]}).status_code == 400


# --------------------------------------------------------------------------
# SAR acquisition-property filters over the API (pol / incidence / resolution)
# --------------------------------------------------------------------------


@pytest.fixture
def sar_client(tmp_path, sample_item_dict) -> TestClient:
    """A client over three items varied by polarization / incidence / resolution.

    item-0: VV,       20 deg, 0.3 m
    item-1: VH,       35 deg, 0.5 m
    item-2: HH, HV,   50 deg, 1.5 m
    """
    specs = [
        (["VV"], 20.0, 0.3),
        (["VH"], 35.0, 0.5),
        (["HH", "HV"], 50.0, 1.5),
    ]
    path = tmp_path / "sar.db"
    with CatalogIndex(path) as idx:
        for i, (pols, inc, res) in enumerate(specs):
            doc = copy.deepcopy(sample_item_dict)
            doc["id"] = f"item-{i}"
            doc["properties"]["sar:polarizations"] = pols
            doc["properties"]["view:incidence_angle"] = inc
            doc["properties"]["sar:resolution_range"] = res
            doc["properties"]["sar:resolution_azimuth"] = res
            idx.add(UmbraItem.from_dict(doc, href=_href(i)))
    return TestClient(serve.build_app(path))


def _returned_ids(body: dict) -> list[str]:
    return [f["id"] for f in body["features"]]


def test_search_filters_by_polarization(sar_client):
    assert _returned_ids(sar_client.get("/search?polarizations=VV").json()) == ["item-0"]
    assert _returned_ids(sar_client.get("/search?polarizations=VH").json()) == ["item-1"]
    # An item is kept if it exposes at least one requested polarization.
    assert _returned_ids(sar_client.get("/search?polarizations=HV").json()) == ["item-2"]
    assert sar_client.get("/search?polarizations=VV,VH").json()["context"]["returned"] == 2


def test_search_filters_by_incidence_range(sar_client):
    assert sar_client.get("/search?min_incidence=30").json()["context"]["returned"] == 2
    assert sar_client.get("/search?max_incidence=40").json()["context"]["returned"] == 2
    body = sar_client.get("/search?min_incidence=30&max_incidence=40").json()
    assert _returned_ids(body) == ["item-1"]


def test_search_filters_by_max_resolution(sar_client):
    # max_resolution keeps items at least this fine (range AND azimuth <= value).
    assert sar_client.get("/search?max_resolution=0.5").json()["context"]["returned"] == 2
    assert _returned_ids(sar_client.get("/search?max_resolution=0.3").json()) == ["item-0"]


def test_items_endpoint_filters_by_sar_properties(sar_client):
    path = f"/collections/{COLLECTION}/items?polarizations=VV"
    assert _returned_ids(sar_client.get(path).json()) == ["item-0"]
    path = f"/collections/{COLLECTION}/items?min_incidence=45"
    assert _returned_ids(sar_client.get(path).json()) == ["item-2"]


def test_sar_filters_survive_pagination(sar_client):
    page1 = sar_client.get("/search?min_incidence=30&limit=1").json()
    next_link = next(link for link in page1["links"] if link["rel"] == "next")
    assert "min_incidence=30" in next_link["href"]
    href = next_link["href"].replace("http://testserver", "")
    page2 = sar_client.get(href).json()
    assert _returned_ids(page2) == ["item-2"]


def test_post_search_query_extension_sar_properties(sar_client):
    # The proper STAC Query object form, using the namespaced property names.
    body = {
        "query": {
            "sar:polarizations": {"in": ["VV", "VH"]},
            "view:incidence_angle": {"lte": 30},
        }
    }
    assert _returned_ids(sar_client.post("/search", json=body).json()) == ["item-0"]
    # A gte/lte incidence range in one object.
    body = {"query": {"view:incidence_angle": {"gte": 30, "lte": 40}}}
    assert _returned_ids(sar_client.post("/search", json=body).json()) == ["item-1"]
    # Resolution lte.
    body = {"query": {"sar:resolution": {"lte": 0.3}}}
    assert _returned_ids(sar_client.post("/search", json=body).json()) == ["item-0"]


def test_post_search_top_level_sar_fields_override_query(sar_client):
    # A top-level field overrides the same field inside `query`.
    body = {
        "polarizations": ["HH"],
        "query": {"sar:polarizations": {"in": ["VV"]}},
    }
    assert _returned_ids(sar_client.post("/search", json=body).json()) == ["item-2"]
    # Top-level numeric fields also reach the index.
    body = {"min_incidence": 45}
    assert _returned_ids(sar_client.post("/search", json=body).json()) == ["item-2"]


def test_post_search_rejects_bad_sar_query(sar_client):
    assert (
        sar_client.post("/search", json={"query": {"view:incidence_angle": 30}}).status_code == 400
    )
    assert (
        sar_client.post("/search", json={"query": {"sar:resolution": {"gte": 1}}}).status_code
        == 400
    )
    assert sar_client.post("/search", json={"min_incidence": "wide"}).status_code == 400


def test_openapi_document_is_served(client):
    assert client.get("/openapi.json").status_code == 200


def test_missing_index_reports_service_unavailable(tmp_path):
    app = serve.build_app(tmp_path / "absent.db")
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/search")
    assert resp.status_code == 503
    assert "umbra index" in resp.json()["detail"]


def test_run_search_offset_paging_is_stable(index_path):
    with CatalogIndex(index_path) as source:
        first, has_next = serve.run_search(source, limit=2, offset=0)
        assert has_next is True
        assert [i.id for i in first] == ["item-0", "item-1"]
    with CatalogIndex(index_path) as source:
        second, has_next = serve.run_search(source, limit=2, offset=2)
        assert has_next is False
        assert [i.id for i in second] == ["item-2"]


# --------------------------------------------------------------------------
# GET /sites (discovery: rank the archive's most repeat-imaged sites)
# --------------------------------------------------------------------------


def _site_href(task: str, day: str, idx: int) -> str:
    # The index derives a pass's date for the datetime filter from the href path,
    # so keep it in step with the STAC ``datetime`` this fixture also sets.
    return (
        "https://umbra-open-data-catalog.s3.amazonaws.com/sar-data/tasks/"
        f"{task}/{day}-00-00-00_UMBRA-{idx:02d}/x{idx}.stac.v2.json"
    )


@pytest.fixture
def sites_index(tmp_path, sample_item_dict) -> Path:
    """A temp index with two sites: Alpha (3 passes) then Beta (2 passes)."""
    path = tmp_path / "sites.db"
    passes = [
        ("Alpha", "2024-01-01"),
        ("Alpha", "2024-01-11"),
        ("Alpha", "2024-01-21"),
        ("Beta", "2024-02-01"),
        ("Beta", "2024-02-05"),
    ]
    with CatalogIndex(path) as idx:
        for i, (task, day) in enumerate(passes):
            doc = copy.deepcopy(sample_item_dict)
            doc["id"] = f"{task.lower()}-{i}"
            doc["properties"]["datetime"] = f"{day}T00:00:00Z"
            idx.add(UmbraItem.from_dict(doc, href=_site_href(task, day, i)))
    return path


@pytest.fixture
def sites_client(sites_index) -> TestClient:
    return TestClient(serve.build_app(sites_index))


def test_sites_ranks_repeat_imaged_sites_best_first(sites_client):
    body = sites_client.get("/sites").json()
    assert body["count"] == 2
    tasks = [(s["task"], s["passes"]) for s in body["sites"]]
    # Best-covered first: Alpha (3 passes) then Beta (2).
    assert tasks == [("Alpha", 3), ("Beta", 2)]
    # The pass hrefs come back oldest-first, ready to pipe onward.
    alpha = body["sites"][0]
    assert alpha["hrefs"] == [
        _site_href("Alpha", day, i)
        for i, day in enumerate(("2024-01-01", "2024-01-11", "2024-01-21"))
    ]
    assert alpha["first"] == "2024-01-01" and alpha["last"] == "2024-01-21"
    assert alpha["span_days"] == 20
    assert body["attribution"].startswith("Contains Umbra open data")


def test_sites_respects_top_and_min_passes(sites_client):
    top1 = sites_client.get("/sites?top=1").json()
    assert [s["task"] for s in top1["sites"]] == ["Alpha"]
    # Only Alpha has three dated passes.
    deep = sites_client.get("/sites?min_passes=3").json()
    assert [s["task"] for s in deep["sites"]] == ["Alpha"]


def test_sites_filters_by_area(sites_client):
    body = sites_client.get("/sites?area=Beta").json()
    assert [s["task"] for s in body["sites"]] == ["Beta"]
    assert body["resolved_area"] == "Beta"
    assert "matched_by" not in body
    assert "hint" not in body


def test_sites_filters_by_datetime(sites_client):
    # February bounds the pool to Beta's passes.
    body = sites_client.get("/sites?datetime=2024-02-01/2024-02-28").json()
    assert [s["task"] for s in body["sites"]] == ["Beta"]


def test_sites_echoes_the_ranking_and_selection_inputs(sites_client):
    # The answer records how it was ranked and filtered, so a client reads the
    # selection from the response rather than from its own request. The default
    # answer echoes the defaults; a relative date echoes verbatim (the raw
    # expression, not the day it resolved to).
    default = sites_client.get("/sites").json()["query"]
    assert default["rank_by"] == "passes"
    assert default["top"] == 20
    assert default["min_passes"] == 2
    assert default["active_since"] is None
    assert default["max_revisit_days"] is None

    body = sites_client.get(
        "/sites?rank_by=recency&top=5&min_passes=3&active_since=6+months+ago&max_revisit=45"
    ).json()
    query = body["query"]
    assert query["rank_by"] == "recency"
    assert query["top"] == 5
    assert query["min_passes"] == 3
    assert query["active_since"] == "6 months ago"
    assert query["max_revisit_days"] == 45.0
    # Every selection key is present, unset filters as null -- a stable shape.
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


def test_sites_active_since_keeps_only_recently_imaged_sites(sites_client):
    # Alpha's newest pass is 2024-01-21, Beta's is 2024-02-05; a cutoff between
    # them drops the stale site and keeps the live one -- discovery for "still
    # being imaged", the whole-site recency filter datetime cannot express.
    body = sites_client.get("/sites?active_since=2024-02-01").json()
    assert [s["task"] for s in body["sites"]] == ["Beta"]
    # Boundary is inclusive (on or after), so Alpha's own newest date keeps it.
    both = sites_client.get("/sites?active_since=2024-01-21").json()
    assert [s["task"] for s in both["sites"]] == ["Alpha", "Beta"]


def test_sites_active_since_keeps_each_survivors_full_history(sites_client):
    # Unlike datetime (which truncates every series to the window), active_since
    # selects whole sites and keeps all their passes: Alpha survives a mid-series
    # cutoff at its full depth of 3, including the pass before the cutoff.
    body = sites_client.get("/sites?active_since=2024-01-11").json()
    alpha = {s["task"]: s for s in body["sites"]}["Alpha"]
    assert alpha["passes"] == 3
    assert alpha["first"] == "2024-01-01"  # the pre-cutoff pass is retained
    # The datetime window, by contrast, drops Alpha's first pass from the series.
    windowed = sites_client.get("/sites?datetime=2024-01-11/2024-12-31").json()
    assert {s["task"]: s["passes"] for s in windowed["sites"]}["Alpha"] == 2


def test_sites_active_since_bad_date_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.get("/sites?active_since=not-a-date").status_code == 400


def test_sites_active_before_keeps_only_dormant_sites(sites_client):
    # The complement of active_since: a cutoff between the two sites' newest passes
    # keeps the stale one (Alpha, newest 2024-01-21) and drops the live one (Beta,
    # newest 2024-02-05) -- the whole-site "stopped imaging" filter.
    body = sites_client.get("/sites?active_before=2024-01-25").json()
    assert [s["task"] for s in body["sites"]] == ["Alpha"]
    # A bare month snaps to its last day (is_end), so 2024-01 keeps Alpha too.
    month = sites_client.get("/sites?active_before=2024-01").json()
    assert [s["task"] for s in month["sites"]] == ["Alpha"]


def test_sites_active_window_bounds_the_newest_pass(sites_client):
    # active_since and active_before together bound the site's latest pass to a
    # window: [2024-01-25, 2024-02-28] excludes Alpha (too old) and keeps Beta.
    body = sites_client.get("/sites?active_since=2024-01-25&active_before=2024-02-28").json()
    assert [s["task"] for s in body["sites"]] == ["Beta"]


def test_sites_active_before_bad_date_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.get("/sites?active_before=not-a-date").status_code == 400


def test_sites_first_since_keeps_only_newly_appeared_sites(sites_client):
    # Alpha's earliest pass is 2024-01-01, Beta's is 2024-02-01; an onset cutoff
    # between them keeps the newly-appeared Beta and drops the long-established
    # Alpha -- the earliest-pass twin of active_since (which gates the newest).
    body = sites_client.get("/sites?first_since=2024-01-15").json()
    assert [s["task"] for s in body["sites"]] == ["Beta"]
    # Boundary is inclusive (on or after), so Beta's own earliest date keeps it.
    boundary = sites_client.get("/sites?first_since=2024-02-01").json()
    assert [s["task"] for s in boundary["sites"]] == ["Beta"]


def test_sites_first_before_keeps_only_established_sites(sites_client):
    # The complement of first_since: a cutoff between the two sites' earliest passes
    # keeps the long-established Alpha (first 2024-01-01) and drops Beta.
    body = sites_client.get("/sites?first_before=2024-01-15").json()
    assert [s["task"] for s in body["sites"]] == ["Alpha"]
    # A bare month snaps to its last day (is_end), so 2024-01 keeps Alpha (first 01-01)
    # and still drops Beta (first 02-01).
    month = sites_client.get("/sites?first_before=2024-01").json()
    assert [s["task"] for s in month["sites"]] == ["Alpha"]


def test_sites_first_window_bounds_the_onset(sites_client):
    # first_since and first_before together bound the site's earliest pass to a
    # window: [2024-01-15, 2024-02-15] excludes Alpha (onset too early) and keeps Beta.
    body = sites_client.get("/sites?first_since=2024-01-15&first_before=2024-02-15").json()
    assert [s["task"] for s in body["sites"]] == ["Beta"]


def test_sites_first_since_bad_date_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.get("/sites?first_since=not-a-date").status_code == 400
    assert client.get("/sites?first_before=not-a-date").status_code == 400


def test_sites_max_revisit_keeps_only_reliably_imaged_sites(sites_client):
    # Alpha's passes are 10 days apart (worst gap 10); Beta's are 4 days apart. A
    # 5-day cadence bound keeps the reliably-imaged Beta and drops Alpha.
    tight = sites_client.get("/sites?max_revisit=5").json()
    assert [s["task"] for s in tight["sites"]] == ["Beta"]
    # A bound wide enough for Alpha's 10-day gap keeps both.
    both = sites_client.get("/sites?max_revisit=10").json()
    assert [s["task"] for s in both["sites"]] == ["Alpha", "Beta"]


def test_sites_non_positive_max_revisit_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    # gt=0 on the query rejects a non-positive cadence bound (FastAPI validation).
    assert client.get("/sites?max_revisit=0").status_code == 422


def test_sites_median_revisit_keeps_only_usually_imaged_sites(sites_client):
    # Alpha's median gap is 10 days; Beta's is 4. A 5-day typical-cadence bound keeps
    # the regularly-imaged Beta and drops Alpha -- the typical-cadence twin of
    # max_revisit, wired the same way through GET /sites.
    tight = sites_client.get("/sites?median_revisit=5").json()
    assert [s["task"] for s in tight["sites"]] == ["Beta"]
    both = sites_client.get("/sites?median_revisit=10").json()
    assert [s["task"] for s in both["sites"]] == ["Alpha", "Beta"]


def test_sites_non_positive_median_revisit_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    # gt=0 on the query rejects a non-positive typical-cadence bound.
    assert client.get("/sites?median_revisit=0").status_code == 422


def test_sites_min_span_keeps_only_long_baseline_sites(sites_client):
    # Alpha spans 20 days (Jan 1 -> Jan 21); Beta spans 4 (Feb 1 -> Feb 5). A 10-day
    # baseline bound keeps the long-baseline Alpha and drops the short-window Beta --
    # the opposite selection from max_revisit, which drops Alpha's looser cadence.
    long_baseline = sites_client.get("/sites?min_span=10").json()
    assert [s["task"] for s in long_baseline["sites"]] == ["Alpha"]
    # A bound Beta's 4-day span clears (boundary-inclusive) keeps both.
    both = sites_client.get("/sites?min_span=4").json()
    assert [s["task"] for s in both["sites"]] == ["Alpha", "Beta"]


def test_sites_non_positive_min_span_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    # gt=0 on the query rejects a non-positive baseline bound (FastAPI validation).
    assert client.get("/sites?min_span=0").status_code == 422


def test_sites_max_span_keeps_only_short_baseline_sites(sites_client):
    # The upper twin of min_span: Alpha spans 20 days, Beta spans 4. A 10-day ceiling
    # keeps the short-window Beta and drops the long-baseline Alpha -- the complement
    # of the min_span selection above.
    short_baseline = sites_client.get("/sites?max_span=10").json()
    assert [s["task"] for s in short_baseline["sites"]] == ["Beta"]
    # A ceiling Alpha's 20-day span clears (boundary-inclusive) keeps both.
    both = sites_client.get("/sites?max_span=20").json()
    assert [s["task"] for s in both["sites"]] == ["Alpha", "Beta"]


def test_sites_span_window_bounds_the_baseline(sites_client):
    # min_span and max_span together bound each site's span to a window: [10, 25]
    # keeps only Alpha (span 20); Beta (span 4) is below the floor.
    body = sites_client.get("/sites?min_span=10&max_span=25").json()
    assert [s["task"] for s in body["sites"]] == ["Alpha"]


def test_sites_non_positive_max_span_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    # gt=0 on the query rejects a non-positive span ceiling (FastAPI validation).
    assert client.get("/sites?max_span=0").status_code == 422


def test_sites_filters_by_bbox(sites_client):
    # A bbox far from the sample footprint leaves an empty pool.
    empty = sites_client.get("/sites?bbox=0,0,1,1").json()
    assert empty["count"] == 0
    assert empty["resolved_bbox"] == [0.0, 0.0, 1.0, 1.0]


def test_sites_rejects_bbox_and_intersects_together(sites_client):
    resp = sites_client.get('/sites?bbox=0,0,1,1&intersects={"type":"Point","coordinates":[0,0]}')
    assert resp.status_code == 400


def test_sites_bad_bbox_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.get("/sites?bbox=oops").status_code == 400


def test_sites_missing_index_reports_service_unavailable(tmp_path):
    client = TestClient(serve.build_app(tmp_path / "absent.db"), raise_server_exceptions=False)
    assert client.get("/sites").status_code == 503


def test_sites_records_validate_against_the_published_contract(sites_client):
    jsonschema = pytest.importorskip("jsonschema")
    from umbra_py.schemas import load_schema

    validator = jsonschema.Draft202012Validator(load_schema("site-coverage.schema.json"))
    for site in sites_client.get("/sites").json()["sites"]:
        validator.validate(site)


def test_sites_link_is_on_the_landing_page(client):
    rels = {link["rel"] for link in client.get("/").json()["links"]}
    assert "sites" in rels


def test_run_sites_ranks_the_pool_directly(sites_index):
    with CatalogIndex(sites_index) as source:
        ranked = serve.run_sites(source, min_passes=2)
    assert [(s.task, s.passes) for s in ranked] == [("Alpha", 3), ("Beta", 2)]


def test_run_sites_over_an_index_ranks_the_whole_archive_not_a_capped_pool(sites_index):
    # The index measures a site's depth with a GROUP BY task over its whole
    # contents, so `limit` cannot shrink it: Alpha still reads as its full 3
    # passes even though a re-listed pool of one row could never qualify a
    # 2-pass site. This is the whole-archive drop-in -- a deep
    # site no longer under-counts because its passes fell outside the first
    # `limit` rows.
    with CatalogIndex(sites_index) as source:
        ranked = serve.run_sites(source, limit=1, min_passes=2)
    assert [(s.task, s.passes) for s in ranked] == [("Alpha", 3), ("Beta", 2)]


def test_sites_route_ranks_whole_archive_under_a_tiny_limit(sites_client):
    # The HTTP surface inherits the whole-archive ranking: `limit=1` on an index
    # instance still returns both sites at their full depth.
    body = sites_client.get("/sites?limit=1").json()
    assert [(s["task"], s["passes"]) for s in body["sites"]] == [("Alpha", 3), ("Beta", 2)]


@pytest.fixture
def ranked_sites_client(tmp_path, sample_item_dict) -> TestClient:
    """An index with a broad-but-mixed site (5 passes, 2 differenceable) and a
    deep single-polarization one (3 passes, all 3 differenceable), so the two
    rankings disagree."""
    path = tmp_path / "ranked.db"
    passes = [
        ("Broad", "2024-01-01", ["VV"]),
        ("Broad", "2024-01-02", ["VV"]),
        ("Broad", "2024-01-03", ["HH"]),
        ("Broad", "2024-01-04", ["HH"]),
        ("Broad", "2024-01-05", ["VH"]),
        ("Deep", "2024-02-01", ["VV"]),
        ("Deep", "2024-02-02", ["VV"]),
        ("Deep", "2024-02-03", ["VV"]),
    ]
    with CatalogIndex(path) as idx:
        for i, (task, day, pols) in enumerate(passes):
            doc = copy.deepcopy(sample_item_dict)
            doc["id"] = f"{task.lower()}-{i}"
            doc["properties"]["datetime"] = f"{day}T00:00:00Z"
            doc["properties"]["sar:polarizations"] = pols
            idx.add(UmbraItem.from_dict(doc, href=_site_href(task, day, i)))
    return TestClient(serve.build_app(path))


def test_sites_route_rank_by_comparable_reorders(ranked_sites_client):
    by_passes = ranked_sites_client.get("/sites").json()["sites"]
    assert [(s["task"], s["comparable_passes"]) for s in by_passes] == [("Broad", 2), ("Deep", 3)]
    by_comparable = ranked_sites_client.get("/sites?rank_by=comparable").json()["sites"]
    assert [(s["task"], s["comparable_passes"]) for s in by_comparable] == [
        ("Deep", 3),
        ("Broad", 2),
    ]


def test_post_sites_rank_by_comparable_reorders(ranked_sites_client):
    body = ranked_sites_client.post("/sites", json={"rank_by": "comparable"}).json()
    assert [s["task"] for s in body["sites"]] == ["Deep", "Broad"]


def test_sites_rejects_unknown_rank_by(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.get("/sites?rank_by=bogus").status_code == 400
    assert client.post("/sites", json={"rank_by": "bogus"}).status_code == 400


def test_sites_route_rank_by_recency_orders_by_newest_pass(sites_client):
    # Alpha's newest pass is 2024-01-21, Beta's is 2024-02-05, so recency ranking
    # puts Beta first even though Alpha has more passes (the default depth order).
    assert [s["task"] for s in sites_client.get("/sites").json()["sites"]] == ["Alpha", "Beta"]
    by_recency = sites_client.get("/sites?rank_by=recency").json()["sites"]
    assert [s["task"] for s in by_recency] == ["Beta", "Alpha"]
    # POST honours the same ranking through the request body.
    by_recency_post = sites_client.post("/sites", json={"rank_by": "recency"}).json()["sites"]
    assert [s["task"] for s in by_recency_post] == ["Beta", "Alpha"]


def test_sites_route_rank_by_cadence_orders_by_typical_revisit(sites_client):
    # Alpha's passes are 10 days apart (median gap 10), Beta's 4 days apart (median 4),
    # so cadence ranking puts the more-frequently-imaged Beta first even though Alpha
    # has more passes (the default depth order). It reads the median gap, the same
    # figure --median-revisit filters on.
    assert [s["task"] for s in sites_client.get("/sites").json()["sites"]] == ["Alpha", "Beta"]
    by_cadence = sites_client.get("/sites?rank_by=cadence").json()["sites"]
    assert [s["task"] for s in by_cadence] == ["Beta", "Alpha"]
    # POST honours the same ranking through the request body.
    by_cadence_post = sites_client.post("/sites", json={"rank_by": "cadence"}).json()["sites"]
    assert [s["task"] for s in by_cadence_post] == ["Beta", "Alpha"]


# --------------------------------------------------------------------------
# POST /sites (the GeoJSON-body twin of GET /sites)
# --------------------------------------------------------------------------


def test_post_sites_matches_get_sites(sites_client):
    # The POST twin ranks the same way and returns the same records as GET.
    get_body = sites_client.get("/sites").json()
    post_body = sites_client.post("/sites", json={}).json()
    assert post_body["count"] == get_body["count"]
    assert [(s["task"], s["passes"]) for s in post_body["sites"]] == [("Alpha", 3), ("Beta", 2)]
    assert post_body["attribution"].startswith("Contains Umbra open data")


def test_post_sites_echoes_the_ranking_and_selection_inputs(sites_client):
    # The POST twin echoes the same query shape as GET, from body fields, with the
    # defaults filled in (so the echo says what actually ranked, not what the body
    # happened to omit).
    default = sites_client.post("/sites", json={}).json()["query"]
    assert default["rank_by"] == "passes"
    assert default["top"] == 20
    assert default["min_passes"] == 2

    query = sites_client.post(
        "/sites",
        json={
            "rank_by": "span",
            "top": 3,
            "min_passes": 3,
            "first_since": "2024",
            "min_span": 10,
        },
    ).json()["query"]
    assert query["rank_by"] == "span"
    assert query["top"] == 3
    assert query["min_passes"] == 3
    # A bare year is echoed as the caller wrote it, not its resolved bound.
    assert query["first_since"] == "2024"
    assert query["min_span_days"] == 10.0
    assert query["active_before"] is None


def test_post_sites_respects_top_and_min_passes(sites_client):
    top1 = sites_client.post("/sites", json={"top": 1}).json()
    assert [s["task"] for s in top1["sites"]] == ["Alpha"]
    deep = sites_client.post("/sites", json={"min_passes": 3}).json()
    assert [s["task"] for s in deep["sites"]] == ["Alpha"]


def test_post_sites_filters_by_active_since(sites_client):
    # The POST twin honours the recency filter exactly as GET does.
    body = sites_client.post("/sites", json={"active_since": "2024-02-01"}).json()
    assert [s["task"] for s in body["sites"]] == ["Beta"]


def test_post_sites_active_since_bad_date_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.post("/sites", json={"active_since": "nope"}).status_code == 400


def test_post_sites_filters_by_active_before_and_window(sites_client):
    # The POST twin honours the upper recency bound and the window exactly as GET.
    dormant = sites_client.post("/sites", json={"active_before": "2024-01-25"}).json()
    assert [s["task"] for s in dormant["sites"]] == ["Alpha"]
    window = sites_client.post(
        "/sites", json={"active_since": "2024-01-25", "active_before": "2024-02-28"}
    ).json()
    assert [s["task"] for s in window["sites"]] == ["Beta"]


def test_post_sites_active_before_bad_date_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.post("/sites", json={"active_before": "nope"}).status_code == 400


def test_post_sites_filters_by_first_since_before_and_window(sites_client):
    # The POST twin honours the onset bounds and the window exactly as GET. Alpha's
    # earliest pass is 2024-01-01, Beta's is 2024-02-01.
    newly = sites_client.post("/sites", json={"first_since": "2024-01-15"}).json()
    assert [s["task"] for s in newly["sites"]] == ["Beta"]
    established = sites_client.post("/sites", json={"first_before": "2024-01-15"}).json()
    assert [s["task"] for s in established["sites"]] == ["Alpha"]
    window = sites_client.post(
        "/sites", json={"first_since": "2024-01-15", "first_before": "2024-02-15"}
    ).json()
    assert [s["task"] for s in window["sites"]] == ["Beta"]


def test_post_sites_first_since_bad_date_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.post("/sites", json={"first_since": "nope"}).status_code == 400
    assert client.post("/sites", json={"first_before": "nope"}).status_code == 400


def test_post_sites_filters_by_max_revisit(sites_client):
    # The POST twin honours the cadence bound exactly as GET: a 5-day bound keeps
    # Beta (4-day gaps) and drops Alpha (10-day gaps).
    tight = sites_client.post("/sites", json={"max_revisit": 5}).json()
    assert [s["task"] for s in tight["sites"]] == ["Beta"]


def test_post_sites_non_positive_max_revisit_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.post("/sites", json={"max_revisit": 0}).status_code == 400


def test_post_sites_filters_by_median_revisit(sites_client):
    # The POST twin honours the typical-cadence bound exactly as GET: a 5-day bound
    # keeps Beta (median 4) and drops Alpha (median 10).
    tight = sites_client.post("/sites", json={"median_revisit": 5}).json()
    assert [s["task"] for s in tight["sites"]] == ["Beta"]


def test_post_sites_non_positive_median_revisit_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.post("/sites", json={"median_revisit": 0}).status_code == 400


def test_post_sites_filters_by_min_span(sites_client):
    # The POST twin honours the baseline bound exactly as GET: a 10-day bound keeps
    # Alpha (20-day span) and drops Beta (4-day span).
    long_baseline = sites_client.post("/sites", json={"min_span": 10}).json()
    assert [s["task"] for s in long_baseline["sites"]] == ["Alpha"]


def test_post_sites_non_positive_min_span_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.post("/sites", json={"min_span": 0}).status_code == 400


def test_post_sites_filters_by_max_span(sites_client):
    # The POST twin honours the ceiling exactly as GET: a 10-day ceiling keeps Beta
    # (4-day span) and drops Alpha (20-day span) -- and set with min_span the two
    # bound the baseline to a window.
    short_baseline = sites_client.post("/sites", json={"max_span": 10}).json()
    assert [s["task"] for s in short_baseline["sites"]] == ["Beta"]
    windowed = sites_client.post("/sites", json={"min_span": 10, "max_span": 25}).json()
    assert [s["task"] for s in windowed["sites"]] == ["Alpha"]


def test_post_sites_non_positive_max_span_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.post("/sites", json={"max_span": 0}).status_code == 400


def test_post_sites_filters_by_area_top_level_and_query(sites_client):
    top_level = sites_client.post("/sites", json={"area": "Beta"}).json()
    assert [s["task"] for s in top_level["sites"]] == ["Beta"]
    assert top_level["resolved_area"] == "Beta"
    # The STAC query extension is accepted exactly as POST /search accepts it.
    via_query = sites_client.post("/sites", json={"query": {"area": {"like": "Beta"}}}).json()
    assert [s["task"] for s in via_query["sites"]] == ["Beta"]


def test_post_sites_takes_intersects_as_a_geojson_object(sites_client):
    # The reason POST exists beside GET: a body carries the polygon as an object,
    # not the JSON-string query param GET needs. A far-away polygon empties the pool.
    far = {
        "type": "Polygon",
        "coordinates": [[[0, 0], [0, 1], [1, 1], [1, 0], [0, 0]]],
    }
    body = sites_client.post("/sites", json={"intersects": far}).json()
    assert body["count"] == 0


def test_post_sites_rejects_bbox_and_intersects_together(sites_client):
    resp = sites_client.post(
        "/sites",
        json={"bbox": [0, 0, 1, 1], "intersects": {"type": "Point", "coordinates": [0, 0]}},
    )
    assert resp.status_code == 400


def test_post_sites_bad_field_is_a_client_error(sites_index):
    client = TestClient(serve.build_app(sites_index), raise_server_exceptions=False)
    assert client.post("/sites", json={"bbox": "oops"}).status_code == 400
    # A non-integral ranking field is a 400, not a silent truncation.
    assert client.post("/sites", json={"top": 1.5}).status_code == 400


def test_post_sites_ranks_whole_archive_under_a_tiny_limit(sites_client):
    body = sites_client.post("/sites", json={"limit": 1}).json()
    assert [(s["task"], s["passes"]) for s in body["sites"]] == [("Alpha", 3), ("Beta", 2)]


def test_post_sites_records_validate_against_the_published_contract(sites_client):
    jsonschema = pytest.importorskip("jsonschema")
    from umbra_py.schemas import load_schema

    validator = jsonschema.Draft202012Validator(load_schema("site-coverage.schema.json"))
    for site in sites_client.post("/sites", json={}).json()["sites"]:
        validator.validate(site)


def test_post_sites_link_is_on_the_landing_page(client):
    methods = {(link["rel"], link.get("method")) for link in client.get("/").json()["links"]}
    assert ("sites", "POST") in methods


# --------------------------------------------------------------------------
# On-demand render artifacts
# --------------------------------------------------------------------------

# A short, valid-enough PNG signature the fake renderers hand back. The routes
# treat render output as opaque bytes, so this never needs to be a real image.
FAKE_PNG = b"\x89PNG\r\n\x1a\nFAKE"

#: The stats endpoint's artifact is JSON, not an image, so its fake differs.
FAKE_STATS = b'{"count":2,"units":"dB"}'


class RecordingRenderers:
    """Fake :class:`serve.Renderers` that records calls and returns fixed bytes.

    Lets the artifact routes be exercised with zero network and no ``viz`` /
    ``load`` extra -- the whole point of the renderers being injectable.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str], dict]] = []

    def _make(self, kind, payload: bytes = FAKE_PNG):
        def render(items, opts):
            ids = [items.id] if hasattr(items, "id") else [it.id for it in items]
            self.calls.append((kind, ids, dict(opts)))
            return payload

        return render

    def as_renderers(self) -> serve.Renderers:
        return serve.Renderers(
            quicklook=self._make("quicklook"),
            change=self._make("change"),
            timescan=self._make("timescan"),
            swipe=self._make("swipe"),
            stats=self._make("stats", payload=FAKE_STATS),
        )


@pytest.fixture
def recorder() -> RecordingRenderers:
    return RecordingRenderers()


@pytest.fixture
def art_client(index_path, recorder, tmp_path) -> TestClient:
    app = serve.build_app(
        index_path,
        renderers=recorder.as_renderers(),
        cache_dir=tmp_path / "artifacts",
    )
    return TestClient(app)


# ---- pure helpers (no server) --------------------------------------------


def test_artifact_cache_key_is_order_sensitive_on_items():
    opts = {"asset": "GEC", "max_size": 1024, "db": False}
    a = serve.artifact_cache_key("change", ["item-0", "item-1"], opts)
    b = serve.artifact_cache_key("change", ["item-1", "item-0"], opts)
    assert a != b, "frame order defines a distinct change composite"
    assert serve.artifact_cache_key("change", ["item-0", "item-1"], opts) == a


def test_artifact_cache_key_is_option_order_independent():
    a = serve.artifact_cache_key("quicklook", ["x"], {"asset": "GEC", "db": True, "max_size": 512})
    b = serve.artifact_cache_key("quicklook", ["x"], {"max_size": 512, "asset": "GEC", "db": True})
    assert a == b
    # A changed option changes the key.
    c = serve.artifact_cache_key("quicklook", ["x"], {"asset": "GEC", "db": False, "max_size": 512})
    assert c != a


def test_artifact_options_normalises_and_clamps():
    opts = serve.artifact_options({"max_size": 100_000, "db": 1})
    assert opts == {"asset": "GEC", "max_size": 8192, "db": True}
    assert serve.artifact_options(None) == {
        "asset": "GEC",
        "max_size": serve.ARTIFACT_MAX_SIZE,
        "db": False,
    }


def test_change_frames_selects_two_or_three():
    items = [f"i{n}" for n in range(5)]  # stand-ins; helper only counts/indexes
    assert serve.change_frames(items[:2]) == items[:2]
    assert serve.change_frames(items[:3]) == items[:3]
    three = serve.change_frames(items)  # 5 -> first/middle/last
    assert three == ["i0", "i2", "i4"]
    with pytest.raises(ValueError):
        serve.change_frames(items[:1])


def test_timescan_frames_requires_three_and_caps():
    with pytest.raises(ValueError):
        serve.timescan_frames(["a", "b"])
    many = [f"i{n}" for n in range(serve.ARTIFACT_MAX_FRAMES + 20)]
    picked = serve.timescan_frames(many)
    assert len(picked) == serve.ARTIFACT_MAX_FRAMES
    assert picked[0] == "i0" and picked[-1] == many[-1]


def test_resolve_items_preserves_requested_id_order(index_path):
    with CatalogIndex(index_path) as source:
        got = serve.resolve_items(source, ids=["item-2", "item-0"])
    assert [it.id for it in got] == ["item-2", "item-0"]


# ---- endpoints -----------------------------------------------------------


def test_quicklook_endpoint_renders_and_caches(art_client, recorder):
    resp = art_client.get("/artifacts/quicklook/item-1.png")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["x-umbra-cache"] == "miss"
    assert resp.content == FAKE_PNG
    assert recorder.calls == [
        ("quicklook", ["item-1"], {"asset": "GEC", "max_size": 1024, "db": False})
    ]

    # Second identical request is served from disk -- renderer not called again.
    again = art_client.get("/artifacts/quicklook/item-1.png")
    assert again.status_code == 200
    assert again.headers["x-umbra-cache"] == "hit"
    assert again.content == FAKE_PNG
    assert len(recorder.calls) == 1


def test_quicklook_passes_options_through(art_client, recorder):
    art_client.get("/artifacts/quicklook/item-0.png?db=true&max_size=512&asset=CSI")
    assert recorder.calls[0][2] == {"asset": "CSI", "max_size": 512, "db": True}


def test_quicklook_unknown_item_is_404(art_client):
    assert art_client.get("/artifacts/quicklook/nope.png").status_code == 404


def test_thumbnail_endpoint_serves_baked_png(client, index_path):
    """A baked thumbnail is served straight from the index -- no render."""
    with CatalogIndex(index_path) as idx:
        assert idx.bake_thumbnails(lambda item: b"THUMB-" + item.id.encode()) == 3

    resp = client.get("/artifacts/thumbnail/item-1.png")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content == b"THUMB-item-1"


def test_thumbnail_endpoint_unbaked_is_404(client):
    """A known item without a baked thumbnail is a 404 pointing at quicklook."""
    resp = client.get("/artifacts/thumbnail/item-0.png")
    assert resp.status_code == 404
    assert "bake-thumbnails" in resp.json()["detail"]


def test_thumbnail_endpoint_unknown_item_is_404(client):
    assert client.get("/artifacts/thumbnail/nope.png").status_code == 404


def _bake_ids(index_path: Path, ids: set[str]) -> None:
    def render(item: UmbraItem) -> bytes | None:
        if item.id not in ids:
            return None
        return b"PNG-" + item.id.encode()

    with CatalogIndex(index_path) as idx:
        idx.bake_thumbnails(render)


def test_local_serve_keeps_the_png_route_and_does_not_stamp_assets(client, index_path):
    """A local server still serves the baked PNG. Item documents stay as they were."""
    _bake_ids(index_path, {"item-1"})
    png = client.get("/artifacts/thumbnail/item-1.png")
    assert png.status_code == 200
    assert png.content == b"PNG-item-1"
    assert png.headers.get("cache-control") is None
    # HEAD stays unregistered locally. The public host is the one link checkers hit.
    assert client.head("/artifacts/thumbnail/item-1.png").status_code == 405

    missing = client.get("/artifacts/thumbnail/item-0.png")
    assert missing.status_code == 404
    assert "bake-thumbnails" in missing.json()["detail"]
    assert "quicklook" in missing.json()["detail"]

    features = {f["id"]: f for f in client.get("/search?limit=10").json()["features"]}
    assert all("thumbnail" not in feature["assets"] for feature in features.values())
    listed = client.get(f"/collections/{COLLECTION}/items?limit=10").json()["features"]
    assert all("thumbnail" not in feature["assets"] for feature in listed)
    one = client.get(f"/collections/{COLLECTION}/items/item-1").json()
    assert "thumbnail" not in one["assets"]
    posted = client.post("/search", json={"limit": 10}).json()["features"]
    assert all("thumbnail" not in feature["assets"] for feature in posted)
    assert "/artifacts/quicklook/{item_id}.png" in client.get("/openapi.json").json()["paths"]


def test_local_without_artifacts_has_no_thumbnail_route_or_asset(index_path, tmp_path):
    _bake_ids(index_path, {"item-0", "item-1", "item-2"})
    app = serve.build_app(index_path, artifacts=False, cache_dir=tmp_path / "art")
    quiet = TestClient(app)
    assert quiet.get("/artifacts/thumbnail/item-0.png").status_code == 404
    assert quiet.get("/artifacts/quicklook/item-0.png").status_code == 404
    body = quiet.get("/search?limit=10").json()
    assert all("thumbnail" not in feature["assets"] for feature in body["features"])
    paths = quiet.get("/openapi.json").json()["paths"]
    assert "/artifacts/thumbnail/{item_id}.png" not in paths


def test_thumbnail_endpoint_advertised_in_landing_when_artifacts_enabled():
    page = serve.landing_page("http://localhost:8000/", artifacts=True)
    rels = {link["rel"] for link in page["links"]}
    assert "thumbnail" in rels
    off = serve.landing_page("http://localhost:8000/", artifacts=False)
    assert "thumbnail" not in {link["rel"] for link in off["links"]}


def test_change_endpoint_two_dates(art_client, recorder):
    resp = art_client.post("/artifacts/change", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    kind, ids, _ = recorder.calls[0]
    assert kind == "change"
    assert ids == ["item-0", "item-1"]


def test_change_endpoint_collapses_many_to_three(art_client, recorder):
    # A bbox query resolves all three items -> first/middle/last three-date RGB.
    resp = art_client.post("/artifacts/change", json={"bbox": [-69, 10, -67, 11]})
    assert resp.status_code == 200
    assert recorder.calls[0][1] == ["item-0", "item-1", "item-2"]


def test_change_endpoint_needs_two_acquisitions(art_client):
    resp = art_client.post("/artifacts/change", json={"ids": ["item-0"]})
    assert resp.status_code == 400
    assert "at least 2" in resp.json()["detail"]


def test_timescan_endpoint_renders(art_client, recorder):
    resp = art_client.post("/artifacts/timescan", json={"bbox": [-69, 10, -67, 11]})
    assert resp.status_code == 200
    kind, ids, _ = recorder.calls[0]
    assert kind == "timescan"
    assert ids == ["item-0", "item-1", "item-2"]


def test_timescan_endpoint_needs_three_acquisitions(art_client):
    resp = art_client.post("/artifacts/timescan", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 400
    assert "at least 3" in resp.json()["detail"]


def test_swipe_frames_takes_temporal_endpoints():
    items = [f"i{n}" for n in range(5)]  # stand-ins; helper only counts/indexes
    assert serve.swipe_frames(items[:2]) == items[:2]
    # A query resolving many collapses to first and last (widest span).
    assert serve.swipe_frames(items) == ["i0", "i4"]
    with pytest.raises(ValueError):
        serve.swipe_frames(items[:1])


def test_swipe_endpoint_serves_html_from_its_own_cache(art_client, recorder):
    resp = art_client.post("/artifacts/swipe", json={"ids": ["item-0", "item-2"]})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    # Folium's template loads a different CDN set; the map-page CSP would blank it.
    assert "content-security-policy" not in resp.headers
    assert resp.headers["x-umbra-cache"] == "miss"
    kind, ids, _ = recorder.calls[0]
    assert kind == "swipe"
    assert ids == ["item-0", "item-2"]

    # A repeat request is served from the HTML cache entry, renderer not re-run.
    again = art_client.post("/artifacts/swipe", json={"ids": ["item-0", "item-2"]})
    assert again.status_code == 200
    assert again.headers["x-umbra-cache"] == "hit"
    assert len(recorder.calls) == 1


def test_swipe_endpoint_needs_two_acquisitions(art_client):
    resp = art_client.post("/artifacts/swipe", json={"ids": ["item-0"]})
    assert resp.status_code == 400
    assert "at least 2" in resp.json()["detail"]


# ---- the numeric artifact (POST /artifacts/stats) ------------------------


def test_stats_options_defaults_to_a_utm_decibel_grid():
    """The stats defaults mirror the ``stack_stats`` agent tool, not the
    composites: an equal-area grid and the radiometric scale."""
    opts = serve.stats_options({})
    assert opts["crs"] == "utm" and opts["db"] is True
    assert opts["extent"] == "intersection"
    assert opts["blocks"] == 0 and opts["change_threshold_db"] == 3.0
    assert opts["block_series"] is False
    # Exact percentiles unless a request asks to trade them for the memory.
    assert opts["windowed"] is False
    assert opts["clip_bbox"] is None
    # And the pixels as the archive published them: averaging speckle down
    # spends resolution, so it is asked for rather than assumed.
    assert opts["speckle_filter"] is None and opts["speckle_window"] is None


def test_stats_options_reads_the_stacking_parameters():
    opts = serve.stats_options(
        {
            "asset": "CSI",
            "db": False,
            "extent": "Union",
            "crs": "EPSG:32633",
            "clip_bbox": [-69, 10, -67, 11],
            "blocks": 6,
            "block_series": True,
            "windowed": True,
            "change_threshold_db": 1.5,
            "max_size": 256,
        }
    )
    assert opts == {
        "asset": "CSI",
        "max_size": 256,
        "db": False,
        "extent": "union",
        "crs": "EPSG:32633",
        "clip_bbox": [-69.0, 10.0, -67.0, 11.0],
        "blocks": 6,
        "block_series": True,
        "windowed": True,
        "change_threshold_db": 1.5,
        "speckle_filter": None,
        "speckle_window": None,
    }
    # An explicit null CRS is the opt-in to the lon/lat grid.
    assert serve.stats_options({"crs": None})["crs"] is None
    # Blocks are bounded so one request cannot ask for an unbounded payload.
    assert serve.stats_options({"blocks": 999})["blocks"] == serve.STATS_MAX_BLOCKS


def test_stats_options_rejects_bad_extent_and_threshold():
    with pytest.raises(ValueError):
        serve.stats_options({"extent": "everything"})
    with pytest.raises(ValueError):
        serve.stats_options({"change_threshold_db": -1})
    # The per-block series hangs on a grid, so one without the other is refused
    # rather than silently ignored.
    with pytest.raises(ValueError, match="block_series needs a blocks grid"):
        serve.stats_options({"block_series": True})


def test_stats_frames_requires_two_and_caps(index_path):
    with CatalogIndex(index_path) as source:
        items = list(source.search(limit=None))
    assert len(serve.stats_frames(items)) == 3
    with pytest.raises(ValueError):
        serve.stats_frames(items[:1])
    many = items * 40  # stand-in for a long series; the helper only counts
    assert len(serve.stats_frames(many)) == serve.ARTIFACT_MAX_FRAMES


def test_stats_frames_refuses_mixed_polarizations(sample_item_dict):
    """A mixed-polarization *number* is wrong, not merely confusing: the HH/VV
    difference lands on the time axis and reads as change."""
    items = []
    for i, pols in enumerate((["VV"], ["HH"])):
        doc = copy.deepcopy(sample_item_dict)
        doc["id"] = f"pol-{i}"
        doc["properties"]["sar:polarizations"] = pols
        items.append(UmbraItem.from_dict(doc, href=_href(i)))
    with pytest.raises(ValueError, match="mixed polarizations"):
        serve.stats_frames(items)


def test_stats_endpoint_returns_json_and_caches(art_client, recorder):
    resp = art_client.post("/artifacts/stats", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/json"
    assert resp.headers["x-umbra-cache"] == "miss"
    assert resp.json() == {"count": 2, "units": "dB"}
    kind, ids, opts = recorder.calls[0]
    assert kind == "stats"
    assert ids == ["item-0", "item-1"]
    # The reduction gets the equal-area, decibel defaults without being asked.
    assert opts["crs"] == "utm" and opts["db"] is True

    again = art_client.post("/artifacts/stats", json={"ids": ["item-0", "item-1"]})
    assert again.status_code == 200
    assert again.headers["x-umbra-cache"] == "hit"
    assert again.json() == {"count": 2, "units": "dB"}
    assert len(recorder.calls) == 1


def test_stats_endpoint_resolves_a_bbox_query(art_client, recorder):
    resp = art_client.post("/artifacts/stats", json={"bbox": [-69, 10, -67, 11]})
    assert resp.status_code == 200
    assert recorder.calls[0][1] == ["item-0", "item-1", "item-2"]


def test_stats_blocks_is_a_distinct_artifact(art_client, recorder):
    """The spatial breakdown is a different answer, so it is a different cache
    entry -- asking for blocks after a scene-wide run must re-run the reduction."""
    body = {"ids": ["item-0", "item-1"]}
    art_client.post("/artifacts/stats", json=body)
    art_client.post("/artifacts/stats", json={**body, "blocks": 6})
    assert [c[2]["blocks"] for c in recorder.calls] == [0, 6]


def test_stats_block_series_is_a_distinct_artifact_and_needs_blocks(art_client, recorder):
    """The series is a bigger answer to the same question, so it caches apart."""
    body = {"ids": ["item-0", "item-1"], "blocks": 4}
    art_client.post("/artifacts/stats", json=body)
    art_client.post("/artifacts/stats", json={**body, "block_series": True})
    assert [c[2]["block_series"] for c in recorder.calls] == [False, True]

    bad = art_client.post(
        "/artifacts/stats", json={"ids": ["item-0", "item-1"], "block_series": True}
    )
    assert bad.status_code == 400
    assert "blocks" in bad.json()["detail"]


def test_stats_endpoint_needs_two_acquisitions(art_client):
    resp = art_client.post("/artifacts/stats", json={"ids": ["item-0"]})
    assert resp.status_code == 400
    assert "at least 2" in resp.json()["detail"]


def test_stats_endpoint_rejects_bad_options(art_client):
    resp = art_client.post(
        "/artifacts/stats", json={"ids": ["item-0", "item-1"], "extent": "everything"}
    )
    assert resp.status_code == 400
    assert "extent" in resp.json()["detail"]


def test_stats_endpoint_runs_async(inline_client, recorder):
    resp = inline_client.post("/artifacts/stats", json={"ids": ["item-0", "item-1"], "async": True})
    assert resp.status_code == 200
    job = resp.json()
    assert job["kind"] == "stats" and job["status"] == "succeeded"
    result = inline_client.get(f"/jobs/{job['id']}/result")
    assert result.status_code == 200
    assert result.headers["content-type"] == "application/json"
    assert result.json() == {"count": 2, "units": "dB"}
    assert len(recorder.calls) == 1


def test_stats_missing_load_extra_maps_to_501(index_path, tmp_path, recorder):
    from umbra_py.exceptions import MissingDependencyError

    def boom(items, opts):
        raise MissingDependencyError("needs the 'load' extra")

    renderers = serve.Renderers(quicklook=boom, change=boom, timescan=boom, swipe=boom, stats=boom)
    app = serve.build_app(index_path, renderers=renderers, cache_dir=tmp_path / "art")
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post("/artifacts/stats", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 501
    assert "load" in resp.json()["detail"]


def test_default_renderers_stats_reduces_a_stack(monkeypatch):
    """The production stats renderer threads its options into ``to_stack`` /
    ``stack_stats`` and serialises the reduction as JSON bytes."""
    from umbra_py import load

    seen: dict = {}

    def fake_to_stack(items, **kwargs):
        seen["to_stack"] = ([it.id for it in items], kwargs)
        return "CUBE"

    def fake_stack_stats(cube, **kwargs):
        seen["stack_stats"] = (cube, kwargs)
        return {"count": 2, "units": "dB"}

    monkeypatch.setattr(load, "to_stack", fake_to_stack)
    monkeypatch.setattr(load, "stack_stats", fake_stack_stats)

    class _Item:
        def __init__(self, id_):
            self.id = id_

    opts = serve.stats_options({"blocks": 4, "clip_bbox": [-69, 10, -67, 11]})
    payload = serve.default_renderers().stats([_Item("a"), _Item("b")], opts)
    assert json.loads(payload) == {"count": 2, "units": "dB"}
    ids, kwargs = seen["to_stack"]
    assert ids == ["a", "b"]
    assert kwargs["crs"] == "utm" and kwargs["db"] is True
    assert kwargs["extent"] == "intersection"
    assert kwargs["bbox"] == (-69.0, 10.0, -67.0, 11.0)
    assert seen["stack_stats"] == (
        "CUBE",
        {"change_threshold_db": 3.0, "blocks": 4, "block_series": False, "windowed": False},
    )


# ---- the instance-wide stacking policy (``umbra serve --stack-lazy``) -----


class _StatsItem:
    """A stand-in acquisition for the stats renderer, which only reads ``id``."""

    def __init__(self, id_: str) -> None:
        self.id = id_


def _record_stack(monkeypatch) -> dict:
    """Patch ``to_stack`` / ``stack_stats`` and return what the renderer passed."""
    from umbra_py import load

    seen: dict = {}

    def fake_to_stack(items, **kwargs):
        seen["to_stack"] = kwargs
        return "CUBE"

    def fake_stack_stats(cube, **kwargs):
        import dask

        seen["scheduler"] = dask.config.get("scheduler", None)
        return {"count": 2, "units": "dB"}

    monkeypatch.setattr(load, "to_stack", fake_to_stack)
    monkeypatch.setattr(load, "stack_stats", fake_stack_stats)
    return seen


def test_stack_execution_defaults_to_the_eager_read():
    execution = serve.StackExecution()
    assert execution.lazy is False
    assert execution.chunk_size is None
    assert execution.describe() == "eager (whole series in memory)"


def test_stack_execution_rejects_an_impossible_policy():
    """The same rules ``to_stack`` enforces, caught when the server starts
    rather than on the first stats request."""
    with pytest.raises(ValueError, match="chunk_size needs lazy"):
        serve.StackExecution(chunk_size=512)
    with pytest.raises(ValueError, match="positive pixel count"):
        serve.StackExecution(lazy=True, chunk_size=0)
    with pytest.raises(ValueError, match="scheduler must be one of"):
        serve.StackExecution(lazy=True, scheduler="processes")


def test_stack_execution_describes_itself_for_the_operator():
    assert serve.StackExecution(lazy=True).describe() == (
        "lazy (one chunk per pass, synchronous scheduler)"
    )
    assert serve.StackExecution(lazy=True, chunk_size=512, scheduler="threads").describe() == (
        "lazy (512px windows, threads scheduler)"
    )


def test_eager_stats_render_never_touches_dask(monkeypatch):
    """The default policy computes nothing deferred, so it must not require --
    or configure -- the dask extra."""
    seen = _record_stack(monkeypatch)
    monkeypatch.setattr(
        "umbra_py.load._require_dask",
        lambda: pytest.fail("the eager path must not import dask"),
    )
    serve.default_renderers().stats([_StatsItem("a"), _StatsItem("b")], serve.stats_options({}))
    assert seen["to_stack"]["lazy"] is False
    assert seen["to_stack"]["chunk_size"] is None


def test_lazy_stats_render_threads_the_instance_policy(monkeypatch):
    """``--stack-lazy --stack-chunk-size`` reach ``to_stack``, and the render
    runs under the operator's chosen scheduler."""
    pytest.importorskip("dask.array")
    seen = _record_stack(monkeypatch)
    execution = serve.StackExecution(lazy=True, chunk_size=256, scheduler="synchronous")
    payload = serve.default_renderers(execution).stats(
        [_StatsItem("a"), _StatsItem("b")], serve.stats_options({})
    )
    assert json.loads(payload) == {"count": 2, "units": "dB"}
    assert seen["to_stack"]["lazy"] is True
    assert seen["to_stack"]["chunk_size"] == 256
    assert seen["scheduler"] == "synchronous"


def test_lazy_scheduler_choice_is_scoped_to_the_render(monkeypatch):
    """``dask.config.set`` is entered as a context manager, so an instance's
    policy does not leak into the surrounding process."""
    dask = pytest.importorskip("dask")
    seen = _record_stack(monkeypatch)
    before = dask.config.get("scheduler", None)
    serve.default_renderers(serve.StackExecution(lazy=True, scheduler="threads")).stats(
        [_StatsItem("a"), _StatsItem("b")], serve.stats_options({})
    )
    assert seen["scheduler"] == "threads"
    assert dask.config.get("scheduler", None) == before


def test_lazy_stats_without_dask_maps_to_501(index_path, tmp_path, monkeypatch):
    """A server started with --stack-lazy but no dask extra answers the same
    501 a missing ``load`` extra does, naming the extra to install."""
    import sys

    # Absent for the duration of the request, however it is installed here.
    monkeypatch.setitem(sys.modules, "dask", None)
    app = serve.build_app(
        index_path,
        stack_execution=serve.StackExecution(lazy=True),
        cache_dir=tmp_path / "cache",
    )
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post("/artifacts/stats", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 501
    assert "umbra-py[dask]" in resp.json()["detail"]


def test_stacking_policy_is_not_part_of_the_cache_key():
    """The policy changes the server's memory, not the answer, so an operator
    can flip it without invalidating a single cached artifact -- which it can
    only do by staying out of the request options the key hashes."""
    options = serve.stats_options({"lazy": True, "chunk_size": 64, "scheduler": "threads"})
    assert not {"lazy", "chunk_size", "scheduler"} & set(options)
    assert serve.artifact_cache_key("stats", ["item-0", "item-1"], options) == (
        serve.artifact_cache_key("stats", ["item-0", "item-1"], serve.stats_options({}))
    )


# ---- the per-request measurement mode (``"windowed": true``) -------------


def test_windowed_reaches_stack_stats_on_a_chunked_instance(monkeypatch):
    """The request field the policy is not: it is the client's, so it rides in
    the options rather than in ``StackExecution``."""
    pytest.importorskip("dask")
    seen = _record_stack(monkeypatch)
    execution = serve.StackExecution(lazy=True, chunk_size=128)
    captured: dict = {}

    from umbra_py import load

    def fake_stack_stats(cube, **kwargs):
        captured.update(kwargs)
        return {"count": 2, "units": "dB"}

    monkeypatch.setattr(load, "stack_stats", fake_stack_stats)
    serve.default_renderers(execution).stats(
        [_StatsItem("a"), _StatsItem("b")], serve.stats_options({"windowed": True})
    )
    assert captured["windowed"] is True
    assert seen["to_stack"]["chunk_size"] == 128


def test_windowed_needs_a_chunked_instance(monkeypatch):
    """Measuring window by window follows the cube's chunks, so on an instance
    that builds whole slices it would estimate the percentiles and hold exactly
    as much -- refused, not silently answered."""
    monkeypatch.setattr(
        "umbra_py.load._require_dask",
        lambda: pytest.fail("the refusal must land before any stacking work"),
    )
    options = serve.stats_options({"windowed": True})
    for execution in (None, serve.StackExecution(lazy=True)):
        with pytest.raises(ValueError, match="--stack-chunk-size"):
            serve.default_renderers(execution).stats([_StatsItem("a"), _StatsItem("b")], options)


def test_windowed_on_an_unchunked_instance_maps_to_400(index_path, tmp_path):
    """And the refusal is the client's mistake, not a 500 or a 501: the option
    is well-formed, this instance just cannot honour it usefully."""
    app = serve.build_app(index_path, cache_dir=tmp_path / "cache")
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post("/artifacts/stats", json={"ids": ["item-0", "item-1"], "windowed": True})
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "--stack-chunk-size" in detail and "eager" in detail


def test_windowed_is_part_of_the_cache_key(art_client, recorder):
    """The decision this option turns on: unlike the instance policy, it moves
    the percentiles, so it is a distinct artifact rather than an invisible flag
    a cached one silently depends on."""
    exact = serve.stats_options({})
    estimated = serve.stats_options({"windowed": True})
    assert serve.artifact_cache_key("stats", ["item-0", "item-1"], exact) != (
        serve.artifact_cache_key("stats", ["item-0", "item-1"], estimated)
    )

    body = {"ids": ["item-0", "item-1"]}
    art_client.post("/artifacts/stats", json=body)
    art_client.post("/artifacts/stats", json={**body, "windowed": True})
    assert [c[2]["windowed"] for c in recorder.calls] == [False, True]


# ---- the per-request correction (``"speckle_filter": "boxcar" | "lee"``) ----


def test_stats_options_reads_the_speckle_filter():
    """The other request field that moves a number, normalised the same way."""
    opts = serve.stats_options({"speckle_filter": "Lee", "speckle_window": 7})
    assert opts["speckle_filter"] == "lee" and opts["speckle_window"] == 7
    # The window has one default, shared with `umbra convert` rather than
    # respelled here, so a filtered artifact means the same thing everywhere.
    assert serve.stats_options({"speckle_filter": "boxcar"})["speckle_window"] == (
        serve.SPECKLE_WINDOW_DEFAULT
    )


def test_stats_options_rejects_an_unknown_filter_or_an_uncentred_window():
    """Both are the client's mistake and are caught at the request, so they cost
    a 400 naming the name rather than an error from inside a datacube build."""
    with pytest.raises(ValueError, match="speckle_filter must be one of"):
        serve.stats_options({"speckle_filter": "frost"})
    # Even windows have no centre pixel; 1 filters nothing.
    for window in (4, 1):
        with pytest.raises(ValueError, match="odd integer"):
            serve.stats_options({"speckle_filter": "boxcar", "speckle_window": window})


def test_an_unapplied_window_does_not_split_the_cache():
    """A window nobody filtered with is not a property of the artifact, so it is
    dropped rather than hashed -- two unfiltered requests are one cache entry."""
    plain = serve.stats_options({})
    with_window = serve.stats_options({"speckle_window": 9})
    assert with_window["speckle_window"] is None
    assert serve.artifact_cache_key("stats", ["item-0"], plain) == (
        serve.artifact_cache_key("stats", ["item-0"], with_window)
    )


def test_windowed_and_speckle_filter_are_one_request(monkeypatch):
    """The pair used to be unsatisfiable on every instance -- windowed needed a
    chunked build and the filter an unchunked one. ``to_stack`` reads a halo per
    window now, so a chunked instance answers both: the sharpest cube this server
    can build, measured with the speckle averaged out of it."""
    pytest.importorskip("dask")
    seen = _record_stack(monkeypatch)
    captured: dict = {}

    from umbra_py import load

    monkeypatch.setattr(
        load,
        "stack_stats",
        lambda cube, **kwargs: (captured.update(kwargs), {"count": 2, "units": "dB"})[1],
    )
    options = serve.stats_options({"windowed": True, "speckle_filter": "boxcar"})
    execution = serve.StackExecution(lazy=True, chunk_size=128)
    serve.default_renderers(execution).stats([_StatsItem("a"), _StatsItem("b")], options)

    assert seen["to_stack"]["chunk_size"] == 128
    assert seen["to_stack"]["speckle_filter"] == "boxcar"
    assert captured["windowed"] is True


def test_speckle_filter_reaches_to_stack(monkeypatch):
    """It is the cube that filters, on the shared grid, so the option rides
    through the build rather than the reduction."""
    seen = _record_stack(monkeypatch)
    serve.default_renderers().stats(
        [_StatsItem("a"), _StatsItem("b")],
        serve.stats_options({"speckle_filter": "lee", "speckle_window": 7}),
    )
    assert seen["to_stack"]["speckle_filter"] == "lee"
    assert seen["to_stack"]["speckle_window"] == 7


def test_an_unfiltered_request_still_passes_a_usable_window(monkeypatch):
    """``speckle_window`` is ``None`` in the options (so it cannot split the
    cache) but ``to_stack`` takes an int, so the default fills in -- and with no
    filter named it changes nothing."""
    seen = _record_stack(monkeypatch)
    serve.default_renderers().stats([_StatsItem("a"), _StatsItem("b")], serve.stats_options({}))
    assert seen["to_stack"]["speckle_filter"] is None
    assert seen["to_stack"]["speckle_window"] == serve.SPECKLE_WINDOW_DEFAULT


@pytest.mark.parametrize(
    "execution",
    [None, serve.StackExecution(lazy=True), serve.StackExecution(lazy=True, chunk_size=128)],
)
def test_speckle_filter_has_no_instance_condition_left(execution, monkeypatch):
    """It used to be refused on a chunked instance, on the argument that a filter
    window near a chunk edge needs cells the neighbouring chunk holds. The cube
    reads that halo now, so every shape of instance honours the option."""
    pytest.importorskip("dask")
    seen = _record_stack(monkeypatch)
    serve.default_renderers(execution).stats(
        [_StatsItem("a"), _StatsItem("b")], serve.stats_options({"speckle_filter": "boxcar"})
    )
    assert seen["to_stack"]["speckle_filter"] == "boxcar"
    assert serve.stats_option_refusal(execution or serve.StackExecution(), "speckle_filter") is None


def test_speckle_filter_is_part_of_the_cache_key(art_client, recorder):
    """It changes what the cells *are*, so a filtered measurement is a distinct
    artifact -- and so is one filtered over a different window."""
    plain = serve.stats_options({})
    boxcar5 = serve.stats_options({"speckle_filter": "boxcar"})
    boxcar9 = serve.stats_options({"speckle_filter": "boxcar", "speckle_window": 9})
    lee5 = serve.stats_options({"speckle_filter": "lee"})
    keys = {
        serve.artifact_cache_key("stats", ["item-0", "item-1"], o)
        for o in (plain, boxcar5, boxcar9, lee5)
    }
    assert len(keys) == 4

    body = {"ids": ["item-0", "item-1"]}
    art_client.post("/artifacts/stats", json=body)
    art_client.post("/artifacts/stats", json={**body, "speckle_filter": "boxcar"})
    assert [c[2]["speckle_filter"] for c in recorder.calls] == [None, "boxcar"]


# ---- the preflight for it (POST /artifacts/provenance) -------------------


def _provenance_report(*, agrees: bool = True):
    """A real :class:`~umbra_py.load.StackProvenance`, built without rasterio.

    The dataclasses are core; only :func:`~umbra_py.load.stack_provenance`
    itself needs the extra, so a route test can assert on the *document* the
    CLI emits rather than on a stand-in for it.
    """
    from umbra_py.load import ProvenanceGroup, StackProvenance

    calibrated = ProvenanceGroup(
        record={"calibration": "gamma0", "rtc_model": "facet"},
        item_ids=("item-0",),
        hrefs=(_href(0),),
    )
    if agrees:
        return StackProvenance(
            asset="GEC",
            groups=(calibrated,),
            unreadable=(),
            shared=dict(calibrated.record),
            refusal=None,
        )
    plain = ProvenanceGroup(
        record={"calibration": "(unrecorded)", "rtc_model": "(unrecorded)"},
        item_ids=("item-1", "item-2"),
        hrefs=(_href(1), _href(2)),
    )
    return StackProvenance(
        asset="GEC",
        groups=(plain, calibrated),
        unreadable=(),
        shared={},
        refusal="Refusing to stack rasters whose calibration disagrees (...)",
    )


@pytest.fixture
def provenance_client(index_path, recorder, tmp_path, monkeypatch):
    """An artifacts client whose provenance read is stubbed, and the calls it saw."""
    seen: list[tuple[list[str], str]] = []
    reports: list = [_provenance_report()]

    def fake(items, *, asset="GEC"):
        seen.append(([it.id for it in items], asset))
        return reports[-1]

    monkeypatch.setattr(serve, "stack_provenance", fake)
    app = serve.build_app(
        index_path, renderers=recorder.as_renderers(), cache_dir=tmp_path / "artifacts"
    )
    return TestClient(app), seen, reports


def test_provenance_endpoint_emits_the_cli_document(provenance_client):
    """The response *is* ``StackProvenance.to_dict()`` -- byte-for-byte what
    ``umbra stack --provenance --json`` writes, so one reader serves both."""
    client, _, reports = provenance_client
    resp = client.post("/artifacts/provenance", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/json"
    assert resp.json() == reports[-1].to_dict()
    assert resp.json()["agrees"] is True


def test_provenance_answers_for_the_frames_stats_would_stack(provenance_client):
    """The preflight is asked about the selection ``/artifacts/stats`` resolves
    and vets, so a cleared report cannot be contradicted by the stats call it
    cleared -- the same construction that keeps the verdict ``to_stack``'s own."""
    client, seen, _ = provenance_client
    client.post("/artifacts/provenance", json={"bbox": [-69, 10, -67, 11], "asset": "CSI"})
    ids, asset = seen[0]
    assert ids == ["item-0", "item-1", "item-2"]
    assert asset == "CSI"


def test_provenance_reports_a_mix_as_an_answer_not_an_error(provenance_client):
    """A mixed selection is a 200: reporting the mix is what was asked for.
    The same mix at ``/artifacts/stats`` is the 400 this endpoint quotes."""
    client, _, reports = provenance_client
    reports.append(_provenance_report(agrees=False))
    resp = client.post("/artifacts/provenance", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["agrees"] is False
    assert "calibration disagrees" in body["refusal"]
    # The half the refusal could not give: the biggest agreeing subset, with
    # the hrefs to re-run on.
    assert body["groups"][0]["item_ids"] == ["item-1", "item-2"]
    assert body["groups"][0]["hrefs"] == [_href(1), _href(2)]


def test_provenance_is_not_cached(provenance_client):
    """A re-converted source is exactly the case a content-addressed answer
    would get wrong, and the read is kilobytes -- so it is asked every time."""
    client, seen, _ = provenance_client
    first = client.post("/artifacts/provenance", json={"ids": ["item-0", "item-1"]})
    again = client.post("/artifacts/provenance", json={"ids": ["item-0", "item-1"]})
    assert first.status_code == again.status_code == 200
    assert "x-umbra-cache" not in {k.lower() for k in again.headers}
    assert len(seen) == 2


def test_provenance_needs_a_selection_that_could_be_measured(provenance_client):
    """Fewer than two passes is a 400: there is no stack to preflight."""
    client, seen, _ = provenance_client
    resp = client.post("/artifacts/provenance", json={"ids": ["item-0"]})
    assert resp.status_code == 400
    assert "at least 2" in resp.json()["detail"]
    assert not seen


def test_provenance_rejects_the_same_bad_options_stats_would(provenance_client):
    """It takes the stats body, so a bad option costs a 400 here rather than
    surviving the preflight and failing the request it was meant to save."""
    client, seen, _ = provenance_client
    resp = client.post(
        "/artifacts/provenance", json={"ids": ["item-0", "item-1"], "extent": "everything"}
    )
    assert resp.status_code == 400
    assert "extent" in resp.json()["detail"]
    assert not seen


def test_provenance_missing_load_extra_maps_to_501(index_path, tmp_path, recorder, monkeypatch):
    from umbra_py.exceptions import MissingDependencyError

    def boom(items, *, asset="GEC"):
        raise MissingDependencyError("needs the 'load' extra")

    monkeypatch.setattr(serve, "stack_provenance", boom)
    app = serve.build_app(index_path, renderers=recorder.as_renderers(), cache_dir=tmp_path / "art")
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post("/artifacts/provenance", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 501
    assert "load" in resp.json()["detail"]


def test_landing_advertises_the_provenance_preflight():
    page = serve.landing_page("http://localhost:8000/", artifacts=True)
    link = next(link for link in page["links"] if link["rel"] == "provenance")
    assert link["href"].endswith("/artifacts/provenance")
    assert link["method"] == "POST"
    off = serve.landing_page("http://localhost:8000/", artifacts=False)
    assert not [link for link in off["links"] if link["rel"] == "provenance"]


# ---- what an instance says it can be asked for (the landing page) ---------


#: The three instance shapes and which stats options each honours. Only
#: ``windowed`` is conditional now -- it needs the cube built in windows;
#: ``speckle_filter`` is honoured whatever the policy, so a chunked instance is
#: the one that takes both.
_INSTANCE_SHAPES = (
    (None, ("speckle_filter",), ("windowed",)),
    (serve.StackExecution(lazy=True), ("speckle_filter",), ("windowed",)),
    (serve.StackExecution(lazy=True, chunk_size=128), ("windowed", "speckle_filter"), ()),
)


@pytest.mark.parametrize(("execution", "supported", "refused"), _INSTANCE_SHAPES)
def test_landing_page_advertises_which_stats_options_an_instance_honours(
    execution, supported, refused
):
    """Whether ``windowed`` works is a property of the instance, and was
    previously discoverable only by sending a request and reading the ``400``."""
    page = serve.landing_page("http://localhost:8000/", artifacts=True, stack_execution=execution)
    (link,) = [ln for ln in page["links"] if ln["rel"] == "stats"]
    capabilities = link[serve.STATS_CAPABILITY_FIELD]

    for option in supported:
        assert capabilities[option] == {"supported": True}
    for option in refused:
        assert capabilities[option]["supported"] is False
        # The unsupported one says *why*, so a client can tell the operator what
        # to change rather than only that it was told no.
        assert "umbra serve" in capabilities[option]["reason"]
    # And the shape of the instance, which is what makes the reason legible.
    assert capabilities["stacking"] == (execution or serve.StackExecution()).describe()


def test_the_advertisement_is_the_refusal(monkeypatch):
    """One source of truth, checked against the renderer that enforces it: a
    refused option's advertised ``reason`` is the exact message the render
    raises, and an advertised one renders."""
    from umbra_py import load

    monkeypatch.setattr(load, "to_stack", lambda items, **kwargs: "CUBE")
    monkeypatch.setattr(load, "stack_stats", lambda cube, **kwargs: {"count": 2, "units": "dB"})
    items = [_StatsItem("a"), _StatsItem("b")]
    asked = {"windowed": {"windowed": True}, "speckle_filter": {"speckle_filter": "boxcar"}}

    for execution, supported, refused in _INSTANCE_SHAPES:
        page = serve.landing_page("http://x/", artifacts=True, stack_execution=execution)
        (link,) = [ln for ln in page["links"] if ln["rel"] == "stats"]
        capabilities = link[serve.STATS_CAPABILITY_FIELD]
        render = serve.default_renderers(execution).stats

        for option in refused:
            with pytest.raises(ValueError) as excinfo:
                render(items, serve.stats_options(asked[option]))
            assert str(excinfo.value) == capabilities[option]["reason"]

        # The other half: what the page advertises actually renders. Without it
        # a page that refused everything would pass the check above.
        for option in supported:
            assert json.loads(render(items, serve.stats_options(asked[option])))["units"] == "dB"


def test_the_advertisement_reaches_the_running_server(index_path, tmp_path):
    """Not a document builder in isolation: the route hands the instance's own
    policy to the page, so a client reads it from ``GET /``."""
    app = serve.build_app(
        index_path,
        stack_execution=serve.StackExecution(lazy=True, chunk_size=64),
        cache_dir=tmp_path / "cache",
    )
    client = TestClient(app)
    (link,) = [ln for ln in client.get("/").json()["links"] if ln["rel"] == "stats"]
    capabilities = link[serve.STATS_CAPABILITY_FIELD]
    # The chunked instance is the one that takes both, which is what the halo
    # read bought: measure a cube too large to hold, with the speckle averaged
    # out of it.
    assert capabilities["windowed"]["supported"] is True
    assert capabilities["speckle_filter"]["supported"] is True
    assert "64px windows" in capabilities["stacking"]


def test_an_unknown_stats_option_is_a_programming_error():
    """The roster is the vocabulary: a typo must not read as "supported"."""
    with pytest.raises(ValueError, match="option must be one of"):
        serve.stats_option_refusal(serve.StackExecution(), "speckle-filter")


def _stats_scenes(tmp_path):
    """Three same-footprint passes (fills 2/4/8) as items the renderer can read."""
    rasterio = pytest.importorskip("rasterio")
    np = pytest.importorskip("numpy")
    from rasterio.transform import from_origin

    profile = {
        "driver": "GTiff",
        "height": 40,
        "width": 40,
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:32633",
        "transform": from_origin(500000.0, 4000000.0, 10.0, 10.0),
    }
    items = []
    for n, value in ((1, 2.0), (2, 4.0), (3, 8.0)):
        path = tmp_path / f"stats-{n}.tif"
        with rasterio.open(path, "w", **profile) as dst:
            dst.write(np.full((40, 40), value, dtype="float32"), 1)
        item = UmbraItem(id=f"acq-{n}", properties={"datetime": f"2024-0{n}-08T12:00:00Z"})
        item.asset_href = lambda asset="GEC", _p=str(path): _p  # type: ignore[method-assign]
        items.append(item)
    return items


def test_lazy_stats_render_answers_byte_identically(tmp_path):
    """The whole justification for the policy: it moves where the memory goes,
    not a single figure a client reads back."""
    pytest.importorskip("xarray")
    pytest.importorskip("dask.array")
    items = _stats_scenes(tmp_path)
    options = serve.stats_options({"blocks": 2, "block_series": True, "max_size": 64})

    eager = serve.default_renderers().stats(items, options)
    for execution in (
        serve.StackExecution(lazy=True),
        serve.StackExecution(lazy=True, chunk_size=16),
        serve.StackExecution(lazy=True, chunk_size=16, scheduler="threads"),
    ):
        assert serve.default_renderers(execution).stats(items, options) == eager, execution


def test_windowed_stats_render_keeps_the_exact_numbers_exact(tmp_path):
    """The trade, measured through the endpoint's own renderer: everything that
    is a count or a sum is unchanged, only the percentiles become estimates --
    and the document says so, which is what makes the extra cache entry honest."""
    pytest.importorskip("xarray")
    pytest.importorskip("dask.array")
    from umbra_py.load import _QUANTILE_BIN_DB

    items = _stats_scenes(tmp_path)
    renderers = serve.default_renderers(serve.StackExecution(lazy=True, chunk_size=16))
    body = {"blocks": 2, "max_size": 64}
    exact = json.loads(renderers.stats(items, serve.stats_options(body)))
    estimated = json.loads(renderers.stats(items, serve.stats_options({**body, "windowed": True})))

    assert "quantile_method" not in exact
    assert estimated["quantile_method"] == "histogram"
    assert estimated["quantile_bin_db"] == _QUANTILE_BIN_DB
    assert any("window by window" in c for c in estimated["caveats"])

    assert estimated["net_change"] == exact["net_change"]
    assert estimated["spatial"] == exact["spatial"]
    for a, b in zip(exact["passes"], estimated["passes"], strict=True):
        assert (b["mean"], b["std"], b["valid_cells"]) == (a["mean"], a["std"], a["valid_cells"])
        assert b["change_vs_previous"] == a["change_vs_previous"]
        assert abs(b["median"] - a["median"]) <= _QUANTILE_BIN_DB


def _speckled_stats_scenes(tmp_path):
    """Three passes of one site, each a constant surface under single-look speckle.

    Exponentially-distributed *power* about a fixed mean is what a single look
    of a rough surface actually is (its standard deviation equals its mean), so
    a filter's effect on these rasters is the effect it has on real imagery
    rather than on a smooth synthetic one. The surface is constant, so every
    decibel of spread a pass reports is speckle and nothing else.
    """
    rasterio = pytest.importorskip("rasterio")
    np = pytest.importorskip("numpy")
    from rasterio.transform import from_origin

    profile = {
        "driver": "GTiff",
        "height": 96,
        "width": 96,
        "count": 1,
        "dtype": "float32",
        "crs": "EPSG:32633",
        "transform": from_origin(500000.0, 4000000.0, 10.0, 10.0),
    }
    rng = np.random.default_rng(20260801)
    items = []
    for n, mean_power in ((1, 4.0), (2, 8.0), (3, 16.0)):
        path = tmp_path / f"speckled-{n}.tif"
        power = rng.exponential(mean_power, size=(96, 96))
        with rasterio.open(path, "w", **profile) as dst:
            dst.write(np.sqrt(power).astype("float32"), 1)
        item = UmbraItem(id=f"acq-{n}", properties={"datetime": f"2024-0{n}-08T12:00:00Z"})
        item.asset_href = lambda asset="GEC", _p=str(path): _p  # type: ignore[method-assign]
        items.append(item)
    return items


def test_speckle_filtered_stats_render_averages_the_variance_down(tmp_path):
    """What the option is *for*, measured through the endpoint's own renderer:
    the surface is constant, so a pass's spread is pure speckle, and the filter
    is the only thing in the chain that removes it."""
    pytest.importorskip("xarray")
    items = _speckled_stats_scenes(tmp_path)
    body = {"max_size": 96}
    renderers = serve.default_renderers()

    plain = json.loads(renderers.stats(items, serve.stats_options(body)))
    filtered = json.loads(
        renderers.stats(items, serve.stats_options({**body, "speckle_filter": "boxcar"}))
    )

    # Every pass is measurably less noisy, and the ground it measures is the
    # same ground: a boxcar averages power, so the mean survives the smoothing.
    for before, after in zip(plain["passes"], filtered["passes"], strict=True):
        assert after["std"] < before["std"] / 2
        assert abs(after["mean"] - before["mean"]) < 3.0

    # And the document says what that cost, unasked -- the filter's own record
    # riding the cube into the reduction.
    assert not any("speckle-filtered" in c for c in plain["caveats"])
    assert any("speckle-filtered (boxcar, 5x5 window)" in c for c in filtered["caveats"])
    assert any("effective resolution" in c for c in filtered["caveats"])


def test_lee_keeps_more_than_boxcar_through_the_endpoint(tmp_path):
    """The two filters are offered because they are a real choice: ``lee``
    averages only where a window is no more variable than speckle explains, so
    it leaves more of the original spread than the unconditional multilook."""
    pytest.importorskip("xarray")
    items = _speckled_stats_scenes(tmp_path)
    body = {"max_size": 96}
    renderers = serve.default_renderers()

    spreads = {
        name: json.loads(
            renderers.stats(items, serve.stats_options({**body, "speckle_filter": name}))
        )["passes"][0]["std"]
        for name in ("boxcar", "lee")
    }
    plain = json.loads(renderers.stats(items, serve.stats_options(body)))["passes"][0]["std"]
    assert spreads["boxcar"] < spreads["lee"] < plain


def test_build_app_hands_the_policy_to_the_default_renderers(index_path, tmp_path, monkeypatch):
    seen: list = []

    def spy(stack_execution=None, *, narrator=None):
        seen.append(stack_execution)
        return RecordingRenderers().as_renderers()

    monkeypatch.setattr(serve, "default_renderers", spy)
    execution = serve.StackExecution(lazy=True, chunk_size=64)
    serve.build_app(index_path, stack_execution=execution, cache_dir=tmp_path / "cache")
    assert seen == [execution]


def test_serve_cli_forwards_the_stacking_flags(monkeypatch):
    from click.testing import CliRunner

    from umbra_py.cli import cli

    seen: dict = {}
    monkeypatch.setattr(serve, "serve", lambda **kwargs: seen.update(kwargs))

    result = CliRunner().invoke(
        cli,
        ["serve", "--stack-lazy", "--stack-chunk-size", "512", "--stack-scheduler", "threads"],
    )
    assert result.exit_code == 0, result.output
    assert seen["stack_execution"] == serve.StackExecution(
        lazy=True, chunk_size=512, scheduler="threads"
    )
    # The policy is echoed at startup, so an operator can confirm it took.
    assert "lazy (512px windows, threads scheduler)" in result.output
    # …along with the request field it enables, and not the one it rules out.
    assert '"windowed": true' in result.output
    assert "speckle_filter" not in result.output


def test_serve_cli_advertises_the_filter_on_an_unchunked_instance(monkeypatch):
    """The complement: with no windows to straddle, the filter that needs each
    pass whole is the option this instance can honour."""
    from click.testing import CliRunner

    from umbra_py.cli import cli

    monkeypatch.setattr(serve, "serve", lambda **kwargs: None)
    result = CliRunner().invoke(cli, ["serve"])
    assert result.exit_code == 0, result.output
    assert '"speckle_filter"' in result.output
    assert "windowed" not in result.output


def test_serve_cli_rejects_a_chunk_size_without_lazy(monkeypatch):
    """An impossible policy fails at startup, not on the first stats request."""
    from click.testing import CliRunner

    from umbra_py.cli import cli

    monkeypatch.setattr(serve, "serve", lambda **kwargs: pytest.fail("should not have started"))
    result = CliRunner().invoke(cli, ["serve", "--stack-chunk-size", "512"])
    assert result.exit_code == 2
    assert "chunk_size needs lazy" in result.output


def test_serve_cli_public_bundles_the_guardrails(monkeypatch):
    from click.testing import CliRunner

    from umbra_py.cli import cli

    for name in serve.PUBLIC_SECRET_ENV:
        monkeypatch.delenv(name, raising=False)
    seen: dict = {}
    monkeypatch.setattr(serve, "serve", lambda **kwargs: seen.update(kwargs))
    result = CliRunner().invoke(cli, ["serve", "--public"])
    assert result.exit_code == 0, result.output
    assert seen["public"] is True
    assert seen["mcp"] is True
    assert seen["artifacts"] is False
    assert seen["rate_limit"] == serve.PUBLIC_RATE_LIMIT
    assert seen["proxy_headers"] is False
    assert "public mode" in result.output
    assert "MCP at /mcp" in result.output


def test_serve_cli_public_rejects_a_model_key(monkeypatch):
    from click.testing import CliRunner

    from umbra_py.cli import cli

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr(serve, "serve", lambda **kwargs: pytest.fail("should not have started"))
    result = CliRunner().invoke(cli, ["serve", "--public"])
    assert result.exit_code != 0
    assert "ANTHROPIC_API_KEY" in result.output


def test_serve_cli_public_rejects_live_and_artifacts(monkeypatch):
    from click.testing import CliRunner

    from umbra_py.cli import cli

    monkeypatch.setattr(serve, "serve", lambda **kwargs: pytest.fail("should not have started"))
    live = CliRunner().invoke(cli, ["serve", "--public", "--live"])
    assert live.exit_code == 2
    assert "--live" in live.output
    arts = CliRunner().invoke(cli, ["serve", "--public", "--artifacts"])
    assert arts.exit_code == 2
    assert "/artifacts" in arts.output


def test_public_secret_names_lists_configured_keys(monkeypatch):
    monkeypatch.delenv("UMBRA_CANOPY_TOKEN", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert serve.public_secret_names() == []
    monkeypatch.setenv("UMBRA_CANOPY_TOKEN", "secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert serve.public_secret_names() == ["UMBRA_CANOPY_TOKEN", "ANTHROPIC_API_KEY"]


def test_rate_limiter_allows_then_blocks():
    clock = {"now": 0.0}
    limiter = serve.RateLimiter(limit=2, window_s=10, time_fn=lambda: clock["now"])
    assert limiter.capacity == 2
    assert limiter.hit("ip:1")[0] is True
    assert limiter.hit("ip:1")[0] is True
    allowed, remaining, retry = limiter.hit("ip:1")
    assert allowed is False
    assert remaining == 0
    assert retry >= 1
    # A different client is unaffected.
    assert limiter.hit("ip:2")[0] is True
    # After a full refill, the first client is allowed again.
    clock["now"] = 10.1
    assert limiter.hit("ip:1")[0] is True


def test_token_bucket_default_burst_fits_a_parallel_handful():
    """The public cap bursts in the teens and refills at 120/minute."""
    limiter = serve.RateLimiter(serve.PUBLIC_RATE_LIMIT, window_s=serve.PUBLIC_RATE_WINDOW_S)
    assert limiter.capacity == serve.PUBLIC_RATE_BURST
    assert 15 <= limiter.capacity <= 20
    assert limiter.refill_per_s == 2
    tight = serve.RateLimiter(2)
    assert tight.capacity == 2
    explicit = serve.RateLimiter(120, burst=20)
    assert explicit.capacity == 20


def test_token_bucket_eight_parallel_calls_all_succeed():
    """Eight concurrent hits at one instant all take a token. No sleep."""
    clock = {"now": 0.0}
    limiter = serve.RateLimiter(
        serve.PUBLIC_RATE_LIMIT,
        burst=serve.PUBLIC_RATE_BURST,
        time_fn=lambda: clock["now"],
    )
    barrier = threading.Barrier(8)
    outcomes: list[bool] = []
    guard = threading.Lock()

    def once() -> None:
        barrier.wait()
        allowed, _, _ = limiter.hit("ip:203.0.113.9")
        with guard:
            outcomes.append(allowed)

    threads = [threading.Thread(target=once) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes == [True] * 8
    # The threads spent 8 of the burst and did not mint extra tokens.
    assert sum(limiter.hit("ip:203.0.113.9")[0] for _ in range(limiter.capacity - 8)) == (
        limiter.capacity - 8
    )
    assert limiter.hit("ip:203.0.113.9")[0] is False


def test_token_bucket_sustained_abuse_is_still_limited():
    """Well over 120/minute is refused. The clock jumps; the test does not sleep."""
    clock = {"now": 0.0}
    limiter = serve.RateLimiter(
        serve.PUBLIC_RATE_LIMIT,
        window_s=serve.PUBLIC_RATE_WINDOW_S,
        time_fn=lambda: clock["now"],
    )
    for _ in range(limiter.capacity):
        assert limiter.hit("ip:1")[0] is True
    allowed, remaining, retry = limiter.hit("ip:1")
    assert allowed is False
    assert remaining == 0
    # 2 tokens/second, so one token is half a second away. Integer seconds: 1.
    assert retry == 1
    allowed_n = 0
    for _ in range(120):
        clock["now"] += 0.5
        ok, _, waited = limiter.hit("ip:1")
        assert ok is True
        assert waited == 0
        ok, _, waited = limiter.hit("ip:1")
        assert ok is False
        assert waited == 1
        allowed_n += 1
    assert allowed_n == 120


def test_retry_after_is_the_wait_until_one_token():
    clock = {"now": 0.0}
    # 30/minute is half a token per second, so an empty bucket needs 2 seconds.
    limiter = serve.RateLimiter(30, window_s=60, burst=1, time_fn=lambda: clock["now"])
    assert limiter.hit("c") == (True, 0, 0)
    assert limiter.hit("c") == (False, 0, 2)
    clock["now"] = 1
    allowed, _, retry = limiter.hit("c")
    assert allowed is False
    assert retry == 1
    clock["now"] = 2
    assert limiter.hit("c")[0] is True


def test_rate_limit_rejection_names_the_bucket_and_the_local_index():
    limiter = serve.RateLimiter(serve.PUBLIC_RATE_LIMIT, burst=serve.PUBLIC_RATE_BURST)
    body = limiter.rejection(1, scope="IP")
    assert body["error"] == "RateLimited"
    assert f"sustained {serve.PUBLIC_RATE_LIMIT} requests/min per IP" in body["message"]
    assert f"burst {serve.PUBLIC_RATE_BURST}" in body["message"]
    assert "Pace calls serially" in body["hint"]
    assert "Retry-After" in body["hint"]
    assert "umbra index fetch" in body["hint"]
    assert "no rate limit" in body["hint"]
    local = serve.RateLimiter(2).rejection(30, scope="client")
    assert "sustained 2 requests/min per client, burst 2" in local["message"]
    assert "30 seconds" in local["hint"]


def test_rate_limiter_evicts_idle_clients_and_stays_bounded():
    clock = {"now": 0.0}
    limiter = serve.RateLimiter(
        60, window_s=60, burst=2, max_clients=2, time_fn=lambda: clock["now"]
    )
    assert limiter.hit("a")[0] is True
    clock["now"] = 10
    assert limiter.hit("b")[0] is True
    clock["now"] = 10.1
    assert limiter.hit("c")[0] is True
    # ``a`` had been idle long enough to be full again, so it is the one dropped.
    assert "a" not in limiter._buckets
    assert len(limiter._buckets) <= 2
    # Nobody is idle: the least-recently-seen client is still the one evicted.
    clock["now"] = 10.2
    assert limiter.hit("d")[0] is True
    assert len(limiter._buckets) <= 2
    assert "b" not in limiter._buckets


def test_license_headers_are_on_every_response(client):
    resp = client.get("/")
    assert resp.headers.get("X-Umbra-License") == "CC-BY-4.0"
    assert "Contains Umbra open data" in resp.headers.get("X-Umbra-Attribution", "")
    assert 'rel="license"' in resp.headers.get("Link", "")


def test_security_headers_on_json_and_docs(client):
    """nosniff and a referrer policy on API responses. JSON gets no CSP.
    FastAPI's docs HTML loads jsDelivr, so it does not get the map-page CSP."""
    landing = client.get("/")
    assert landing.headers["x-content-type-options"] == "nosniff"
    assert landing.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "content-security-policy" not in landing.headers

    search = client.get("/search?limit=1")
    assert search.status_code == 200
    assert search.headers["content-type"].startswith("application/geo+json") or search.headers[
        "content-type"
    ].startswith("application/json")
    assert search.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" not in search.headers

    docs = client.get("/docs")
    assert docs.status_code == 200
    assert docs.headers["content-type"].startswith("text/html")
    assert docs.headers["x-content-type-options"] == "nosniff"
    assert docs.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "content-security-policy" not in docs.headers


def test_map_page_csp_is_not_attached_to_json_or_folium_html():
    csp = serve._csp_for_response("text/html; charset=utf-8", "/explorer")
    assert csp is not None
    assert "https://unpkg.com" in csp
    assert "https://*.tile.openstreetmap.org" in csp
    assert serve._csp_for_response("application/json", "/search") is None
    assert serve._csp_for_response("application/geo+json", "/search") is None
    assert serve._csp_for_response("text/html", "/docs") is None
    assert serve._csp_for_response("text/html", "/redoc") is None
    assert serve._csp_for_response("text/html", "/artifacts/swipe") is None
    assert serve._csp_for_response("text/html", "/jobs/abc/result") is None


def test_security_headers_survive_a_rate_limit_response(index_path, tmp_path):
    """The header middleware sits outside the rate-limit guard, so a 429 the
    guard returns itself still carries nosniff."""
    app = serve.build_app(index_path, artifacts=False, rate_limit=1, cache_dir=tmp_path / "art")
    limited = TestClient(app)
    assert limited.get("/search?limit=1").status_code == 200
    blocked = limited.get("/search?limit=1")
    assert blocked.status_code == 429
    assert blocked.headers["x-content-type-options"] == "nosniff"
    assert blocked.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "content-security-policy" not in blocked.headers


def test_public_policy_disables_artifacts_and_rate_limits(index_path, tmp_path):
    """STAC-side guardrails do not need the mcp extra (public=True would)."""
    app = serve.build_app(
        index_path,
        artifacts=False,
        rate_limit=2,
        public=False,
        cache_dir=tmp_path / "art",
    )
    client = TestClient(app)
    page = client.get("/").json()
    rels = {link["rel"] for link in page["links"]}
    assert "quicklook" not in rels
    assert client.get("/artifacts/quicklook/item-0.png").status_code == 404

    limited = serve.build_app(
        index_path, artifacts=False, rate_limit=2, cache_dir=tmp_path / "art2"
    )
    searcher = TestClient(limited)
    assert searcher.get("/search?limit=1").status_code == 200
    assert searcher.get("/search?limit=1").status_code == 200
    blocked = searcher.get("/search?limit=1")
    assert blocked.status_code == 429
    body = blocked.json()
    assert body["error"] == "RateLimited"
    assert "sustained 2 requests/min per client, burst 2" in body["message"]
    assert "umbra index fetch" in body["hint"]
    assert "Retry-After" in body["hint"]
    assert blocked.headers["retry-after"].isdigit()
    assert int(blocked.headers["retry-after"]) >= 1


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="mcp extra")
def test_public_app_mounts_mcp_and_notes_the_community_instance(index_path, tmp_path):
    app = serve.build_app(index_path, public=True, cache_dir=tmp_path / "art")
    from umbra_py import mcp_server as ms

    assert not ms._cog_streaming_allowed()
    with TestClient(app) as client:
        page = client.get("/").json()
        assert "Unofficial community instance" in page["description"]
        rels = {link["rel"] for link in page["links"]}
        assert "mcp" in rels
        assert "quicklook" not in rels
        assert client.get("/artifacts/quicklook/item-0.png").status_code == 404
        assert client.get("/search?limit=1").status_code == 200
        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.json()["ready"] is True
        # Mounted, not a STAC 404 -- the MCP handler answers this path.
        assert client.post("/mcp").status_code != 404
        # The community URL's Host header must not hit the SDK's localhost-only
        # DNS-rebinding allowlist (421 Invalid Host header). Content-Type is
        # required so the Host check runs at all (it sits behind it).
        public_host = client.post(
            "/mcp",
            headers={"host": "api.umbra-py.space", "content-type": "application/json"},
            content=b"{}",
        )
        assert public_host.status_code != 421
        assert public_host.text != "Invalid Host header"


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="mcp extra")
def test_local_mcp_mount_rejects_a_non_localhost_host(index_path, tmp_path):
    """``umbra serve --mcp`` (not --public) keeps the SDK localhost allowlist."""
    app = serve.build_app(index_path, mcp=True, artifacts=False, cache_dir=tmp_path / "art")
    with TestClient(app) as client:
        json_headers = {"content-type": "application/json"}
        rejected = client.post(
            "/mcp",
            headers={**json_headers, "host": "api.umbra-py.space"},
            content=b"{}",
        )
        assert rejected.status_code == 421
        assert rejected.text == "Invalid Host header"
        allowed = client.post(
            "/mcp",
            headers={**json_headers, "host": "localhost:8000"},
            content=b"{}",
        )
        assert allowed.status_code != 421


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="mcp extra")
def test_public_serves_baked_thumbnails_and_advertises_them(index_path, tmp_path, monkeypatch):
    """Public mode mounts only the baked PNG. Quicklook and the other renders stay off."""
    _bake_ids(index_path, {"item-1"})
    monkeypatch.setenv(serve.PUBLIC_BASE_URL_ENV, "https://api.umbra-py.space")
    app = serve.build_app(index_path, public=True, rate_limit=0, cache_dir=tmp_path / "art")
    with TestClient(app) as client:
        origin = {"Origin": "https://www.watched.earth"}
        png = client.get("/artifacts/thumbnail/item-1.png", headers=origin)
        assert png.status_code == 200
        assert png.headers["content-type"].startswith("image/png")
        assert png.content == b"PNG-item-1"
        assert png.headers["cache-control"] == serve.PUBLIC_THUMBNAIL_CACHE_CONTROL
        assert png.headers["access-control-allow-origin"] == "*"
        exposed = png.headers["access-control-expose-headers"]
        for name in serve.CORS_EXPOSE_HEADERS:
            assert name in exposed
        assert "x-ratelimit-limit" not in png.headers

        preflight = client.options(
            "/artifacts/thumbnail/item-1.png",
            headers={
                **origin,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        assert preflight.status_code == 200
        assert preflight.headers["access-control-allow-origin"] == "*"
        assert "GET" in preflight.headers["access-control-allow-methods"]

        missing = client.get("/artifacts/thumbnail/item-0.png", headers=origin)
        assert missing.status_code == 404
        assert "No baked thumbnail" in missing.json()["detail"]
        assert "quicklook" not in missing.json()["detail"]
        assert missing.headers["access-control-allow-origin"] == "*"

        for bad in ("..", "a" * 200, "has space", ".hidden"):
            missing_id = client.get(f"/artifacts/thumbnail/{bad}.png")
            assert missing_id.status_code == 404, bad
            assert "No baked thumbnail" in missing_id.json()["detail"]
        slash = client.get("/artifacts/thumbnail/foo%2Fbar.png")
        assert slash.status_code == 404

        for path in (
            "/artifacts/quicklook/item-1.png",
            "/artifacts/change",
            "/artifacts/timescan",
            "/artifacts/swipe",
            "/artifacts/stats",
            "/artifacts/provenance",
            "/artifacts/narrate",
        ):
            assert client.get(path).status_code == 404, path
        change = client.post("/artifacts/change", json={"ids": ["item-0", "item-1"]})
        assert change.status_code == 404

        paths = client.get("/openapi.json").json()["paths"]
        assert "/artifacts/thumbnail/{item_id}.png" in paths
        assert "/artifacts/quicklook/{item_id}.png" not in paths
        assert "/artifacts/change" not in paths

        rels = {link["rel"] for link in client.get("/").json()["links"]}
        assert "thumbnail" not in rels
        assert "quicklook" not in rels

        one = client.get(f"/collections/{COLLECTION}/items/item-1").json()
        assert (
            one["assets"]["thumbnail"]["href"]
            == "https://api.umbra-py.space/artifacts/thumbnail/item-1.png"
        )
        assert one["assets"]["thumbnail"]["roles"] == ["thumbnail"]
        plain = client.get(f"/collections/{COLLECTION}/items/item-0").json()
        assert "thumbnail" not in plain["assets"]
        features = {f["id"]: f for f in client.get("/search?limit=10").json()["features"]}
        assert "thumbnail" in features["item-1"]["assets"]
        assert "thumbnail" not in features["item-0"]["assets"]
        posted = client.post("/search", json={"limit": 10}).json()
        posted_ids = {f["id"]: f for f in posted["features"]}
        assert "thumbnail" in posted_ids["item-1"]["assets"]
        assert "thumbnail" not in posted_ids["item-2"]["assets"]

    limited = serve.build_app(index_path, public=True, rate_limit=2, cache_dir=tmp_path / "art2")
    with TestClient(limited) as client:
        first = client.get("/artifacts/thumbnail/item-1.png")
        assert first.status_code == 200
        assert first.headers["x-ratelimit-limit"] == "2"
        assert client.get("/search?limit=1").status_code == 200
        blocked = client.get("/artifacts/thumbnail/item-1.png")
        assert blocked.status_code == 429
        assert blocked.json()["error"] == "RateLimited"


class _BodySpy:
    """Record the response body each HTTP method actually sent.

    ``TestClient`` drops a HEAD body before the test can see it, so an
    assertion on ``resp.content`` cannot tell an empty HEAD from a PNG the
    client discarded.
    """

    def __init__(self, app: object) -> None:
        self.app = app
        self.sent: dict[tuple[str, str], bytes] = {}

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []

        async def send_spy(message: dict) -> None:
            if message["type"] == "http.response.body":
                chunks.append(message.get("body") or b"")
            await send(message)

        await self.app(scope, receive, send_spy)
        self.sent[(scope["method"], scope["path"])] = b"".join(chunks)


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="mcp extra")
def test_public_thumbnail_head_matches_get_without_a_body(index_path, tmp_path):
    """HEAD is the GET response with an empty body. GET itself is unchanged."""
    _bake_ids(index_path, {"item-1"})
    before = index_path.stat()
    app = serve.build_app(index_path, public=True, rate_limit=0, cache_dir=tmp_path / "art")
    spy = _BodySpy(app)
    with TestClient(spy) as client:
        origin = {"Origin": "https://www.watched.earth"}
        path = "/artifacts/thumbnail/item-1.png"
        got = client.get(path, headers=origin)
        head = client.head(path, headers=origin)
        assert got.status_code == 200
        assert got.content == b"PNG-item-1"
        assert got.headers["content-type"].startswith("image/png")
        assert got.headers["cache-control"] == serve.PUBLIC_THUMBNAIL_CACHE_CONTROL
        assert head.status_code == 200
        assert head.content == b""
        assert head.headers["content-type"].startswith("image/png")
        assert head.headers["content-length"] == got.headers["content-length"]
        assert int(head.headers["content-length"]) == len(got.content)
        assert head.headers["cache-control"] == serve.PUBLIC_THUMBNAIL_CACHE_CONTROL
        assert head.headers["access-control-allow-origin"] == "*"
        exposed = head.headers["access-control-expose-headers"]
        for name in serve.CORS_EXPOSE_HEADERS:
            assert name in exposed
        assert spy.sent[("GET", path)] == b"PNG-item-1"
        assert spy.sent[("HEAD", path)] == b""

        missing = client.head("/artifacts/thumbnail/nope.png", headers=origin)
        missing_get = client.get("/artifacts/thumbnail/nope.png", headers=origin)
        assert missing.status_code == 404
        assert missing_get.status_code == 404
        assert "No baked thumbnail" in missing_get.json()["detail"]
        assert "cache-control" not in missing.headers
        assert "cache-control" not in missing_get.headers
        assert missing.headers["access-control-allow-origin"] == "*"
        assert missing.headers["content-length"] == missing_get.headers["content-length"]

        unbaked = client.head("/artifacts/thumbnail/item-0.png")
        assert unbaked.status_code == 404
        assert "cache-control" not in unbaked.headers
    after = index_path.stat()
    assert after.st_size == before.st_size
    assert after.st_mtime_ns == before.st_mtime_ns


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="mcp extra")
def test_public_thumbnail_head_counts_once_with_get(index_path, tmp_path):
    """HEAD shares the rate limit with GET and consumes one hit, not two."""
    _bake_ids(index_path, {"item-1"})
    app = serve.build_app(index_path, public=True, rate_limit=2, cache_dir=tmp_path / "art")
    with TestClient(app) as client:
        path = "/artifacts/thumbnail/item-1.png"
        head = client.head(path)
        assert head.status_code == 200
        assert head.headers["x-ratelimit-limit"] == "2"
        assert head.headers["x-ratelimit-remaining"] == "1"
        got = client.get(path)
        assert got.status_code == 200
        assert got.content == b"PNG-item-1"
        assert got.headers["x-ratelimit-remaining"] == "0"
        blocked = client.head(path)
        assert blocked.status_code == 429
        assert blocked.headers["x-ratelimit-remaining"] == "0"


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="mcp extra")
def test_public_thumbnail_head_missing_catalog_is_503(tmp_path):
    """A missing catalog is 503 for HEAD, the same as GET, with no cache header."""
    app = serve.build_app(
        tmp_path / "absent.db", public=True, rate_limit=0, cache_dir=tmp_path / "art"
    )
    with TestClient(app, raise_server_exceptions=False) as client:
        path = "/artifacts/thumbnail/item-1.png"
        head = client.head(path)
        got = client.get(path)
        assert head.status_code == 503
        assert got.status_code == 503
        assert "cache-control" not in head.headers
        assert "cache-control" not in got.headers
        assert head.headers["content-length"] == got.headers["content-length"]


@pytest.mark.skipif(importlib.util.find_spec("mcp") is None, reason="mcp extra")
def test_public_thumbnail_does_not_open_catalog_index(index_path, tmp_path, monkeypatch):
    """The PNG route is a point lookup. It does not construct a CatalogIndex."""
    _bake_ids(index_path, {"item-0"})
    opened: list[str] = []
    real_init = CatalogIndex.__init__

    def spy(self, *args, **kwargs):
        opened.append("open")
        return real_init(self, *args, **kwargs)

    monkeypatch.setattr(serve.CatalogIndex, "__init__", spy)
    before_stat = index_path.stat()
    app = serve.build_app(index_path, public=True, rate_limit=0, cache_dir=tmp_path / "art")
    with TestClient(app) as client:
        before = len(opened)
        resp = client.get("/artifacts/thumbnail/item-0.png")
        assert resp.status_code == 200
        assert resp.content == b"PNG-item-0"
        assert opened[before:] == []
    after_stat = index_path.stat()
    assert after_stat.st_size == before_stat.st_size
    assert after_stat.st_mtime_ns == before_stat.st_mtime_ns


def test_rate_limit_does_not_count_healthz(index_path, tmp_path):
    app = serve.build_app(index_path, artifacts=False, rate_limit=1, cache_dir=tmp_path / "art")
    client = TestClient(app)
    assert client.get("/healthz").status_code == 200
    assert client.get("/healthz").status_code == 200
    assert client.get("/search?limit=1").status_code == 200
    assert client.get("/search?limit=1").status_code == 429


def test_public_refuses_a_live_backend(index_path):
    with pytest.raises(ValueError, match="live S3 walk"):
        serve.build_app(index_path, public=True, live=True)


def test_landing_advertises_artifacts_when_enabled(art_client):
    rels = {link["rel"] for link in art_client.get("/").json()["links"]}
    assert {"quicklook", "change", "timescan", "swipe", "stats"} <= rels


def test_cors_headers_allow_cross_origin_calls(art_client):
    resp = art_client.get("/", headers={"Origin": "https://example.com"})
    assert resp.headers.get("access-control-allow-origin") == "*"


def test_artifacts_can_be_disabled(index_path, tmp_path):
    app = serve.build_app(index_path, artifacts=False, cache_dir=tmp_path / "art")
    client = TestClient(app)
    assert client.get("/artifacts/quicklook/item-0.png").status_code == 404
    assert client.post("/artifacts/change", json={"ids": ["item-0", "item-1"]}).status_code == 404
    assert client.post("/artifacts/swipe", json={"ids": ["item-0", "item-1"]}).status_code == 404
    assert client.post("/artifacts/stats", json={"ids": ["item-0", "item-1"]}).status_code == 404
    assert (
        client.post("/artifacts/provenance", json={"ids": ["item-0", "item-1"]}).status_code == 404
    )
    rels = {link["rel"] for link in client.get("/").json()["links"]}
    assert not ({"quicklook", "change", "timescan", "swipe", "stats"} & rels)


def test_bad_render_input_maps_to_400(index_path, tmp_path):
    """A render's ``ValueError`` is the *client's* mistake -- acquisitions whose
    footprints share no ground is the common one -- so it must answer ``400``
    with the explanation, not a ``500`` that reads as a server fault. Shared by
    every artifact route, so the picture endpoints get it too."""

    def boom(items, opts):
        raise ValueError("Footprints do not all overlap, so the intersection is empty.")

    renderers = serve.Renderers(quicklook=boom, change=boom, timescan=boom, swipe=boom, stats=boom)
    app = serve.build_app(index_path, renderers=renderers, cache_dir=tmp_path / "art")
    client = TestClient(app, raise_server_exceptions=False)
    for route in ("/artifacts/stats", "/artifacts/change"):
        resp = client.post(route, json={"ids": ["item-0", "item-1"]})
        assert resp.status_code == 400, route
        assert "do not all overlap" in resp.json()["detail"]


def test_bad_render_input_fails_an_async_job_with_400(index_path, tmp_path):
    """The async path mirrors the synchronous one: a bad-input render becomes a
    ``failed`` job whose result endpoint answers ``400``, not ``500``."""

    def boom(items, opts):
        raise ValueError("Footprints do not all overlap, so the intersection is empty.")

    renderers = serve.Renderers(quicklook=boom, change=boom, timescan=boom, swipe=boom, stats=boom)
    app = serve.build_app(
        index_path,
        renderers=renderers,
        cache_dir=tmp_path / "art",
        job_executor=serve._InlineJobExecutor(),
    )
    client = TestClient(app, raise_server_exceptions=False)
    job = client.post("/artifacts/stats", json={"ids": ["item-0", "item-1"], "async": True}).json()
    assert job["status"] == "failed"
    result = client.get(f"/jobs/{job['id']}/result")
    assert result.status_code == 400
    assert "do not all overlap" in result.json()["detail"]


def test_missing_render_extra_maps_to_501(index_path, tmp_path):
    from umbra_py.exceptions import MissingDependencyError

    def boom(item, opts):
        raise MissingDependencyError("needs the 'viz' extra")

    renderers = serve.Renderers(quicklook=boom, change=boom, timescan=boom, swipe=boom, stats=boom)
    app = serve.build_app(index_path, renderers=renderers, cache_dir=tmp_path / "art")
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.get("/artifacts/quicklook/item-0.png")
    assert resp.status_code == 501
    assert "viz" in resp.json()["detail"]


# --------------------------------------------------------------------------
# Async render jobs (202 + poll; the disk cache is the result store)
# --------------------------------------------------------------------------


class _ManualExecutor:
    """An executor-shaped runner that defers submitted work until asked.

    Lets a test observe the ``queued``/``running`` states a real thread pool
    would produce, with none of the timing nondeterminism: ``submit`` just
    records the callable, and ``run_all`` runs the pending ones.
    """

    def __init__(self) -> None:
        self.pending: list = []

    def submit(self, fn):
        self.pending.append(fn)

    def run_all(self) -> None:
        pending, self.pending = self.pending, []
        for fn in pending:
            fn()

    def shutdown(self, wait: bool = True) -> None:
        pass


@pytest.fixture
def inline_client(index_path, recorder, tmp_path) -> TestClient:
    """A client whose jobs run synchronously on submit (deterministic)."""
    app = serve.build_app(
        index_path,
        renderers=recorder.as_renderers(),
        cache_dir=tmp_path / "artifacts",
        job_executor=serve._InlineJobExecutor(),
    )
    return TestClient(app)


# ---- pure job document builder (no server) -------------------------------


def test_job_to_dict_queued_has_only_a_self_link():
    job = serve.RenderJob(
        id="abc", kind="change", cache_key="k", suffix="png", media_type="image/png"
    )
    doc = serve.job_to_dict(job, "http://localhost:8000/")
    assert doc["status"] == "queued"
    assert {link["rel"] for link in doc["links"]} == {"self"}
    assert "cache" not in doc and "error" not in doc


def test_job_to_dict_succeeded_adds_a_result_link():
    job = serve.RenderJob(
        id="abc",
        kind="swipe",
        cache_key="k",
        suffix="html",
        media_type="text/html; charset=utf-8",
        status=serve.JOB_SUCCEEDED,
        cached=True,
    )
    doc = serve.job_to_dict(job, "http://localhost:8000")
    result = next(link for link in doc["links"] if link["rel"] == "result")
    assert result["href"].endswith("/jobs/abc/result")
    assert result["type"] == "text/html; charset=utf-8"
    assert doc["cache"] == "hit"


def test_job_to_dict_failed_surfaces_the_error():
    job = serve.RenderJob(
        id="abc",
        kind="change",
        cache_key="k",
        suffix="png",
        media_type="image/png",
        status=serve.JOB_FAILED,
        error="boom",
    )
    doc = serve.job_to_dict(job, "http://localhost:8000")
    assert doc["error"] == "boom"
    assert {link["rel"] for link in doc["links"]} == {"self"}


# ---- endpoints -----------------------------------------------------------


def test_async_change_runs_and_serves_result(inline_client, recorder):
    resp = inline_client.post(
        "/artifacts/change", json={"ids": ["item-0", "item-1"], "async": True}
    )
    # The inline executor finishes the render during submit, so the job is born
    # succeeded and the artifact response is 200, not 202.
    assert resp.status_code == 200
    job = resp.json()
    assert job["kind"] == "change" and job["status"] == "succeeded"
    assert resp.headers["location"].endswith(f"/jobs/{job['id']}")
    assert recorder.calls[0][:2] == ("change", ["item-0", "item-1"])

    # Polling the job reports success with a result link.
    poll = inline_client.get(f"/jobs/{job['id']}").json()
    assert poll["status"] == "succeeded"
    result_link = next(link for link in poll["links"] if link["rel"] == "result")

    # Fetching the result serves the rendered bytes from the disk cache.
    result = inline_client.get(result_link["href"])
    assert result.status_code == 200
    assert result.headers["content-type"] == "image/png"
    assert result.content == FAKE_PNG
    # The render ran exactly once for the whole submit -> poll -> fetch flow.
    assert len(recorder.calls) == 1


def test_async_pending_job_then_result(index_path, recorder, tmp_path):
    executor = _ManualExecutor()
    app = serve.build_app(
        index_path,
        renderers=recorder.as_renderers(),
        cache_dir=tmp_path / "artifacts",
        job_executor=executor,
    )
    client = TestClient(app)

    # The work is deferred, so the request returns 202 with a queued job.
    resp = client.post("/artifacts/timescan", json={"bbox": [-69, 10, -67, 11], "async": True})
    assert resp.status_code == 202
    job_id = resp.json()["id"]
    assert resp.json()["status"] == "queued"
    assert recorder.calls == []  # nothing rendered yet

    # While queued, the result endpoint refuses with 409 (poll, don't fetch).
    assert client.get(f"/jobs/{job_id}").json()["status"] == "queued"
    assert client.get(f"/jobs/{job_id}/result").status_code == 409

    # Run the deferred render; the job flips to succeeded and the result serves.
    executor.run_all()
    assert client.get(f"/jobs/{job_id}").json()["status"] == "succeeded"
    result = client.get(f"/jobs/{job_id}/result")
    assert result.status_code == 200
    assert result.content == FAKE_PNG
    assert recorder.calls[0][0] == "timescan"


def test_async_already_cached_returns_succeeded_without_work(inline_client, recorder):
    body = {"ids": ["item-0", "item-1"]}
    # Populate the cache synchronously first.
    assert inline_client.post("/artifacts/change", json=body).status_code == 200
    assert len(recorder.calls) == 1

    # An async request for the same render finds the cache and does no new work.
    resp = inline_client.post("/artifacts/change", json={**body, "async": True})
    assert resp.status_code == 200
    doc = resp.json()
    assert doc["status"] == "succeeded" and doc["cache"] == "hit"
    assert len(recorder.calls) == 1  # renderer not called again


def test_async_swipe_serves_html_result(inline_client):
    resp = inline_client.post("/artifacts/swipe", json={"ids": ["item-0", "item-2"], "async": True})
    assert resp.status_code == 200
    result = inline_client.get(f"/jobs/{resp.json()['id']}/result")
    assert result.status_code == 200
    assert result.headers["content-type"].startswith("text/html")
    assert result.content == FAKE_PNG


def test_async_validation_error_is_a_synchronous_400(inline_client):
    # Too few acquisitions is caught before any job is created.
    resp = inline_client.post("/artifacts/change", json={"ids": ["item-0"], "async": True})
    assert resp.status_code == 400
    assert "at least 2" in resp.json()["detail"]


def test_async_failed_render_reports_error_status(index_path, tmp_path):
    from umbra_py.exceptions import MissingDependencyError

    def boom(items, opts):
        raise MissingDependencyError("needs the 'viz' extra")

    renderers = serve.Renderers(quicklook=boom, change=boom, timescan=boom, swipe=boom, stats=boom)
    app = serve.build_app(
        index_path,
        renderers=renderers,
        cache_dir=tmp_path / "art",
        job_executor=serve._InlineJobExecutor(),
    )
    client = TestClient(app)
    resp = client.post("/artifacts/change", json={"ids": ["item-0", "item-1"], "async": True})
    # A failed render is not an HTTP error on submit -- it is a failed job.
    assert resp.status_code == 202
    job_id = resp.json()["id"]
    poll = client.get(f"/jobs/{job_id}").json()
    assert poll["status"] == "failed"
    assert "viz" in poll["error"]
    # The result endpoint mirrors the synchronous path's 501 for a missing extra.
    result = client.get(f"/jobs/{job_id}/result")
    assert result.status_code == 501
    assert "viz" in result.json()["detail"]


def test_unknown_job_is_404(art_client):
    assert art_client.get("/jobs/does-not-exist").status_code == 404
    assert art_client.get("/jobs/does-not-exist/result").status_code == 404


def test_sync_default_is_unchanged_by_async_support(art_client, recorder):
    # Without the async flag, the endpoint still returns the artifact directly.
    resp = art_client.post("/artifacts/change", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content == FAKE_PNG
    assert resp.headers["x-umbra-cache"] == "miss"


# --------------------------------------------------------------------------
# The generated OpenAPI document carries the published contracts
# --------------------------------------------------------------------------
#
# The module docstring's own claim for the AI half of this server is that an
# OpenAPI-driven agent consumes it "from the generated OpenAPI document alone".
# That was true of `/search` (FastAPI generates it from the annotations) and
# false of the artifact routes, whose responses are hand-built `Response`
# objects -- so the document described the measurement endpoints as returning a
# bare object while `docs/schemas/` described them exactly.

SCHEMA_DIR = Path(__file__).resolve().parents[1] / "docs" / "schemas"


def _openapi(client: TestClient) -> dict:
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    return resp.json()


def test_openapi_document_carries_the_published_contracts(art_client):
    components = _openapi(art_client)["components"]["schemas"]
    assert {"StackStats", "StackProvenance", "RenderJob"} <= set(components)


@pytest.mark.parametrize(
    ("component", "filename"),
    [
        ("StackStats", "stack-stats.schema.json"),
        ("StackProvenance", "stack-provenance.schema.json"),
        ("RenderJob", "render-job.schema.json"),
    ],
)
def test_each_component_is_the_committed_file_and_says_which(art_client, component, filename):
    """Not a restatement of the contract -- the contract, re-homed.

    Only three keywords may differ: `$schema` and `$id` are dropped (OpenAPI 3.1
    declares the dialect for the whole document, and an `$id` would re-base the
    internal pointers onto a URL nothing can fetch), and the identity comes back
    as `x-umbra-schema-id`. Everything else, including every internal `$ref`
    after re-rooting, has to be what the file says.
    """
    committed = json.loads((SCHEMA_DIR / filename).read_text())
    got = _openapi(art_client)["components"]["schemas"][component]

    assert got.pop("x-umbra-schema-id") == committed["$id"]
    expected = serve._rewrite_refs(
        {k: v for k, v in committed.items() if k not in ("$schema", "$id")},
        f"#/components/schemas/{component}",
    )
    assert got == expected


@pytest.mark.parametrize(
    ("path", "status", "media_type", "component"),
    [
        ("/artifacts/stats", "200", "application/json", "StackStats"),
        ("/artifacts/stats", "202", "application/json", "RenderJob"),
        ("/artifacts/provenance", "200", "application/json", "StackProvenance"),
        ("/artifacts/change", "202", "application/json", "RenderJob"),
    ],
)
def test_the_json_routes_reference_a_contract(art_client, path, status, media_type, component):
    response = _openapi(art_client)["paths"][path]["post"]["responses"][status]
    schema = response["content"][media_type]["schema"]
    assert schema == {"$ref": f"#/components/schemas/{component}"}


@pytest.mark.parametrize(
    ("path", "method", "media_type"),
    [
        ("/artifacts/change", "post", "image/png"),
        ("/artifacts/timescan", "post", "image/png"),
        ("/artifacts/swipe", "post", "text/html"),
        ("/artifacts/quicklook/{item_id}.png", "get", "image/png"),
        ("/artifacts/thumbnail/{item_id}.png", "get", "image/png"),
    ],
)
def test_the_byte_routes_declare_what_they_return(art_client, path, method, media_type):
    # A picture is not a document, so it gets a media type rather than a schema
    # -- and, because `response_class=Response` replaces FastAPI's default, *not*
    # an `application/json` alternative it never emits.
    content = _openapi(art_client)["paths"][path][method]["responses"]["200"]["content"]
    assert set(content) == {media_type}


def test_every_reference_in_the_document_resolves(art_client):
    """No dangling `$ref` -- the failure mode inlining a schema actually has."""
    document = _openapi(art_client)

    def refs(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "$ref":
                    yield value
                else:
                    yield from refs(value)
        elif isinstance(node, list):
            for item in node:
                yield from refs(item)

    seen = 0
    for ref in refs(document):
        assert ref.startswith("#/"), ref
        target = document
        for token in ref[2:].split("/"):
            assert token in target, f"{ref} dangles at {token!r}"
            target = target[token]
        seen += 1
    assert seen > len(serve.OPENAPI_SCHEMAS)  # the routes reference them, not just the components


def test_an_artifactless_instance_publishes_no_artifact_contracts(index_path, tmp_path):
    # A component nothing references would describe a shape this instance does
    # not emit, which is the opposite of a contract.
    app = serve.build_app(index_path, artifacts=False, cache_dir=tmp_path / "art")
    components = _openapi(TestClient(app))["components"]["schemas"]
    assert not {"StackStats", "StackProvenance", "RenderJob"} & set(components)
    # But `GET /sites` is always mounted, so its contract is always published.
    assert "SiteCoverage" in components


def test_sites_response_references_the_site_coverage_contract(client):
    # The always-mounted /sites route describes its records with the committed
    # `site-coverage` schema, in every instance's document.
    document = _openapi(client)
    assert "SiteCoverage" in document["components"]["schemas"]
    schema = document["paths"]["/sites"]["get"]["responses"]["200"]["content"]["application/json"][
        "schema"
    ]
    assert schema["properties"]["sites"]["items"] == {"$ref": "#/components/schemas/SiteCoverage"}
    # The POST twin references the same contract in the same document.
    post_schema = document["paths"]["/sites"]["post"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    assert post_schema["properties"]["sites"]["items"] == {
        "$ref": "#/components/schemas/SiteCoverage"
    }


def test_the_site_coverage_component_is_the_committed_file(client):
    committed = json.loads((SCHEMA_DIR / "site-coverage.schema.json").read_text())
    got = _openapi(client)["components"]["schemas"]["SiteCoverage"]
    assert got.pop("x-umbra-schema-id") == committed["$id"]
    expected = serve._rewrite_refs(
        {k: v for k, v in committed.items() if k not in ("$schema", "$id")},
        "#/components/schemas/SiteCoverage",
    )
    assert got == expected


def test_a_cross_file_reference_is_refused_rather_than_dangled():
    # `render-manifest` and `watch-delta` `$ref` other files by name; inlining
    # one of those without publishing its target would emit a reference no
    # client can resolve.
    with pytest.raises(ValueError, match="cross-file"):
        serve._rewrite_refs(
            {"properties": {"stats": {"$ref": "stack-stats.schema.json"}}}, "#/components/schemas/X"
        )


# --------------------------------------------------------------------------
# POST /artifacts/narrate (Mode B: the model behind the server, opt-in + guarded)
# --------------------------------------------------------------------------


class _NarrateRecorder:
    """A fake narrate renderer that records calls and returns a fixed narration."""

    def __init__(self) -> None:
        self.calls = 0

    def render(self, items, opts):
        self.calls += 1
        return json.dumps(
            {
                "summary": "The northeast brightened.",
                "item_ids": [it.id for it in items],
                "grid": opts["grid"],
                "change_threshold_db": opts["change_threshold_db"],
            }
        ).encode("utf-8")


def _narrate_app(
    index_path,
    tmp_path,
    *,
    narrate_render,
    daily_limit=None,
    client_limit=None,
    allow_bbox=None,
):
    base = serve.default_renderers()
    rends = serve.Renderers(
        quicklook=base.quicklook,
        change=base.change,
        timescan=base.timescan,
        swipe=base.swipe,
        stats=base.stats,
        narrate=narrate_render,
    )
    return serve.build_app(
        index_path,
        renderers=rends,
        narration_daily_limit=daily_limit,
        narration_client_limit=client_limit,
        narration_allow_bbox=allow_bbox,
        cache_dir=tmp_path / "artifacts",
    )


# ---- narrate_options + NarrationBudget (pure) ----------------------------


def test_narrate_options_normalises_and_validates():
    opts = serve.narrate_options({"asset": "GEC", "grid": 4, "change_threshold_db": 2.0})
    assert opts["grid"] == 4 and opts["change_threshold_db"] == 2.0
    # 0 means "use the default" (the codebase's `or` idiom, as in stats_options).
    assert serve.narrate_options({"grid": 0})["grid"] == 6
    for bad in ({"grid": 99}, {"grid": -1}, {"change_threshold_db": -2.0}):
        with pytest.raises(ValueError):
            serve.narrate_options(bad)


def test_narration_budget_caps_per_day_and_is_unlimited_when_unset():
    budget = serve.NarrationBudget(2)
    assert budget.reserve() and budget.reserve()
    assert not budget.reserve()
    assert budget.remaining() == 0
    unlimited = serve.NarrationBudget(None)
    assert all(unlimited.reserve() for _ in range(5))
    assert unlimited.remaining() is None


def test_client_narration_budget_is_per_client_and_unlimited_when_unset():
    budget = serve.ClientNarrationBudget(2)
    # Each client gets its own count of two; one client's spend never touches
    # another's, which is the whole point of the per-client cap.
    assert budget.reserve("a") and budget.reserve("a")
    assert not budget.reserve("a")
    assert budget.remaining("a") == 0
    assert budget.reserve("b")  # a fresh client is unaffected by "a"
    assert budget.remaining("b") == 1
    unlimited = serve.ClientNarrationBudget(None)
    assert all(unlimited.reserve("a") for _ in range(5))
    assert unlimited.remaining("a") is None


def test_client_identity_prefers_bearer_token_then_peer_address():
    class _Req:
        def __init__(self, headers, host):
            self.headers = headers
            self.client = type("C", (), {"host": host})() if host else None

    # A bearer token identifies the caller and is hashed, not stored verbatim.
    tok = serve.client_identity(_Req({"authorization": "Bearer secret-xyz"}, "1.2.3.4"))
    assert tok.startswith("token:") and "secret-xyz" not in tok
    # Same token -> same identity; different token -> different identity.
    assert tok == serve.client_identity(_Req({"authorization": "Bearer secret-xyz"}, "9.9.9.9"))
    assert tok != serve.client_identity(_Req({"authorization": "Bearer other"}, "1.2.3.4"))
    # No token falls back to the peer address; an unknown peer is still a key.
    assert serve.client_identity(_Req({}, "1.2.3.4")) == "ip:1.2.3.4"
    assert serve.client_identity(_Req({}, None)) == "ip:unknown"


def test_narration_allowlist_uses_the_footprint_centroid_and_fails_closed(sample_item_dict):
    from umbra_py.models import UmbraItem

    item = UmbraItem.from_dict(sample_item_dict, href=_href(0))
    assert item.bbox is not None
    cx = (item.bbox[0] + item.bbox[2]) / 2.0
    # Unbounded permits everything, including a footprint-less item.
    assert serve.NarrationAllowlist().permits(item)
    # A box around the centroid permits; a distant one refuses.
    around = serve.NarrationAllowlist((cx - 1, item.bbox[1] - 1, cx + 1, item.bbox[3] + 1))
    assert around.permits(item) and around.disallowed([item]) is None
    away = serve.NarrationAllowlist((cx + 10, 0.0, cx + 11, 1.0))
    assert not away.permits(item)
    assert away.disallowed([item]) is item
    # An item with no footprint cannot be shown to be inside -> refused.
    blind = UmbraItem(id="x", geometry=None, bbox=None)
    assert not around.permits(blind)


def test_narrate_capabilities_reports_the_instance_policy():
    caps = serve.narrate_capabilities(
        serve.NarrationAllowlist((1.0, 2.0, 3.0, 4.0)), daily_limit=10, client_limit=2
    )
    assert caps == {
        "allowed_bbox": [1.0, 2.0, 3.0, 4.0],
        "daily_limit": 10,
        "client_daily_limit": 2,
    }
    # Unbounded is None everywhere, not omitted -- a client reads three fields.
    assert serve.narrate_capabilities() == {
        "allowed_bbox": None,
        "daily_limit": None,
        "client_daily_limit": None,
    }


# ---- the endpoint --------------------------------------------------------


def test_narrate_is_501_and_unadvertised_when_disabled(index_path, tmp_path):
    app = serve.build_app(index_path, cache_dir=tmp_path / "art")
    client = TestClient(app, raise_server_exceptions=False)
    assert "narrate" not in {link["rel"] for link in client.get("/").json()["links"]}
    resp = client.post("/artifacts/narrate", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 501
    assert "not enabled" in resp.json()["detail"]


def test_narrate_is_advertised_when_enabled(index_path, tmp_path):
    app = _narrate_app(index_path, tmp_path, narrate_render=_NarrateRecorder().render)
    link = next(
        link_ for link_ in TestClient(app).get("/").json()["links"] if link_["rel"] == "narrate"
    )
    assert link["href"].endswith("/artifacts/narrate")
    assert link["method"] == "POST"


def test_narrate_endpoint_narrates_and_caches(index_path, tmp_path):
    rec = _NarrateRecorder()
    app = _narrate_app(index_path, tmp_path, narrate_render=rec.render)
    client = TestClient(app)

    first = client.post("/artifacts/narrate", json={"ids": ["item-0", "item-1"]})
    assert first.status_code == 200
    assert first.headers["X-Umbra-Cache"] == "miss"
    body = first.json()
    assert body["summary"] == "The northeast brightened."
    assert body["item_ids"] == ["item-0", "item-1"]

    # The identical request is a cache hit: no second model call.
    again = client.post("/artifacts/narrate", json={"ids": ["item-0", "item-1"]})
    assert again.status_code == 200
    assert again.headers["X-Umbra-Cache"] == "hit"
    assert rec.calls == 1


def test_narrate_grid_is_part_of_the_cache_key(index_path, tmp_path):
    rec = _NarrateRecorder()
    client = TestClient(_narrate_app(index_path, tmp_path, narrate_render=rec.render))
    client.post("/artifacts/narrate", json={"ids": ["item-0", "item-1"], "grid": 4})
    client.post("/artifacts/narrate", json={"ids": ["item-0", "item-1"], "grid": 6})
    # Two distinct artifacts, so two model calls.
    assert rec.calls == 2


def test_narrate_budget_returns_429_and_spares_cache_hits(index_path, tmp_path):
    rec = _NarrateRecorder()
    app = _narrate_app(index_path, tmp_path, narrate_render=rec.render, daily_limit=1)
    client = TestClient(app, raise_server_exceptions=False)

    # First (uncached) narration spends the day's one allowed model call.
    assert client.post("/artifacts/narrate", json={"ids": ["item-0", "item-1"]}).status_code == 200
    # A repeat of it is a cache hit -- it must NOT be refused, since it spends nothing.
    hit = client.post("/artifacts/narrate", json={"ids": ["item-0", "item-1"]})
    assert hit.status_code == 200 and hit.headers["X-Umbra-Cache"] == "hit"
    # A different (uncached) narration would spend a second call -> refused.
    refused = client.post("/artifacts/narrate", json={"ids": ["item-0", "item-2"]})
    assert refused.status_code == 429
    assert rec.calls == 1


def test_narrate_per_client_budget_isolates_and_spares_other_clients(index_path, tmp_path):
    rec = _NarrateRecorder()
    app = _narrate_app(index_path, tmp_path, narrate_render=rec.render, client_limit=1)
    client = TestClient(app, raise_server_exceptions=False)
    a = {"Authorization": "Bearer client-a"}
    b = {"Authorization": "Bearer client-b"}

    # Client A spends its one allowed call...
    assert (
        client.post("/artifacts/narrate", json={"ids": ["item-0", "item-1"]}, headers=a).status_code
        == 200
    )
    # ...and its next *uncached* call is refused with the per-client message.
    refused = client.post("/artifacts/narrate", json={"ids": ["item-0", "item-2"]}, headers=a)
    assert refused.status_code == 429
    assert "per-client" in refused.json()["detail"]
    # A cache hit is spared even at the per-client cap (it spends nothing).
    hit = client.post("/artifacts/narrate", json={"ids": ["item-0", "item-1"]}, headers=a)
    assert hit.status_code == 200 and hit.headers["X-Umbra-Cache"] == "hit"
    # Client B has its own budget -- A's spend never touched it.
    assert (
        client.post("/artifacts/narrate", json={"ids": ["item-0", "item-2"]}, headers=b).status_code
        == 200
    )
    assert rec.calls == 2


def test_narrate_allowlist_refuses_scenes_outside_the_area_before_spending(index_path, tmp_path):
    rec = _NarrateRecorder()
    # The sample item sits near (-68, 10.5); a box far away permits nothing.
    app = _narrate_app(
        index_path,
        tmp_path,
        narrate_render=rec.render,
        allow_bbox=(0.0, 0.0, 1.0, 1.0),
        daily_limit=1,
    )
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post("/artifacts/narrate", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 403
    assert "outside" in resp.json()["detail"]
    # Refused before the model and before the budget: no call, cap untouched.
    assert rec.calls == 0


def test_narrate_allowlist_permits_scenes_inside_the_area(index_path, tmp_path):
    rec = _NarrateRecorder()
    app = _narrate_app(
        index_path, tmp_path, narrate_render=rec.render, allow_bbox=(-69.0, 10.0, -67.0, 11.0)
    )
    client = TestClient(app)
    resp = client.post("/artifacts/narrate", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 200
    assert rec.calls == 1


def test_narrate_link_advertises_the_spend_policy(index_path, tmp_path):
    app = _narrate_app(
        index_path,
        tmp_path,
        narrate_render=_NarrateRecorder().render,
        daily_limit=10,
        client_limit=2,
        allow_bbox=(-69.0, 10.0, -67.0, 11.0),
    )
    link = next(
        link_ for link_ in TestClient(app).get("/").json()["links"] if link_["rel"] == "narrate"
    )
    caps = link[serve.STATS_CAPABILITY_FIELD]
    assert caps["daily_limit"] == 10
    assert caps["client_daily_limit"] == 2
    assert caps["allowed_bbox"] == [-69.0, 10.0, -67.0, 11.0]


def test_narrate_needs_two_acquisitions(index_path, tmp_path):
    app = _narrate_app(index_path, tmp_path, narrate_render=_NarrateRecorder().render)
    client = TestClient(app, raise_server_exceptions=False)
    resp = client.post("/artifacts/narrate", json={"ids": ["item-0"]})
    assert resp.status_code == 400
    assert "at least 2" in resp.json()["detail"]


def test_narrate_maps_a_model_failure_to_502(index_path, tmp_path):
    from umbra_py.narrate import NarrateError

    def boom(items, opts):
        raise NarrateError("the model returned nothing parseable")

    client = TestClient(
        _narrate_app(index_path, tmp_path, narrate_render=boom), raise_server_exceptions=False
    )
    resp = client.post("/artifacts/narrate", json={"ids": ["item-0", "item-1"]})
    assert resp.status_code == 502
    assert "parseable" in resp.json()["detail"]


# ---- default_renderers wiring (opt-in; long-series scan) -----------------


def test_default_renderers_has_no_narrate_without_a_narrator():
    assert serve.default_renderers().narrate is None
    assert serve.default_renderers(narrator=lambda messages: "{}").narrate is not None


def test_default_renderers_narrate_scans_a_long_series(monkeypatch):
    """A series longer than a composite is scanned for the pair worth narrating,
    and the chosen interval rides out on `selected_interval`."""
    import sys

    import umbra_py.narrate  # noqa: F401  (ensure the submodule is in sys.modules)
    from umbra_py import load

    # ``from umbra_py import narrate`` resolves to the *function* (it shadows the
    # submodule attribute), so reach the module through sys.modules to patch it --
    # the same idiom test_narrate.py uses.
    narrate_mod = sys.modules["umbra_py.narrate"]

    picked_pair = [
        UmbraItem(id="p2", properties={"datetime": "2024-03-01T00:00:00Z"}),
        UmbraItem(id="p3", properties={"datetime": "2024-04-01T00:00:00Z"}),
    ]
    selection = {"index": 3, "earlier_id": "p2", "later_id": "p3", "changed_fraction": 0.5}

    def fake_best(items, **kwargs):
        assert len(list(items)) > 3  # only called for a long series
        return {"pair": picked_pair, "selection": selection}

    def fake_narrate(items, **kwargs):
        assert [it.id for it in items] == ["p2", "p3"]  # the picked pair
        return narrate_mod.ChangeNarration(
            item_ids=["p2", "p3"], period_start=None, period_end=None, summary="scanned"
        )

    monkeypatch.setattr(load, "best_change_interval", fake_best)
    monkeypatch.setattr(narrate_mod, "narrate", fake_narrate)

    renderer = serve.default_renderers(narrator=lambda messages: "{}").narrate
    series = [
        UmbraItem(id=f"p{i}", properties={"datetime": f"2024-0{i + 1}-01T00:00:00Z"})
        for i in range(5)
    ]
    payload = json.loads(renderer(series, serve.narrate_options({})))
    assert payload["summary"] == "scanned"
    assert payload["selected_interval"] == selection
