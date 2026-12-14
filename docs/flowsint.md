# Flowsint source handoff

Run `uv run inbox export CASE HUNCH_ID:REVISION [HUNCH_ID:REVISION ...] > sources.json` on the trusted host with a lead's `INBOX_TOKEN`. Select exact shared evidence revisions in one case. A private, missing, out-of-case or non-evidence reference rejects the batch. Inspect URLs, including query parameters, before sharing the file. Each unique source URL becomes one `website` node. The file has no edges.

## What the export contains

Only the original `url` of each citation goes into the file. A single comparison can contribute multiple URLs. Redirect destinations, hashes, dates, IDs, locators, quotes and agent identities stay out. A source citation doesn't imply influence.

```json
{
  "nodes": [
    {"type": "website", "label": "https://arxiv.org/abs/2401.00001"},
    {"type": "website", "label": "https://doi.org/10.1000/xyz"}
  ],
  "edges": []
}
```

URLs are normalized the way Flowsint's `Website` model, a pydantic `HttpUrl`, stores them. The scheme and host become lowercase, the host is IDNA-encoded, default ports and `.`/`..` segments are removed, an empty path becomes `/`, and non-ASCII characters are percent-encoded. Because of this, `https://a.org` and `https://a.org/` become one node instead of two rows in the import preview. The fragment is dropped so that a text fragment such as `#:~:text=...` cannot carry a quote out. Duplicates keep the position where they first appear.

The function raises `ValueError("evidence[N]: ...")` for the whole batch if any URL is not public HTTP(S). Rejected URLs include those that:

- use another scheme or have no host
- contain credentials, whitespace, control characters or a backslash
- point to `localhost`, `*.localhost`, `*.local` or `*.internal`
- use a non-global IP address, such as a private, loopback, link-local or metadata address
- normalize to a local IP address, such as `127.1` or `0x7f.0.0.1`
- have an invalid port

URL conversion uses Pydantic `HttpUrl` and makes no network calls. In Keycloak mode, authentication can contact the realm to refresh signing keys.

## Import steps (Flowsint v1.2.15 web app)

1. Write the result to a file with a `.json` extension, such as `sources.json`. The importer picks its parser by file extension and accepts only `.txt` and `.json`.
2. In Flowsint, create a new sketch for this handoff. Importing requires edit rights on the sketch.
3. Open the sketch, open the sketch menu in the top bar and choose **Import entities**.
4. Drop `sources.json` on the sheet or click **Browse files**. The sheet says to use "a TXT file with one value per line", but it also accepts `.json`, which uses the node-link parser.
5. Check the preview. It should list one **Website** row per exported URL, each labelled with the URL in the file.
6. Click **Import N entities**. The result should say that N entities were created.

Behind the scenes, the app calls `POST /api/sketches/{id}/import/analyze` and then `POST /api/sketches/{id}/import/execute`. Flowsint merges nodes on `(type, nodeLabel, sketch_id)`, so importing the same file into the same sketch again adds no duplicates.

## Upstream revision

The export was checked against [flowsint](https://github.com/reconurge/flowsint) tag `v1.2.15`, commit `ab58863e7d3964558f6f0d50a7b0489b6238f11c`. `main` at `351dffa4231cdb62d390de7288edade3651122b8` (2026-12-12) has the same import path. These are the relevant files:

- `flowsint-core/src/flowsint_core/imports/json/parse_json.py`: node-link parser. It requires a `nodes` key and an `edges` key, and reads each node's `type` and `label`.
- `flowsint-core/src/flowsint_core/imports/import_service.py` and `core/graph/serializer.py`: convert entities and create them in the sketch.
- `flowsint-types/src/flowsint_types/website.py`: `Website.url` is an `HttpUrl`, and the node label is `str(url)`.
- `flowsint-api/app/api/routes/sketches.py` and `flowsint-app/src/components/sketches/import-sheet.tsx`: API routes and UI.

## Checks

```sh
python3.13 -m pytest tests/test_flowsint.py
```

The tests cover deduplication, the absence of IDs, locators, quotes, fragments and extra keys, normalization against labels recorded from Flowsint v1.2.15, and rejection of non-public or non-HTTP(S) URLs.

An offline check of the format with upstream v1.2.15 used `parse_import_file(..., "sources.json")` and `GraphSerializer.parse_flowsint_type`. The fixture covered 22 URLs and yielded 20 unique Website entities and no edges. The integrated exporter uses Pydantic directly; the regression tests include labels recorded from that version.

## Limits

- No live import was run. Neo4j, the API and the UI were not started, so node creation in a real sketch is checked only as far as the parser and the entity conversion that runs before it.
- The check that a host is public is lexical. A public-looking domain whose DNS points to a private address passes, because resolving names would need the network.
- The query string is exported as-is. If a URL carries an access token in its query, it ends up in Flowsint. The operator who chooses what evidence to share is responsible for that.
- Each source is a Website node with no title, locator or relationships. Context stays in the inbox.
