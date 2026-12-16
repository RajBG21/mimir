"""Mimir RAG Engine: Multi-format ingestion, ChromaDB + BM25 Hybrid Search (RRF),
multi-turn query rewriting, grounded Gemini generation, and retrieval telemetry.
"""

from __future__ import annotations

import json
import math
import os
import random
import re
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any

import chromadb
from docx import Document as DocxDocument
from google import genai
from google.genai import errors, types
from pypdf import PdfReader
from rank_bm25 import BM25Okapi

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CHROMA_DIR = os.path.join(BASE_DIR, "chroma_db")
COLLECTION_NAME = "mimir_docs"
DEFAULT_CHAT_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
EMBEDDING_MODEL = "gemini-embedding-001"

MIN_SIMILARITY = 0.58
MIN_BM25_SIMILARITY_FLOOR = 0.32
MIN_BM25_SCORE = 0.40
RRF_K = 60

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}

STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "by",
        "can", "could", "did", "do", "does", "for", "from", "had", "has",
        "have", "he", "her", "here", "hers", "him", "his", "how", "i", "if",
        "in", "into", "is", "it", "its", "may", "me", "might", "more", "most",
        "my", "no", "not", "of", "on", "or", "our", "out", "she", "should",
        "so", "some", "such", "than", "that", "the", "their", "them", "then",
        "there", "these", "they", "this", "those", "to", "too", "up", "us",
        "was", "we", "were", "what", "when", "where", "which", "who", "whom",
        "why", "will", "with", "would", "you", "your",
    }
)

SYSTEM_INSTRUCTION = """You are Mimir, a precise, scholarly document Q&A assistant grounded in the user's indexed files.
Answer the user's question using ONLY the provided context excerpts.
- Format your answer clearly using clean Markdown (short paragraphs, bullet points, or bold terms where helpful).
- Cite your sources inline immediately after the facts they support using the exact bracketed tag shown in each excerpt header, e.g. [sample_notes.pdf, Page 2] or [syllabus.docx, Section 1].
- Never combine multiple sources into one bracket; write separate brackets like [doc1.pdf, Page 1] [doc2.txt, Section 3].
- If the excerpts do not contain enough information to answer the question, state clearly: "The provided documents do not contain enough information to answer this question."
- Do not rely on outside knowledge or invent facts, numbers, or citations."""

REWRITE_INSTRUCTION = """You are a query-rewriting assistant for a document search system.
Given recent conversation turns and a follow-up question, rewrite the follow-up into a single, concise, standalone search query that resolves pronouns (he, she, it, they, this, that) and implicit references.
Rules:
- Output ONLY the rewritten search query text, with no quotes, labels, or explanation.
- If the latest question is already self-contained and clear without chat history, return it unchanged.
- Preserve specific names, IDs, codes, and technical terms exactly."""


def get_clients() -> tuple[genai.Client, chromadb.Collection]:
    """Initialize and return the Gemini client and persistent ChromaDB collection."""
    if not os.getenv("GEMINI_API_KEY"):
        raise RuntimeError("Missing GEMINI_API_KEY in environment or .env file.")
    ai_client = genai.Client()
    os.makedirs(CHROMA_DIR, exist_ok=True)
    chroma_client = chromadb.PersistentClient(path=CHROMA_DIR)
    collection = chroma_client.get_or_create_collection(
        name=COLLECTION_NAME,
        metadata={"hnsw:space": "cosine"},
    )
    return ai_client, collection


def tokenize(text: str) -> list[str]:
    """Tokenize text into lowercase alphanumeric terms, removing common stopwords."""
    raw_tokens = re.findall(r"[a-z0-9]+", text.lower())
    filtered = [t for t in raw_tokens if t not in STOPWORDS]
    return filtered if filtered else raw_tokens


def _extract_pdf_sections(file_path: str) -> tuple[list[tuple[int, str]], str]:
    """Extract (page_number, cleaned_text) pairs from a PDF file."""
    reader = PdfReader(file_path)
    sections: list[tuple[int, str]] = []
    for page_num, page in enumerate(reader.pages, start=1):
        cleaned = " ".join((page.extract_text() or "").split())
        if cleaned:
            sections.append((page_num, cleaned))
    return sections, "Page"


