// The app: its header, its dialogs, and the keyboard.

import { html, render, useEffect, useLayoutEffect, useRef, useState } from "../vendor/htm-preact.js";
import { Copy, Decisions, Dialog, Key, Notices, Pencil, count, hasFiles, webUrl } from "./parts.js";
import { Loupe } from "./loupe.js";
import { Sheet, goTo, move } from "./sheet.js";
import { addPage, allPages, capture, closePage, connect, decide, followAddress, listed, openPage, pageOf, set, show, showInChrome, skip,
  state, subscribe, underWay, undoLast } from "./store.js";

// ---------------------------------------------------------------- the header

function Agent() {
  if (state.agents.length < 2) return html`<h1 class="agent">${state.agent}</h1>`;
  return html`
    <label class="agent"><span class="sr">Agent</span>
      <select value=${state.agent} onChange=${({ target }) => { connect(target.value); show({ filter: "", open: false, current: null, query: "" }); }}>
        ${state.agents.map((agent) => html`<option key=${agent} value=${agent}>${agent}</option>`)}
      </select>
    </label>`;
}

const SIZE = "mind2web2-tile-size";

function Size() {
  const [size, setSize] = useState(() => Number(localStorage.getItem(SIZE)) || 190);
  useLayoutEffect(() => {
    document.documentElement.style.setProperty("--tile", `${size}px`);
    localStorage.setItem(SIZE, size);
    dispatchEvent(new Event("tilesize"));
  }, [size]);
  return html`
    <label class="size" title="Size of the pictures"><i class="small"></i>
      <input type="range" min="110" max="360" step="10" value=${size} aria-label="Size of the pictures"
        onInput=${({ target }) => setSize(Number(target.value))} onPointerUp=${({ target }) => target.blur()} />
      <i class="large"></i></label>`;
}

function Header({ shown }) {
  const pages = allPages();
  const attention = pages.filter((page) => page.attention).length;
  const selected = pages.filter((page) => state.selected.has(page.id));
  const wanting = shown.filter((page) => page.attention && !underWay(page.id));
  if (selected.length) {
    return html`
      <header class="top selecting">
        <button onClick=${() => set({ selected: new Set() })}>Cancel <${Key}>Esc<//></button>
        <b>${count(selected.length, "page")} selected</b>
        <span class="space"></span>
        <${Decisions} pages=${selected} />
      </header>`;
  }
  const filter = (name, label, number) => html`
    <button role="tab" aria-selected=${state.filter === name} onClick=${() => show({ filter: name })}>${label} <b>${number.toLocaleString("en")}</b></button>`;
  return html`
    <header class="top">
      <${Agent} />
      <div class="filters" role="tablist" aria-label="Pages to show">
        ${filter("attention", "To look at", attention)}
        ${filter("all", "All pages", pages.length)}
      </div>
      <label class="search"><span class="sr">Find a page or a task</span>
        <input type="search" placeholder="Find a page or a task" value=${state.query} onInput=${({ target }) => set({ query: target.value })} />
        <${Key}>/<//>
      </label>
      <span class="space"></span>
      <${Size} />
      <button class="round" onClick=${() => set({ dialog: { name: "keys" } })} title="Keyboard shortcuts" aria-label="Keyboard shortcuts">?</button>
      ${wanting.length > 0 && html`<button class="primary" onClick=${() => capture(wanting)}>Capture ${count(wanting.length, "page")} in Chrome</button>`}
    </header>`;
}

/** The captures under way.  A page that waits for the person may not be listed, if another one is by now listed in its place. */
function Captures() {
  const jobs = [...state.jobs.values()];
  const active = jobs.filter((job) => underWay(job.id));
  if (!active.length) return null;
  const waiting = active.filter((job) => job.state === "waiting");
  const over = jobs.length - active.length;
  return html`
    <div class=${`situation ${waiting.length ? "you" : ""}`} role="status">
      <progress value=${over} max=${jobs.length} aria-label="Captures"></progress>
      <span>${over} of ${count(jobs.length, "capture")} done.${" "}
        ${waiting.length === 1 ? "One page waits for you in Chrome."
          : waiting.length ? `${waiting.length} pages wait for you in Chrome, one after the other.` : "Nothing needs you yet."}</span>
      <span class="space"></span>
      ${waiting.length > 0 && !(state.open && waiting.some((job) => job.id === state.current)) && html`
        <button onClick=${() => showInChrome(waiting[0].id)}>Show in Chrome</button>`}
      <button onClick=${() => skip(active.map((job) => job.id))}>Stop</button>
    </div>`;
}

