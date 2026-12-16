"""Mimir Flask Application: Multi-format Hybrid RAG Q&A with Conversational Memory & Metrics."""

from __future__ import annotations

import os
import tempfile
import threading
import time
from typing import Any

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from google.genai import errors
from werkzeug.utils import secure_filename

import rag_engine

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SAMPLE_PDF_PATH = os.path.join(BASE_DIR, "sample_docs", "sample_notes.pdf")


def create_app(ai_client: Any = None, collection: Any = None) -> Flask:
    """Create and configure the Mimir Flask application."""
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB max upload size

    state: dict[str, Any] = {
        "ai_client": ai_client,
        "collection": collection,
    }
    init_lock = threading.Lock()

    def _ensure_clients() -> tuple[Any, Any]:
        if state["ai_client"] is None or state["collection"] is None:
            with init_lock:
                if state["ai_client"] is None or state["collection"] is None:
                    client, col = rag_engine.get_clients()
                    state["ai_client"] = client
                    state["collection"] = col
        return state["ai_client"], state["collection"]

    @app.get("/")
    def index():
        """Render the Mimir RAG interface."""
        return render_template(
            "index.html", sample_available=os.path.exists(SAMPLE_PDF_PATH)
        )

    @app.get("/api/health")
    def health():
        """Return fast health response for Render port/health probes."""
        col = state["collection"]
        return jsonify(
            {
                "status": "ok",
                "app": "Mimir",
                "initialized": col is not None,
                "total_chunks": col.count() if col is not None else 0,
            }
        )

    @app.get("/api/sources")
    def get_sources():
        """Return all indexed documents and their chunk counts from ChromaDB."""
        _, col = _ensure_clients()
        sources = rag_engine.list_sources(col)
        return jsonify(
            {
                "sources": sources,
                "total_chunks": col.count(),
                "supported_extensions": sorted(rag_engine.SUPPORTED_EXTENSIONS),
            }
        )

    @app.post("/api/upload")
    def upload_documents():
        """Accept single or multiple (.pdf, .docx, .txt, .md) files and index them."""
        client, col = _ensure_clients()
        uploaded_files = request.files.getlist("files") or request.files.getlist("file")
        uploaded_files = [f for f in uploaded_files if f and f.filename]

        if not uploaded_files:
            return jsonify({"error": "No files selected."}), 400

        indexed: list[dict[str, Any]] = []
        failed: list[dict[str, str]] = []

        for uploaded in uploaded_files:
            filename = secure_filename(uploaded.filename)
            ext = os.path.splitext(filename)[1].lower()
            if ext not in rag_engine.SUPPORTED_EXTENSIONS:
                failed.append(
                    {
                        "source": uploaded.filename,
                        "error": f"Unsupported file type '{ext}'. Use PDF, DOCX, TXT, or MD.",
                    }
                )
                continue

            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
                    tmp_path = tmp.name
                uploaded.save(tmp_path)

                stats = rag_engine.ingest_document(
                    client, col, tmp_path, source_name=filename
                )
                indexed.append(stats)
            except ValueError as exc:
                failed.append({"source": filename, "error": str(exc)})
            except errors.APIError as exc:
                failed.append(
                    {"source": filename, "error": f"Gemini embedding error: {exc}"}
                )
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    os.remove(tmp_path)

        if not indexed:
            status_code = 502 if any("Gemini" in f["error"] for f in failed) else 400
            return (
                jsonify(
                    {
                        "error": failed[0]["error"] if failed else "Upload failed.",
                        "indexed": indexed,
                        "failed": failed,
                    }
                ),
                status_code,
            )

        payload: dict[str, Any] = {
            "indexed": indexed,
            "failed": failed,
            "total_chunks": col.count(),
        }
        if len(indexed) == 1:
            payload.update(indexed[0])
        return jsonify(payload), 201

    @app.post("/api/load-sample")
    def load_sample_pdf():
        """Index the bundled sample_notes.pdf for quick evaluation."""
        if not os.path.exists(SAMPLE_PDF_PATH):
            return jsonify({"error": "Sample notes PDF not found."}), 404
        client, col = _ensure_clients()
        try:
            stats = rag_engine.ingest_document(
                client, col, SAMPLE_PDF_PATH, source_name="sample_notes.pdf"
            )
            return jsonify(stats), 201
        except errors.APIError as exc:
            return jsonify({"error": f"Gemini embedding error: {exc}"}), 502

    @app.delete("/api/sources/<path:source_name>")
    def remove_source(source_name: str):
        """Delete all indexed chunks for the specified document."""
        _, col = _ensure_clients()
        rag_engine.delete_source(col, source_name)
        return jsonify({"deleted": source_name, "total_chunks": col.count()})

    @app.delete("/api/sources")
    def clear_sources():
        """Clear all indexed documents from ChromaDB."""
        _, col = _ensure_clients()
        deleted_count = rag_engine.clear_all_sources(col)
        return jsonify({"cleared_chunks": deleted_count, "total_chunks": 0})

    @app.post("/api/ask")
    def ask_question():
        """Rewrite query with history, run hybrid retrieval, generate answer, and return metrics."""
        t_start = time.perf_counter()
        payload = request.get_json(silent=True) or {}
        question = (payload.get("question") or "").strip()
        source_filter = (payload.get("source") or "").strip() or None
        search_mode = (payload.get("search_mode") or "hybrid").strip().lower()
        history = payload.get("history") or []
        if not isinstance(history, list):
            history = []

        try:
            top_k = max(1, min(8, int(payload.get("top_k", 4))))
        except (TypeError, ValueError):
            top_k = 4

        if not question:
            return jsonify({"error": "Please enter a question."}), 400

        client, col = _ensure_clients()
        if col.count() == 0:
            return jsonify(
                {
                    "answer": (
                        "Mimir's well is empty. Upload a PDF, DOCX, or TXT file on the left "
                        "(or click **Load Sample Notes**) to begin."
                    ),
                    "sources": [],
                    "model": None,
                    "original_question": question,
                    "rewritten_query": question,
                    "was_rewritten": False,
                    "metrics": {
                        "rewrite_ms": 0.0,
                        "retrieval_ms": 0.0,
                        "generation_ms": 0.0,
                        "total_ms": round((time.perf_counter() - t_start) * 1000, 1),
                        "search_mode": search_mode,
                        "corpus_chunks": 0,
                        "vector_hits": 0,
                        "bm25_hits": 0,
                        "fused_count": 0,
                        "top_similarity": 0.0,
                        "top_rrf_score": 0.0,
                        "grounding_status": "Abstained",
                        "citation_coverage": 1.0,
                        "cited_sources_count": 0,
                        "verified_citations": [],
                        "invalid_citations": [],
                    },
                }
            )

        try:
            search_query, was_rewritten, rewrite_ms = rag_engine.rewrite_query_with_history(
                client, question, history
            )
            matches, retrieval_telemetry = rag_engine.retrieve_chunks(
                client,
                col,
                search_query,
                source_filter=source_filter,
                top_k=top_k,
                search_mode=search_mode,
            )

            if not matches:
                total_ms = round((time.perf_counter() - t_start) * 1000, 1)
                return jsonify(
                    {
                        "answer": (
                            "No excerpts met the relevance threshold in the selected documents. "
                            "The indexed sources do not appear to cover this question."
                        ),
                        "sources": [],
                        "model": None,
                        "original_question": question,
                        "rewritten_query": search_query,
                        "was_rewritten": was_rewritten,
                        "metrics": {
                            **retrieval_telemetry,
                            "rewrite_ms": rewrite_ms,
                            "generation_ms": 0.0,
                            "total_ms": total_ms,
                            "grounding_status": "Abstained",
                            "citation_coverage": 1.0,
                            "cited_sources_count": 0,
                            "verified_citations": [],
                            "invalid_citations": [],
                        },
                    }
                )

            answer, model_used, generation_ms = rag_engine.generate_answer(
                client, question, matches, history=history
            )
            grounding = rag_engine.compute_groundedness_metrics(answer, matches)
            total_ms = round((time.perf_counter() - t_start) * 1000, 1)

            return jsonify(
                {
                    "answer": answer,
                    "sources": matches,
                    "model": model_used,
                    "original_question": question,
                    "rewritten_query": search_query,
                    "was_rewritten": was_rewritten,
                    "metrics": {
                        **retrieval_telemetry,
                        "rewrite_ms": rewrite_ms,
                        "generation_ms": generation_ms,
                        "total_ms": total_ms,
                        **grounding,
                    },
                }
            )
        except errors.APIError as exc:
            return jsonify({"error": f"Gemini API error: {exc}"}), 502

    @app.post("/api/quiz")
    def generate_quiz_route():
        """Generate grounded multiple-choice questions to test understanding of indexed files."""
        payload = request.get_json(silent=True) or {}
        source_filter = (payload.get("source") or "").strip() or None
        difficulty = (payload.get("difficulty") or "medium").strip().lower()

        try:
            num_questions = int(payload.get("num_questions", 5))
        except (TypeError, ValueError):
            num_questions = 5

        client, col = _ensure_clients()
        if col.count() == 0:
            return (
                jsonify(
                    {
                        "error": "No documents are indexed yet. Upload a file or load Sample Notes first."
                    }
                ),
                400,
            )

        try:
            quiz = rag_engine.generate_quiz(
                client,
                col,
                source_filter=source_filter,
                num_questions=num_questions,
                difficulty=difficulty,
            )
            return jsonify(quiz), 200
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except errors.APIError as exc:
            return jsonify({"error": f"Gemini API error: {exc}"}), 502

    return app


if __name__ == "__main__":
    application = create_app()
    application.run(debug=True, use_reloader=False, port=5000)
