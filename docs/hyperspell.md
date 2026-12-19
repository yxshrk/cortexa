# Hyperspell

[Hyperspell](https://docs.hyperspell.com/) connects to a team's Slack, Google Drive and Notion and indexes them. Cortexa copies the documents into Postgres and searches them there; Hyperspell's own search adds results during a meeting if it answers within half a second.

Everything goes through [`services/hyperspell.py`](../backend/services/hyperspell.py), written against version **0.40** of the Python SDK.

## What we use

| SDK call | Used by |
|---|---|
| `integrations.connect(id, redirect_url)` | `POST /connect/start`: the OAuth link |
| `connections.list()`, `connections.revoke(id)` | `GET /connect/status`, `POST /connect/revoke` |
| `integrations.list()` | `GET /connect/integrations` |
| `memories.list(source, size, cursor)` | `POST /ingest/hyperspell`: what a source holds |
| `memories.get(id, source)` | `POST /ingest/hyperspell`: one whole document |
| `memories.search(query, max_results)` | `POST /context/query` |

The client is created with our API key and `user_id=projects.hyperspell_user_id`, so each project has its own connections. The SDK is synchronous, so calls run in threads.

## Source names

| Hyperspell | `context_source` in Postgres |
|---|---|
| `slack` | `slack` |
| `notion` | `notion` |
| `google_drive` | `drive` |

## Things to know

- **The document format changes between versions.** In 0.37 a document's text was a list of strings (`memories`). In 0.40 it is a tree of blocks (`document`), and there is no list. Our code was written for the first and read every document from the second as empty, without an error. The SDK is now pinned to 0.40, and `tests/test_ingest.py` runs the real SDK against a fake server.
- **Documents have no link of their own.** Only web pages have a typed URL. For the rest we look in the free-form `metadata`, so a document may have no link back to its source.
- **`memories.list` returns documents that are still being indexed.** We skip those until they are ready, but don't treat them as deleted.

## Connecting a source

1. The Connectors tab opens a popup straight away (browsers block popups opened later) and asks `/connect/start` for the OAuth link.
2. Hyperspell handles the OAuth, then sends the popup to `/connect/return`, which closes itself.
3. When the popup closes, the tab starts a sync. If popups are blocked, the same happens in the tab itself.
