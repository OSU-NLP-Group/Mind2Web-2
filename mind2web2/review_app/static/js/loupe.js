// An open page: what was captured of it, beside what the answers cite it for.

import { html, useEffect, useLayoutEffect, useRef, useState } from "../vendor/htm-preact.js";
import { Decisions, Key, LABELS, MarkOn, address, count, hasFiles, hasLeft, reasonOf, webUrl, when } from "./parts.js";
import { answersOf, closePage, droppedFiles, fileUrl, openPage, pageOf, set, showInChrome, skip, state, storeFiles, taskOf,
  underWay } from "./store.js";

const loaded = new Map(); // JSON files of pages, by their address

function useFile(page, what) {
  const url = fileUrl(page, what);
  const [, redraw] = useState(0);
  useEffect(() => {
    if (loaded.has(url) && page.time) return; // a file of an earlier version, without a time, can change
    fetch(url).then((response) => (response.ok ? response.json() : { problem: true }))
      .then((content) => { loaded.set(url, content); redraw((n) => n + 1); }, () => {});
  }, [url]);
  return loaded.get(url);
}

// ---------------------------------------------------------------- what the answers say

/** A line of an answer.  What cites the open page is highlighted, and what cites others leads to them. */
function Line({ line, page, below }) {
  const pieces = line.pieces.map(([text, bold, pages]) => {
    if (pages.includes(page.id)) return html`<mark>${text}</mark>`;
    if (pages.length) {
      const wrong = pages.some((id) => pageOf(id)?.attention);
      return html`<button class=${`cite ${wrong ? "wrong" : ""}`} onClick=${() => openPage(pages[0])}
        title=${pages.map((id) => pageOf(id)?.url).join("\n")}>${text}</button>`;
    }
    return bold ? html`<b>${text}</b>` : text;
  });
  return html`<p class=${`line ${line.kind} level-${line.level > 6 ? 6 : line.level}`} data-line=${line.number}>${pieces}${below}</p>`;
}

function Passages({ page, answers }) {
  const passages = answers.passages[page.id] ?? [];
  if (!passages.length) return html`<p class="quiet none">No answer cites this page.</p>`;
  return passages.map(({ run, line, above }, i) => {
    const start = i === 0 || passages[i - 1].run !== run;
    return html`
      ${start && html`<h3>Answer ${run}</h3>`}
      <div class="passage">
        ${above.map((text) => html`<p class="above">${text}</p>`)}
        <${Line} line=${answers.answers[run].find(({ number }) => number === line)} page=${page} />
        <button class="plain" onClick=${() => set({ reading: { run, line, from: page.id } })}>Read on from line ${line}</button>
      </div>`;
  });
}

function WholeAnswer({ page, lines, line }) {
  const ref = useRef();
  useLayoutEffect(() => {
    const at = line ? ref.current.querySelector(`[data-line="${line}"]`) : ref.current.querySelector("mark");
    at?.scrollIntoView({ block: "center" });
  }, [line, page.id]);
  return html`<div class="answer" ref=${ref}>${lines.map((each) => html`<${Line} key=${each.number} line=${each} page=${page} />`)}</div>`;
}

function Citations({ page }) {
  const task = taskOf(page);
  const answers = answersOf(task);
  const { run, line, from } = state.reading ?? {};
  const reads = task.runs.includes(run);
  return html`
    <aside class="citations" aria-label="Answers">
      <div class="bar" role="tablist">
        <button role="tab" aria-selected=${!reads} onClick=${() => set({ reading: null })}>Passages</button>
        ${task.runs.map((each) => html`<button role="tab" key=${each} aria-selected=${reads && run === each}
          onClick=${() => set({ reading: { run: each } })}>Answer ${each}</button>`)}
      </div>
      <div class="reading" tabindex="0">
        ${!answers ? null : reads ? html`<${WholeAnswer} page=${page} lines=${answers.answers[run]} line=${from === page.id && line} />`
          : html`<${Passages} page=${page} answers=${answers} />`}
      </div>
    </aside>`;
}

// ---------------------------------------------------------------- what was captured

function Screenshot({ page }) {
  const [size, setSize] = useState(null);
  const { width, height } = state.judge;
  const seen = size && height * Math.max(1, size.width / width) / size.height; // the part of it that the judge sees
  return html`
    <div class="print">
      <img src=${fileUrl(page, "screenshot")} key=${page.file} class=${state.fresh.has(page.id) ? "fresh" : ""} alt=${`Screenshot of ${page.url}`}
        onLoad=${({ target }) => setSize({ width: target.naturalWidth, height: target.naturalHeight })} />
      ${seen < 1 && html`<p class="limit" style=${{ top: `${seen * 100}%` }}><span>The judge sees the screenshot down to here, and gets the text of the whole page</span></p>`}
    </div>`;
}

