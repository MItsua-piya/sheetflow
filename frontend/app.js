"use strict";

const $ = (id) => document.getElementById(id);
const API = window.SHEETFLOW_API;
const MAX_FILES = 200;
const MAX_BYTES = 10 * 1024 * 1024;
const FILE_TYPES = ["image/jpeg", "image/png", "image/webp", "application/pdf"];

const EXAMPLE = [
  {
    question: "Differentiate between a process and a thread.",
    model_answer:
      "A process is a program in execution with its own address space and resources. A thread is a unit of execution inside a process. Threads of one process share memory and open files but have their own stack and registers. Creating and switching threads is cheaper than processes.",
    max_marks: 5,
  },
  {
    question: "State the four necessary conditions for deadlock.",
    model_answer: "Mutual exclusion, hold and wait, no preemption, and circular wait. One mark for each.",
    max_marks: 4,
  },
  {
    question: "What is a page fault and how is it handled?",
    model_answer:
      "A page fault happens when a process accesses a page that is not in main memory. The OS traps, finds the page on disk, loads it into a free frame (evicting a page if needed), updates the page table and restarts the instruction.",
    max_marks: 6,
  },
];

let files = [];
let batch = null;
let pollTimer = null;
let uploadProblems = [];

// ---------- Helpers ----------

/** Build an element. Text always goes in as text, never as HTML. */
function make(tag, props = {}, ...children) {
  const element = Object.assign(document.createElement(tag), props);
  element.append(...children);
  return element;
}

function notify(message) {
  $("notice").textContent = message || "";
  $("notice").hidden = !message;
  if (message) $("notice").scrollIntoView({ block: "nearest" });
}

