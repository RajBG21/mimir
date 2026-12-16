# Project Handoff: Mimir (Grounded Hybrid RAG & Quiz Web App)

**Date:** 2026-12-16  
**Project Directory:** `C:\Users\Rajavardhan\VSCode\Workspace\mimir`  
**Origin Prototype:** `c:\Users\Rajavardhan\.gemini\antigravity\scratch\rag-learning-lab\Day 5` (kept intact alongside `Day 1`–`Day 5` as learning checkpoints)

---

## 1. Context & User Decisions

Starting from `RAG_LEARNING_SUMMARY.md`, the user chose to evolve the Day 5 `DocCopilot` prototype into a standalone academic mini-project with the following specifications:

- **Branding:** **Mimir** (Norse guardian of the Well of Wisdom)
- **Target Location:** `C:\Users\Rajavardhan\VSCode\Workspace\mimir`
- **Implemented Upgrades:**
  1. Synchronized persistent ChromaDB store + multi-format ingestion (`.pdf`, `.docx`, `.txt`, `.md`).
  2. Hybrid Search combining dense ChromaDB cosine similarity (`gemini-embedding-001`) and sparse BM25 (`PositiveBM25`) via Reciprocal Rank Fusion (`RRF_K = 60`), plus selectable `hybrid` / `vector` / `bm25` retrieval modes.
  3. Multi-turn conversational memory using a Gemini query-rewriting step (`rewrite_query_with_history`) before retrieval.
  4. Deterministic grounding & latency telemetry (`rewrite_ms`, `retrieval_ms`, `generation_ms`, `total_ms`, `vector_hits`, `bm25_hits`, `citation_coverage`, `grounding_status`).
  5. Rebranded front-end featuring a Norse/Mimir visual design, dark/light theme toggle (`localStorage`), drag-and-drop multi-file uploader, safe Markdown rendering with clickable inline citation pills, and a **Clear Chat** button.
  6. **Quiz Me** mode allowing users to generate grounded multiple-choice quizzes from all documents or a specific file (`easy` / `medium` / `hard`; `3` / `5` / `8` questions) with instant feedback, explanations, score tracking, and expandable source excerpts.
  7. Submission-ready `README.md` with a Mermaid architecture diagram and automated `pytest` coverage.

---

## 2. Current Workspace Structure

```text
C:\Users\Rajavardhan\VSCode\Workspace\mimir\
├── .env                          # Local API keys (copied from Day 5; gitignored)
├── .env.example                  # Template environment variables
├── .gitignore                    # Ignores .venv/, .env, chroma_db/, __pycache__/, .pytest_cache/
├── .venv\                        # Python 3.12.10 virtual environment with all deps installed
├── app.py                        # Flask application factory & REST API routes
├── chroma_db\                    # Persistent ChromaDB storage directory
├── HANDOFF.md                    # This handoff document
├── rag_engine.py                 # Ingestion, chunking, hybrid RRF search, rewriting, grounding, quiz
├── README.md                     # Architecture diagram (Mermaid), design notes, setup & API docs
├── requirements.txt              # Pinned minimum package dependencies
├── sample_docs\
│   └── sample_notes.pdf          # Copied from Day 3 for one-click testing
├── static\
│   ├── app.js                    # Front-end logic (uploads, Markdown + citations, chat, Quiz Me)
│   └── style.css                 # Dark/light theme variables, layout, Markdown & quiz styles
├── templates\
│   └── index.html                # Main Mimir UI shell (Ask Mimir & Quiz Me tabs)
└── tests\
    └── test_mimir.py             # 5 automated unit & Flask API tests (mocked Gemini + EphemeralClient)
```

---

## 3. Architecture & Key Symbols

### Backend (`rag_engine.py`)
- **Storage & Sync Fix:** `CHROMA_DIR = os.path.join(BASE_DIR, "chroma_db")` prevents working-directory drift. `COLLECTION_NAME = "mimir_docs"`. `ingest_document` calls `delete_source(collection, name)` prior to `collection.upsert(...)` so re-uploading a shorter version never leaves orphaned chunks.
- **Multi-Format Extraction:** `extract_document_sections` dispatches `.pdf` (`pypdf`), `.docx` (`python-docx`, paragraphs + tables), and `.txt`/`.md` into `(unit_num, text)` pairs with `unit_label` (`"Page"` or `"Section"`).
- **Hybrid Retrieval + RRF:**
  - `PositiveBM25(BM25Okapi)` overrides `_calc_idf` with non-negative Lucene IDF (`ln(1 + (N - df + 0.5)/(df + 0.5))`) so single-document or small corpora still score exact keyword matches while non-matching documents stay at `0.0`.
  - `tokenize` extracts lowercase alphanumeric tokens and strips `STOPWORDS` (falling back to raw tokens if all tokens were stopwords).
  - `retrieve_chunks` runs dense vector search (`_run_vector_search`) and sparse BM25 (`_run_bm25_search`) against the current filtered ChromaDB corpus (keeping ChromaDB and BM25 strictly in sync) and fuses rankings with `RRF_K = 60`.
