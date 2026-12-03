# MEX4 — Architecture & design (deck source)

**Agent:** Kaki · **Harness:** Coco · **Base:** ME3 voice agent · **Delta:** document-grounded answers (MEX4)  
**Repo:** `me3/voice-agent` · **Prompt:** `PROMPT_VERSION` in `me3.conversation.persona` (document rules ≈ v1.4+)  
**Honesty:** Pi official numbers for docs still pending; laptop scale/eval numbers below are labeled as such.

Use this file to build a 2-page (or multi-slide) deck in the same style as ME3. Copy ASCII/Mermaid blocks into slides; keep the honesty labels.

---

# PAGE 1 — System diagram, prompt, context

## 1 · SYSTEM DIAGRAM (what changed from ME3)

ME3 path is unchanged. MEX4 adds a **local document index** and two tools. Speech stays on device; document **search** stays on device; only the LLM (and optional web) go to the cloud.

```
                    ┌────────────── ON DEVICE (Pi 5 target) ──────────────────────────┐
 USB mic ──► Silero VAD
                │
                ▼
         Kroko ASR (local) ──streaming partials → silence-commit
                │
                ▼
 ┌── COCO HARNESS (same as ME3) ────────────────────────────────────────────────────┐
 │  SessionController · Conversation pipeline · UI :8780                             │
 │  turn-taking · echo gate · barge-in · tool dispatch                               │
 │         │                                                                         │
 │         ├──► Tasks (timers, notes, web_* → Tavily)                                │
 │         ├──► Delegation / Publication (unchanged)                                 │
 │         └──► Documents  ★ MEX4                                                    │
 │                doc_search / doc_read → DocumentStore (SQLite FTS5)                 │
 │         │                                                                         │
 │         ▼                                                                         │
 │  Piper TTS (local) · cancel on barge-in                                           │
 └───────────────────────────────────────────────────────────────────────────────────┘
                │
                ▼
            USB speaker

 ★ Document ingest (parallel to the voice loop)
   UI / CLI / HTTP ──► IngestJobs ──► extract (pdf, office, html, …)
                                 ──► batched write ──► SQLite + FTS5
                                 ──► searchable while indexing
                                 ──► active_summary → system prompt (no file names)

 Cloud boundary: Anthropic Haiku · Tavily (fallback / live facts) · GitHub
 Not in cloud: mic PCM · ASR · TTS · zip bytes · FTS search
```

### One-liner flows (say these on the deck)

| Mode | Flow |
|---|---|
| **ME3 (unchanged)** | `voice → VAD → ASR → LLM(+tools) → TTS` |
| **MEX4 document Q** | `voice → ASR → Haiku → doc_search (local FTS) → Haiku → TTS` |
| **Ingest** | `zip/files → extract → SQLite/FTS → searchable set` |
| **Weak docs / live ask** | `doc_search → (optional retry) → web_search → answer or “not found”` |

### Mermaid (paste into Notion / Mermaid Live / some slide tools)

```mermaid
flowchart TB
  subgraph Device["On device"]
    Mic[Mic] --> VAD[Silero VAD] --> ASR[Kroko ASR]
    ASR --> Pipe[Coco pipeline]
    Pipe --> TTS[Piper TTS] --> Spk[Speaker]
    UI[Documents UI / CLI / API] --> Jobs[IngestJobs]
    Jobs --> Ext[Parallel extract] --> Store[(SQLite FTS5)]
    Pipe -->|doc_search / doc_read| Store
  end
  subgraph Cloud["Cloud"]
    Haiku[Claude Haiku]
    Tavily[Tavily]
  end
  Pipe --> Haiku
  Haiku -->|tools| Pipe
  Pipe -.->|weak / time-sensitive| Tavily
```

### Naming (same cast as ME3 + new)

| Name | Role |
|---|---|
| **Kaki** | Spoken agent |
| **Coco** | Duplex harness (SessionController) |
| **DocumentStore** | Local chunks + FTS5; one active set |
| **IngestJobs** | Background zip/file indexing + progress events |
| **doc_search / doc_read** | Tools; passages only — never say paths/pages aloud |

