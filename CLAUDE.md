# ChattamAI

Kerala Building Rules (KBR) compliance checker. Users upload a building plan (PDF/image); the
app extracts facts, retrieves KBR rules (FAISS + BM25), evaluates them (symbolic V2 engine +
LLM, optional second-LLM verifier) and produces reports. One container serves the FastAPI
API and the built React app on port 8000. Primary deployment: Azure Container Apps.

## Commands

```bash
# Backend (Python 3.9 locally, CI tests 3.10 and 3.12; keep code 3.9-compatible)
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q -m "not live_nvidia"          # offline; fakes + respx, no network
python scripts/eval_retrieval.py -v     # offline retrieval recall@k / MRR on the bundled rulebook
ruff check . && ruff format --check .   # CI pins ruff 0.14.5
uvicorn app.main:app --reload           # needs provider keys in .env

# Frontend
cd frontend && npm ci && npm test -- --run && npm run build
npm run dev                             # proxies /api and /auth to :8000
```

## Layout

- `app/config.py` single source of settings (`get_settings()`); env placeholders (`none`, empty) = unset.
- `app/main.py` app, middleware (security headers, rate limit), SPA fallback; lifespan builds `RAGSystem`, `init_db_safe`, background ingest.
- `app/bootstrap.py` first-boot KBR seeding + auto-ingest. `app/routes/` `rag.py` (v1 + health), `rag_v2.py`, `auth.py`.
- `app/rag/` graph, vector store, embeddings, LLM clients, OCR; `structure.py` (rule-aware chunking), `retrieval.py` (multi-query retriever), `lexicon.py` (KBR topics/synonyms), `grounding.py` (citation check), `qa.py` (rulebook Q&A), `vector_backends.py` (FAISS / Pinecone). `app/rules/` symbolic engine. `app/pdf_intel/` plan extraction. `app/amendments/` official-amendment sync (sources, fetcher, gazette parser, review flow). `app/services/` DB, TOTP, OAuth, reports.
- `frontend/src/data.js` the whole API layer (no mock data). Pages: `Applications` + `ApplicationCase` (panels in `components/application/`), quick check (`/new-check`) and report archive (`/reports`), Knowledge Base, Settings. `infra/main.bicep` + `.github/workflows/` deployment.
- `docs/ARCHITECTURE.md` has a function-level map.

## Behaviour that is easy to get wrong

