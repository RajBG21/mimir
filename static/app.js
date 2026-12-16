const uploadForm = document.getElementById("upload-form");
const dropzone = document.getElementById("dropzone");
const fileInput = document.getElementById("file-input");
const selectedFilesEl = document.getElementById("selected-files");
const uploadBtn = document.getElementById("upload-btn");
const sampleBtn = document.getElementById("sample-btn");
const uploadStatus = document.getElementById("upload-status");
const sourceList = document.getElementById("source-list");
const sourceFilter = document.getElementById("source-filter");
const searchModeSelect = document.getElementById("search-mode");
const totalChunks = document.getElementById("total-chunks");
const clearSourcesBtn = document.getElementById("clear-sources-btn");
const messagesEl = document.getElementById("messages");
const askForm = document.getElementById("ask-form");
const questionInput = document.getElementById("question-input");
const askBtn = document.getElementById("ask-btn");
const clearChatBtn = document.getElementById("clear-chat-btn");
const themeToggleBtn = document.getElementById("theme-toggle-btn");
const themeIcon = document.getElementById("theme-icon");
const tabChatBtn = document.getElementById("tab-chat-btn");
const tabQuizBtn = document.getElementById("tab-quiz-btn");
const chatView = document.getElementById("chat-view");
const quizView = document.getElementById("quiz-view");
const quizScopeSelect = document.getElementById("quiz-scope");
const quizCountSelect = document.getElementById("quiz-count");
const quizDifficultySelect = document.getElementById("quiz-difficulty");
const generateQuizBtn = document.getElementById("generate-quiz-btn");
const quizStage = document.getElementById("quiz-stage");

let queuedFiles = [];
let conversationHistory = [];
let quizState = null;

// ---------- Theme Persistence ----------
function applyTheme(theme) {
  const resolved = theme === "light" ? "light" : "dark";
  document.documentElement.dataset.theme = resolved;
  themeIcon.textContent = resolved === "dark" ? "☀" : "☾";
  localStorage.setItem("mimir-theme", resolved);
}

applyTheme(localStorage.getItem("mimir-theme") || "dark");

themeToggleBtn.addEventListener("click", () => {
  const current = document.documentElement.dataset.theme || "dark";
  applyTheme(current === "dark" ? "light" : "dark");
});

// ---------- Status & File Queue Helpers ----------
function setStatus(text, kind = "") {
  uploadStatus.textContent = text;
  uploadStatus.className = `status-msg ${kind}`.trim();
}

function renderSelectedFiles() {
  selectedFilesEl.innerHTML = "";
  if (!queuedFiles.length) {
    selectedFilesEl.classList.add("hidden");
    uploadBtn.disabled = true;
    return;
  }
  selectedFilesEl.classList.remove("hidden");
  uploadBtn.disabled = false;

  for (const file of queuedFiles) {
    const chip = document.createElement("span");
    chip.className = "file-chip";
    chip.textContent = file.name;
    chip.title = file.name;
    selectedFilesEl.appendChild(chip);
  }
}

function setQueuedFiles(fileList) {
  queuedFiles = Array.from(fileList || []);
  renderSelectedFiles();
}

fileInput.addEventListener("change", () => {
  setQueuedFiles(fileInput.files);
});

["dragenter", "dragover"].forEach((evtName) => {
  dropzone.addEventListener(evtName, (e) => {
    e.preventDefault();
    dropzone.classList.add("drag-over");
  });
});

["dragleave", "drop"].forEach((evtName) => {
  dropzone.addEventListener(evtName, (e) => {
    e.preventDefault();
    dropzone.classList.remove("drag-over");
  });
});

dropzone.addEventListener("drop", (e) => {
  const dropped = e.dataTransfer?.files;
  if (dropped && dropped.length) {
    setQueuedFiles(dropped);
    setStatus(`${dropped.length} file(s) ready to index.`);
  }
});