---

## 2 · PROMPT — document rules (deck excerpt)

*Code: `me3.conversation.persona` · `format_document_set_for_prompt`*

```
Reference documents: the owner loaded a document set of N files (kinds…).
Questions can be about anything the documents cover, in any industry or subject.
For every question that is not about timers, notes, jobs, publishing, or the clock,
call doc_search first and answer from the returned passages.
Use alternate_queries (synonyms / formal terms).
Never say file names, paths, sheet names, or page or slide numbers aloud.
If neither the documents nor the web give the answer, say so plainly.
Never answer from training memory.
```

**vs ME3:** ME3 forced `web_search` for world facts. MEX4 forces **`doc_search` first** when a set is loaded; web is fallback or for time-sensitive wording.

---

## 3 · CONTEXT ENGINEERING

| GOES IN | MANAGED |
|---|---|
| System prompt + compact **document set summary** (counts, formats, folders — **no file list**) | Short spoken turns; no markdown |
| ASR text → silence-commit | `doc_search` first on substantive non-session questions |
| Top FTS passages (+ optional `doc_read` table/sheet) | `alternate_queries` ≤ 3; RRF merge |
| Tool results (docs, web, timers, …) | Weak document evidence → retry / `web_search` |
| Owner profile, clock | Never invent from training when a set is loaded |
| Indexing status (`indexing` vs `ready`) | Partial index: say indexing may still be in progress |

---

# PAGE 2 — Documents stack, MCP/tools, eval, demo story

## 4 · DOCUMENT SUBSYSTEM (MEX4 core)

```
Upload sources                    Index                             Query
─────────────                     ─────                             ─────
UI: zip / files / folder    →  IngestJobs (1 at a time)
PUT /api/documents/raw      →  plan_members (caps, zip safety)
POST /api/documents/files   →  worker pool extract              →  doc_search
POST /api/documents/import  →  pack → chunks (≈900 chars)           query + alternate_queries
python -m me3.documents     →  WAL batched write                    → FTS5 + RRF
                            →  activate early (search while indexing)
                            →  finish_set / progress WS events  →  doc_read (optional)
```

| Piece | Implementation | Notes for deck |
|---|---|---|
| Formats | md/txt, csv/tsv, pdf, docx/pptx/xlsx, odt/ods/odp, html, json, xml, rtf, epub; legacy doc/xls/ppt best-effort | Optional OCR/captions for sparse PDF pages + OOXML figures (`documents-media` + Anthropic) |
| Index | SQLite `doc_chunks` + external-content FTS5 | Text stored once; WAL; ~1 GB zip sized limits |
| Retrieval | Porter FTS, selective candidates, IDF coverage rerank | Local ms–subsecond typical |
| Activation | One active set; new upload replaces old | Mid-session replace changes answers |

### Caps (check-day oriented)

| Cap | Approx. |
|---|---|
| Upload | 3 GB |
| Uncompressed | 8 GB |
| Members | 50 000 |
| Chunks | 1.5 M |

---

## 5 · MCP / TOOLS + where models run

| Component | Surface | Model / store | Where |
|---|---|---|---|
| ASR | in-process (+ `me3.mcp.asr`) | Kroko Zipformer | Device |
| TTS | in-process (+ `me3.mcp.tts`) | Piper | Device |
| VAD | in-process | Silero | Device |
| LLM | HTTP client | `claude-haiku-4-5` | **Cloud** |
| Tasks | `me3.mcp.tasks` | timers, notes, web_* | Device → Tavily |
| **Documents ★** | tools `doc_search`, `doc_read` | SQLite FTS5 | **Device** |
| Delegation / Publication | unchanged | OpenCode / GitHub | as ME3 |

**Cloud vs local (one slide):**

| Local | Cloud |
|---|---|
| Mic, VAD, ASR, TTS | Haiku (reason + tool choice + spoken answer) |
| Zip ingest + FTS search/read | Tavily only if docs weak or ask is live |

