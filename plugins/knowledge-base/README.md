# Knowledge Base (`bb-plugin-knowledge-base`)

A BB plugin that searches, reads and adds items in a Markdown knowledge base (a local Git repository on the BB server) from any project, thread, provider and machine.

## Tools and CLI

- Agent tools: `kb_search`, `kb_read`, `kb_topics`, `kb_add`.
- CLI: `bb kb search|read|topics|add|remove|index`.

## Settings

| Setting | Default | Description |
|---|---|---|
| `root` | `~/knowledge-base` | Knowledge base folder on the BB server (created empty on first use). |
| `semantic` | `false` | Enable hybrid semantic search (`mode: "hybrid"`). Disabled by default. |
| `searchBinary` | `""` | Path to an external `me-search` binary on the BB server. |
| `searchModel` | `""` | Path to a GGUF embedding model (e.g. `Qwen3-Embedding-0.6B-Q8_0.gguf`) on the BB server. |

## Hybrid Semantic Search

By default, `kb_search` runs word-based search only (`mode: "all-terms"`, `"any-term"`, or `"list"` for an empty query).

To enable hybrid search (words + meaning via Reciprocal Rank Fusion):

1. Provide a separate `me-search` daemon binary and a GGUF embedding model on the BB server.
2. Set `searchBinary` and `searchModel`, and switch `semantic` to `true` in the plugin settings.
3. Optionally pre-index the whole base with `bb kb index` (embeds missing chunks in batches of 4 and removes stale vectors). Items added later via `kb_add` are embedded automatically on the next search.

The plugin stores its own vector database (`vectors.db`) and Unix socket (`run/me-search.sock`) inside the plugin's BB data directory (`bb.storage`), never inside the knowledge base Git folder. If `searchBinary` or `searchModel` is missing, or the daemon fails, times out, or is busy, `kb_search` transparently falls back to word-based search without an error.

## Tests

```bash
npm test
npm run typecheck
```
