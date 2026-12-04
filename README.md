# ChattamAI — Kerala Building Rules Compliance RAG

A Retrieval-Augmented Generation system that helps LSGD engineers compare an
uploaded building plan against the **Kerala Building Rules (KBR)** and surface
potential violations. Built with **FastAPI** (API), **LangGraph** (compliance
workflow orchestration), **FAISS** (vector store), and pluggable model
providers: embeddings from **NVIDIA NIM** or **OpenAI**, and an analysis LLM from
**Google Gemini**, **Anthropic Claude**, **NVIDIA NIM** or an OpenAI-compatible
endpoint. You choose providers explicitly with `LLM_PROVIDER` and
`EMBEDDING_PROVIDER`.

## How it works

```
building plan (text/PDF)
        │
        ▼
┌──────────────────── LangGraph workflow ─────────────────────┐
│ 1. extract_facts  → pull regulated parameters                │
│ 2. retrieve       → one query per regulated topic, fused     │
│                     (FAISS cosine + BM25), graded for coverage│
│ 3. analyze        → LLM compares facts vs retrieved rules    │
│ 4. verify         → optional second LLM double-checks        │
│ 5. ground         → every citation checked against the rules │
│ 6. summarize      → engineer-friendly report                 │
└───────────────────────────────────────────────────────────────┘
```

If no rules are retrieved, the workflow short-circuits to an `insufficient`
branch rather than guessing.

## Retrieval

The rulebook is indexed and searched in a way that follows its own structure
(none of this needs an extra model call):

- **Structure-aware chunks.** Ingest recognises chapters, rules and tables
  (`CHAPTER IV`, `26. Exterior and Interior open air spaces`, `TABLE 4`) and
  never lets a chunk cross a rule boundary. Each chunk carries a citable
  `rule_id` (`Rule 26, Table 4`), its heading breadcrumb and its PDF page, and is
  embedded together with that breadcrumb so it can be found by the words of its
  headings. Running page footers are stripped.
- **Topic-aware multi-query retrieval.** A fact sheet covers many subjects
  (setbacks, FSI, parking, stairs…); one embedding of all of them lets one
  subject take every slot. The facts are split by regulated topic, each topic is
  queried in the rulebook's vocabulary ("setback" → "yards", "FAR" → "FSI"), all
  queries are embedded in **one** batch, and the rankings are combined with
  reciprocal-rank fusion and MMR de-duplication.
- **Coverage grading.** For every topic in the plan the response says whether a
  rule was retrieved (`retrieval.coverage`). A topic with no rule is a reported
  **gap**: the analyst is told not to invent a requirement for it and the report
  says it was not assessed. A keyword-only corrective pass runs first.
- **Citation grounding.** After the analysis, each finding's cited rule and
  required value are checked against the retrieved excerpts
  (`grounding.items[].status`: `grounded`, `partial`, `ungrounded`, `uncited`).
  Findings are flagged, never deleted.
- **Ask the rulebook.** `POST /api/rules/ask` answers a question from the
  indexed rules with verified `[n]` citations, and abstains
  (`abstained: true`) when the rules do not cover it.

`RETRIEVAL_STRATEGY=simple` restores the single hybrid query;
`STRUCTURED_CHUNKING=0` restores flat chunks (re-ingest with `rebuild`).

Measure it offline (deterministic, no keys) against the bundled rulebook:

```bash
python scripts/eval_retrieval.py -v      # recall@k / MRR per index and strategy
```

| Index | Strategy | recall@8 | MRR |
| --- | --- | --- | --- |
| flat chunks | single query (previous) | 0.78 | 0.51 |
| structured | single query | 0.78 | 0.68 |
| structured | topic-aware (default) | **0.96** | **0.86** |

These numbers use a hashed bag-of-words embedder, so they measure chunking,
query decomposition and fusion, not a real embedding model. Run with
`--provider configured` to evaluate with your own provider.

## What's in this build