/** What needs to be known in the sheet and at an open page alike. */
function Situation() {
  if (!state.connected) {
    return html`<div class="situation gone" role="alert"><span>The app is not running any more. Start it again, and this page goes on by itself:${" "}
      <code>${state.command}</code></span><${Copy} text=${state.command} /></div>`;
  }
  const problems = (state.tasks ?? []).filter((task) => task.problem);
  return html`
    ${problems.map((task) => html`<div class="situation gone" role="alert" key=${task.id}>${task.id}: ${task.problem}</div>`)}
    <${Captures} />`;
}

// ---------------------------------------------------------------- the dialogs

const SHORTCUTS = [
  ["Arrow keys", "Go to another page"], ["Enter or Space", "Open the page"], ["Esc", "Back to all pages"],
  ["A", "Keep the page as it is"], ["X", "Flag the page as wrong"], ["U", "Take back what was decided about the page"],
  ["Z", "Undo the last decision"], ["C", "Capture the page in Chrome, or go to its tab if it waits for you there"],
  ["S", "Skip the capture that is under way"], ["F", "Store a file as the open page"],
  ["T", "Switch between the picture and the text"], ["O", "Open the page in this browser"],
  ["Shift with arrow keys", "Select several pages"], ["/", "Find a page or a task"], ["?", "Show these shortcuts"],
];

const Shortcuts = () => html`
  <${Dialog} title="Keyboard shortcuts">
    <dl class="shortcuts">${SHORTCUTS.map(([keys, what]) => html`<div><dt>${keys}</dt><dd>${what}</dd></div>`)}</dl>
    <form method="dialog"><button>Close</button></form>
  <//>`;

function AddPage({ task }) {
  const [problem, setProblem] = useState("");
  const add = async (event) => {
    event.preventDefault();
    try {
      const { id } = await addPage(task, new FormData(event.target).get("url"));
      set({ dialog: null, query: "" });
      openPage(id);
    } catch (error) {
      setProblem(error.message);
    }
  };
  return html`
    <${Dialog} title=${`Add a page to ${task}`}>
      <form onSubmit=${add}>
        <p>For a page that an answer cites in a form that was not recognized, for example because its address is split over two lines.</p>
        <label>Address of the page<input name="url" required autofocus placeholder="https://" autocomplete="off" spellcheck=${false} /></label>
        ${problem && html`<p class="program" role="alert">${problem}</p>`}
        <div class="actions"><button type="button" onClick=${() => set({ dialog: null })}>Cancel</button><button class="primary">Add the page</button></div>
      </form>
    <//>`;
}

// ---------------------------------------------------------------- the keyboard

/** Go to the search field at once: what is typed next must not be taken for shortcuts. */
function search() {
  if (state.open) closePage();
  if (state.selected.size) set({ selected: new Set() }); // which hides the field
  Promise.resolve().then(() => { // the field is drawn by now
    const field = document.querySelector(".search input");
    field?.focus();
    field?.select();
  });
}

/** Take back the last decision, and go to the page that it was about. */
function undo() {
  const [page, ...others] = undoLast();
  if (page && !others.length) (state.open ? openPage : goTo)(page.id);
}

