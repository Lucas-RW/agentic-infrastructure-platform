# CLAUDE.md — Agentic Code & Docs RAG Assistant

This file is the source of truth for this project. Read it before every task.

## Rules for the coding agent

1. **Follow the plan.** Use the tools, models, and structure listed below. Do not swap a technology, add a new major dependency, or change the architecture on your own.
2. **If a change looks necessary, stop and ask first.** Explain what you want to change, why, and what it affects. Wait for approval.
3. **Every approved change gets logged.** Add an entry to the Decision Log at the bottom of this file, then update the matching section above it so the plan stays current.
4. **Never delete log entries.** If a change is reversed, add a new entry that says so.
5. **Experiments are allowed, but labeled.** Code that tries an alternative (e.g. DBSF fusion, miniCOIL) lives behind a config flag and is listed under "Planned comparisons." It does not replace the default unless logged.
6. **Free models only.** No paid APIs. Free tiers are allowed only for the eval judge.
7. **Must run on a 16GB RAM laptop.** Watch memory when adding models or services.

## What this project is

An AI assistant that answers questions about a codebase and its docs. It searches code and docs with hybrid search, checks whether the results are good enough, retries with a rewritten query if not, and answers with file and line citations. Tool actions (like opening a GitHub issue) need human approval. Quality is tested in CI and regressions block merges.

## Architecture

There are two separate flows. Both share Qdrant. Only indexing writes to it.

### Flow 1: Indexing (runs when the code changes)

```
GitHub repo → Sync worker (polls) → Ingest pipeline → Qdrant
```

1. **Sync worker** runs `git fetch` every few minutes. If there are new commits, it runs `git diff --name-status <last_SHA> <new_SHA>`.
2. **Ingest pipeline**, per file:
   - Deleted → delete its points
   - Changed → delete old points, then chunk + embed the new version
   - New → chunk + embed
3. Each chunk is stored as one Qdrant point:
   - `vector.dense`: Jina embedding (size 896)
   - `vector.sparse`: BM25 weights (on text with camelCase names split)
   - `payload`: `repo_id`, `text`, `file_path`, `start_line`, `end_line`, `type` (code/doc), `file_hash`
4. Save the new commit SHA for that repo to SQLite.
5. File hash check is a safety net: skip files whose hash didn't change.

Indexing is a plain Python pipeline. It does **not** use LangGraph.

### Multi-repo support

- The app must work on **any** repo that gets registered. No repo-specific code.
- Every chunk carries a `repo_id` in its payload. All repos share **one** Qdrant collection.
- SQLite keeps a repo list: `repo_id`, Git URL or local path, last indexed SHA, extra skip patterns.
- The sync worker loops over every registered repo.
- Every search filters by `repo_id` (with a Qdrant payload index on `repo_id`).
- Per-repo differences (skip lists, languages) live in config, not code. Default skip list covers common folders (`node_modules`, `.git`, `venv`, `dist`, `build`, `target`, lock files, binaries). Unsupported languages fall back to the LangChain splitter.

### Flow 2: Answering (runs on every question)

```
Chainlit → FastAPI /ask → LangGraph agent → streamed answer
```

LangGraph nodes:
1. **Retrieve:** embed the question (Jina + BM25) → one hybrid Qdrant query with RRF, filtered by `repo_id` (~25 results) → Jina reranker → top 5
2. **Judge:** Gemma decides "is this enough context?" (structured output via Pydantic)
3. **Rewrite:** if not enough, Gemma rewrites the query and loops back to Retrieve. **Max 2 retries.** After that, continue anyway.
4. **Generate:** Qwen writes the answer with file citations, streamed back to Chainlit. If context is still weak, say "I couldn't find this" instead of guessing.

**Every LLM call goes through LiteLLM**, which checks Redis (exact-match) before calling Ollama.

**Tool actions (MCP):**
- Read-only tools (search repo, read file, list files) run with no approval
- Write tools (open issue, create PR, edit file) trigger LangGraph `interrupt()` → state saved to SQLite checkpointer → Chainlit shows approve/deny → `/approve` resumes the run

**Evals (CI):** GitHub Actions runs the golden dataset through Flow 2. RAGAS scores the answers (using the free-tier eval judge). Merge is blocked if scores drop below thresholds. LangSmith traces every run.

## Tech stack (decided)

