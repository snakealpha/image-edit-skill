from __future__ import annotations

import json
import ipaddress
import os
import shutil
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID

from .config import setting
from .storage import EditError, install_new, staged_file

IMMICH_DEFAULT = "http://127.0.0.1:2283"
FILMS_DEFAULT = "http://127.0.0.1:8768"


def endpoint(value: str, suffix: str) -> str:
    value = value.rstrip("/")
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise EditError(f"Expected an HTTP(S) service base URL without a query, credentials or fragment: {value}")
    return value if parts.path.endswith(suffix) else value + suffix


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, location):
        return None


def private_host(base: str) -> bool:
    host = urlsplit(base).hostname or ""
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        host = host.rstrip(".")
        return "." not in host or host.endswith((".home.arpa", ".local"))


class Client:
    def __init__(self, base: str, *, key: str | None = None):
        self.base = base
        self.headers = {"x-api-key": key} if key else {}
        handlers = [NoRedirect()]
        if private_host(base):
            handlers.append(ProxyHandler({}))
        self.opener = build_opener(*handlers)

    def request(self, path: str, *, data=None, accept="application/json", timeout=30):
        if not path.startswith("/") or path.startswith("//"):
            raise EditError("Invalid service API route")
        headers = {**self.headers, "Accept": accept}
        body = None
        if data is not None:
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(self.base + path, headers=headers, data=body)
        try:
            return self.opener.open(request, timeout=timeout)
        except HTTPError as error:
            status = error.code
            error.close()
            hint = " Check the API key and its permissions." if status in {401, 403} else ""
            raise EditError(f"{request.get_method()} {path} returned HTTP {status}.{hint}") from error
        except URLError as error:
            raise EditError(f"Cannot reach {self.base}: {error.reason}") from error

    def json(self, path: str, *, data=None):
        with self.request(path, data=data) as result:
            try:
                return json.load(result)
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise EditError(f"Expected JSON from {path}") from error

    def download(self, path: str, destination: Path) -> None:
        with staged_file(destination) as temporary:
            with self.request(path, accept="*/*", timeout=180) as response, temporary.open("wb") as output:
                if response.headers.get_content_type() in {"text/html", "application/json"}:
                    raise EditError("The Immich original endpoint returned a document instead of image bytes")
                shutil.copyfileobj(response, output)
            if temporary.stat().st_size == 0:
                raise EditError("Immich returned an empty original file")
            install_new(temporary, destination)


def immich_client() -> Client:
    key = os.environ.get("IMMICH_API_KEY", "").strip()
    if not key and (filename := os.environ.get("IMMICH_API_KEY_FILE")):
        key = Path(filename).expanduser().read_text(encoding="utf-8-sig").strip()
    if not key or any(ord(character) < 33 or ord(character) > 126 for character in key):
        raise EditError("Set IMMICH_API_KEY or IMMICH_API_KEY_FILE for this Immich account")
    return Client(endpoint(setting("IMMICH_URL", IMMICH_DEFAULT), "/api"), key=key)


def films_client() -> Client:
    return Client(endpoint(setting("FILMS_MGR_URL", FILMS_DEFAULT), "/api/v1"))


def query(path: str, **params) -> str:
    return f"{path}?{urlencode(params)}"


def uuid(value: str) -> str:
    try:
        return str(UUID(value))
    except (TypeError, ValueError, AttributeError) as error:
        raise EditError(f"Expected an Immich UUID: {value!r}") from error


def asset_id(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme:
        if parts.scheme not in {"http", "https"}:
            raise EditError("Expected an Immich HTTP(S) photo URL")
        segments = parts.path.rstrip("/").split("/")
        if len(segments) < 2 or segments[-2] != "photos":
            raise EditError("Open the individual photo in Immich and use its URL or asset ID")
        value = segments[-1]
    return uuid(value)