def _group_paragraphs_into_sections(
    paragraphs: list[str], target_chars: int = 1200
) -> list[tuple[int, str]]:
    """Group non-empty text blocks into numbered sections of roughly target_chars."""
    sections: list[tuple[int, str]] = []
    buffer: list[str] = []
    current_len = 0
    section_num = 1

    for para in paragraphs:
        cleaned = " ".join(para.split())
        if not cleaned:
            continue
        if buffer and current_len + len(cleaned) > target_chars:
            sections.append((section_num, "\n".join(buffer)))
            section_num += 1
            buffer = [cleaned]
            current_len = len(cleaned)
        else:
            buffer.append(cleaned)
            current_len += len(cleaned) + 1

    if buffer:
        sections.append((section_num, "\n".join(buffer)))
    return sections


def _extract_docx_sections(file_path: str) -> tuple[list[tuple[int, str]], str]:
    """Extract (section_number, cleaned_text) pairs from a DOCX document."""
    doc = DocxDocument(file_path)
    blocks: list[str] = [p.text for p in doc.paragraphs if p.text and p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [" ".join(c.text.split()) for c in row.cells if c.text and c.text.strip()]
            if cells:
                blocks.append(" | ".join(cells))
    return _group_paragraphs_into_sections(blocks), "Section"


def _extract_text_sections(file_path: str) -> tuple[list[tuple[int, str]], str]:
    """Extract (section_number, cleaned_text) pairs from a TXT or Markdown file."""
    try:
        with open(file_path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except UnicodeDecodeError:
        with open(file_path, "r", encoding="latin-1", errors="replace") as fh:
            raw = fh.read()

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", raw) if p.strip()]
    return _group_paragraphs_into_sections(paragraphs), "Section"


def extract_document_sections(file_path: str, ext: str | None = None) -> tuple[list[tuple[int, str]], str]:
    """Extract structured (unit_number, text) pairs and unit label from PDF, DOCX, TXT, or MD."""
    extension = (ext or os.path.splitext(file_path)[1]).lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise ValueError(
            f"Unsupported file type '{extension}'. Allowed: {', '.join(sorted(SUPPORTED_EXTENSIONS))}"
        )

    if extension == ".pdf":
        return _extract_pdf_sections(file_path)
    if extension == ".docx":
        return _extract_docx_sections(file_path)
    return _extract_text_sections(file_path)


def chunk_text(text: str, chunk_size: int = 420, overlap: int = 85) -> list[str]:
    """Split text into overlapping word-aligned chunks."""
    if overlap >= chunk_size:
        raise ValueError("overlap must be smaller than chunk_size")

    chunks: list[str] = []
    start = 0
    text_len = len(text)

    while start < text_len:
        end = min(start + chunk_size, text_len)
        if end < text_len:
            space_idx = text.rfind(" ", start, end)
            if space_idx > start + (chunk_size // 2):
                end = space_idx

        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)

        if end >= text_len:
            break

        next_start = max(end - overlap, start + 1)
        next_space = text.find(" ", next_start, end)
        if next_space != -1:
            next_start = next_space + 1
        start = next_start

    return chunks


def embed_texts(
    ai_client: genai.Client, texts: list[str], task_type: str, batch_size: int = 50
) -> list[list[float]]:
    """Embed texts in batches using Gemini embeddings."""
    vectors: list[list[float]] = []
    for i in range(0, len(texts), batch_size):
        batch = texts[i : i + batch_size]
        response = ai_client.models.embed_content(
            model=EMBEDDING_MODEL,
            contents=batch,
            config=types.EmbedContentConfig(task_type=task_type),
        )
        vectors.extend(emb.values for emb in response.embeddings)
    return vectors


def ingest_document(
    ai_client: genai.Client,
    collection: chromadb.Collection,
    file_path: str,
    source_name: str | None = None,
) -> dict[str, Any]:
    """Parse, chunk, embed, and upsert a document into ChromaDB cleanly."""
    name = source_name or os.path.basename(file_path)
    ext = os.path.splitext(name)[1].lower() or os.path.splitext(file_path)[1].lower()
    sections, unit_label = extract_document_sections(file_path, ext=ext)

    if not sections:
        raise ValueError(
            f"No readable text found in '{name}'. If this is a scanned PDF, please OCR it first."
        )

    indexed_at = datetime.now(timezone.utc).isoformat()
    records: list[dict[str, Any]] = []
    for unit_num, unit_text in sections:
        for chunk_idx, chunk in enumerate(chunk_text(unit_text), start=1):
            citation = f"{name}, {unit_label} {unit_num}"
            records.append(
                {
                    "id": f"{name}::{unit_label.lower()}_{unit_num}::c_{chunk_idx}",
                    "text": chunk,
                    "metadata": {
                        "source": name,
                        "file_type": ext.lstrip("."),
                        "unit_label": unit_label,
                        "page": unit_num,
                        "chunk": chunk_idx,
                        "citation": citation,
                        "indexed_at": indexed_at,
                    },
                }
            )

    if not records:
        raise ValueError(f"No chunks could be generated from '{name}'.")

    vectors = embed_texts(
        ai_client, [r["text"] for r in records], task_type="RETRIEVAL_DOCUMENT"
    )

    # Delete previous chunks for the same source first so re-uploading a shorter
    # document never leaves orphaned chunks in ChromaDB.
    delete_source(collection, name)

    collection.upsert(
        ids=[r["id"] for r in records],
        documents=[r["text"] for r in records],
        metadatas=[r["metadata"] for r in records],
        embeddings=vectors,
    )
    return {
        "source": name,
        "file_type": ext.lstrip("."),
        "units": len(sections),
        "unit_label": unit_label,
        "chunks": len(records),
    }


def ingest_pdf(
    ai_client: genai.Client,
    collection: chromadb.Collection,
    pdf_path: str,
    source_name: str | None = None,
) -> dict[str, Any]:
    """Backward-compatible wrapper around ingest_document."""
    stats = ingest_document(ai_client, collection, pdf_path, source_name=source_name)
    stats["pages"] = stats["units"]
    return stats


def list_sources(collection: chromadb.Collection) -> list[dict[str, Any]]:
    """Return all indexed documents and their metadata directly from ChromaDB."""
    data = collection.get(include=["metadatas"])
    metadatas = data.get("metadatas") or []
    counts: Counter[str] = Counter()
    info: dict[str, dict[str, Any]] = {}

    for meta in metadatas:
        if not meta or "source" not in meta:
            continue
        src = meta["source"]
        counts[src] += 1
        existing = info.get(src)
        page_num = int(meta.get("page") or 1)
        if existing is None:
            info[src] = {
                "source": src,
                "file_type": meta.get("file_type", "pdf"),
                "unit_label": meta.get("unit_label", "Page"),
                "units": page_num,
            }
        else:
            existing["units"] = max(existing["units"], page_num)

    results = []
    for src in sorted(counts):
        entry = info[src]
        entry["chunks"] = counts[src]
        results.append(entry)
    return results


def delete_source(collection: chromadb.Collection, source_name: str) -> None:
    """Remove all chunks belonging to a specific source document."""
    existing = collection.get(where={"source": source_name}, include=[])
    ids = existing.get("ids") or []
    if ids:
        collection.delete(ids=ids)


def clear_all_sources(collection: chromadb.Collection) -> int:
    """Delete all chunks from the ChromaDB collection; return deleted count."""
    existing = collection.get(include=[])
    ids = existing.get("ids") or []
    if ids:
        collection.delete(ids=ids)
    return len(ids)


def _list_fallback_flash_models(
    ai_client: genai.Client, exclude: set[str]
) -> list[str]:
    """Discover newer available Gemini Flash text models."""
    candidates: list[str] = []
    excluded_tags = ("tts", "image", "audio", "robotics", "computer-use", "embedding")
    for model in ai_client.models.list():
        name = (getattr(model, "name", "") or "").removeprefix("models/")
        actions = getattr(model, "supported_actions", []) or []
        if (
            ("gemini-3" in name or "gemini-2.5" in name)
            and "flash" in name
            and name not in exclude
            and "generateContent" in actions
            and not any(tag in name for tag in excluded_tags)
        ):
            candidates.append(name)
    return sorted(candidates, reverse=True)


def _call_gemini_with_fallback(
    ai_client: genai.Client,
    contents: str,
    config: types.GenerateContentConfig,
) -> tuple[str, str]:
    """Invoke Gemini generate_content with automatic Flash model fallback."""
    models_to_try = list(dict.fromkeys([DEFAULT_CHAT_MODEL, "gemini-3.8-flash"]))
    tried_discovery = False
    idx = 0

    while idx < len(models_to_try):
        model_name = models_to_try[idx]
        idx += 1
        try:
            response = ai_client.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
            return (response.text or "").strip(), model_name
        except (errors.ServerError, errors.ClientError):
            if idx >= len(models_to_try) and not tried_discovery:
                tried_discovery = True
                models_to_try.extend(
                    _list_fallback_flash_models(ai_client, exclude=set(models_to_try))
                )
            if idx >= len(models_to_try):
                raise

    raise RuntimeError("No Gemini generation model succeeded.")


def rewrite_query_with_history(
    ai_client: genai.Client,
    question: str,
    history: list[dict[str, str]] | None,
) -> tuple[str, bool, float]:
    """Rewrite a follow-up question into a standalone search query using chat history."""
    if not history:
        return question, False, 0.0

    recent = history[-6:]
    transcript_lines = []
    for turn in recent:
        role = "User" if turn.get("role") == "user" else "Assistant"
        content = (turn.get("content") or "").strip()
        if content:
            transcript_lines.append(f"{role}: {content[:400]}")

    if not transcript_lines:
        return question, False, 0.0

    prompt = (
        "Conversation history:\n"
        + "\n".join(transcript_lines)
        + f"\n\nLatest user question: {question}\nStandalone search query:"
    )
    config = types.GenerateContentConfig(
        system_instruction=REWRITE_INSTRUCTION,
        temperature=0.0,
        http_options=types.HttpOptions(
            timeout=10_000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )

    t0 = time.perf_counter()
    rewritten, _ = _call_gemini_with_fallback(ai_client, prompt, config)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)

    cleaned = rewritten.strip().strip('"').strip("'")
    if not cleaned:
        return question, False, elapsed_ms

    was_rewritten = cleaned.lower() != question.strip().lower()
    return cleaned, was_rewritten, elapsed_ms


def _run_vector_search(
    ai_client: genai.Client,
    collection: chromadb.Collection,
    query: str,
    candidate_ids: list[str],
    source_filter: str | None,
    candidate_k: int,
) -> tuple[dict[str, float], dict[str, int]]:
    """Run dense ChromaDB vector query and return (similarity_by_id, rank_by_id)."""
    q_vec = embed_texts(ai_client, [query], task_type="RETRIEVAL_QUERY")[0]
    query_kwargs: dict[str, Any] = {
        "query_embeddings": [q_vec],
        "n_results": min(candidate_k, len(candidate_ids)),
    }
    if source_filter:
        query_kwargs["where"] = {"source": source_filter}

    results = collection.query(**query_kwargs)
    ids = (results.get("ids") or [[]])[0]
    dists = (results.get("distances") or [[]])[0]

    sim_by_id: dict[str, float] = {}
    rank_by_id: dict[str, int] = {}
    for rank, (doc_id, dist) in enumerate(zip(ids, dists), start=1):
        sim_by_id[doc_id] = max(0.0, 1.0 - float(dist))
        rank_by_id[doc_id] = rank
    return sim_by_id, rank_by_id


class PositiveBM25(BM25Okapi):
    """BM25Okapi with Lucene non-negative IDF so small corpora still score exact matches."""

    def _calc_idf(self, nd: dict[str, int]) -> None:
        for word, freq in nd.items():
            self.idf[word] = math.log(
                1.0 + (self.corpus_size - freq + 0.5) / (freq + 0.5)
            )


def _run_bm25_search(
    query: str,
    corpus_ids: list[str],
    corpus_docs: list[str],
    candidate_k: int,
) -> tuple[dict[str, float], dict[str, int]]:
    """Score documents using PositiveBM25 and return (score_by_id, rank_by_id)."""
    if not corpus_docs:
        return {}, {}

    tokenized_corpus = [tokenize(doc) for doc in corpus_docs]
    query_tokens = tokenize(query)
    if not query_tokens:
        return {}, {}

    bm25 = PositiveBM25(tokenized_corpus)
    scores = bm25.get_scores(query_tokens)

    scored_pairs = [
        (doc_id, float(score))
        for doc_id, score in zip(corpus_ids, scores)
        if score > 0.0
    ]
    scored_pairs.sort(key=lambda pair: pair[1], reverse=True)

    score_by_id: dict[str, float] = {}
    rank_by_id: dict[str, int] = {}
    for rank, (doc_id, score) in enumerate(scored_pairs[:candidate_k], start=1):
        score_by_id[doc_id] = score
        rank_by_id[doc_id] = rank
    return score_by_id, rank_by_id


def retrieve_chunks(
    ai_client: genai.Client,
    collection: chromadb.Collection,
    query: str,
    source_filter: str | None = None,
    top_k: int = 4,
    min_similarity: float = MIN_SIMILARITY,
    search_mode: str = "hybrid",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Retrieve top-K chunks via hybrid (Vector + BM25 + RRF), vector, or bm25 mode."""
    t0 = time.perf_counter()
    mode = search_mode if search_mode in {"hybrid", "vector", "bm25"} else "hybrid"

    get_kwargs: dict[str, Any] = {"include": ["documents", "metadatas"]}
    if source_filter:
        get_kwargs["where"] = {"source": source_filter}
    corpus = collection.get(**get_kwargs)

    corpus_ids: list[str] = corpus.get("ids") or []
    corpus_docs: list[str] = corpus.get("documents") or []
    corpus_metas: list[dict[str, Any]] = corpus.get("metadatas") or []

    if not corpus_ids:
        return [], {
            "search_mode": mode,
            "retrieval_ms": 0.0,
            "corpus_chunks": 0,
            "vector_hits": 0,
            "bm25_hits": 0,
            "fused_count": 0,
            "top_similarity": 0.0,
            "top_rrf_score": 0.0,
        }

    doc_lookup = {
        doc_id: (doc_text, meta or {})
        for doc_id, doc_text, meta in zip(corpus_ids, corpus_docs, corpus_metas)
    }

    candidate_k = min(max(top_k * 3, 12), len(corpus_ids))

    sim_by_id: dict[str, float] = {}
    vec_rank_by_id: dict[str, int] = {}
    if mode in {"hybrid", "vector"}:
        sim_by_id, vec_rank_by_id = _run_vector_search(
            ai_client, collection, query, corpus_ids, source_filter, candidate_k
        )

    bm25_by_id: dict[str, float] = {}
    bm25_rank_by_id: dict[str, int] = {}
    if mode in {"hybrid", "bm25"}:
        bm25_by_id, bm25_rank_by_id = _run_bm25_search(
            query, corpus_ids, corpus_docs, candidate_k
        )

    # Filter eligible candidates per mode to prevent noisy low-relevance matches
    eligible_ids: list[str] = []
    seen: set[str] = set()
    for doc_id in list(vec_rank_by_id.keys()) + list(bm25_rank_by_id.keys()):
        if doc_id in seen:
            continue
        seen.add(doc_id)
        sim = sim_by_id.get(doc_id, 0.0)
        bm25_score = bm25_by_id.get(doc_id, 0.0)

        if mode == "vector":
            if sim >= min_similarity:
                eligible_ids.append(doc_id)
        elif mode == "bm25":
            if bm25_score >= MIN_BM25_SCORE:
                eligible_ids.append(doc_id)
        else:  # hybrid
            strong_vec = sim >= min_similarity
            strong_bm25 = bm25_score >= MIN_BM25_SCORE and sim >= MIN_BM25_SIMILARITY_FLOOR
            if strong_vec or strong_bm25:
                eligible_ids.append(doc_id)

    scored_candidates: list[tuple[float, dict[str, Any]]] = []
    for doc_id in eligible_ids:
        v_rank = vec_rank_by_id.get(doc_id)
        b_rank = bm25_rank_by_id.get(doc_id)
        sim = sim_by_id.get(doc_id, 0.0)
        bm25_score = bm25_by_id.get(doc_id, 0.0)

        if mode == "vector":
            primary_score = sim
            rrf_score = 1.0 / (RRF_K + v_rank) if v_rank else 0.0
        elif mode == "bm25":
            primary_score = bm25_score
            rrf_score = 1.0 / (RRF_K + b_rank) if b_rank else 0.0
        else:
            rrf_score = (
                (1.0 / (RRF_K + v_rank) if v_rank else 0.0)
                + (1.0 / (RRF_K + b_rank) if b_rank else 0.0)
            )
            primary_score = rrf_score

        doc_text, meta = doc_lookup[doc_id]
        source = meta.get("source", "unknown")
        unit_label = meta.get("unit_label", "Page")
        page = meta.get("page", "?")
        citation = meta.get("citation") or f"{source}, {unit_label} {page}"

        if v_rank and b_rank and sim >= min_similarity and bm25_score >= MIN_BM25_SCORE:
            matched_by = "hybrid"
        elif b_rank and (not v_rank or sim < min_similarity):
            matched_by = "bm25"
        else:
            matched_by = "vector"

        match_entry = {
            "id": doc_id,
            "text": doc_text,
            "source": source,
            "file_type": meta.get("file_type", "pdf"),
            "unit_label": unit_label,
            "page": page,
            "chunk": meta.get("chunk", "?"),
            "citation": citation,
            "similarity": round(sim, 4),
            "bm25_score": round(bm25_score, 3),
            "rrf_score": round(rrf_score, 5),
            "vector_rank": v_rank,
            "bm25_rank": b_rank,
            "matched_by": matched_by,
        }
        scored_candidates.append((primary_score, match_entry))

    scored_candidates.sort(key=lambda item: item[0], reverse=True)
    matches = [item[1] for item in scored_candidates[:top_k]]

    retrieval_ms = round((time.perf_counter() - t0) * 1000, 1)
    vector_hits = sum(1 for s in sim_by_id.values() if s >= min_similarity)
    bm25_hits = sum(1 for b in bm25_by_id.values() if b >= MIN_BM25_SCORE)

    telemetry = {
        "search_mode": mode,
        "retrieval_ms": retrieval_ms,
        "corpus_chunks": len(corpus_ids),
        "vector_hits": vector_hits,
        "bm25_hits": bm25_hits,
        "fused_count": len(matches),
        "top_similarity": round(max((m["similarity"] for m in matches), default=0.0), 4),
        "top_rrf_score": round(max((m["rrf_score"] for m in matches), default=0.0), 5),
    }
    return matches, telemetry


def compute_groundedness_metrics(
    answer: str, matches: list[dict[str, Any]]
) -> dict[str, Any]:
    """Verify inline citations against retrieved chunks and compute citation coverage."""
    if not matches:
        return {
            "grounding_status": "Abstained",
            "citation_coverage": 1.0,
            "cited_sources_count": 0,
            "verified_citations": [],
            "invalid_citations": [],
        }

    valid_citations = {m["citation"] for m in matches}
    bracket_tags = re.findall(r"\[([^\[\]\n]+?)\]", answer)
    citation_like = [
        tag.strip()
        for tag in bracket_tags
        if re.search(r",\s*(?:Page|Section)\s+\d+", tag, re.IGNORECASE)
    ]

    verified = sorted({tag for tag in citation_like if tag in valid_citations})
    invalid = sorted({tag for tag in citation_like if tag not in valid_citations})

    abstained_phrase = "do not contain enough information" in answer.lower()
    if abstained_phrase:
        return {
            "grounding_status": "Abstained",
            "citation_coverage": 1.0,
            "cited_sources_count": len(verified),
            "verified_citations": verified,
            "invalid_citations": invalid,
        }

    sentences = [
        s.strip()
        for s in re.split(r"(?<=[.!?])\s+|\n+", answer)
        if len(s.strip()) >= 15
    ]
    cited_sentences = sum(
        1 for s in sentences if any(f"[{cit}]" in s for cit in verified)
    )
    coverage = round(cited_sentences / len(sentences), 2) if sentences else 0.0

    if invalid:
        status = "Partial"
    elif verified and coverage >= 0.45:
        status = "Grounded"
    elif verified:
        status = "Partial"
    else:
        status = "Unverified"

    return {
        "grounding_status": status,
        "citation_coverage": coverage,
        "cited_sources_count": len(verified),
        "verified_citations": verified,
        "invalid_citations": invalid,
    }


def generate_answer(
    ai_client: genai.Client,
    query: str,
    matches: list[dict[str, Any]],
    history: list[dict[str, str]] | None = None,
) -> tuple[str, str, float]:
    """Generate a grounded answer from matches; return (answer_text, model_used, generation_ms)."""
    context_blocks = [
        f"[{m['citation']}]\n{m['text']}" for m in matches
    ]

    history_section = ""
    if history:
        recent = history[-4:]
        lines = []
        for turn in recent:
            role = "User" if turn.get("role") == "user" else "Mimir"
            content = (turn.get("content") or "").strip()
            if content:
                lines.append(f"{role}: {content[:350]}")
        if lines:
            history_section = (
                "Recent conversation context (for continuity only — facts must come from Context excerpts):\n"
                + "\n".join(lines)
                + "\n\n"
            )

    augmented_prompt = (
        f"{history_section}"
        "Context excerpts:\n\n"
        + "\n\n---\n\n".join(context_blocks)
        + f"\n\nQuestion: {query}\nAnswer:"
    )

    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTION,
        temperature=0.2,
        http_options=types.HttpOptions(
            timeout=20_000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )

    t0 = time.perf_counter()
    answer_text, model_name = _call_gemini_with_fallback(
        ai_client, augmented_prompt, config
    )
    generation_ms = round((time.perf_counter() - t0) * 1000, 1)
    return (answer_text or "(Empty response from model)"), model_name, generation_ms


QUIZ_INSTRUCTION = """You are Mimir's Quiz Master. Create multiple-choice comprehension questions grounded strictly in the provided document excerpts.
Rules:
- Return ONLY valid JSON: an object {"questions": [ ... ]}.
- Each item must have:
  - "question": clear question text answerable solely from the excerpts.
  - "options": array of exactly 4 distinct answer choices (strings, without "A."/"B." prefixes).
  - "correct_index": integer 0, 1, 2, or 3 indicating the single correct option.
  - "explanation": 1-2 sentence explanation grounded in the excerpt.
  - "citation": the exact citation tag from the excerpt header, e.g. "sample_notes.pdf, Page 2".
- Vary the position of correct_index across questions so answers are not predictable.
- Do not invent facts outside the provided excerpts."""


def _sample_quiz_chunks(
    collection: chromadb.Collection,
    source_filter: str | None = None,
    max_chunks: int = 12,
) -> list[dict[str, Any]]:
    """Sample a diverse subset of indexed chunks from ChromaDB for quiz generation."""
    get_kwargs: dict[str, Any] = {"include": ["documents", "metadatas"]}
    if source_filter:
        get_kwargs["where"] = {"source": source_filter}

    data = collection.get(**get_kwargs)
    docs = data.get("documents") or []
    metas = data.get("metadatas") or []

    chunks: list[dict[str, Any]] = []
    for text, meta in zip(docs, metas):
        if not text or not text.strip():
            continue
        meta = meta or {}
        source = meta.get("source", "unknown")
        unit_label = meta.get("unit_label", "Page")
        page = int(meta.get("page") or 1)
        chunk_idx = int(meta.get("chunk") or 1)
        citation = meta.get("citation") or f"{source}, {unit_label} {page}"
        chunks.append(
            {
                "text": text,
                "source": source,
                "page": page,
                "chunk": chunk_idx,
                "citation": citation,
            }
        )

    if not chunks:
        return []

    chunks.sort(key=lambda c: (c["source"], c["page"], c["chunk"]))
    if len(chunks) <= max_chunks:
        return chunks

    # Evenly sample across the sorted corpus, with slight jitter for fresh quizzes
    step = len(chunks) / max_chunks
    picked: list[dict[str, Any]] = []
    used_indices: set[int] = set()
    for i in range(max_chunks):
        low = int(i * step)
        high = max(low, int((i + 1) * step) - 1)
        idx = random.randint(low, min(high, len(chunks) - 1))
        while idx in used_indices and idx + 1 < len(chunks):
            idx += 1
        used_indices.add(idx)
        picked.append(chunks[idx])
    return picked


def _parse_quiz_json(raw_text: str) -> list[dict[str, Any]]:
    """Extract question objects defensively from Gemini JSON output."""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    parsed = json.loads(cleaned)
    if isinstance(parsed, dict):
        items = parsed.get("questions", [])
    elif isinstance(parsed, list):
        items = parsed
    else:
        return []
    return [item for item in items if isinstance(item, dict)]


def generate_quiz(
    ai_client: genai.Client,
    collection: chromadb.Collection,
    source_filter: str | None = None,
    num_questions: int = 5,
    difficulty: str = "medium",
) -> dict[str, Any]:
    """Generate a grounded multiple-choice quiz from indexed documents."""
    count = max(1, min(10, int(num_questions)))
    level = difficulty if difficulty in {"easy", "medium", "hard"} else "medium"

    sampled = _sample_quiz_chunks(collection, source_filter=source_filter)
    if not sampled:
        scope_msg = f"'{source_filter}'" if source_filter else "the index"
        raise ValueError(f"No chunks found in {scope_msg}. Upload or load a document first.")

    excerpt_by_citation: dict[str, str] = {}
    context_blocks: list[str] = []
    for chunk in sampled:
        cit = chunk["citation"]
        excerpt_by_citation.setdefault(cit, chunk["text"])
        context_blocks.append(f"[{cit}]\n{chunk['text']}")

    prompt = (
        f"Generate exactly {count} {level}-difficulty multiple-choice questions "
        f"based strictly on the following document excerpts.\n\n"
        + "\n\n---\n\n".join(context_blocks)
    )

    config = types.GenerateContentConfig(
        system_instruction=QUIZ_INSTRUCTION,
        temperature=0.4,
        response_mime_type="application/json",
        http_options=types.HttpOptions(
            timeout=25_000,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )

    t0 = time.perf_counter()
    raw_json, model_used = _call_gemini_with_fallback(ai_client, prompt, config)
    generation_ms = round((time.perf_counter() - t0) * 1000, 1)

    try:
        raw_items = _parse_quiz_json(raw_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Could not parse quiz JSON from model: {exc}") from exc

    validated: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items[:count], start=1):
        question_text = str(item.get("question") or "").strip()
        raw_options = item.get("options") or []
        options = [str(opt).strip() for opt in raw_options if str(opt).strip()]
        try:
            correct_idx = int(item.get("correct_index", 0))
        except (TypeError, ValueError):
            correct_idx = 0

        if not question_text or len(options) != 4 or not (0 <= correct_idx < 4):
            continue

        citation = str(item.get("citation") or "").strip().strip("[]")
        if citation not in excerpt_by_citation and sampled:
            # Best-effort match by source substring or fallback to first sampled chunk
            matched = next(
                (c["citation"] for c in sampled if c["citation"].lower() == citation.lower()),
                None,
            )
            citation = matched or sampled[(idx - 1) % len(sampled)]["citation"]

        validated.append(
            {
                "id": len(validated) + 1,
                "question": question_text,
                "options": options,
                "correct_index": correct_idx,
                "explanation": str(item.get("explanation") or "").strip(),
                "citation": citation,
                "excerpt": excerpt_by_citation.get(citation, ""),
            }
        )

    if not validated:
        raise ValueError("No valid quiz questions could be generated from these documents.")

    return {
        "questions": validated,
        "model": model_used,
        "source": source_filter or "All documents",
        "difficulty": level,
        "chunks_sampled": len(sampled),
        "generation_ms": generation_ms,
    }