| Part | Choice | Notes |
|---|---|---|
| Language / agent | Python, LangGraph, LangChain | LangGraph for the agent loop, LangChain for loaders/splitters |
| Vector database | Qdrant | Docker, with a volume so data persists. Chosen over Elasticsearch for being lighter and doing hybrid in one place |
| Code chunking | LangChain `RecursiveCharacterTextSplitter.from_language` (baseline) → Chonkie `CodeChunker` (main) | Chonkie uses tree-sitter. Install `chonkie[code]` |
| Doc chunking | LangChain `MarkdownHeaderTextSplitter` | Keep heading path as metadata |
| Embeddings | Jina `jina-code-embeddings-0.5b` (main) | Local, free. Size 896. Check model card for query/document prefixes. Use the same model for code and docs |
| Embeddings (comparison) | `nomic-embed-text` via Ollama | For eval comparison only |
| Keyword search | BM25 via FastEmbed (`Qdrant/bm25`) | `qdrant-client[fastembed]`. IDF modifier on. Split camelCase before indexing |
| Fusion | RRF (default) | DBSF tested later behind a flag |
| Reranker | Jina `jina-reranker-v3` (main) | Local. Reranks ~25 → top 5 |
| Reranker (comparison) | `bge-reranker-v2-m3`, and no reranker | For eval comparison only |
| Answer LLM | Qwen 3.5 9B (Ollama) | Check exact tag on ollama.com/library |
| Judge + rewrite LLM | Gemma 4 E4B (Ollama) | Small and fast. Fallback: use Qwen for both if memory is tight |
| Eval judge | Free-tier API model, local fallback | Only place a non-local model is allowed |
| Model routing | LiteLLM | `ollama/` prefix for local models |
| Cache | Redis, exact-match, via LiteLLM | Set a TTL. **No semantic cache** for agent traffic |
| Tools | MCP Python SDK | Write tools require approval |
| Human approval | LangGraph `interrupt()` | |
| Checkpointer + sync state | SQLite | Also stores the repo list and last indexed SHA per repo |
| Multi-repo | `repo_id` in payload, one shared Qdrant collection | Payload index on `repo_id`; every query filters by it |
| Sync worker | Polling + `git fetch` + `git diff --name-status` | APScheduler or simple loop; GitPython or `subprocess` |
| Tracing / evals | LangSmith, RAGAS | Metrics: faithfulness, answer relevancy, context precision, context recall |
| Tests / CI | pytest, GitHub Actions | Redis service in CI to cache judge calls |
| API | FastAPI | Endpoints: `/ingest`, `/ask` (streaming), `/approve` |
| UI | Chainlit | Shows streaming, agent steps, approve/deny buttons |
| Deployment | Docker Compose | Services: app, sync worker, Qdrant, Redis, Ollama |

### Memory budget (16GB)
- Qwen 3.5 9B ~6.6GB, Gemma 4 E4B a few GB, Jina embed + reranker ~2–3GB, plus Qdrant/Redis/OS
- Use Ollama `keep_alive` so models unload when idle
- Use 4-bit model versions (Ollama default tags)

## Planned comparisons (for the results table)

Run each on the golden dataset and record the scores:
- Chunking: LangChain splitter vs Chonkie
- Embeddings: Jina vs nomic
- Search: dense only vs BM25 only vs hybrid RRF vs hybrid DBSF
- Reranker: none vs BGE v2-m3 vs Jina v3
- Agent: plain RAG vs retrieve-judge-retry agent
- Cache: latency with vs without Redis
- Indexing: full re-index time vs incremental update time

## Project layout

```
ingest/      # loading, chunking, embedding, sync worker
retrieval/   # Qdrant queries, fusion, reranking
agent/       # LangGraph state, nodes, graph
tools/       # MCP server and tools
evals/       # golden dataset, RAGAS runs, thresholds
api/         # FastAPI app
ui/          # Chainlit app
tests/       # pytest
```

## Build stages

Do stages in order. Each stage must meet its "done when" before moving on.

**Stage 0: Setup.** Architecture diagram, pick test repo, project folders, Python env (`uv` or `poetry`), `.env`, Git, `pre-commit` with `ruff`.
*Done when:* clean empty repo + diagram.

**Stage 1: Ingestion + sync worker.**
- A: Qdrant in Docker with volume; collection with dense (896) + sparse (BM25, IDF) vectors and a payload index on `repo_id`; register a repo in the SQLite repo list; load files (skip `node_modules`, `.git`, binaries, lock files); chunk with LangChain splitter + markdown splitter; camelCase split; embed; store points with payload; save SHA.
- B: `update` function using `git diff --name-status`; file hash safety net.
- C: polling sync worker as its own Docker Compose service; log files changed, chunks added/removed, time.
*Done when:* full index works; pushing a one-file change replaces only that file's points within a few minutes; deleting a file removes its points; registering a second repo keeps both repos' chunks separate by `repo_id`.