- **Providers are explicit.** Set `LLM_PROVIDER` and `EMBEDDING_PROVIDER`; changing the embedding provider changes the vector dimension and the index is rebuilt. A saved index embedded by another model is rebuilt too (same dimension or not). NVIDIA embeddings (default `nvidia/nemotron-3.5-embed-1b`; `nemotron-3-embed-1b` was retired 2026-11-23) are asymmetric: index text with `embed()` (`input_type=passage`) and searches with `embed_query()` (`query`).
- **Vector backends hold vectors only.** `VECTOR_STORE_PROVIDER=faiss` (default) or `pinecone` (app/rag/vector_backends.py). `RuleVectorStore` keeps chunk text, metadata and BM25 itself, so hybrid scores are identical across backends. Pinecone stores chunk text with each vector so an empty `INDEX_DIR` is restored, not re-embedded (`pinecone_meta.json` is only a cache); namespaces are `<prefix>-v<_INDEX_VERSION>-<embedding fingerprint>`. A misconfigured or unreachable backend is a health issue, never a boot crash. The test suite is pinned to FAISS in `tests/conftest.py`.
- **The index format is versioned.** `_INDEX_VERSION` (app/rag/vectorstore.py) changes whenever chunking or what gets embedded changes; an older index is discarded at boot and rebuilt by the startup ingest. Chunks are embedded as `heading breadcrumb + text` but stored and returned as bare text.
- **Retrieval is topic-aware by default** (`RETRIEVAL_STRATEGY=advanced`, app/rag/retrieval.py): one sub-query per regulated topic, all embedded in a single call. `retrieval.coverage` gaps are real output, passed to the prompts; do not pad them with unrelated rules. Domain vocabulary lives in app/rag/lexicon.py.
- **Grounding annotates, never deletes.** `grounding` reports whether each finding's citation is in the retrieved excerpts; `violations` is returned exactly as analysed. Rulebook Q&A (`/api/rules/ask`) must abstain rather than answer without evidence.
- **Floor-plan OCR** (`OCR_ENABLED`) uses `OCR_PROVIDER=nim` (PaddleOCR on NVIDIA NIM, `app/rag/paddle_ocr.py`) or `tesseract`. The hosted NIM caps inline images (~180 kB base64), so large plans are tiled, not downscaled. NIM failures fall back to Tesseract when it is installed (the image bundles it).
- **Health has three endpoints.** `/api/health` is always 200 with `status` + `issues`; `/api/health/ready` is 503 unless ok; `/api/health/live` is process-only. Deploy gates use `ready`.
- **Registration is admin-gated when `ADMIN_KEY` is set** (always, on Azure) unless `ALLOW_SELF_REGISTRATION` is true; Google sign-in follows the same policy (it links existing accounts, creates new ones only when registration is open or the email is in `ADMIN_EMAILS`). The UI reads `GET /auth/config` to hide the sign-up link. Emails are normalised to lower-case; lookups are case-insensitive.
- **Changing the rulebook is admin-only.** KBR upload, `/api/ingest`, `/api/setmodel` and amendment check/approve/reject use `require_admin` (an `ADMIN_EMAILS` account or the `X-Admin-Key` header when `AUTH_REQUIRED` is on). `/auth/me` returns `is_admin`; the Knowledge page hides those actions only when it is false.
- **Google sign-in test doubles** (`mock-google-code-*`, `mock-google-token-*`) work only with `GOOGLE_OAUTH_MOCK=1`, which tests set. Never accept them otherwise, and never verify an ID token without `GOOGLE_CLIENT_ID` (audience check).
- **Symbolic rule values live in `app/rules/data/kbr_rules.json`, never in code.** Each value cites its gazette notification and page (KPBR/KMBR 2019 as amended to G.O.(P) 54/2025 and 53/2025); `tests/test_rule_data.py` checks every value and quote against the saved page text in `tests/fixtures/gazette_rule_pages.json` (`python scripts/refresh_gazette_fixture.py --from-dir <pdfs>` after citing a new page). Do not change a number without the gazette page. The engine never guesses a missing fact: an unknown panchayat category or sub-type is evaluated both ways, total floor area is bounded by built-up area, and a check that depends on the answer is `needs_input` (overall `incomplete`).
- **Extraction never fills in a fact.** `PlanFacts` requires only jurisdiction, occupancy, plot area and built-up area; every other field is `None` = not stated (no 7.5 m height, 1 floor, PANCHAYAT/A1 or similar defaults anywhere: normalizer, vision extractor, title block, graph). `app/pdf_intel/normalizer.py` returns each fact's source (`area statement`, `OCR`, `title block`, `title block keyword` = guessed from wording, `vision model`, `entered`). A drawing that lacks a required fact gets a 422 from `/api/v2/check/pdf` with `detail.missing_facts`, `extracted` and `fact_sources`; an API client reviews the facts and re-checks through `/api/v2/check/facts` (saved as a report); in the UI the facts review is a stage of an application. The PDF (`/api/v2/reports/pdf`) lists every fact with its source or "not stated".
- **An application is a self-assessment case** (`/api/v2/applications`, `app/applications/workflow.py`; UI in `ApplicationCase.jsx`). `STAGES` in the backend is the only stage order; it ends at `ready_to_submit`, never "issued". Changing a fact makes scrutiny stale and blocks every later stage until it is re-run. An answer never closes a query: only a scrutiny run does. Facts that contradict each other are refused (422), and conflicting drawing values are skipped with a reason.
- **Fees, documents and inspection steps are rule data too** (`fees`, `submission`, `inspection` in `kbr_rules.json`, read by `app/rules/submission.py`), cited like every limit. Show a range when an unstated fact decides the fee; the KMBR 19A-19F procedure has no official copy in our sources, so it is a stated `gap`, not a guess.
- **Report status is honest.** `derive_status` keeps the engine status (`incomplete` included) and saves `insufficient`, not `pass`, when a v1 check retrieved no rules. The UI labels `pass` as "NO ISSUES FOUND", never "compliant".
- **Outputs are advisory self-assessments.** Reports and exports must never carry LSGD / Government of Kerala branding, "certificate" or approval wording, a local-body sign-off, or an `APPROVED` status; the local body decides on a permit.
- **UI uses design tokens only.** Colours are `--c-*` variables in `frontend/src/index.css` mapped to Tailwind (`bg-surface`, `text-ink-2`, `border-line`, `text-danger`...). Never write hex values or `text-white`/`bg-black` in components (a test fails). Light is the default theme; dark is `[data-theme='dark']`, toggled by `src/theme.js`. Status = colour + label + glyph. See `docs/redesign/README.md`; `frontend/scripts/ui-audit` is the browser audit.
- **There is no mock/demo mode.** Every page shows backend data or an error/empty state; never add placeholder, sample or fallback data to the UI. Empty `VITE_API_URL` means same origin.
- **Amendment sources are verified, not guessed.** `app/amendments/sources.py` lists LSGD gazette PDFs (one notification each) first, new ones are discovered via LSGD's gazette feed, and Sanketham bundles (several notifications per PDF) come last so they are recorded as `covered` instead of being indexed twice. The parser finds each notification by its `Dated, Thiruvananthapuram` line; the first G.O. in a preamble is usually a *reference* (`issued under ...`), never assume it is the notification's own. Regression text from real gazettes is in `tests/fixtures/gazette_preambles.json`.
- **Only official KBR documents go in `data/kbr/`.** Everything there is baked into the image and indexed in production; test fixtures belong in `tests/` (e.g. `tmp_path`).
- **Unknown `/api/*` and `/auth/*` must 404 as JSON**, not fall through to the SPA.
- **Rate limiting trusts `X-Forwarded-For` only via `TRUSTED_PROXY_COUNT`** (image default 1; 0 ignores the header). State is per replica, so Azure `maxReplicas` stays 1 (SQLite + FAISS are per replica too; with Pinecone, two replicas would also race on chunk positions).
- **Data volume masks baked-in files.** The KBR corpus ships at `/app/seed/kbr` and is copied into `KBR_DATA_DIR` at boot.
- Tests disable startup ingest via an autouse fixture (`AUTO_INGEST=0`); tests that exercise it set it explicitly.
- Migrations: `entrypoint.sh` runs `alembic upgrade head`; the `ALTER TABLE` fallbacks in `database_init.py` only run when Alembic failed.

## Verification before declaring done

Run the backend suite, ruff check + format check, and for frontend changes `npm test -- --run` and `npm run build`.
Docker/Azure paths (image build, Bicep, the deploy workflow) are not exercised by the test suite.