- **Hybrid index** — embeddings are L2-normalized and stored in a FAISS
  inner-product index (cosine similarity) alongside a BM25 keyword index; the
  two are fused into one score (higher = better). A `MIN_SCORE` threshold drops
  weak matches, every chunk carries a `rule_id`, and ingest is **idempotent**
  (content-hash dedup) with an optional `rebuild` flag to start fresh.
- **Async pipeline + in-process caches** — `RAGSystem.acheck` runs the same
  graph asynchronously, and two TTL caches cut latency/cost: a query-embedding
  cache (`EmbeddingCache`) and an analyze-step memo that skips the analysis LLM
  on an identical re-check. Retriever facts are embedded once and reused.
- **Plumbing** — Claude/OpenAI clients are built with configurable timeouts and
  retries (`LLM_TIMEOUT`, `LLM_MAX_RETRIES`); large ingests are split into
  embedding batches (`EMBEDDING_BATCH_SIZE`).
- **Auth (opt-in, off by default)** — JWT auth is wired up: `POST
  /auth/register`, `POST /auth/login` (+ `/auth/login/json`), and `GET
  /auth/me`. Passwords are bcrypt-hashed; users live in a SQLAlchemy DB. When
  `AUTH_REQUIRED` is truthy, `POST /api/ingest` and `POST /api/check` require a
  bearer token. The credential-less smoke test on `/api/health` always passes.
- **KBR downloader** — `python -m scripts.fetch_kbr --url <URL>` fetches rule
  documents into `KBR_DATA_DIR` (offline-safe; only uses the network when run).
- **Perf harness** — `python scripts/bench_check.py --checks N` runs an
  offline, keyless benchmark and reports p50/p95 latency plus the cache win.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # choose providers and set their API keys
