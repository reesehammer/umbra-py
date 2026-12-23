"""Hosted API keys: request one, or revoke and export on the host.

``request`` calls ``POST /keys`` on the hosted API and prints the secret
once. ``revoke`` and ``export`` read ``api-keys.db`` beside the catalog
index. There is no HTTP admin route. None of them print the hash or the
secret except ``request``, which prints the secret once.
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

_HOSTED_KEYS = "https://api.umbra-py.space/keys"


@cli.group()
def keys() -> None:
    """Request a hosted API key, or revoke and export keys on the host.

    ``request`` talks to the hosted API. ``revoke`` and ``export`` read the
    key database beside the catalog index. They do not print the hash.
    ``request`` prints the secret once.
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
def keys_request(
    email: str,
    name: str | None,
    organization: str | None,
    intended_use: str | None,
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
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        _HOSTED_KEYS,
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
        text = f"HTTP {exc.code}: {message}"
        if exc.code == 429:
            text = (
                f"{text} Anonymous use of the hosted API is limited. "
                "Retry this command after Retry-After, or wait and run "
                "`umbra keys request --email you@example.com` again."
            )
        raise click.ClickException(text) from exc
    except urllib.error.URLError as exc:
        raise click.ClickException(f"Could not reach {_HOSTED_KEYS}: {exc.reason}") from exc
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


@keys.command("revoke")
@click.argument("email", required=False)
@click.option(
    "--key-id",
    "key_id",
    default=None,
    help=(
        "key_id from `umbra keys export` (12 hex digits). Revokes that key. "
        "Two keys created in the same second have different ids."
    ),
)
@click.option(
    "--created",
    "created_at",
    default=None,
    help=(
        "created_at from `umbra keys export`. Selects one key when an email has "
        "more than one active key and the timestamps differ."
    ),
)
@click.option(
    "--db",
    "db_path",
    default=None,
    help="Catalog index the key database sits beside (default: $UMBRA_INDEX_DB or "
    "the shared index path). The file is api-keys.db in that directory.",
)
def keys_revoke(
    email: str | None,
    key_id: str | None,
    created_at: str | None,
    db_path: str | None,
) -> None:
    """Revoke one active key by email or by key id. Does not print the hash.

    Pass an email, or --key-id. --created selects among an email's keys when
    their timestamps differ. --key-id selects one key when they do not. An
    unknown id is an error.
    """
    if email is None and key_id is None:
        raise click.ClickException("Pass an email or --key-id.")
    path, store = _open_store(db_path)
    if store is None:
        raise click.ClickException(f"No API key database at {path}.")
    try:
        revoked = store.revoke(email, created_at=created_at, key_id=key_id)
    except UmbraError as exc:
        raise click.ClickException(str(exc)) from exc
    for record in revoked:
        click.echo(f"revoked {record.email} key_id {record.key_id} created {record.created_at}")


@keys.command("export")
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["csv", "json"]),
    default="csv",
    show_default=True,
    help="csv or json. Includes key_id. Neither includes the hash or the secret.",
)
@click.option(
    "--db",
    "db_path",
    default=None,
    help="Catalog index the key database sits beside (default: $UMBRA_INDEX_DB or "
    "the shared index path). The file is api-keys.db in that directory.",
)
def keys_export(fmt: str, db_path: str | None) -> None:
    """Write keys as CSV or JSON, including key_id. No hash or secret.

    Host only. The file has the email, the key id, the created date, status,
    and the optional name, organization, and intended use. It does not have
    the hash, the secret, or the sign-up network.
    """
    _path, store = _open_store(db_path)
    rows = [] if store is None else [_export_row(row) for row in store.list_public()]
    if fmt == "json":
        click.echo(json.dumps(rows, indent=2))
        return
    buffer = io.StringIO()
    writer = csv.DictWriter(
        buffer,
        fieldnames=[
            "email",
            "key_id",
            "created_at",
            "status",
            "name",
            "organization",
            "intended_use",
        ],
        lineterminator="\n",
    )
    writer.writeheader()
    writer.writerows(rows)
    click.echo(buffer.getvalue(), nl=False)


def _export_row(row: dict) -> dict[str, str]:
    return {
        "email": row["email"],
        "key_id": row["key_id"],
        "created_at": row["created_at"],
        "status": "revoked" if row["revoked"] else "active",
        "name": row["name"] or "",
        "organization": row["organization"] or "",
        "intended_use": row["intended_use"] or "",
    }
