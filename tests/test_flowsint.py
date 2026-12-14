import json

import pytest

from research_inbox.flowsint import export_sources


def _evidence(url, n=0):
    return {"id": f"ev-{n}", "url": url, "locator": f"p. {n}", "quote": f"secret quote {n}"}


def test_exports_only_unique_source_urls_as_website_nodes():
    evidence = [
        _evidence("https://arxiv.org/abs/2401.00001", 1),
        _evidence("https://doi.org/10.1000/xyz", 2),
        _evidence("https://arxiv.org/abs/2401.00001", 3),
    ]

    assert export_sources(evidence) == {
        "nodes": [
            {"type": "website", "label": "https://arxiv.org/abs/2401.00001"},
            {"type": "website", "label": "https://doi.org/10.1000/xyz"},
        ],
        "edges": [],
    }


def test_export_carries_no_ids_locators_quotes_or_extra_keys():
    evidence = [
        {
            **_evidence("https://example.org/report#:~:text=secret%20quote", 7),
            "agent": "scout-agent",
        },
    ]

    raw = json.dumps(export_sources(evidence))

    assert "https://example.org/report" in raw
    for leaked in ("ev-7", "p. 7", "secret", "scout-agent", "#"):
        assert leaked not in raw


@pytest.mark.parametrize(
    ("urls", "label"),
    [
        # Expected labels are what Flowsint v1.2.15's Website model stores.
        (
            ["https://example.com", "https://example.com/", "HTTPS://Example.COM:443/"],
            "https://example.com/",
        ),
        (["HTTPS://EXAMPLE.com:443/A%7e?x=1"], "https://example.com/A%7e?x=1"),
        (["https://example.com/a/./b/../c"], "https://example.com/a/c"),
        (["https://bücher.de/ü?ä=1"], "https://xn--bcher-kva.de/%C3%BC?%C3%A4=1"),
        (["https://[2606:4700:0:0:0:0:0:1]/x"], "https://[2606:4700::1]/x"),
        (["https://example.com:8443"], "https://example.com:8443/"),
        (["https://example.com/p'q?r'=s"], "https://example.com/p'q?r%27=s"),
    ],
)
def test_labels_match_flowsint_url_normalization(urls, label):
    result = export_sources([_evidence(u, i) for i, u in enumerate(urls)])

    assert result["nodes"] == [{"type": "website", "label": label}]


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/file",
        "mailto:someone@example.com",
        "https:///no-host",
        "https://user:pw@example.com/",
        "https://localhost/x",
        "https://printer.local/",
        "http://127.0.0.1/",
        "http://127.1/",
        "http://0x7f.0.0.1/",
        "http://10.0.0.1/",
        "http://169.254.169.254/latest",
        "http://[::1]/",
        "https://example.com:99999/",
        "https://exa mple.com/",
        "https://example.com/a\\b",
    ],
)
def test_rejects_non_public_or_non_http_urls_naming_the_item(url):
    evidence = [_evidence("https://example.com/", 0), _evidence(url, 1)]

    with pytest.raises(ValueError, match=r"^evidence\[1\]: "):
        export_sources(evidence)


def test_rejects_missing_url():
    with pytest.raises(ValueError, match=r"^evidence\[0\]: url must be a string"):
        export_sources([{"id": "ev-1", "locator": "p. 1", "quote": "q"}])


def test_empty_selection_exports_an_empty_graph():
    assert export_sources([]) == {"nodes": [], "edges": []}
