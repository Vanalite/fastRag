# fastRag status

_Updated: 2026-11-21 · Last commit: `58070f0` Add LLM-drafted reference questions with human review_

## Where we are

**v0.1 is built but not yet tried on real data.** All the code is in place. We are waiting on the pilot client's files and questions.

## Works today

- Document search: BM25 and vector search, merged, then reranked, with evidence signals
- Listings: spreadsheets become typed rows you can filter (prices, districts and areas are standardized)
- Access control inside SQL (customers see `public` content only)
- Vietnamese text handling (NFC, TCVN3 repair, word segmentation, matching without diacritics)
- Sync: upload, folder, web, Google Drive/Sheets; bulk import with a dry run
- Agent access: HTTP API, MCP server, DeepSeek Harness tools
- Quality checks: `eval`, `calibrate`, `compare`, LLM-drafted questions that a person approves
- Admin page at `/admin`, Docker Compose, CI, about 127 tests

## Not proven yet

- Google Drive connector against a real account (tested with a mock only)
- OCR through a vision model, docling parsing, hosted Cohere/Jina rerankers
- Latency against the 300 ms customer target with a real hosted reranker

## Blocked on

- **Pilot data:** about 20 sample files and about 30 real customer questions (design log D4)
- **Q12:** what counts as "good enough to launch", and who maintains the questions

## Next up

1. **Get the pilot files and questions** ← the current priority. It is blocked on the client.
2. Load them, build the first reference set, then run `fastrag eval` alongside a RAGFlow baseline.
3. Benchmark embedding and reranker pairs, run `fastrag calibrate`, and choose the hosted reranker.

**Not blocked, can start now:** verify the Google Drive connector with a real service account.

---
Details: decisions are in [`docs/design-log.md`](docs/design-log.md) and operations in [`docs/operations.md`](docs/operations.md). Refresh this file with `/project-status`.