```

Provider selection (set both explicitly; see `.env.example`):
- `EMBEDDING_PROVIDER` = `nim` (needs `NVIDIA_API_KEY`) or `openai` (needs `OPENAI_API_KEY`).
- `LLM_PROVIDER` = `gemini` (`GEMINI_API_KEY`), `anthropic` (`ANTHROPIC_API_KEY` or
  `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_BASE_URL`), `nim` (`NVIDIA_API_KEY`) or `openai`.
- Placeholder credentials such as `none`, `null` or an empty string are treated as
  *unset*, so infrastructure templates that inject them cannot select a provider.
- Switching `EMBEDDING_PROVIDER` changes the vector dimension, so the index is
  discarded on the next start and rebuilt by the startup ingest (needs `AUTO_INGEST`
  on, the default; otherwise call `/api/ingest`).
- `VECTOR_STORE_PROVIDER` = `faiss` (default; in-process index in `INDEX_DIR`) or
  `pinecone` (needs `PINECONE_API_KEY`; `PINECONE_INDEX` is created when missing).
  With Pinecone the chunk text is stored beside each vector, so a container with
  an empty `INDEX_DIR` restores the index from Pinecone instead of re-embedding.
  Hybrid scoring (dense + BM25) is the same with either backend.
- `KBR_DATA_DIR` — folder of KBR PDFs/text (default `./data/kbr`)

Tunables with sane defaults (see `.env.example` for the full list): `MIN_SCORE`,
`TOP_K`, `RETRIEVAL_STRATEGY`, `STRUCTURED_CHUNKING`, `CHUNK_SIZE`/`CHUNK_OVERLAP`, the cache `*_TTL`/`*_MAXSIZE` knobs,
`EMBEDDING_BATCH_SIZE`, `LLM_TIMEOUT`/`LLM_MAX_RETRIES`, and the auth settings
(`SECRET_KEY`, `AUTH_REQUIRED`, `ADMIN_KEY`, `TIME_OUT`).

## First boot, health and readiness

On start the app copies the bundled KBR documents into `KBR_DATA_DIR` if it holds
none (it never overwrites your files) and, when embeddings are configured and the
index is empty, builds the index in a background thread (`AUTO_INGEST=0` turns
this off). The server accepts requests immediately; use the probes to know when
it is usable:

| Endpoint | Meaning |
| --- | --- |
| `GET /api/health/live` | Process is up (never touches providers or the index). |
| `GET /api/health` | Always 200. `status` is `ok` only when embeddings, the LLM, a non-empty index and the database are ready; otherwise `degraded` with a human-readable `issues` list. |
| `GET /api/health/ready` | Same body, but **503** unless `status` is `ok`. Use for deploy gates and readiness probes. |

Unknown `/api/*` and `/auth/*` paths return a JSON 404 (never the web app).

## Run

```bash
uvicorn app.main:app --reload
# docs at http://127.0.0.1:8000/docs
```

## Usage

1. **(Optional) Fetch the rules** — download KBR documents into `KBR_DATA_DIR`:
   ```bash
   # e.g. the official KPBR 2019 gazette copy (already bundled in data/kbr)
   python -m scripts.fetch_kbr --url https://lsgd.kerala.gov.in/wp-content/uploads/lsgd_orders_pdf/gz20191108_24872.pdf
   # or: KBR_SOURCE_URLS="https://.../a.pdf,https://.../b.txt" python -m scripts.fetch_kbr
   ```
   Official amendments are fetched for you: the amendment sync (Knowledge page,
   `/api/amendments`) checks LSGD's gazette notifications and the Sanketham
   portal, and stages new notifications for an admin to approve
   (`app/amendments/sources.py` lists the verified sources).
2. **Ingest the rules** (chunks, embeds, builds the vector index; idempotent —
   add `{"rebuild": true}` to reindex from scratch):
   ```bash
   curl -X POST http://127.0.0.1:8000/api/ingest
   ```
3. **Check a plan** (text):
   ```bash
   curl -X POST http://127.0.0.1:8000/api/check \
     -H "Content-Type: application/json" \
     -d '{"plan_text": "3-floor building, 12m tall, 1m front setback"}'
   ```
   Or upload a file:
   ```bash
   curl -X POST http://127.0.0.1:8000/api/check/upload -F "file=@plan.pdf"
   ```
4. **Health**: `GET /api/health`

### Sign-up form

The web app has a `/register` page (linked from the sign-in screen). It creates an
account with an email and a password (8+ characters, a letter and a number), then
sends the user to sign in. Whether it is offered depends on the backend:

- `ADMIN_KEY` unset: registration is open.
- `ADMIN_KEY` set (the Azure template always sets one): registration needs the
  `X-Admin-Key` header, so the form shows "by invitation only" and the link is hidden.
  Set `ALLOW_SELF_REGISTRATION=true` (Bicep: `allowSelfRegistration`) to open public
  sign-up. Think first: every account can trigger LLM and embedding calls, and the
  rate limit is per IP only.

Emails are trimmed and lower-cased, so `A@x.com` and `a@x.com` are one account.
`GET /auth/config` exposes `registration_open`, `totp_required` and `google_enabled`.

### Auth (optional)

Registration/login are available out of the box; protecting the RAG routes is
opt-in. With `AUTH_REQUIRED=true`:
```bash
# register (needs X-Admin-Key header only if ADMIN_KEY is set)
curl -X POST http://127.0.0.1:8000/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email": "eng@example.com", "password": "secret"}'
# login -> bearer token
TOKEN=$(curl -s -X POST http://127.0.0.1:8000/auth/login/json \
  -H "Content-Type: application/json" \
  -d '{"email": "eng@example.com", "password": "secret"}' | jq -r .access_token)
# call a protected route
curl -X POST http://127.0.0.1:8000/api/check \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{"plan_text": "3-floor building, 12m tall, 1m front setback"}'
```

## Benchmark (offline, no keys)

```bash
python scripts/bench_check.py --checks 20          # human summary
python scripts/bench_check.py --checks 20 --json   # machine-readable
```
Runs N compliance checks against a fakes-backed `RAGSystem` (no OpenAI/Anthropic
keys, no network) and prints p50/p95 latency plus the latency/cost win from the
embedding cache + analysis memo versus an uncached baseline.

## Layout

```
app/
  main.py            FastAPI app + lifespan init (mounts RAG + auth routers; init_db)
  config.py          env-based settings
  schemas.py         request/response models
  routes/
    rag.py           /api/ingest (+rebuild), /api/check, /api/check/upload,
                     /api/check/plan-ocr (opt-in OCR), /api/health
    auth.py          /auth/register, /auth/login(/json), /auth/me + JWT dependencies
  rag/
    embeddings.py    EmbeddingProvider + OpenAI impl + EmbeddingCache
    vectorstore.py   rule store: dense (cosine) + BM25 hybrid scoring, dedup/rebuild
    vector_backends.py  where vectors live: FAISS (default) or Pinecone (REST)
    ingestion.py     KBR + plan loaders, sentence-aware chunking, rule_id extraction
    llm.py           LLM clients (Gemini, Anthropic, NIM, OpenAI-compatible)
    prompts.py       prompt templates
    graph.py         LangGraph workflow (sync + async) with per-node telemetry
    system.py        RAGSystem (wires it all together) + AnalysisMemo
  bootstrap.py       first-boot KBR seeding + background auto-ingest
  services/          SQLAlchemy auth/user store and report persistence
scripts/
  fetch_kbr.py       download KBR documents into KBR_DATA_DIR
  bench_check.py     offline perf harness
data/kbr/            drop Kerala Building Rules documents here
data/index/          generated FAISS index (rules.faiss) + rules_meta.json
                     (pinecone_meta.json: local cache of a Pinecone index)
```

For a **line-referenced map of every function and where it lives** (full-system
flowchart, call graph, and extension/test seams), see
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Production Deployment

- **Microsoft Azure (Container Apps) — primary target**: one container serves the API and the web app. `infra/main.bicep` provisions it; `.github/workflows/deploy-azure.yml` deploys the commit that passed CI and only succeeds once `/api/health/ready` returns `ok`. Set `LLM_PROVIDER` / `EMBEDDING_PROVIDER` and the matching key. Keep `maxReplicas` at 1: the SQLite database, FAISS index and rate limiter are per-replica. See [docs/DEPLOYMENT_AZURE.md](docs/DEPLOYMENT_AZURE.md).
- **Fly.io + Vercel + Cloudflare (Option A) — optional, not the active deployment**: `fly.toml` and `cloudflare/wrangler.toml` are templates (e.g. `BACKEND_ORIGIN` is a placeholder). A Vercel frontend needs `VITE_API_URL` pointing at a reachable HTTPS backend; there is no offline demo mode. See [docs/DEPLOYMENT_OPTION_A.md](docs/DEPLOYMENT_OPTION_A.md).

## Production & Security Hardening

- **CORS Hardening**: Configurable via `CORS_ORIGINS` (defaults to local dev endpoints; set to your specific production origins e.g. `https://chattamai.vercel.app`).
- **Security Headers & CSP**: Built-in HTTP middleware injects `Content-Security-Policy`, `Strict-Transport-Security`, `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, and `Referrer-Policy: strict-origin-when-cross-origin`.
- **Authentication**: Supports JWT token auth, TOTP 2-Factor Authentication, and Google OAuth 2.0 / OpenID Connect federation.
- **Upload Validation**: Enforces 25MB file size caps and `%PDF-` magic header bytes validation.
- **Rate Limiting**: Protects sensitive endpoints (`/auth/*`, `/api/check`, `/api/v2/*`) with configurable per-IP rate limits (`RATE_LIMIT_PER_MINUTE`). Limits are in memory and per replica. The client IP comes from `X-Forwarded-For` only when `TRUSTED_PROXY_COUNT` says how many proxies sit in front (the Docker image sets 1 for Azure ingress; use 2 if a Cloudflare Worker proxies to it; the default 0 ignores the header because clients can forge it).

## Limitations

- Analysis depends on what rules were ingested and retrieved; always have an
  engineer review the output before acting on it.
- Ensure production deployments set a cryptographically secure `SECRET_KEY` and define appropriate `CORS_ORIGINS`.