function duration(seconds) {
  const total = Math.max(0, Math.round(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (hours) return `${hours} h ${minutes} min`;
  if (minutes) return `${minutes} min ${total % 60} s`;
  return `${total} s`;
}

function storedToken(value) {
  try {
    if (value !== undefined) localStorage.setItem("sheetflow-token", value);
    return localStorage.getItem("sheetflow-token") || "";
  } catch {
    return storedToken.fallback = value ?? storedToken.fallback ?? "";
  }
}

function askForToken() {
  $("token").value = "";
  if (!$("token-dialog").open) $("token-dialog").showModal();
}

async function api(method, path, body) {
  let response;
  try {
    response = await fetch(API + path, {
      method,
      headers: {
        authorization: `Bearer ${storedToken()}`,
        ...(body && { "content-type": "application/json" }),
      },
      body: body && JSON.stringify(body),
    });
  } catch {
    throw new Error("Could not reach the server. Check your connection and try again.");
  }
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) askForToken();
  if (!response.ok) {
    const error = new Error(data.error || data.message || `The server answered ${response.status}`);
    error.status = response.status;
    throw error;
  }
  return data;
}

// ---------- Setup ----------

function addQuestion(values = {}) {
  const field = (label, control) => make("label", { className: "field" }, make("span", { textContent: label }), control);
  const remove = make("button", { type: "button", className: "quiet", textContent: "Remove question" });
  const item = make(
    "li",
    { className: "question" },
    field("Question", make("textarea", { name: "question", required: true, maxLength: 2000, value: values.question || "" })),
    field("Model answer", make("textarea", { name: "model_answer", required: true, maxLength: 5000, value: values.model_answer || "" })),
    make(
      "div",
      { className: "heading-row" },
      field(
        "Marks",
        make("input", { name: "max_marks", className: "marks", type: "number", min: 1, max: 100, step: 0.5, required: true, value: values.max_marks || 5 })
      ),
      remove
    )
  );
  remove.addEventListener("click", () => {
    item.remove();
    if (!$("questions").children.length) addQuestion();
  });
  $("questions").append(item);
}

function chooseFiles(chosen) {
  const list = [...chosen];
  const wrongType = list.filter((file) => !FILE_TYPES.includes(file.type));
  const tooBig = list.filter((file) => file.size > MAX_BYTES);
  files = list.filter((file) => !wrongType.includes(file) && !tooBig.includes(file));

  const problems = [];
  if (wrongType.length) problems.push(`${wrongType.length} skipped: not a JPG, PNG, WebP or PDF.`);
  if (tooBig.length) problems.push(`${tooBig.length} skipped: larger than 10 MB.`);
  if (files.length > MAX_FILES) {
    problems.push(`Only the first ${MAX_FILES} files were kept.`);
    files = files.slice(0, MAX_FILES);
  }
  notify(problems.join(" "));
  const count = `${files.length} ${files.length === 1 ? "sheet" : "sheets"}`;
  $("file-count").textContent = files.length ? `${count} ready` : "Choose files or drop them here";
  $("start").textContent = files.length ? `Grade ${count}` : "Grade sheets";
}

async function startBatch(event) {
  event.preventDefault();
  if (!files.length) return notify("Add at least one answer sheet.");
  notify("");
  $("start").disabled = true;
  try {
    const questions = [...$("questions").children].map((item) => ({
      question: item.querySelector("[name=question]").value,
      model_answer: item.querySelector("[name=model_answer]").value,
      max_marks: Number(item.querySelector("[name=max_marks]").value),
    }));
    const chosen = files;
    const created = await api("POST", "/batches", {
      name: $("batch-name").value,
      questions,
      files: chosen.map(({ name, type }) => ({ name, type })),
    });
    uploadProblems = [];
    location.hash = created.batch_id;
    await uploadAll(created, chosen);
  } catch (error) {
    notify(error.message);
  } finally {
    $("start").disabled = false;
  }
}

/** Send files straight to S3, six at a time. */
async function uploadAll(created, chosen) {
  const jobs = created.uploads.map((upload, index) => ({ ...upload, file: chosen[index] }));
  const runner = async () => {
    for (let job = jobs.shift(); job; job = jobs.shift()) {
      if (!(await upload(job))) uploadProblems.push(job.file.name);
    }
  };
  await Promise.all(Array.from({ length: 6 }, runner));
  if (uploadProblems.length && location.hash.slice(1) === created.batch_id) {
    notify(`These files did not upload: ${uploadProblems.join(", ")}. Grade them again in a new batch.`);
  }
}

async function upload({ form, file }) {
  for (let attempt = 0; attempt < 3; attempt++) {
    const data = new FormData();
    for (const [name, value] of Object.entries(form.fields)) data.append(name, value);
    data.append("file", file); // S3 ignores every field after the file
    try {
      const response = await fetch(form.url, { method: "POST", body: data });
      if (response.ok) return true;
    } catch {
      // Network problem: wait a moment, then try again.
    }
    await new Promise((resolve) => setTimeout(resolve, 1000 * 2 ** attempt));
  }
  return false;
}

// ---------- Batch progress ----------

async function poll(batchId) {
  clearTimeout(pollTimer);
  let wait = 2000;
  try {
    const latest = await api("GET", `/batches/${encodeURIComponent(batchId)}`);
    if (location.hash.slice(1) !== batchId) return;
    renderBatch(latest);
    if (latest.complete) return;
  } catch (error) {
    if (location.hash.slice(1) !== batchId) return;
    notify(error.message);
    if (error.status === 401 || error.status === 404) return;
    wait = 10000;
  }
  pollTimer = setTimeout(poll, wait, batchId);
}

const STATES = { WAITING: "Waiting", PROCESSING: "Grading", RETRYING: "Retrying", FAILED: "Failed" };

function renderBatch(latest) {
  const before = new Map((batch?.batch_id === latest.batch_id ? batch.sheets : []).map((s) => [s.sheet_id, s.status]));
  batch = latest;
  $("batch").hidden = false;
  $("title").textContent = batch.name;
  document.title = `${batch.graded} of ${batch.total} graded, ${batch.name}`;

  const review = batch.sheets.filter((sheet) => sheet.needs_review).length;
  const parts = [`${batch.graded} of ${batch.total} sheets graded.`];
  if (review) parts.push(`${review} to check by hand.`);
  if (batch.failed) parts.push(`${batch.failed} failed.`);
  $("summary").textContent = parts.join(" ");
  $("timing").textContent = timing();
  $("mock-note").hidden = !batch.mock;
  $("retry").hidden = !batch.failed;
  $("retry").textContent = `Retry ${batch.failed} failed`;
  $("export").disabled = !batch.graded;

  // Reuse the tiles, so keyboard focus survives each refresh.
  const list = $("sheets");
  if (list.dataset.batch !== batch.batch_id) {
    list.replaceChildren();
    list.dataset.batch = batch.batch_id;
  }
  const filter = $("filter").value;
  let visible = 0;
  batch.sheets.forEach((sheet, index) => {
    const item = list.children[index] || list.appendChild(newTile());
    const tile = item.firstChild;
    const graded = sheet.status === "GRADED";
    const label = graded ? String(sheet.marks) : STATES[sheet.status];
    tile.dataset.sheet = sheet.sheet_id;
    tile.className = `sheet ${sheet.status}`;
    tile.classList.toggle("review", Boolean(sheet.needs_review));
    tile.classList.toggle("just-graded", graded && before.has(sheet.sheet_id) && before.get(sheet.sheet_id) !== "GRADED");
    tile.title = sheet.filename;
    tile.setAttribute(
      "aria-label",
      `${sheet.filename}: ${graded ? `${label} out of ${batch.max_marks}` : label}${sheet.needs_review ? ", check by hand" : ""}`
    );
    tile.firstChild.textContent = sheet.filename;
    tile.lastChild.textContent = label;
    const shown = filter === "all" || (filter === "review" ? sheet.needs_review : sheet.status === filter);
    item.hidden = !shown;
    visible += shown ? 1 : 0;
  });
  $("empty").hidden = visible > 0;
}

function newTile() {
  const tile = make("button", { type: "button" }, make("span", { className: "file" }), make("span", { className: "state" }));
  tile.addEventListener("click", () => openSheet(tile.dataset.sheet));
  return make("li", {}, tile);
}

function timing() {
  if (!batch.started_at) return "Waiting for the first sheet.";
  const elapsed = (batch.finished_at || batch.server_time) - batch.started_at;
  if (!batch.complete) return `Running for ${duration(elapsed)}.`;
  if (!batch.graded) return `Stopped after ${duration(elapsed)}.`;
  const speedup = batch.grading_seconds / elapsed;
  const comparison = speedup > 1.2 ? ` One at a time, it would have taken ${duration(batch.grading_seconds)}.` : "";
  return `Finished in ${duration(elapsed)}.${comparison}`;
}

async function retryFailed() {
  $("retry").disabled = true;
  try {
    await api("POST", `/batches/${batch.batch_id}/retry`);
    notify("");
    await poll(batch.batch_id);
  } catch (error) {
    notify(error.message);
  } finally {
    $("retry").disabled = false;
  }
}

function exportCsv() {
  const cell = (value) => {
    let text = String(value ?? "");
    // Spreadsheets run cells that start like a formula, and file names come from outside.
    if (typeof value === "string" && /^[=+\-@\t\r]/.test(text)) text = `'${text}`;
    return `"${text.replaceAll('"', '""')}"`;
  };
  const rows = [["File", "Status", "Marks", "Out of", "Check by hand"]];
  for (const sheet of batch.sheets) {
    rows.push([sheet.filename, sheet.status.toLowerCase(), sheet.marks, batch.max_marks, sheet.needs_review ? "yes" : "no"]);
  }
  const csv = "﻿" + rows.map((row) => row.map(cell).join(",")).join("\r\n");
  const url = URL.createObjectURL(new Blob([csv], { type: "text/csv" }));
  make("a", { href: url, download: "marks.csv" }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// ---------- One sheet ----------

async function openSheet(sheetId) {
  let sheet;
  try {
    sheet = await api("GET", `/batches/${batch.batch_id}/sheets/${sheetId}`);
  } catch (error) {
    return notify(error.message);
  }
  $("detail-title").textContent = sheet.filename;

  const scan = sheet.is_pdf
    ? make("iframe", { src: sheet.scan_url, title: "Scanned answer sheet" })
    : make("img", { src: sheet.scan_url, alt: "Scanned answer sheet" });
  scan.addEventListener("error", () => $("scan").replaceChildren("The scan is not uploaded yet."));
  $("scan").replaceChildren(scan);

  if (sheet.answers.length) {
    $("answers").replaceChildren(...sheet.answers.map(renderAnswer));
  } else {
    const reason = sheet.last_error ? ` Last error: ${sheet.last_error}` : "";
    $("answers").replaceChildren(make("p", { textContent: `${STATES[sheet.status] || "Graded"}.${reason}` }));
  }
  $("detail").showModal();
}

function renderAnswer(answer, index) {
  const question = batch.questions.find((q) => q.id === answer.question_id);
  const element = make(
    "article",
    { className: "answer" },
    make(
      "div",
      { className: "answer-head" },
      make("span", { textContent: `${index + 1}. ${question?.question || ""}` }),
      make("span", { className: "given", textContent: `${answer.marks} / ${answer.max_marks}` })
    ),
    make("blockquote", { textContent: answer.transcript || "No answer found on the sheet." }),
    make("p", { textContent: answer.feedback })
  );
  if (answer.confidence < 0.7) {
    element.append(make("p", { className: "check", textContent: "Check by hand: the grader was unsure" }));
  }
  return element;
}

// ---------- Start ----------

function route() {
  clearTimeout(pollTimer);
  notify("");
  const batchId = location.hash.slice(1);
  $("setup").hidden = Boolean(batchId);
  $("batch").hidden = true;
  if (batchId) {
    $("filter").value = "all";
    poll(batchId);
  } else {
    document.title = "SheetFlow";
  }
}

$("setup").addEventListener("submit", startBatch);
$("add-question").addEventListener("click", () => addQuestion());
$("load-example").addEventListener("click", () => {
  $("questions").replaceChildren();
  EXAMPLE.forEach(addQuestion);
  if (!$("batch-name").value) $("batch-name").value = "Operating Systems, unit test 2";
});
$("files").addEventListener("change", (event) => chooseFiles(event.target.files));
for (const type of ["dragover", "dragleave", "drop"]) {
  $("drop").addEventListener(type, (event) => {
    event.preventDefault();
    $("drop").classList.toggle("over", type === "dragover");
    if (type === "drop") chooseFiles(event.dataTransfer.files);
  });
}
$("filter").addEventListener("change", () => renderBatch(batch));
$("retry").addEventListener("click", retryFailed);
$("export").addEventListener("click", exportCsv);
$("close-detail").addEventListener("click", () => $("detail").close());
$("change-token").addEventListener("click", askForToken);
$("token-form").addEventListener("submit", () => {
  storedToken($("token").value.trim());
  notify("");
  if (location.hash.length > 1) poll(location.hash.slice(1));
});
window.addEventListener("hashchange", route);

addQuestion();
route();
if (!storedToken()) askForToken();
