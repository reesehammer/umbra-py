"""The replace-crawler docs, snippets, and daily canary stay on one copy.

``docs/replace-crawler.md`` includes the programs in
``docs/examples/replace_crawler/``. The workflow runs
``scripts/replace_crawler_canary.py``, which executes those files. These
tests lock that wiring, the query parameters checked against ``/search``,
and the v2 key rules. They do not call the network.
"""

from __future__ import annotations

import ast
import importlib.util
import os
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from umbra_py.models import ASSET_KEYS

ROOT = Path(__file__).resolve().parents[1]
SNIPPETS = ROOT / "docs" / "examples" / "replace_crawler"
PAGE = ROOT / "docs" / "replace-crawler.md"
WORKFLOW = ROOT / ".github" / "workflows" / "replace-crawler-canary.yml"
PARQUET_URL = (
    "https://github.com/reesehammer/umbra-py/releases/download/"
    "catalog-index/umbra-open-data.parquet"
)


def _load_canary():
    path = ROOT / "scripts" / "replace_crawler_canary.py"
    spec = importlib.util.spec_from_file_location("replace_crawler_canary", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


canary = _load_canary()


def test_snippet_filenames_do_not_shadow_imports():
    """Running a snippet puts its directory first on sys.path.

    A file named ``http.py`` is imported as the stdlib ``http`` package, and
    ``pystac_client.py`` hides the installed client. The names stay off those
    modules.
    """
    names = {path.stem for path in SNIPPETS.glob("*.py")}
    assert names.isdisjoint({"http", "urllib", "json", "duckdb", "pystac_client"})


def test_docs_include_the_snippet_files_the_canary_runs():
    page = PAGE.read_text(encoding="utf-8")
    for path in (canary.HTTP_SNIPPET, canary.PYSTAC_SNIPPET, canary.DUCKDB_SNIPPET):
        assert path.is_file(), path
        rel = path.relative_to(ROOT).as_posix()
        assert f'--8<-- "{rel}"' in page
        ast.parse(path.read_text(encoding="utf-8"))
    document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    step = document["jobs"]["canary"]["steps"][-2]
    assert step["run"] == "python scripts/replace_crawler_canary.py"


def test_workflow_is_a_daily_dispatchable_canary():
    document = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # PyYAML 1.1 parses a bare `on:` key as boolean true.
    triggers = document["on"] if "on" in document else document[True]
    assert triggers["schedule"][0]["cron"] == "17 11 * * *"
    assert triggers["workflow_dispatch"] is None
    assert document["jobs"]["canary"]["runs-on"] == "ubuntu-24.04"
    assert document["permissions"]["issues"] == "write"
    failure = document["jobs"]["canary"]["steps"][-1]
    assert failure["if"] == "failure()"
    assert 'gh issue create --title "Replace-crawler canary failed"' in failure["run"]
    assert "gh issue comment" in failure["run"]


def test_page_shows_the_encoded_intersects_example():
    page = PAGE.read_text(encoding="utf-8")
    assert "umbra-gec" in page
    assert "product_types=GEC" in page
    assert "urlencode" in page
    assert '{"type": "Point", "coordinates": [85.52, 28.29]}' in page
    assert "--data-urlencode" in page


def test_page_names_every_v2_asset_key_and_the_parquet_url():
    page = PAGE.read_text(encoding="utf-8")
    for key in ASSET_KEYS:
        assert f"`{key}`" in page
    assert "`umbra-py:filename`" in page
    assert PARQUET_URL in page
    assert "https://api.umbra-py.space/" in page


def test_canary_key_list_matches_the_schema():
    assert canary.V2_BASE_KEYS == ASSET_KEYS


def test_snippets_use_the_verified_search():
    http = (SNIPPETS / "get_search.py").read_text(encoding="utf-8")
    assert canary.search_url(http) == (
        "https://api.umbra-py.space/search"
        "?bbox=85.49,28.26,85.56,28.32"
        "&datetime=2026-09-01/.."
        "&product_types=GEC"
        "&collections=umbra-open-data"
        "&limit=5"
    )
    assert '["gec"]' in http

    pystac = (SNIPPETS / "pystac_search.py").read_text(encoding="utf-8")
    assert "bbox=[85.49, 28.26, 85.56, 28.32]" in pystac
    assert 'datetime="2026-09-01/.."' in pystac
    assert '"product_types": {"in": ["GEC"]}' in pystac
    assert 'collections=["umbra-open-data"]' in pystac
    assert 'item.assets["gec"].href' in pystac

    duck = (SNIPPETS / "duckdb_gec.py").read_text(encoding="utf-8")
    assert canary.parquet_url(duck) == PARQUET_URL
    assert "assets.gec.href" in duck
    assert "bbox.xmin" in duck and "bbox.xmax" in duck
    assert "bbox.ymin" in duck and "bbox.ymax" in duck
    assert "CAST(datetime AS DATE) >= DATE '2026-09-01'" in duck


def test_href_and_v2_assertions():
    href = (
        "https://s3.us-west-2.amazonaws.com/umbra-open-data-catalog/"
        "sar-data/tasks/x/2026-09-02_GEC.tif"
    )
    assert canary.assert_hrefs([href], label="t") == [href]
    with pytest.raises(SystemExit):
        canary.assert_hrefs([], label="t")
    with pytest.raises(SystemExit):
        canary.assert_hrefs(["http://example.com/a.tif"], label="t")
    with pytest.raises(SystemExit):
        canary.assert_hrefs(
            ["https://example.com/prod-prod-processed/a.tif"],
            label="t",
        )

    assert canary.is_v2_asset_key("gec")
    assert canary.is_v2_asset_key("gec_2")
    assert canary.is_v2_asset_key("csi_sidd")
    assert canary.is_v2_asset_key("file_json")
    assert not canary.is_v2_asset_key("2026-09-02_UMBRA-07_GEC.tif")
    assert not canary.is_v2_asset_key("thumbnail")
    assert canary.is_allowed_search_asset_key("thumbnail")
    assert canary.is_allowed_search_asset_key("gec")
    assert not canary.is_allowed_search_asset_key("2026-09-02_UMBRA-07_GEC.tif")

    feature = {
        "id": "abc",
        "properties": {"umbra-py:asset_schema": 2},
        "assets": {
            "gec": {"href": href, "umbra-py:filename": "2026-09-02_GEC.tif"},
            "sicd": {"href": "https://example.com/a.nitf"},
        },
    }
    assert canary.assert_v2_features([feature]) == [href]
    with_thumbnail = {
        "id": "abc",
        "properties": {"umbra-py:asset_schema": 2},
        "assets": {
            "gec": {"href": href, "umbra-py:filename": "2026-09-02_GEC.tif"},
            "thumbnail": {
                "href": "https://api.umbra-py.space/artifacts/thumbnail/abc.png",
                "type": "image/png",
                "roles": ["thumbnail"],
                "title": "Baked SAR quicklook thumbnail",
            },
        },
    }
    assert canary.assert_v2_features([with_thumbnail]) == [href]
    broken = {
        "id": "abc",
        "properties": {"umbra-py:asset_schema": 2},
        "assets": {"2026_GEC.tif": {"href": href, "umbra-py:filename": "x.tif"}},
    }
    with pytest.raises(SystemExit, match="asset keys are not v2"):
        canary.assert_v2_features([broken])
    filename_and_thumbnail = {
        "id": "abc",
        "properties": {"umbra-py:asset_schema": 2},
        "assets": {
            "2026_GEC.tif": {"href": href, "umbra-py:filename": "x.tif"},
            "thumbnail": {
                "href": "https://api.umbra-py.space/artifacts/thumbnail/abc.png",
                "type": "image/png",
            },
        },
    }
    with pytest.raises(SystemExit, match="asset keys are not v2"):
        canary.assert_v2_features([filename_and_thumbnail])
    thumbnail_only = {
        "id": "abc",
        "properties": {"umbra-py:asset_schema": 2},
        "assets": {
            "thumbnail": {
                "href": "https://api.umbra-py.space/artifacts/thumbnail/abc.png",
                "type": "image/png",
            }
        },
    }
    with pytest.raises(SystemExit, match="no gec asset"):
        canary.assert_v2_features([thumbnail_only])


def test_snippets_do_not_send_the_smoke_header_themselves():
    for path in SNIPPETS.glob("*.py"):
        assert "X-Umbra-Smoke" not in path.read_text(encoding="utf-8")
    page = PAGE.read_text(encoding="utf-8")
    assert "X-Umbra-Smoke" not in page


def test_fetch_json_sends_the_smoke_header(monkeypatch):
    seen = {}

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return b'{"features": []}'

    def urlopen(request, timeout=60):
        seen["header"] = request.get_header("X-umbra-smoke")
        return _Response()

    monkeypatch.setattr(canary.urllib.request, "urlopen", urlopen)
    assert canary._fetch_json("https://api.umbra-py.space/search") == {"features": []}
    assert seen["header"] == "1"


def test_run_snippet_puts_the_smoke_hook_on_pythonpath(monkeypatch, tmp_path):
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["env"] = kwargs["env"]
        return SimpleNamespace(returncode=0, stdout="ok\n", stderr="")

    monkeypatch.setattr(canary.subprocess, "run", fake_run)
    script = tmp_path / "get_search.py"
    script.write_text("print('ok')\n", encoding="utf-8")
    assert canary.run_snippet(script) == ["ok"]
    first = seen["env"]["PYTHONPATH"].split(os.pathsep)[0]
    assert first == str(ROOT / "scripts" / "canary_sitecustomize")


def test_smoke_hook_tags_urllib_and_session_send():
    """The hook tags urllib and ``requests.Session.send``.

    pystac-client is not installed here. It calls ``session.send()`` with a
    prepared request, so this drives that method and stops inside the adapter.
    """
    requests = pytest.importorskip("requests")
    path = ROOT / "scripts" / "canary_sitecustomize" / "sitecustomize.py"
    spec = importlib.util.spec_from_file_location("canary_sitecustomize_hook", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    saved_open = urllib.request.OpenerDirector.open
    saved_send = requests.sessions.Session.send
    try:
        import httpx

        saved_httpx = httpx.Client.send
    except ImportError:
        httpx = None
        saved_httpx = None
    spec.loader.exec_module(module)
    seen: dict[str, str | None] = {}

    def adapter_send(self, request, **kwargs):
        seen["header"] = request.headers.get("X-Umbra-Smoke")
        response = requests.Response()
        response.status_code = 200
        response.url = request.url
        response.request = request
        return response

    from requests.adapters import HTTPAdapter

    saved_adapter = HTTPAdapter.send
    HTTPAdapter.send = adapter_send
    try:
        request, data = module.tag_urllib("https://api.umbra-py.space/search")
        assert data is None
        assert request.get_header("X-umbra-smoke") == "1"
        assert module.tag_headers({"Accept": "application/json"})["X-Umbra-Smoke"] == "1"
        assert urllib.request.OpenerDirector.open is not saved_open
        assert requests.sessions.Session.send is not saved_send

        session = requests.Session()
        prepared = requests.Request("GET", "https://example.test/search").prepare()
        session.send(prepared, stream=True, allow_redirects=False)
        assert seen["header"] == "1"

        seen.clear()
        kept = requests.Request("GET", "https://example.test/search").prepare()
        kept.headers["X-Umbra-Smoke"] = "already"
        session.send(kept, stream=True, allow_redirects=False)
        assert seen["header"] == "already"
    finally:
        urllib.request.OpenerDirector.open = saved_open
        requests.sessions.Session.send = saved_send
        HTTPAdapter.send = saved_adapter
        if httpx is not None:
            httpx.Client.send = saved_httpx


def test_duckdb_gate_waits_for_schema_v2():
    assert canary.duckdb_v2_ready({"version": "1.0.0"}, set()) is False
    assert (
        canary.duckdb_v2_ready(
            {"collections": {"umbra-open-data": {"umbra-py:asset_schema": 2}}},
            set(),
        )
        is True
    )
    assert canary.duckdb_v2_ready({"version": "1.0.0"}, {"gec"}) is True
    assert canary.duckdb_v2_ready(None, set()) is False