function Pdf({ page }) {
  const sizes = useFile(page, "sizes");
  if (!sizes) return null;
  if (sizes.problem) return html`<p class="note">The PDF cannot be read.</p>`;
  const limit = state.judge.pdf_pages;
  return html`
    ${sizes.slice(0, limit).map(([width, height], i) => html`
      <img class="print sheet-of-pdf" key=${i} loading="lazy" style=${{ aspectRatio: `${width} / ${height}` }}
        src=${fileUrl(page, `pages/${i}`)} alt=${`Page ${i + 1}`} />`)}
    ${sizes.length > limit && html`<p class="note">The judge sees the pictures of the first ${limit} pages, and gets the text of all ${sizes.length}.</p>`}`;
}

function Text({ page }) {
  const text = useFile(page, "text");
  if (!text) return null;
  if (text.problem) return html`<p class="note">The text cannot be read.</p>`;
  if (!text.text.trim()) return html`<p class="note">The page has no text. The judge sees only its picture.</p>`;
  return html`
    <pre class="print writing">${text.text.slice(0, text.read)}</pre>
    ${text.read < text.text.length && html`<p class="note">The judge’s text ends here, after ${text.read.toLocaleString("en")} characters of ${text.text.length.toLocaleString("en")}.</p>`}`;
}

function StoreFile({ page }) {
  const input = useRef();
  const store = ({ target }) => {
    if (target.files.length) storeFiles(page, [...target.files].map((file) => [file.name, file]));
    target.value = ""; // so that the same file can be chosen again
  };
  return html`
    <button onClick=${() => input.current.click()}>Store a file <${Key}>F<//></button>
    <input ref=${input} type="file" hidden multiple accept=".pdf,.mhtml,.mht,.html,.htm,.png,.jpg,.jpeg,.webp,.md,.txt" onChange=${store} />`;
}

function Unexposed({ page }) {
  const job = underWay(page.id);
  if (job?.state === "waiting") {
    return html`
      <div class="print unexposed waiting">
        <h2>Waits for you in Chrome</h2>
        <p>${job.message}.</p>
        <p>The blue panel in its tab says what to do there, and captures the tab when you tell it to. If you cannot get to the page, skip it.</p>
      </div>`;
  }
  if (job) return html`<div class=${`print unexposed ${job.state}`}><h2>${job.state === "loading" ? "Loading in Chrome" : "In line for Chrome"}</h2></div>`;
  const accepted = page.status === "accepted";
  return html`
    <div class="print unexposed">
      <${MarkOn} page=${page} />
      <h2>${accepted ? "Kept without a capture" : LABELS[page.status]}</h2>
      ${!accepted && page.status !== "pending" && html`
        <p>${reasonOf(page)}. ${page.attempts > 1 ? `Tried ${page.attempts} times, the last time on` : "Tried on"} ${when(page.time)}.</p>`}
      <p>${page.type === "failed" ? "The judge cannot see this page. Until it is captured, the checks that need it fail, whether the answer is right or not."
        : accepted ? "Nobody has tried to capture this page. The evaluation still does so when a check needs it."
          : "The evaluation tries to capture this page when a check needs it. Capture it now to see whether that works."}</p>
      <p>You can also open the page in any browser, save it as PDF or MHTML, and drop the file here. A picture of it does as well.</p>
      <${StoreFile} page=${page} />
    </div>`;
}

function PagePane({ page }) {
  const ref = useRef();
  const stored = Boolean(page.file);
  const text = stored && state.asText;
  useLayoutEffect(() => {
    ref.current.scrollTop = 0;
    ref.current.focus({ preventScroll: true });
  }, [page.id, text]);
  return html`
    <section class="page" aria-label="Captured page">
      ${stored && html`
        <div class="bar">
          <span role="tablist">
            <button role="tab" aria-selected=${!text} onClick=${() => set({ asText: false })}>${page.type === "pdf" ? "PDF" : "Screenshot"}</button>
            <button role="tab" aria-selected=${Boolean(text)} onClick=${() => set({ asText: true })}>Text for the judge</button>
            <${Key}>T<//>
          </span>
          <span class="quiet">Captured on ${when(page.time)}</span>
        </div>`}
      <div class="pane" ref=${ref} tabindex="0" key=${`${page.id}/${text}`}>
        ${!stored ? html`<${Unexposed} page=${page} />` : text ? html`<${Text} page=${page} />`
          : page.type === "pdf" ? html`<${Pdf} page=${page} />` : html`<${Screenshot} page=${page} />`}
      </div>
    </section>`;
}

