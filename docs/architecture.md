# Architecture

Two separate flows. Both share one Qdrant collection, but **only indexing writes to it** —
the answering flow reads only.

## Flow 1 — Indexing (runs when the code changes)

```mermaid
flowchart LR
    repo["GitHub repo\n(any registered repo)"]

    subgraph worker["Sync worker (own Compose service)"]
        poll["Poll: git fetch"]
        diff["git diff --name-status\nlast_SHA -> new_SHA"]
    end

    subgraph pipeline["Ingest pipeline (plain Python, no LangGraph)"]
        route{"File status"}
        del["Delete this file's points"]
        hash["File hash check\n(safety net)"]
        chunk["Chunk\ncode: RecursiveCharacterTextSplitter.from_language\ndocs: MarkdownHeaderTextSplitter"]
        embed["Embed\ndense: Jina jina-code-embeddings-0.5b (896)\nsparse: BM25 via FastEmbed (IDF, camelCase split)"]
    end

    qdrant[("Qdrant\none shared collection\npayload index on repo_id")]
    sqlite[("SQLite\nrepo list, last indexed SHA,\nfile hashes")]

    repo --> poll --> diff --> route
    route -->|"D deleted"| del
    route -->|"M changed"| del
    route -->|"A new"| hash
    del --> hash
    hash -->|"changed"| chunk --> embed
    hash -.->|"unchanged: skip"| sqlite
    embed -->|"upsert points"| qdrant
    del -->|"delete points"| qdrant
    embed --> sqlite
    sqlite -.->|"last_SHA, repo list"| poll
```

**Point schema** — one Qdrant point per chunk:

| Field | Contents |
|---|---|
| `vector.dense` | Jina embedding, size 896 (document prefix applied) |
| `vector.sparse` | BM25 weights, IDF modifier on, camelCase identifiers split |
| `payload` | `repo_id`, `text`, `file_path`, `start_line`, `end_line`, `type` (code/doc), `file_hash` |

## Flow 2 — Answering (runs on every question)

```mermaid
flowchart TD
    ui["Chainlit UI\nstreaming, agent steps, approve/deny"]
    api["FastAPI\n/ask (streaming), /ingest, /approve"]

    subgraph graph["LangGraph agent"]
        retrieve["Retrieve\nembed question (Jina + BM25)\n-> one hybrid Qdrant query, RRF\n-> filter repo_id, ~25 results\n-> Jina reranker v3 -> top 5"]
        judge{"Judge (Gemma)\nenough context?\nPydantic structured output"}
        rewrite["Rewrite (Gemma)\nmax 2 retries"]
        generate["Generate (Qwen)\nanswer + file:line citations\nweak context -> 'I couldn't find this'"]
        toolcall{"Tool requested?"}
        readonly["Read-only tools\nsearch repo, read file, list files\nno approval"]
        interrupt["interrupt()\nstate -> SQLite checkpointer"]
    end

    qdrant[("Qdrant\nREAD ONLY")]
    litellm["LiteLLM router"]
    redis[("Redis\nexact-match cache, TTL")]
    ollama["Ollama\nQwen 3.5 9B, Gemma 4 E4B\nkeep_alive"]
    mcp["MCP server"]
    sqlite[("SQLite\ncheckpointer")]

    ui --> api --> retrieve
    retrieve -->|"query"| qdrant
    retrieve --> judge
    judge -->|"no, retries < 2"| rewrite --> retrieve
    judge -->|"yes, or retries exhausted"| generate
    generate --> toolcall
    toolcall -->|"read-only"| readonly --> mcp
    toolcall -->|"write: issue, PR, edit"| interrupt
    interrupt --> sqlite
    interrupt -->|"approve/deny shown"| ui
    ui -->|"/approve resumes"| api
    generate -->|"streamed tokens"| ui

    judge -.-> litellm
    rewrite -.-> litellm
    generate -.-> litellm
    litellm -->|"check first"| redis
    litellm -->|"on miss"| ollama
```

Every LLM call goes through LiteLLM, which checks the Redis exact-match cache before
calling Ollama. No semantic cache for agent traffic.

## Observability

LangSmith traces every run. RAGAS scores the golden dataset in CI
(faithfulness, answer relevancy, context precision, context recall); merges are blocked
when scores fall below threshold.

## Deployment

Docker Compose services: `app`, `sync-worker`, `qdrant`, `redis`, `ollama` — with
health checks and secrets passed as env vars.
