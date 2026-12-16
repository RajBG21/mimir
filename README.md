<div align="center">

<img src="docs/mimir-logo.svg" alt="Mimir — Well of Grounded Knowledge" width="600" />

<br />

**Citation-grounded Retrieval-Augmented Generation (RAG) web app and interactive study quiz companion.**

[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Flask](https://img.shields.io/badge/Flask-3.x-000000?style=flat-square&logo=flask&logoColor=white)](https://flask.palletsprojects.com/)
[![ChromaDB](https://img.shields.io/badge/ChromaDB-Vector_Store-FF6F00?style=flat-square)](https://www.trychroma.com/)
[![Gemini API](https://img.shields.io/badge/Gemini-3.5_Flash_Lite-4285F4?style=flat-square&logo=google&logoColor=white)](https://ai.google.dev/)
[![License: MIT](https://img.shields.io/badge/License-MIT-e5b85c?style=flat-square)](LICENSE)

[Features](#-features) · [Architecture](#-system-architecture) · [Quick Start](#-quick-start) · [API Reference](#-api-reference) · [Tests](#-running-tests)

</div>

---

> *Named after **Mímir**, guardian of the Well of Wisdom in Norse mythology — designed to answer questions and quiz your understanding strictly from your own documents, with zero hallucination and verifiable inline citations.*

---

## ✨ Features

| Capability | Details |
| :--- | :--- |
| **Multi-Format Ingestion** | Drag-and-drop multi-file upload supporting **`.pdf`**, **`.docx`** (paragraphs + tables), **`.txt`**, and **`.md`**. |
| **Hybrid Search (Vector + BM25)** | Combines dense semantic search (`gemini-embedding-001` in ChromaDB) with sparse keyword scoring (`PositiveBM25`) via **Reciprocal Rank Fusion (RRF)**—plus live mode switching (`Hybrid`, `Vector Only`, `BM25 Only`). |
| **Multi-Turn Query Rewriting** | Resolves follow-up pronouns (e.g., *"What is his USN?"*) into standalone search queries using conversation history and displays the rewritten query in the UI. |
| **Verified Inline Citations** | Every answer renders formatted Markdown with **clickable `[source, Page/Section N]` pills** that open the Sources & Metrics drawer and highlight the exact excerpt card. |
| **Grounding & Latency Telemetry** | Measures `rewrite_ms`, `retrieval_ms`, `generation_ms`, `total_ms`, `vector_hits`, `bm25_hits`, and deterministic **Citation Coverage**. |
| **Interactive Quiz Me Mode** | Generates grounded 4-option MCQs (`Easy`, `Medium`, `Hard`; `3` / `5` / `8` questions) scoped to all documents or a single file, with instant feedback, explanations, score tracking, and expandable source excerpts. |
| **Polished Norse UI** | Dark / Light theme toggle persisted in `localStorage`, synchronized persistent document store, and one-click sample notes loader. |

---

## 🏗 System Architecture

```mermaid
flowchart LR
    U["User / Browser UI"] -->|"1. Upload (.pdf, .docx, .txt, .md)"| ING["Ingestion Pipeline"]
    ING -->|"Extract Pages / Sections"| CHK["Word-Aligned Chunker"]
    CHK -->|"Embed (RETRIEVAL_DOCUMENT)"| VDB[("ChromaDB Persistent Store")]
    VDB -->|"Single Source of Truth"| BM25["Dynamic PositiveBM25 Index"]

    U -->|"2. Question + Chat History"| RW["Multi-Turn Query Rewriter"]
    RW -->|"Standalone Search Query"| RET{"Hybrid Retriever"}
    RET -->|"Dense Cosine Similarity"| VDB
    RET -->|"Sparse Keyword Match"| BM25
    VDB --> RRF["Reciprocal Rank Fusion (RRF)"]
    BM25 --> RRF
    RRF -->|"Top-K Context Chunks"| GEN["Grounded Gemini Generator"]
    GEN -->|"Inline Citations"| VER["Citation Verifier & Telemetry"]
    VER -->|"Answer + Scores + Metrics"| U

    VDB -->|"3. Balanced Chunk Sampling"| QUIZ["Grounded MCQ Quiz Generator"]
    QUIZ -->|"JSON MCQs + Excerpts"| U
```

### Hybrid Scoring Formula (RRF)

Candidate rankings from dense vector similarity and sparse BM25 keyword matching are fused with **Reciprocal Rank Fusion** ($k = 60$):

$$\text{RRF}(d) = \frac{1}{k + r_{\text{vector}}(d)} + \frac{1}{k + r_{\text{bm25}}(d)}$$

This prevents exact identifiers (IDs, acronyms, course codes) from being missed by semantic-only retrieval while preserving conceptual recall.

---

## 🚀 Quick Start

### 1. Clone & Create a Virtual Environment

**Windows (PowerShell):**
```powershell
git clone https://github.com/RajBG21/mimir.git
cd mimir
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

**macOS / Linux:**
```bash
git clone https://github.com/RajBG21/mimir.git
cd mimir
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure Environment Variables

Copy `.env.example` to `.env` and add your [Google AI Studio](https://aistudio.google.com/) API key:

```powershell
copy .env.example .env
```

```env
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-3.5-flash-lite
```

### 3. Run Mimir

```powershell
python app.py
```

Open **http://127.0.0.1:5000** in your browser. Click **Load Sample Notes** to try it immediately or drag and drop your own files.

---

## ☁️ Deploy on Render

This repository includes `render.yaml` and `Procfile` preconfigured for Render:

1. In [Render](https://render.com/), click **New → Blueprint** (or **New → Web Service**) and connect `RajBG21/mimir`.
2. Set the required secret environment variable **`GEMINI_API_KEY`** when prompted.
3. Render builds with `pip install -r requirements.txt` and starts with:
   ```bash
   gunicorn "app:create_app()" --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 120 --access-logfile - --error-logfile -
   ```
   *(Single worker with 4 threads avoids SQLite file-lock contention on local ChromaDB.)*

---

## 🧪 Running Tests

The test suite verifies chunking, multi-format ingestion, re-upload synchronization, hybrid RRF scoring, groundedness verification, multi-turn query rewriting, and quiz generation offline using an ephemeral ChromaDB instance and mocked Gemini client:

```powershell
python -m pytest -v
```

---

## 📡 API Reference

<details>
<summary><strong>Click to expand all REST endpoints</strong></summary>

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/` | Render the Mimir web interface |
| `GET` | `/api/health` | Index health, document count, and ChromaDB path diagnostics |
| `GET` | `/api/sources` | List all indexed documents directly from ChromaDB |
| `POST` | `/api/upload` | Ingest one or more `.pdf`, `.docx`, `.txt`, `.md` files |
| `POST` | `/api/load-sample` | Load bundled `sample_docs/sample_notes.pdf` |
| `DELETE` | `/api/sources/<name>` | Remove a specific document from ChromaDB |
| `DELETE` | `/api/sources` | Clear all documents from ChromaDB |
| `POST` | `/api/ask` | Rewrite query, run hybrid retrieval, generate grounded answer & telemetry |
| `POST` | `/api/quiz` | Generate grounded MCQ comprehension quizzes from indexed files |

</details>

---

## 📁 Project Structure

```text
mimir/
├── app.py                  # Flask application factory & API endpoints
├── rag_engine.py           # Ingestion, chunking, Hybrid RRF, query rewriting, quiz & metrics
├── requirements.txt        # Python dependencies (including Gunicorn)
├── Procfile                # Production WSGI start command
├── render.yaml             # Render Blueprint configuration
├── docs/
│   └── mimir-logo.svg      # Custom Mimir vector banner
├── sample_docs/
│   └── sample_notes.pdf    # Sample PDF for instant evaluation
├── static/
│   ├── app.js              # Upload queue, Markdown + clickable citations, Quiz Arena UI
│   └── style.css           # Dark/light theme tokens and responsive layout
├── templates/
│   └── index.html          # Main application template
└── tests/
    └── test_mimir.py       # Automated unit & Flask API test suite
```

---

## 📄 License

Released under the [MIT License](LICENSE).
