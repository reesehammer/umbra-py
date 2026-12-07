"""Hosted API keys: request one, or list, revoke, and export on the host.

``request`` calls ``POST /keys`` on the hosted API and prints the secret
once. ``list``, ``revoke``, and ``export`` read ``api-keys.db`` beside the
catalog index. There is no HTTP admin route. None of them print the hash
or the secret except ``request``, which prints the secret once.
"""

from __future__ import annotations

import csv
import io
import json
import urllib.error
import urllib.request

import click

from ..api_keys import SignupError, keys_path_for, signup_from_mapping
from ..exceptions import UmbraError
from . import _shared
from ._root import cli

_DEFAULT_BASE = "https://api.umbra-py.space"


@cli.group()
def keys() -> None:
    """Request a hosted API key, or list, revoke, and export keys on the host.

    ``request`` talks to the hosted API. ``list``, ``revoke``, and
    ``export`` read the key database beside the catalog index. They do not
    print the hash. ``request`` prints the secret once.
    """


def _open_store(db_path: str | None):
    from ..api_keys import ApiKeyStore

    path = keys_path_for(_shared._index_path(db_path))
    if not path.is_file():
        return path, None
    return path, ApiKeyStore(path)


@keys.command("request")
@click.option("--email", required=True, help="Contact email. Required by POST /keys.")
@click.option("--name", default=None, help="Optional name, one printable line.")
@click.option("--organization", default=None, help="Optional organization, one printable line.")
@click.option("--intended-use", default=None, help="Optional intended use, one printable line.")
@click.option(
    "--base-url",
    default=_DEFAULT_BASE,
    show_default=True,
    help="Hosted API origin. The request is POST {base}/keys.",
)
def keys_request(
    email: str,
    name: str | None,
    organization: str | None,
    intended_use: str | None,
    base_url: str,
) -> None:
    """Request a key from the hosted API. Prints the secret once."""
    payload: dict[str, str] = {"email": email}
    if name:
        payload["name"] = name
    if organization:
        payload["organization"] = organization
    if intended_use:
        payload["intended_use"] = intended_use
    try:
        signup_from_mapping(payload)
    except SignupError as exc:
        raise click.ClickException(str(exc)) from exc
    origin = base_url.rstrip("/")
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"{origin}/keys",
        data=body,
        method="POST",
        headers={"content-type": "application/json", "accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
            status = getattr(response, "status", 200)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        try:
            message = json.loads(detail).get("message") or detail
        except json.JSONDecodeError:
            message = detail or exc.reason
        raise click.ClickException(f"HTTP {exc.code}: {message}") from exc
    except urllib.error.URLError as exc:
        raise click.ClickException(f"Could not reach {origin}/keys: {exc.reason}") from exc
    if status != 201:
        raise click.ClickException(f"HTTP {status}: key was not issued.")
    try:
        issued = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise click.ClickException("The host did not return JSON.") from exc
    secret = issued.get("key") if isinstance(issued, dict) else None
    if not isinstance(secret, str) or not secret:
        raise click.ClickException("The host did not return a key.")
    click.echo(secret)
    created = issued.get("created_at") if isinstance(issued, dict) else None
    if isinstance(created, str):
        click.echo(f"created {created}", err=True)


@keys.command("list")
@click.option(
    "--db",
    "db_path",
    default=None,
    help="Catalog index the key database sits beside (default: $UMBRA_INDEX_DB or "
    "the shared index path). The file is api-keys.db in that directory.",
)
def keys_list(db_path: str | None) -> None:
    """Print email, created date, and status. No hashes."""
    _path, store = _open_store(db_path)
    if store is None:
        click.echo("No API keys.")
        return
    rows = store.list_public()
    if not rows:
        click.echo("No API keys.")
        return
    click.echo("email\tcreated_at\tstatus")
    for row in rows:
        status = "revoked" if row["revoked"] else "active"
        click.echo(f"{row['email']}\t{row['created_at']}\t{status}")


@keys.command("revoke")
@click.argument("email")
@click.option(
    "--created",
    "created_at",
    default=None,
    help="created_at from `umbra keys list`. Required when the email has more than one active key.",
)
@click.option(
    "--db",
    "db_path",
    default=None,
    help="Catalog index the key database sits beside (default: $UMBRA_INDEX_DB or "
    "the shared index path). The file is api-keys.db in that directory.",
)
def keys_revoke(email: str, created_at: str | None, db_path: str | None) -> None:
    """Revoke an active key by email. Does not print the hash."""
    path, store = _open_store(db_path)
    if store is None:
        raise click.ClickException(f"No API key database at {path}.")
    try:
        revoked = store.revoke(email, created_at=created_at)
    except UmbraError as exc:
        raise click.ClickException(str(exc)) from exc
    for record in revoked:
        click.echo(f"revoked {record.email} created {record.created_at}")


@keys.command("export")
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["csv", "json"]),
    default="csv",
    show_default=True,
    help="csv or json. Neither includes the hash or the secret.",
)
@click.option(
    "--db",
    "db_path",
    default=None,
    help="Catalog index the key database sits beside (default: $UMBRA_INDEX_DB or "
    "the shared index path). The file is api-keys.db in that directory.",
)
def keys_export(fmt: str, db_path: str | None) -> None:
    """Write keys as CSV or JSON. No hash or secret.

    Host only. The file has the email, the created date, status, and the
    optional name, organization, and intended use. It does not have the
    hash, the secret, or the sign-up network.
    """
    _path, store = _open_store(db_path)
    rows = [] if store is None else [_export_row(row) for row in store.list_public()]
    if fmt == "json":
        click.echo(json.dumps(rows, indent=2))
        return
    buffer = io.StringIO()
    writer = csv.DictWriter(
        buffer,
        fieldnames=["email", "created_at", "status", "name", "organization", "intended_use"],
        lineterminator="\n",
    )
    writer.writeheader()
    writer.writerows(rows)
    click.echo(buffer.getvalue(), nl=False)


def _export_row(row: dict) -> dict[str, str]:
    return {
        "email": row["email"],
        "created_at": row["created_at"],
        "status": "revoked" if row["revoked"] else "active",
        "name": row["name"] or "",
        "organization": row["organization"] or "",
        "intended_use": row["intended_use"] or "",
    }