**Stage 2: Basic RAG baseline.** Dense search → top 5 → Qwen answer with citations. 10–15 hand-written test questions.
*Done when:* easy questions answered correctly. Save baseline results.

**Stage 3: Hybrid search + rerank.** BM25 + dense with RRF in one Qdrant query; Jina reranker.
*Done when:* measurably better than Stage 2.

**Stage 4: Golden dataset + evals.** 30–50 questions (include vague, multi-file, and no-answer questions) with expected answers and source files. Upload to LangSmith. RAGAS metrics. Tracing on.
*Prerequisite:* **register a second, larger eval repo first.** `distributed-metrics-platform` is ~23 KB of Go (~30–60 chunks), which is too small to differentiate the Planned Comparisons — top-5 out of ~40 points scores well under every configuration, and a reranker has no noisy tail to fix. Pick a mid-size Go OSS repo (target roughly 500+ chunks), register it alongside the test repo, and write the golden dataset against it. `distributed-metrics-platform` stays the Stage 1 / sync-worker / MCP-write-tool repo. This needs no architecture change — multi-repo is already built per D-003 — and doubles as the real proof that `repo_id` filtering isolates repos.
*Done when:* one command produces a score report. Then swap in Chonkie and measure.

**Stage 5: LangGraph agent.** State (question, rewritten query, chunks, retry count, answer); nodes Retrieve, Judge, Rewrite, Generate; max 2 retries; "I couldn't find this" fallback.
*Done when:* agent beats plain RAG scores, especially on hard questions.

**Stage 6: LiteLLM + Redis + model split.** Route all calls through LiteLLM; Redis cache with TTL; Gemma for judge/rewrite, Qwen for answers; log cost/latency.
*Done when:* models switch via config; before/after latency numbers recorded.

**Stage 7: MCP tools + approval.** Read-only vs write tools; `interrupt()` before write tools; log every approval.
*Done when:* agent asks before any write action and resumes correctly.

**Stage 8: API + UI.** FastAPI `/ingest`, `/ask` (streaming), `/approve`; Chainlit chat with agent steps and approve/deny.
*Done when:* someone can ask a question and approve an action in the UI.

**Stage 9: CI gating.** GitHub Actions: unit tests, then eval subset; fail below thresholds (e.g. faithfulness < 0.85); post scores as PR comment.
*Done when:* a deliberately bad change gets blocked.

**Stage 10: Docker.** Dockerfile + `docker-compose.yml` (app, sync worker, Qdrant, Redis, Ollama), health checks, env vars for secrets.
*Done when:* `docker compose up` runs everything on a fresh machine.

**Stage 11: Polish.** README with diagram, setup, and results table; demo GIF; real numbers for resume bullets.

Stages 6–8 may be done in any order once Stage 5 works.

## Test repo

- **Build and eval on:** `distributed-metrics-platform` — https://github.com/Lucas-RW/distributed-metrics-platform
  - `repo_id`: `distributed-metrics-platform`
  - Languages: Go (primary), Dockerfile
  - Chosen because Lucas knows the code well enough to write correct golden answers, can push to it to test the sync worker, and can safely test MCP write tools on it.
- The golden dataset is written for this repo.
- **Chunking note:** Go is supported by `RecursiveCharacterTextSplitter.from_language` (`Language.GO`) and by Chonkie's tree-sitter `CodeChunker`. Dockerfiles have no language-specific splitter and fall back to the generic recursive splitter.

## Open items
- None

---

## Decision Log

Newest entries at the bottom. Never delete entries.

**Format:**
```
### D-XXX — YYYY-MM-DD — Short title
- Area: (e.g. Embeddings, Agent, Sync worker)
- Was: what the plan said before
- Now: what it says now
- Why: the reason for the change
- Impact: files, stages, or comparisons affected
- Approved by: Lucas
```

### D-001 — 2026-10-22 — Baseline plan set
- Area: Whole project
- Was: —
- Now: Tech stack, architecture, and build stages as written above
- Why: Initial planning complete
- Impact: All stages
- Approved by: Lucas

### D-002 — 2026-10-22 — Sync worker added to Stage 1, using polling
- Area: Indexing / Sync worker
- Was: Indexing was a manual one-time script
- Now: Polling sync worker with `git diff` incremental updates, run as its own Docker Compose service. Webhook trigger deferred until deployment
- Why: Keep Qdrant up to date with the repo automatically; polling works on a laptop with no public URL
- Impact: Stage 1 (now 5–7 days), Docker Compose services, SQLite stores last SHA
- Approved by: Lucas