// ---------- Sources Sync ----------
async function refreshSources() {
  const res = await fetch("/api/sources");
  const data = await res.json();
  totalChunks.textContent = `${data.total_chunks} chunks`;

  const previousFilter = sourceFilter.value;
  const previousQuizScope = quizScopeSelect.value;
  sourceFilter.innerHTML = '<option value="">All documents</option>';
  quizScopeSelect.innerHTML = '<option value="">All documents</option>';
  sourceList.innerHTML = "";

  if (!data.sources.length) {
    clearSourcesBtn.classList.add("hidden");
    const empty = document.createElement("li");
    empty.className = "status-msg";
    empty.textContent = "No documents indexed yet.";
    sourceList.appendChild(empty);
    return;
  }

  clearSourcesBtn.classList.remove("hidden");

  for (const item of data.sources) {
    const option = document.createElement("option");
    option.value = item.source;
    option.textContent = `${item.source} (${item.chunks})`;
    sourceFilter.appendChild(option);

    const quizOpt = document.createElement("option");
    quizOpt.value = item.source;
    quizOpt.textContent = `${item.source} (${item.chunks})`;
    quizScopeSelect.appendChild(quizOpt);

    const li = document.createElement("li");
    li.className = "source-item";

    const meta = document.createElement("div");
    meta.className = "source-meta";

    const topRow = document.createElement("div");
    topRow.className = "source-top";

    const typePill = document.createElement("span");
    typePill.className = "type-pill";
    typePill.textContent = item.file_type || "doc";

    const nameSpan = document.createElement("span");
    nameSpan.className = "source-name";
    nameSpan.textContent = item.source;
    nameSpan.title = item.source;

    topRow.append(typePill, nameSpan);

    const countSpan = document.createElement("span");
    countSpan.className = "source-count";
    const unitWord = (item.unit_label || "Page").toLowerCase();
    countSpan.textContent = `${item.units || 1} ${unitWord}(s) · ${item.chunks} chunks`;

    meta.append(topRow, countSpan);

    const delBtn = document.createElement("button");
    delBtn.className = "delete-btn";
    delBtn.type = "button";
    delBtn.title = `Remove ${item.source}`;
    delBtn.textContent = "✕";
    delBtn.addEventListener("click", async () => {
      await fetch(`/api/sources/${encodeURIComponent(item.source)}`, {
        method: "DELETE",
      });
      setStatus(`Removed ${item.source}`);
      await refreshSources();
    });

    li.append(meta, delBtn);
    sourceList.appendChild(li);
  }

  if ([...sourceFilter.options].some((o) => o.value === previousFilter)) {
    sourceFilter.value = previousFilter;
  }
  if ([...quizScopeSelect.options].some((o) => o.value === previousQuizScope)) {
    quizScopeSelect.value = previousQuizScope;
  }
}

clearSourcesBtn.addEventListener("click", async () => {
  await fetch("/api/sources", { method: "DELETE" });
  setStatus("Cleared all indexed documents.");
  await refreshSources();
});