---

## 6 · EVALUATION (what to put on Results)

### Internal (already in repo)

| Eval | What it shows | Laptop snapshot (label as laptop) |
|---|---|---|
| Harbor doc QA | Single-company mixed formats | Live Haiku **22/22** |
| Industries suite | 16 domains, paraphrased Qs | Live ~**31/32** (one loose wording miss) |
| `doc_scale.py` | ~300 MB text stand-in for heavy zip | ~15 s ingest / ~480k sections; rare search ~1 ms; planted recall **40/40** |
| ASR gate | Entity recall vs Whisper | Kroko **0.79** vs Whisper **0.67** entity recall |

### Class / peer (not wired yet — say so on the deck)

| Bench | Status |
|---|---|
| [me4-rag-bench](https://github.com/airimonda/me4-rag-bench) (`crb` adapter) | **Adapter not built** — needed for official ViDoRe + CRAG rank |
| FRAMES / MMLongBench / MiMoTable | Peer targets; OCR gap on image-only PDFs |

**Suggested Results honesty line:**  
*“Document QA and scale measured on laptop; Pi `doc_scale` / spoken TTFB and `crb` official run still to collect.”*

---

## 7 · DEMO STORY (check day)

1. Session ON (same as ME3).
2. **Documents** panel → upload zip (or folder) → wait for indexing (can ask early; coverage grows).
3. Ask questions whose answers are **only** in the files.
4. Agent answers from passages; **does not** name files/pages.
5. Ask something absent → “not in the documents” (optional web if live).
6. Optional: time-sensitive ask → docs then web.

**Operator fallbacks if UI path is awkward:**  
`python -m me3.documents pack.zip` · `PUT /api/documents/raw` · `POST /api/documents/import`

---

## 8 · CHALLENGES / TRADEOFFS (deck § challenges)

| Challenge | Our stance |
|---|---|
| ASR mangling rare names (ME3 GCash demo) | Keep Kroko; rely on `alternate_queries` + future fuzzy recovery — not full cloud ASR |
| Scanned PDFs / charts | Ingest OCR (rapidocr/tesseract) + Haiku vision captions → same FTS chunks; install `documents-media` |
| Everyday-word FTS on huge indexes | Tuned query plan; worst-case still higher latency |
| Cloud RAG instead of local FTS | Rejected as primary: check-day zip, latency, cost, CRAG offline pages |
| Mid-session re-upload | Replaces active set immediately |

---

## 9 · ME3 → MEX4 DELTA (one comparison slide)

| | ME3 | MEX4 |
|---|---|---|
| Grounding | Web + tools + memory policy | **Documents first**, then web |
| New tools | — | `doc_search`, `doc_read` |
| New UI | — | Documents upload / progress / clear |
| New storage | — | SQLite FTS document set |
| Speech path | Local ASR/TTS | **Same** |
| Harness | Coco | **Same** |

---

## 10 · SLIDE CHECKLIST (copy into deck outline)

1. Title: MEX4 document-grounded voice agent (Kaki / Coco)  
2. System diagram (ME3 box + Documents ★)  
3. Cloud boundary table  
4. Ingest pipeline (3–4 boxes)  
5. Question sequence (doc_search → answer)  
6. Prompt excerpt (never say file names)  
7. Tools / MCP table  
8. Eval table + honesty labels  
9. Demo steps  
10. Challenges / next (`crb` adapter, Pi timing, image-heavy ViDoRe packs)

---

## Related repo docs

| File | Use |
|---|---|
| `docs/deck/ME3_2page_FILLED.md` | ME3 deck twin — keep speech/barge-in slides from here |
| `docs/SYSTEM_NARRATIVE.md` | Spoken walkthrough of duplex path |
| `docs/SYSTEM_TOPOLOGY.md` | ME3 topology lock (still true for speech) |
| This file | **MEX4 architecture + documents** |

*Last aligned with local commits through Documents UI + scale/industry evals; update Pi rows when measured.*
