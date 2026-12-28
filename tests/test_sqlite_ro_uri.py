"""Read-only SQLite file URIs for POSIX, Windows, and reserved path characters.

Offline. Windows layouts are checked with ``PureWindowsPath`` so the same
assertions run on Linux. Round-trips open a real database through
``sqlite3.connect(..., uri=True)``.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from umbra_py.index import CatalogIndex, _sqlite_ro_uri


def _write_marker_db(path: Path, marker: str = "ok") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.execute("INSERT INTO t VALUES (?)", (marker,))
        conn.commit()
    finally:
        conn.close()


def _read_marker(path: Path) -> str:
    conn = sqlite3.connect(_sqlite_ro_uri(path), uri=True)
    try:
        row = conn.execute("SELECT v FROM t").fetchone()
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("INSERT INTO t VALUES ('nope')")
    finally:
        conn.close()
    assert row is not None
    return str(row[0])


def test_posix_absolute_uri_uses_file_triple_slash(tmp_path):
    path = tmp_path / "catalog.db"
    uri = _sqlite_ro_uri(path)
    resolved = path.resolve()
    assert uri == f"{resolved.as_uri()}?mode=ro"
    assert uri.startswith("file:///")
    assert uri.endswith("?mode=ro")
    assert resolved.as_posix() in uri or resolved.as_posix().replace(" ", "%20") in uri


def test_relative_path_is_resolved_before_the_uri(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    relative = Path("catalog.db")
    uri = _sqlite_ro_uri(relative)
    assert uri == f"{(tmp_path / 'catalog.db').resolve().as_uri()}?mode=ro"
    assert "file:catalog.db" not in uri


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (r"C:\Users\me\catalog.db", "file:///C:/Users/me/catalog.db?mode=ro"),
        (r"C:\Users\me\a b\catalog.db", "file:///C:/Users/me/a%20b/catalog.db?mode=ro"),
        (
            r"C:\Users\me\a#b%c?d\catalog.db",
            "file:///C:/Users/me/a%23b%25c%3Fd/catalog.db?mode=ro",
        ),
        (r"c:\data\catalog.db", "file:///c:/data/catalog.db?mode=ro"),
        (r"\\server\share\catalog.db", "file://server/share/catalog.db?mode=ro"),
        (r"\\server\share\a b\catalog.db", "file://server/share/a%20b/catalog.db?mode=ro"),
    ],
)
def test_windows_paths_keep_the_drive_colon_and_encode_reserved_chars(raw, expected):
    uri = _sqlite_ro_uri(PureWindowsPath(raw))
    assert uri == expected
    assert "C%3A" not in uri
    assert "c%3A" not in uri
    path_part = uri.split("?", 1)[0]
    assert "#" not in path_part
    # A raw '?' in the path would start a second query; only ?mode=ro remains.
    assert uri.count("?") == 1


def test_posix_pure_path_with_reserved_characters():
    uri = _sqlite_ro_uri(PurePosixPath("/tmp/a b/c#d%e?f/catalog.db"))
    assert uri == "file:///tmp/a%20b/c%23d%25e%3Ff/catalog.db?mode=ro"


def test_relative_pure_windows_path_is_rejected():
    with pytest.raises(ValueError, match="absolute"):
        _sqlite_ro_uri(PureWindowsPath("catalog.db"))


@pytest.mark.parametrize(
    "dirname",
    ["plain", "a b", "a#b", "a%b", "100%done #1"],
)
def test_sqlite_round_trip_opens_special_character_paths(tmp_path, dirname):
    path = tmp_path / dirname / "catalog.db"
    _write_marker_db(path, marker=dirname)
    uri = _sqlite_ro_uri(path)
    path_part = uri.split("?", 1)[0]
    assert "#" not in path_part
    assert uri.count("?") == 1
    if " " in dirname:
        assert "%20" in uri
    if "#" in dirname:
        assert "%23" in uri
    if "%" in dirname:
        assert "%25" in uri
    assert _read_marker(path) == dirname


@pytest.mark.skipif(os.name == "nt", reason="Windows filenames cannot contain '?'")
def test_sqlite_round_trip_opens_question_mark_path(tmp_path):
    path = tmp_path / "a?b" / "catalog.db"
    _write_marker_db(path, marker="q")
    uri = _sqlite_ro_uri(path)
    assert "%3F" in uri
    assert uri.count("?") == 1
    assert _read_marker(path) == "q"


def test_readonly_catalog_index_round_trip_on_special_path(tmp_path):
    dirname = "a#b%c d" if os.name == "nt" else "a#b%c?d e"
    path = tmp_path / dirname / "catalog.db"
    path.parent.mkdir()
    with CatalogIndex(path) as idx:
        idx.set_meta("built_at", "2026-12-28")
        idx.commit()
    with CatalogIndex(path, readonly=True) as ro:
        assert ro.get_meta("built_at") == "2026-12-28"
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            ro.set_meta("watch:x", '{"seen": []}')