const REPEATED = ["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "j", "k"]; // what a key does again while it is held

function pressed(event, sections) {
  const typing = event.target.closest?.("input:not([type=range]), select, textarea");
  if (state.dialog || event.altKey) return false;
  if (event.target.type === "range" && /^(Arrow|Home|End|Page)/.test(event.key)) return false; // which move the slider
  if (typing) {
    if (event.key !== "Escape" && !(event.key === "Enter" && typing.type === "search")) return false;
    typing.blur();
    if (event.key === "Enter") move(sections, 0, 0);
    return true;
  }
  const key = event.key.length === 1 ? event.key.toLowerCase() : event.key;
  if (event.metaKey || event.ctrlKey) {
    if (event.repeat) return ["a", "z"].includes(key);
    if (key === "z") undo();
    else if (key === "a" && !state.open) set({ selected: new Set(sections.flatMap(({ pages }) => pages.map((page) => page.id))) });
    else return false;
    return true;
  }
  const order = sections.flatMap(({ pages }) => pages);
  const page = pageOf(state.current);
  const chosen = !state.open && state.selected.size ? order.filter(({ id }) => state.selected.has(id)) : page ? [page] : [];
  const step = (by) => {
    const next = order[order.findIndex(({ id }) => id === state.current) + by];
    if (next) openPage(next.id);
  };
  const settle = (decision, able) => {
    const pages = chosen.filter(able);
    if (!pages.length) return;
    decide(decision, pages);
    if (state.open && decision !== "clear") step(1); // on to the next one, as nothing is left to do here
    set({ selected: new Set() });
  };
  const actions = {
    a: () => settle("accept", (each) => each.attention || each.status === "flagged"),
    x: () => settle("flag", (each) => each.file && each.status !== "flagged"),
    u: () => settle("clear", (each) => ["accepted", "flagged"].includes(each.status)),
    c: () => {
      if (chosen.length === 1 && underWay(chosen[0].id)?.state === "waiting") showInChrome(chosen[0].id);
      else capture(chosen);
      set({ selected: new Set() });
    },
    s: () => skip(chosen.filter(({ id }) => underWay(id)).map(({ id }) => id)),
    f: () => state.open && document.querySelector("input[type=file]")?.click(),
    z: undo,
    o: () => page && webUrl(page.url) && window.open(page.url, "_blank", "noreferrer"),
    t: () => state.open && set({ asText: !state.asText }),
    "/": search,
    "?": () => set({ dialog: { name: "keys" } }),
    Escape: () => (state.open ? closePage() : set({ selected: new Set() })),
    ...(state.open ? {
      ArrowLeft: () => step(-1), ArrowRight: () => step(1), k: () => step(-1), j: () => step(1),
    } : {
      ArrowLeft: () => move(sections, -1, 0, event.shiftKey), ArrowRight: () => move(sections, 1, 0, event.shiftKey),
      ArrowUp: () => move(sections, 0, -1, event.shiftKey), ArrowDown: () => move(sections, 0, 1, event.shiftKey),
      k: () => move(sections, -1, 0), j: () => move(sections, 1, 0),
      Enter: () => page && openPage(page.id), " ": () => page && openPage(page.id),
    }),
  };
  if (!Object.hasOwn(actions, key)) return false;
  if (["Enter", " "].includes(key) && event.target.closest?.("button, a:not(.tile), summary")) return false; // presses it
  if (!event.repeat || REPEATED.includes(key)) actions[key]();
  return true;
}

// ---------------------------------------------------------------- the app

function App() {
  const [, redraw] = useState(0);
  useLayoutEffect(() => subscribe(() => redraw((n) => n + 1)), []); // before anything can change
  const sections = listed();
  const latest = useRef();
  latest.current = sections;
  useEffect(() => {
    const onKey = (event) => pressed(event, latest.current) && event.preventDefault();
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, []);
  const attention = allPages().filter((page) => page.attention).length;
  useEffect(() => { document.title = state.agent ? `${attention ? `(${attention}) ` : ""}${state.agent}: page review` : "Page review"; });
  const order = sections.flatMap(({ pages }) => pages);
  const { dialog } = state;
  if (!state.tasks) return html`<${Situation} />${state.connected && html`<p class="reading-pages">Reading the pages of ${state.agent}</p>`}`;
  return html`
    ${!state.open && html`<${Header} shown=${order} />`}
    <${Situation} />
    <div class="work" hidden=${state.open}><${Sheet} sections=${sections} /></div>
    ${state.open && html`<${Loupe} order=${order} />`}
    <${Notices} />
    <${Pencil} />
    ${dialog?.name === "keys" && html`<${Shortcuts} />`}
    ${dialog?.name === "add" && html`<${AddPage} task=${dialog.task} />`}`;
}

addEventListener("popstate", followAddress);
for (const name of ["dragenter", "dragover", "drop"]) { // where no part of the app takes a file, the browser must not open it instead
  addEventListener(name, (event) => {
    if (event.defaultPrevented || !hasFiles(event)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "none";
  });
}
// The second click of a double click is meant for what was there before the first one, and not for what has taken its place
addEventListener("click", (event) => {
  if (event.detail < 2 || !event.target.closest?.("a, button")) return;
  event.preventDefault();
  event.stopPropagation();
}, true);
// The browser would offer a picture that is dragged as a file, and the page on which it is let go would be replaced with it
addEventListener("dragstart", (event) => event.target.tagName === "IMG" && event.preventDefault());
render(html`<${App} />`, document.body);
if (!followAddress()) {
  await connect();
  show({});
}
