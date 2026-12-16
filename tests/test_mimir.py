"""Unit and API tests for Mimir RAG Engine and Flask routes."""

from __future__ import annotations

import hashlib
import io
import json
from types import SimpleNamespace

import chromadb
from docx import Document as DocxDocument

import app as app_module
import rag_engine


class FakeEmbeddingsAPI:
    """Deterministic bag-of-hash embeddings for offline testing."""

    @staticmethod
    def _vec(text: str) -> list[float]:
        dims = 16
        vec = [0.0] * dims
        tokens = rag_engine.tokenize(text) or ["empty"]
        for tok in tokens:
            digest = hashlib.sha256(tok.encode("utf-8")).digest()
            idx = digest[0] % dims
            vec[idx] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        return [v / norm for v in vec]

    def embed_content(self, model: str, contents: list[str], config=None):
        embs = [SimpleNamespace(values=self._vec(t)) for t in contents]
        return SimpleNamespace(embeddings=embs)


class FakeModelsAPI(FakeEmbeddingsAPI):
    def generate_content(self, model: str, contents: str, config=None):
        sys_inst = getattr(config, "system_instruction", "") or ""
        if "query-rewriting" in sys_inst:
            if "his" in contents.lower():
                return SimpleNamespace(text="What is Rahul Sharma's USN?")
            return SimpleNamespace(text="What is the topic?")
        if "Quiz Master" in sys_inst:
            payload = {
                "questions": [
                    {
                        "question": "What is Rahul Sharma's USN?",
                        "options": [
                            "1MS21CS001",
                            "1MS21CS042",
                            "1MS21CS099",
                            "1MS20EC010",
                        ],
                        "correct_index": 1,
                        "explanation": "The document states Rahul Sharma holds USN 1MS21CS042.",
                        "citation": "records.txt, Section 1",
                    }
                ]
            }
            return SimpleNamespace(text=json.dumps(payload))
        return SimpleNamespace(
            text="Rahul Sharma's USN is **1MS21CS042** [records.txt, Section 1]."
        )


class FakeGeminiClient:
    def __init__(self):
        self.models = FakeModelsAPI()


def _ephemeral_collection(name: str = "test_mimir"):
    client = chromadb.EphemeralClient()
    try:
        client.delete_collection(name)
    except Exception:
        pass
    return client.create_collection(name=name, metadata={"hnsw:space": "cosine"})


def test_chunk_text_word_aligned():
    text = " ".join(f"word{i}" for i in range(120))
    chunks = rag_engine.chunk_text(text, chunk_size=120, overlap=25)
    assert len(chunks) > 2
    assert all(len(c) <= 120 for c in chunks)


def test_docx_and_txt_ingestion_and_reupload_sync(tmp_path):
    ai_client = FakeGeminiClient()
    collection = _ephemeral_collection("sync_test")

    docx_path = tmp_path / "notes.docx"
    doc = DocxDocument()
    doc.add_paragraph("Mimir is the Norse guardian of the Well of Wisdom.")
    doc.add_paragraph("Hybrid search combines dense vector embeddings with BM25.")
    doc.save(docx_path)

    stats1 = rag_engine.ingest_document(
        ai_client, collection, str(docx_path), source_name="notes.docx"
    )
    assert stats1["file_type"] == "docx"
    assert stats1["chunks"] >= 1

    # Re-upload shorter version with same name; verify old chunks don't linger
    txt_v1 = tmp_path / "records.txt"
    txt_v1.write_text(("Alpha beta gamma delta. " * 60).strip(), encoding="utf-8")
    v1_stats = rag_engine.ingest_document(
        ai_client, collection, str(txt_v1), source_name="records.txt"
    )
    assert v1_stats["chunks"] > 1

    txt_v1.write_text("Rahul Sharma has USN 1MS21CS042.", encoding="utf-8")
    v2_stats = rag_engine.ingest_document(
        ai_client, collection, str(txt_v1), source_name="records.txt"
    )
    assert v2_stats["chunks"] == 1

    sources = {s["source"]: s for s in rag_engine.list_sources(collection)}
    assert sources["records.txt"]["chunks"] == 1