- **Conversational Memory & Grounding:**
  - `rewrite_query_with_history` resolves follow-up pronouns against up to the last 6 messages.
  - `generate_answer` uses `_call_gemini_with_fallback` (`DEFAULT_CHAT_MODEL` = `gemini-3.5-flash-lite`, fallback `gemini-3.8-flash`, plus `_list_fallback_flash_models`).
  - `compute_groundedness_metrics` verifies bracketed citations against retrieved `citation` strings and computes `citation_coverage` and `grounding_status` (`Grounded`, `Partial`, `Unverified`, `Abstained`).
- **Quiz Generation:**
  - `generate_quiz` samples up to 12 evenly distributed chunks via `_sample_quiz_chunks`, calls Gemini with `response_mime_type="application/json"`, validates 4-option MCQs via `_parse_quiz_json`, and attaches matching source excerpts.

### Flask API (`app.py`)
`create_app(ai_client=None, collection=None)` exposes:
- `GET /` — Renders `templates/index.html`
- `GET /api/health` — Index status, document count, total chunks, `chroma_dir`
- `GET /api/sources` — Lists indexed documents and chunk/unit counts directly from ChromaDB
- `POST /api/upload` — Accepts single (`file`) or multi-file (`files`) uploads for `.pdf`, `.docx`, `.txt`, `.md`
- `POST /api/load-sample` — Indexes `sample_docs/sample_notes.pdf`
- `DELETE /api/sources/<source_name>` — Deletes chunks for one document
- `DELETE /api/sources` — Clears all chunks (`clear_all_sources`)
- `POST /api/ask` — Multi-turn query rewrite, hybrid/vector/bm25 retrieval, grounded answer, and telemetry
- `POST /api/quiz` — Generates grounded MCQs (`source`, `num_questions`, `difficulty`)

### Front-End (`templates/index.html`, `static/style.css`, `static/app.js`)
- **Theme:** `[data-theme="dark"]` (default) and `[data-theme="light"]`, toggled via `#theme-toggle-btn` and persisted under `localStorage["mimir-theme"]`.
- **Uploader:** Drag-and-drop `#dropzone` + multi-file queue chips (`#selected-files`) + `#sample-btn` + `#clear-sources-btn`.
- **Ask Mimir View (`#chat-view`):** Safe HTML-escaped `renderMarkdown` renderer turning `[source, Page/Section N]` tags into `.inline-citation` buttons that open the `Sources & Metrics` `<details>` panel and highlight the matching `.citation-card`. Includes `#clear-chat-btn` and rewritten-query pill (`.rewrite-pill`).
- **Quiz Me View (`#quiz-view`):** Mode switcher (`#tab-chat-btn`, `#tab-quiz-btn`), scope/count/difficulty toolbar, live progress/score summary bar (`.quiz-summary-bar`), immediate option feedback (`.correct` / `.wrong`), citation badge, and collapsible `View Source Excerpt`.

---

## 4. How to Run & Test

```powershell
Set-Location "C:\Users\Rajavardhan\VSCode\Workspace\mimir"

# Run automated test suite (offline, mocked Gemini + EphemeralClient)
.\.venv\Scripts\python.exe -m pytest -v

# Start local Flask server on http://127.0.0.1:5000
.\.venv\Scripts\python.exe app.py
```

Environment variables in `.env`:
- `GEMINI_API_KEY` (required)
- `GEMINI_MODEL` (optional, defaults to `gemini-3.5-flash-lite`)

---

## 5. Verification Status (Last Run in This Session)

- **`pytest -v`:** **5 passed in 1.35s** (`test_chunk_text_word_aligned`, `test_docx_and_txt_ingestion_and_reupload_sync`, `test_hybrid_search_and_groundedness`, `test_flask_api_upload_ask_rewrite_and_clear`, `test_quiz_generation_and_api`). Note: these tests use `FakeGeminiClient` and `chromadb.EphemeralClient()`.
- **Live Gemini End-to-End Checks (via Flask `test_client()`):**
  - Verified `/`, `/api/health`, `/api/load-sample`, `/api/ask` (including multi-turn query rewriting and `Grounded` citation verification), `/api/quiz` (returned `200` with `3` grounded MCQs across Pages 1–3 of `sample_notes.pdf`), and `/api/sources` (`DELETE` cleanup).
- **Manual UI Check:** User confirmed the app and front-end (including Quiz Me) work as intended.

---

## 6. Suggested Next Steps (If Continuing Later)

- **Quiz Enhancements:** Quiz score history across sessions, short-answer/flashcard mode, or exporting quiz results to Markdown/PDF.
- **OCR for Scanned PDFs:** Optional fallback (e.g., `pytesseract` or Gemini multimodal page vision) when `pypdf` extracts empty text from scanned PDFs.
- **Evaluation Benchmark Script:** Automated ablation runner comparing `vector` vs. `bm25` vs. `hybrid` retrieval precision/recall for project report charts or viva defense.
- **Submission Assets:** Export the Mermaid architecture diagram from `README.md` or prepare slide deck notes for the academic viva.
