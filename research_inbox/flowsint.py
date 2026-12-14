"""Export selected research evidence as a Flowsint V1 sketch import file.

The output is the node-link JSON that Flowsint's "Import entities" sheet
accepts (flowsint-core ``imports/json/parse_json.py`` at tag v1.2.15). Only
source URLs leave this module: one ``website`` node per unique URL and no
edges. Evidence IDs, locators, quotes and every other input key stay out.

Flowsint stores a website's URL as a pydantic ``HttpUrl`` and uses it as the
node label, so the URLs here are normalized the same way (lowercase scheme and
host, IDNA host, default port dropped, ``/`` for an empty path, dot segments
resolved, non-ASCII percent-encoded). Without that, ``https://a.org`` and
``https://a.org/`` would show up twice in the import preview.
"""

import ipaddress
from urllib.parse import urlsplit

from pydantic import HttpUrl


def export_sources(evidence: list[dict]) -> dict:
    """Return Flowsint import JSON with one website node per unique source URL.

    Raises ValueError, naming the item's position, for a URL that is not a
    public http(s) URL. Fragments are dropped; duplicate URLs keep their first
    position.
    """
    urls = {}
    for index, item in enumerate(evidence):
        url = item.get("url") if isinstance(item, dict) else None
        if not url or not isinstance(url, str):
            raise ValueError(f"evidence[{index}]: url must be a string")
        try:
            urls[normalize_public_http_url(url)] = None
        except ValueError:
            raise ValueError(f"evidence[{index}]: expected a public HTTP(S) URL") from None
    return {
        "nodes": [{"type": "website", "label": url} for url in urls],
        "edges": [],
    }


def normalize_public_http_url(url: str) -> str:
    # Drop the fragment: it never names a different source, and a text
    # fragment (#:~:text=...) would carry the quote into the export.
    url = url.strip().split("#", 1)[0]
    if any(c.isspace() or ord(c) < 0x20 or c == "\\" for c in url):
        raise ValueError("url must not contain whitespace, control characters or backslashes")
    parts = urlsplit(url)
    if not parts.hostname or parts.username is not None:
        raise ValueError("Expected host without credentials")
    canonical = HttpUrl(url)
    host = canonical.host.strip("[]").rstrip(".")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if "." not in host or host.endswith((".localhost", ".local", ".internal")):
            raise ValueError("Non-public host") from None
    else:
        if not address.is_global or address.is_multicast:
            raise ValueError("Non-public IP address")
    return str(canonical)