// ---------------------------------------------------------------- the frame around them

/** What is known about the page, in a sentence. */
function Standing({ page }) {
  const job = underWay(page.id);
  if (job?.state === "waiting") return html`<p class="standing you">Waits for you in Chrome. ${job.message}.</p>`;
  if (job) return html`<p class="standing">${job.state === "loading" ? "Chrome is loading this page." : "This page is in line for Chrome."}</p>`;
  const elsewhere = page.final_url && html` The site led to <a href=${webUrl(page.final_url)} target="_blank" rel="noreferrer">${page.final_url}</a>.`;
  if (page.status === "accepted") return html`<p class="standing">You keep this page as it is.${elsewhere}</p>`;
  if (page.status === "flagged") return html`<p class="standing you">You flagged this page as wrong. The judge gets it as it is until it is captured again.</p>`;
  if (page.status === "ready") return html`<p class="standing">Nothing seems wrong with this page.${elsewhere}</p>`;
  return html`<p class=${`standing ${page.attention ? "program" : ""}`}>${page.message}.${elsewhere}</p>`;
}

function Filmstrip({ order, at }) {
  const ref = useRef();
  useLayoutEffect(() => ref.current.querySelector(".current")?.scrollIntoView({ block: "nearest", inline: "center" }), [at]);
  const from = Math.max(0, at - 30);
  return html`
    <nav class="strip" aria-label="Pages" ref=${ref}>
      ${order.slice(from, at + 31).map((page, i, shown) => html`
        <button key=${page.id} class=${`${page.id === state.current ? "current" : ""} ${i && page.task !== shown[i - 1].task ? "first" : ""}`}
          title=${`${page.url}\n${LABELS[page.status]}`} onClick=${() => openPage(page.id)} tabindex="-1">
          <span class=${`frame ${page.file ? "" : "unexposed"}`}>
            ${page.file && html`<img src=${fileUrl(page, "thumbnail")} alt="" loading="lazy" decoding="async" />`}
            <${MarkOn} page=${page} />
          </span>
          <i class=${underWay(page.id) ? "you" : page.attention ? "program" : ""}></i>
        </button>`)}
    </nav>`;
}

export function Loupe({ order }) {
  const page = pageOf(state.current);
  const [dropping, setDropping] = useState(false);
  const at = order.findIndex(({ id }) => id === state.current);
  useEffect(() => { // so that the next page is there at once
    for (const { file, type, ...near } of [order[at + 1], order[at - 1]].filter(Boolean)) {
      if (file && type === "web") new Image().src = fileUrl({ file, ...near }, "screenshot");
    }
  }, [at, order.length]);
  if (!page) return html`<main class="loupe"><p class="note">This page is not listed any more. <button onClick=${closePage}>Back to the pages</button></p></main>`;
  const [site, path] = address(page);
  const job = underWay(page.id);
  const drag = (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    setDropping(true);
  };
  const drop = (event) => {
    setDropping(false);
    if (!hasFiles(event)) return;
    event.preventDefault();
    storeFiles(page, droppedFiles(event));
  };
  return html`
    <main class="loupe" onDragEnter=${drag} onDragOver=${drag} onDrop=${drop}
      onDragLeave=${(event) => hasLeft(event) && setDropping(false)}>
      <header class="head">
        <button class="back" onClick=${closePage} aria-label="Back to all pages"><svg viewBox="0 0 16 16"><path d="M10 3 5 8l5 5" /></svg><${Key}>Esc<//></button>
        <div class="about">
          <h1><a href=${webUrl(page.url)} target="_blank" rel="noreferrer" title="Open the page in this browser"><b>${site}</b>${path}</a></h1>
          <${Standing} page=${page} />
        </div>
        <div class="actions">
          ${job ? html`
              <button onClick=${() => skip([page.id])}>Skip <${Key}>S<//></button>
              ${job.state === "waiting" && html`<button class="primary" onClick=${() => showInChrome(page.id)}>Show in Chrome <${Key}>C<//></button>`}`
            : html`${page.file && html`<${StoreFile} page=${page} />`}<${Decisions} pages=${[page]} />`}
        </div>
      </header>
      <${Citations} page=${page} />
      <${PagePane} page=${page} />
      <footer>
        <${Filmstrip} order=${order} at=${at} />
        <span class="quiet">${at >= 0 ? `${at + 1} of ${count(order.length, "page")}` : ""}<br />${page.task}</span>
      </footer>
      ${dropping && html`<div class="drop">Store the file as this page</div>`}
    </main>`;
}