def test_hybrid_search_and_groundedness(tmp_path):
    ai_client = FakeGeminiClient()
    collection = _ephemeral_collection("hybrid_test")

    txt_path = tmp_path / "records.txt"
    txt_path.write_text(
        "Student Rahul Sharma holds USN 1MS21CS042 in Computer Science.",
        encoding="utf-8",
    )
    rag_engine.ingest_document(
        ai_client, collection, str(txt_path), source_name="records.txt"
    )

    matches, telemetry = rag_engine.retrieve_chunks(
        ai_client, collection, "1MS21CS042 USN", search_mode="hybrid"
    )
    assert len(matches) == 1
    assert matches[0]["bm25_score"] > 0
    assert matches[0]["rrf_score"] > 0
    assert telemetry["bm25_hits"] >= 1

    answer, model_used, gen_ms = rag_engine.generate_answer(
        ai_client, "What is Rahul's USN?", matches
    )
    metrics = rag_engine.compute_groundedness_metrics(answer, matches)
    assert model_used
    assert gen_ms >= 0
    assert metrics["grounding_status"] == "Grounded"
    assert "records.txt, Section 1" in metrics["verified_citations"]


def test_flask_api_upload_ask_rewrite_and_clear():
    ai_client = FakeGeminiClient()
    collection = _ephemeral_collection("flask_test")
    flask_app = app_module.create_app(ai_client=ai_client, collection=collection)
    client = flask_app.test_client()

    # Initial empty state
    res = client.get("/api/sources")
    assert res.status_code == 200
    assert res.get_json()["total_chunks"] == 0

    # Multi-file upload (.txt + .md)
    res_up = client.post(
        "/api/upload",
        data={
            "files": [
                (io.BytesIO(b"Rahul Sharma has USN 1MS21CS042."), "records.txt"),
                (io.BytesIO(b"# Overview\nMimir uses hybrid RRF search."), "readme.md"),
            ]
        },
        content_type="multipart/form-data",
    )
    assert res_up.status_code == 201
    up_data = res_up.get_json()
    assert len(up_data["indexed"]) == 2

    # Multi-turn ask triggering query rewrite
    res_ask = client.post(
        "/api/ask",
        json={
            "question": "What is his USN?",
            "search_mode": "hybrid",
            "history": [
                {"role": "user", "content": "Tell me about Rahul Sharma."},
                {"role": "assistant", "content": "Rahul Sharma is a student."},
            ],
        },
    )
    assert res_ask.status_code == 200
    ask_data = res_ask.get_json()
    assert ask_data["was_rewritten"] is True
    assert "1MS21CS042" in ask_data["rewritten_query"] or "USN" in ask_data["rewritten_query"]
    assert ask_data["metrics"]["grounding_status"] == "Grounded"

    # Clear all sources
    res_clear = client.delete("/api/sources")
    assert res_clear.status_code == 200
    assert client.get("/api/sources").get_json()["total_chunks"] == 0


def test_quiz_generation_and_api():
    ai_client = FakeGeminiClient()
    collection = _ephemeral_collection("quiz_test")
    flask_app = app_module.create_app(ai_client=ai_client, collection=collection)
    client = flask_app.test_client()

    # Empty index returns 400
    res_empty = client.post("/api/quiz", json={"num_questions": 3})
    assert res_empty.status_code == 400

    # Upload a document and generate quiz
    res_up = client.post(
        "/api/upload",
        data={"files": [(io.BytesIO(b"Rahul Sharma has USN 1MS21CS042."), "records.txt")]},
        content_type="multipart/form-data",
    )
    assert res_up.status_code == 201

    res_quiz = client.post(
        "/api/quiz",
        json={"source": "records.txt", "num_questions": 3, "difficulty": "easy"},
    )
    assert res_quiz.status_code == 200
    quiz_data = res_quiz.get_json()
    assert quiz_data["source"] == "records.txt"
    assert quiz_data["difficulty"] == "easy"
    assert len(quiz_data["questions"]) == 1
    q = quiz_data["questions"][0]
    assert q["correct_index"] == 1
    assert q["citation"] == "records.txt, Section 1"
    assert "1MS21CS042" in q["excerpt"]


def test_lazy_health_without_api_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    flask_app = app_module.create_app()
    client = flask_app.test_client()

    res_head = client.head("/")
    assert res_head.status_code == 200

    res_health = client.get("/api/health")
    assert res_health.status_code == 200
    assert res_health.get_json()["status"] == "ok"