### D-003 — 2026-11-08 — Multi-repo support with `repo_id`
- Area: Indexing / Retrieval / Data model
- Was: One repo assumed; payload had no repo field; SQLite stored a single last SHA
- Now: Every chunk has `repo_id` in its payload, all repos share one Qdrant collection with a payload index on `repo_id`, every search filters by it, and SQLite keeps a repo list (ID, URL/path, last SHA, extra skip patterns). Sync worker loops over all registered repos
- Why: The app must work on any codebase, not just the test repo. Adding the field now avoids a rewrite later
- Impact: Stage 1 (collection setup, repo registration, done-when check), Retrieve node filter, SQLite schema
- Approved by: Lucas

### D-004 — 2026-11-08 — Test repo chosen
- Area: Evals / Testing
- Was: Test repo not chosen
- Now: Lucas's own small full-stack project is the build and eval repo
- Why: Known code means accurate golden answers, and Lucas can push to it to test syncing and write tools
- Impact: Stage 1 (first repo indexed), Stage 4 (golden dataset written for this repo)
- Approved by: Lucas

### D-005 — 2026-12-05 — Stage 0 scaffolding built
- Area: Setup
- Was: Repo contained only this file — no Python env, folders, config, or diagram
- Now: `uv` env on Python 3.12; package folders per the Project layout section; root `config.py` (pydantic-settings `Settings`) holding all defaults and skip lists; `.env.example` + `.gitignore`; `pre-commit` with `ruff check --fix`, `ruff format`, and basic hygiene hooks; `docs/architecture.md` with Mermaid diagrams for both flows. `uv` chosen over `poetry` for faster installs and a simpler lockfile. Stage 1 dependencies (`qdrant-client[fastembed]`, `langchain-text-splitters`, `sentence-transformers`, `GitPython`, `APScheduler`) deliberately deferred to the start of Stage 1 so multi-GB torch wheels do not land before they are used
- Why: Stage 0 done-when (clean repo + architecture diagram)
- Impact: Stage 0 complete; `config.py` is where later experiment flags (DBSF, Chonkie, miniCOIL) belong per rule 5
- Approved by: Lucas

### D-006 — 2026-12-05 — This file renamed from `CLAUDE.MD` to `CLAUDE.md`
- Area: Setup
- Was: `CLAUDE.MD` (uppercase extension)
- Now: `CLAUDE.md`
- Why: Ruff's pre-commit hook mis-identified the uppercase `.MD` extension as Python and failed to parse the file
- Impact: None beyond the filename; lowercase is also the conventional casing
- Approved by: Lucas

### D-007 — 2026-12-05 — Test repo details filled in
- Area: Evals / Testing
- Was: Test repo named only as "Lucas's own small full-stack project"; name, URL, and languages unfilled
- Now: `distributed-metrics-platform` (https://github.com/Lucas-RW/distributed-metrics-platform), `repo_id` = `distributed-metrics-platform`, languages Go (primary) and Dockerfile. Verified via `gh repo view`: Go 22.6 KB, Dockerfile 358 B
- Why: Closes the last open item; Stage 1 needs a concrete repo to register and Stage 4's golden dataset is written against it
- Impact: Stage 1 (repo registration, chunker language map must cover Go), Stage 4 (golden dataset). Note the repo is small (~23 KB of Go), which may limit how many distinct golden questions are answerable — see D-008
- Approved by: Lucas

### D-008 — 2026-12-05 — Second, larger repo required before Stage 4
- Area: Evals / Testing
- Was: Golden dataset and all Planned Comparisons were to be run on the single test repo
- Now: Stage 4 gains a prerequisite — register a second, larger eval repo (mid-size Go OSS, target ~500+ chunks) and write the golden dataset against it. `distributed-metrics-platform` remains the Stage 1 indexing, sync-worker, and MCP-write-tool repo
- Why: At ~23 KB / ~30–60 chunks, retrieving top-5 from ~40 points succeeds under every configuration, so the chunking, embedding, fusion, and reranker comparisons would all score the same and the results table would show nothing. A reranker in particular has no noisy tail to correct at that scale
- Impact: Stage 4 (prerequisite added, golden dataset written against the larger repo), Planned comparisons (now meaningful), Stage 11 results table. No architecture change — multi-repo support already exists per D-003, and this exercises `repo_id` isolation for real
- Approved by: Lucas