// ---------- Safe Markdown + Clickable Citations Renderer ----------
function escapeHtml(raw) {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderInlineFormatting(escapedLine, validCitations) {
  let html = escapedLine;
  // Inline code
  html = html.replace(/`([^`]+)`/g, "<code>$1</code>");
  // Bold & italic
  html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/\*([^*]+)\*/g, "<em>$1</em>");

  // Clickable inline citations like [sample_notes.pdf, Page 2]
  html = html.replace(/\[([^\[\]]+?,\s*(?:Page|Section)\s+\d+)\]/gi, (full, label) => {
    const trimmed = label.trim();
    const known = validCitations.has(trimmed);
    return `<button type="button" class="inline-citation" data-citation="${escapeHtml(
      trimmed
    )}" title="${known ? "Jump to source excerpt" : "Referenced source"}">${escapeHtml(
      trimmed
    )}</button>`;
  });
  return html;
}

function renderMarkdown(text, sources = []) {
  const validCitations = new Set(sources.map((s) => s.citation));
  const normalized = (text || "").replace(/\r\n/g, "\n");
  const segments = normalized.split(/(```[\s\S]*?```)/g);
  const out = [];

  for (const seg of segments) {
    if (seg.startsWith("```") && seg.endsWith("```")) {
      const codeBody = seg.slice(3, -3).replace(/^[a-zA-Z0-9_-]+\n/, "");
      out.push(`<pre><code>${escapeHtml(codeBody.trim())}</code></pre>`);
      continue;
    }

    const lines = seg.split("\n");
    let listType = null;
    let paraLines = [];

    const flushPara = () => {
      if (paraLines.length) {
        const joined = paraLines
          .map((l) => renderInlineFormatting(escapeHtml(l), validCitations))
          .join("<br />");
        out.push(`<p>${joined}</p>`);
        paraLines = [];
      }
    };

    const closeList = () => {
      if (listType) {
        out.push(`</${listType}>`);
        listType = null;
      }
    };

    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed) {
        flushPara();
        closeList();
        continue;
      }

      const headingMatch = trimmed.match(/^(#{1,3})\s+(.+)$/);
      if (headingMatch) {
        flushPara();
        closeList();
        const level = Math.min(headingMatch[1].length + 1, 4);
        out.push(
          `<h${level}>${renderInlineFormatting(
            escapeHtml(headingMatch[2]),
            validCitations
          )}</h${level}>`
        );
        continue;
      }

      const quoteMatch = trimmed.match(/^>\s?(.*)$/);
      if (quoteMatch) {
        flushPara();
        closeList();
        out.push(
          `<blockquote>${renderInlineFormatting(
            escapeHtml(quoteMatch[1]),
            validCitations
          )}</blockquote>`
        );
        continue;
      }

      const ulMatch = trimmed.match(/^[-*]\s+(.+)$/);
      if (ulMatch) {
        flushPara();
        if (listType !== "ul") {
          closeList();
          listType = "ul";
          out.push("<ul>");
        }
        out.push(
          `<li>${renderInlineFormatting(escapeHtml(ulMatch[1]), validCitations)}</li>`
        );
        continue;
      }

      const olMatch = trimmed.match(/^\d+\.\s+(.+)$/);
      if (olMatch) {
        flushPara();
        if (listType !== "ol") {
          closeList();
          listType = "ol";
          out.push("<ol>");
        }
        out.push(
          `<li>${renderInlineFormatting(escapeHtml(olMatch[1]), validCitations)}</li>`
        );
        continue;
      }

      closeList();
      paraLines.push(trimmed);
    }

    flushPara();
    closeList();
  }

  return out.join("");
}

// ---------- Chat UI ----------
function appendWelcomeMessage() {
  appendMessage(
    "assistant",
    "Welcome to **Mimir**. Drop `.pdf`, `.docx`, `.txt`, or `.md` files on the left (or click **Load Sample Notes**), then ask any question. Follow-up questions automatically resolve pronouns using conversation memory."
  );
}

function appendMessage(role, text, options = {}) {
  const {
    sources = [],
    model = null,
    metrics = null,
    rewrittenQuery = null,
    wasRewritten = false,
  } = options;

  const wrapper = document.createElement("div");
  wrapper.className = `msg ${role}`;

  if (role === "assistant" && wasRewritten && rewrittenQuery) {
    const rewritePill = document.createElement("div");
    rewritePill.className = "rewrite-pill";
    rewritePill.textContent = `Searched for: "${rewrittenQuery}"`;
    wrapper.appendChild(rewritePill);
  }

  const bubble = document.createElement("div");
  bubble.className = "bubble";

  if (role === "user") {
    bubble.textContent = text;
  } else {
    bubble.classList.add("md-body");
    bubble.innerHTML = renderMarkdown(text, sources);
  }
  wrapper.appendChild(bubble);

  let detailsEl = null;
  if (role === "assistant" && (sources.length > 0 || metrics)) {
    detailsEl = document.createElement("details");
    detailsEl.className = "citations";

    const summary = document.createElement("summary");
    const titleSpan = document.createElement("span");
    titleSpan.textContent = model
      ? `Sources (${sources.length}) · ${model}`
      : `Sources & Metrics (${sources.length})`;
    summary.appendChild(titleSpan);

    if (metrics) {
      const statusChip = document.createElement("span");
      const statusLower = (metrics.grounding_status || "").toLowerCase();
      statusChip.className = `metric-chip ${
        statusLower === "grounded" ? "grounded" : statusLower === "partial" ? "partial" : ""
      }`.trim();
      const covPct = Math.round((metrics.citation_coverage || 0) * 100);
      statusChip.textContent =
        statusLower === "abstained"
          ? "Abstained"
          : `${metrics.grounding_status} · ${covPct}% cited`;
      summary.appendChild(statusChip);

      const timeChip = document.createElement("span");
      timeChip.className = "metric-chip";
      timeChip.textContent = `${Math.round(metrics.total_ms || 0)} ms`;
      summary.appendChild(timeChip);
    }

    detailsEl.appendChild(summary);

    if (metrics) {
      const strip = document.createElement("div");
      strip.className = "telemetry-strip";
      strip.innerHTML = `
        <span><strong>Mode:</strong> ${escapeHtml(metrics.search_mode || "hybrid")}</span>
        <span><strong>Vector hits:</strong> ${metrics.vector_hits ?? 0}</span>
        <span><strong>BM25 hits:</strong> ${metrics.bm25_hits ?? 0}</span>
        <span><strong>Retrieval:</strong> ${metrics.retrieval_ms ?? 0} ms</span>
        <span><strong>Gen:</strong> ${metrics.generation_ms ?? 0} ms</span>
      `;
      detailsEl.appendChild(strip);
    }

    for (const src of sources) {
      const card = document.createElement("div");
      card.className = "citation-card";
      card.dataset.citation = src.citation || `${src.source}, ${src.unit_label || "Page"} ${src.page}`;

      const head = document.createElement("div");
      head.className = "citation-head";

      const title = document.createElement("span");
      title.textContent = card.dataset.citation;

      const badges = document.createElement("div");
      badges.className = "score-badges";

      const simPct = Math.round((src.similarity || 0) * 100);
      const simBadge = document.createElement("span");
      simBadge.className = "score-badge";
      simBadge.textContent = `Vec ${simPct}%`;

      const bm25Badge = document.createElement("span");
      bm25Badge.className = "score-badge";
      bm25Badge.textContent = `BM25 ${src.bm25_score ?? 0}`;

      const viaBadge = document.createElement("span");
      viaBadge.className = "score-badge";
      viaBadge.textContent = `via ${src.matched_by || "hybrid"}`;

      badges.append(simBadge, bm25Badge, viaBadge);
      head.append(title, badges);

      const body = document.createElement("div");
      body.className = "citation-text";
      body.textContent = src.text;

      card.append(head, body);
      detailsEl.appendChild(card);
    }

    wrapper.appendChild(detailsEl);

    // Wire clickable inline citation pills to jump straight to the matching card
    bubble.querySelectorAll(".inline-citation").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (!detailsEl) return;
        detailsEl.open = true;
        const target = btn.dataset.citation;
        const card = Array.from(detailsEl.querySelectorAll(".citation-card")).find(
          (c) => (c.dataset.citation || "").toLowerCase() === (target || "").toLowerCase()
        );
        if (card) {
          card.scrollIntoView({ behavior: "smooth", block: "nearest" });
          card.classList.remove("pulse-highlight");
          void card.offsetWidth;
          card.classList.add("pulse-highlight");
        }
      });
    });
  }

  messagesEl.appendChild(wrapper);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return wrapper;
}

clearChatBtn.addEventListener("click", () => {
  conversationHistory = [];
  messagesEl.innerHTML = "";
  appendWelcomeMessage();
  questionInput.focus();
});

// ---------- Upload & Ask Handlers ----------
uploadForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!queuedFiles.length) return;

  const formData = new FormData();
  for (const file of queuedFiles) {
    formData.append("files", file);
  }

  uploadBtn.disabled = true;
  setStatus(`Indexing ${queuedFiles.length} file(s)...`);

  try {
    const res = await fetch("/api/upload", { method: "POST", body: formData });
    const data = await res.json();
    if (!res.ok) {
      setStatus(data.error || "Upload failed.", "err");
    } else {
      const okCount = (data.indexed || []).length;
      const failCount = (data.failed || []).length;
      const summary = failCount
        ? `Indexed ${okCount} file(s); ${failCount} failed (${data.failed[0].error}).`
        : `Indexed ${okCount} file(s) · ${data.total_chunks} total chunks.`;
      setStatus(summary, failCount ? "err" : "ok");
      fileInput.value = "";
      setQueuedFiles([]);
      await refreshSources();
    }
  } catch {
    setStatus("Network error while uploading.", "err");
  } finally {
    uploadBtn.disabled = queuedFiles.length === 0;
  }
});

if (sampleBtn) {
  sampleBtn.addEventListener("click", async () => {
    sampleBtn.disabled = true;
    setStatus("Loading sample_notes.pdf...");
    try {
      const res = await fetch("/api/load-sample", { method: "POST" });
      const data = await res.json();
      if (!res.ok) {
        setStatus(data.error || "Failed to load sample.", "err");
      } else {
        setStatus(`Loaded ${data.source} (${data.chunks} chunks).`, "ok");
        await refreshSources();
      }
    } catch {
      setStatus("Network error loading sample.", "err");
    } finally {
      sampleBtn.disabled = false;
    }
  });
}

askForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const question = questionInput.value.trim();
  if (!question) return;

  appendMessage("user", question);
  questionInput.value = "";
  askBtn.disabled = true;

  const pendingEl = appendMessage(
    "assistant",
    "Searching Mimir's well and synthesizing grounded answer..."
  );

  try {
    const res = await fetch("/api/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question,
        source: sourceFilter.value || null,
        search_mode: searchModeSelect.value || "hybrid",
        history: conversationHistory,
      }),
    });
    const data = await res.json();
    pendingEl.remove();

    if (!res.ok) {
      appendMessage("assistant", `**Error:** ${data.error || "Request failed."}`);
    } else {
      appendMessage("assistant", data.answer, {
        sources: data.sources || [],
        model: data.model,
        metrics: data.metrics || null,
        rewrittenQuery: data.rewritten_query,
        wasRewritten: Boolean(data.was_rewritten),
      });
      conversationHistory.push({ role: "user", content: question });
      conversationHistory.push({ role: "assistant", content: data.answer });
      if (conversationHistory.length > 12) {
        conversationHistory = conversationHistory.slice(-12);
      }
    }
  } catch {
    pendingEl.remove();
    appendMessage("assistant", "**Network error** while contacting Mimir.");
  } finally {
    askBtn.disabled = false;
    questionInput.focus();
  }
});

appendWelcomeMessage();
refreshSources();

// ---------- Workspace Mode Tabs & Quiz Arena ----------
function switchMode(mode) {
  const isQuiz = mode === "quiz";
  tabChatBtn.classList.toggle("active", !isQuiz);
  tabQuizBtn.classList.toggle("active", isQuiz);
  tabChatBtn.setAttribute("aria-selected", String(!isQuiz));
  tabQuizBtn.setAttribute("aria-selected", String(isQuiz));
  chatView.classList.toggle("hidden", isQuiz);
  quizView.classList.toggle("hidden", !isQuiz);
  clearChatBtn.classList.toggle("hidden", isQuiz);

  if (isQuiz && !quizScopeSelect.value && sourceFilter.value) {
    quizScopeSelect.value = sourceFilter.value;
  }
}

tabChatBtn.addEventListener("click", () => switchMode("chat"));
tabQuizBtn.addEventListener("click", () => switchMode("quiz"));

function renderQuiz() {
  if (!quizState) return;

  const { questions, model, difficulty, source, generation_ms, answers } = quizState;
  const total = questions.length;
  const answeredCount = Object.keys(answers).length;
  const correctCount = questions.reduce(
    (sum, q, idx) => sum + (answers[idx] === q.correct_index ? 1 : 0),
    0
  );
  const completed = answeredCount === total;

  quizStage.innerHTML = "";

  const summaryBar = document.createElement("div");
  summaryBar.className = `quiz-summary-bar${completed ? " completed" : ""}`;

  const progressMeta = document.createElement("div");
  progressMeta.className = "quiz-progress-meta";

  const pct = total ? Math.round((correctCount / total) * 100) : 0;
  progressMeta.innerHTML = completed
    ? `<span>Completed! Score: ${correctCount} / ${total} (${pct}%)</span>`
    : `<span>Progress: ${answeredCount} / ${total} answered</span>`;

  const metaChips = document.createElement("div");
  metaChips.className = "score-badges";
  metaChips.innerHTML = `
    <span class="metric-chip">${escapeHtml(source)}</span>
    <span class="metric-chip">${escapeHtml(difficulty)}</span>
    <span class="metric-chip">${escapeHtml(model || "")} · ${Math.round(generation_ms || 0)} ms</span>
  `;

  summaryBar.append(progressMeta, metaChips);
  quizStage.appendChild(summaryBar);

  const letters = ["A", "B", "C", "D"];

  questions.forEach((q, qIdx) => {
    const card = document.createElement("article");
    card.className = "quiz-card";

    const head = document.createElement("div");
    head.className = "quiz-q-head";

    const qNum = document.createElement("span");
    qNum.className = "quiz-q-num";
    qNum.textContent = `Question ${qIdx + 1} of ${total}`;
    head.appendChild(qNum);

    const qText = document.createElement("div");
    qText.className = "quiz-q-text";
    qText.textContent = q.question;

    const optionsWrap = document.createElement("div");
    optionsWrap.className = "quiz-options";

    const chosen = answers[qIdx];
    const isAnswered = chosen !== undefined;

    q.options.forEach((optText, optIdx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "quiz-option";
      btn.disabled = isAnswered;

      if (isAnswered) {
        if (optIdx === q.correct_index) {
          btn.classList.add("correct");
        } else if (optIdx === chosen) {
          btn.classList.add("wrong");
        }
      }

      const letterSpan = document.createElement("span");
      letterSpan.className = "quiz-opt-letter";
      letterSpan.textContent = letters[optIdx] || String(optIdx + 1);

      const labelSpan = document.createElement("span");
      labelSpan.textContent = optText;

      btn.append(letterSpan, labelSpan);
      btn.addEventListener("click", () => {
        if (quizState.answers[qIdx] !== undefined) return;
        quizState.answers[qIdx] = optIdx;
        renderQuiz();
      });

      optionsWrap.appendChild(btn);
    });

    card.append(head, qText, optionsWrap);

    if (isAnswered) {
      const isRight = chosen === q.correct_index;
      const feedback = document.createElement("div");
      feedback.className = "quiz-feedback";

      const fbHead = document.createElement("div");
      fbHead.className = "quiz-feedback-head";

      const verdict = document.createElement("span");
      verdict.className = `quiz-verdict ${isRight ? "ok" : "err"}`;
      verdict.textContent = isRight
        ? "✓ Correct"
        : `✕ Incorrect — Answer is ${letters[q.correct_index]}`;

      const citBadge = document.createElement("span");
      citBadge.className = "metric-chip";
      citBadge.textContent = q.citation;

      fbHead.append(verdict, citBadge);

      const expl = document.createElement("p");
      expl.textContent = q.explanation;

      feedback.append(fbHead, expl);

      if (q.excerpt) {
        const details = document.createElement("details");
        details.className = "quiz-excerpt-details";
        const sum = document.createElement("summary");
        sum.textContent = "View Source Excerpt";
        const body = document.createElement("div");
        body.className = "quiz-excerpt-body";
        body.textContent = q.excerpt;
        details.append(sum, body);
        feedback.appendChild(details);
      }

      card.appendChild(feedback);
    }

    quizStage.appendChild(card);
  });
}

generateQuizBtn.addEventListener("click", async () => {
  generateQuizBtn.disabled = true;
  generateQuizBtn.textContent = "Generating...";
  quizStage.innerHTML = `
    <div class="quiz-empty">
      <h3>Preparing your quiz...</h3>
      <p>Sampling sections from your indexed files and crafting grounded questions.</p>
    </div>
  `;

  try {
    const res = await fetch("/api/quiz", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source: quizScopeSelect.value || null,
        num_questions: Number(quizCountSelect.value || 5),
        difficulty: quizDifficultySelect.value || "medium",
      }),
    });
    const data = await res.json();
    if (!res.ok) {
      quizState = null;
      quizStage.innerHTML = `
        <div class="quiz-empty">
          <h3>Cannot Generate Quiz</h3>
          <p>${escapeHtml(data.error || "Please index a document first.")}</p>
        </div>
      `;
    } else {
      quizState = { ...data, answers: {} };
      renderQuiz();
    }
  } catch {
    quizState = null;
    quizStage.innerHTML = `
      <div class="quiz-empty">
        <h3>Network Error</h3>
        <p>Could not reach Mimir while generating the quiz.</p>
      </div>
    `;
  } finally {
    generateQuizBtn.disabled = false;
    generateQuizBtn.textContent = "Generate Quiz";
  }
});
