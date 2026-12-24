// The contact sheet: every page as a small picture, by task.

import { html, Component, useEffect, useLayoutEffect, useRef, useState } from "../vendor/htm-preact.js";
import { LABELS, Mark, MarkOn, address, count, hasFiles, hasLeft, reasonOf } from "./parts.js";
import { allPages, fileUrl, notify, openPage, pageOf, set, show, state, storeFiles, underWay } from "./store.js";

/** What a tile says on the page's picture, or instead of it, and whose word that is. */
function wordOn(page, job, dropping) {
  if (dropping) return ["you", "Store the file as this page"];
  if (job?.state === "waiting") return ["you", job.by_hand ? "Ready for you in Chrome" : "Waits for you in Chrome"];
  if (job?.state === "loading") return ["work", "Loading in Chrome"];
  if (job?.state === "queued") return ["work", "In line"];
  if (!page.file) return ["program", LABELS[page.status === "accepted" ? "accepted" : page.status]];
  if (page.attention && page.status !== "flagged") return ["program", LABELS[page.status]];
  if (page.status === "missing") return ["quiet", LABELS.missing];
  return [null, ""];
}

class Tile extends Component {
  shouldComponentUpdate(next) {
    return Object.keys(next).some((name) => next[name] !== this.props[name]);
  }

  render({ page, job, current, selected, fresh, dropping, onPick }) {
    const [whose, word] = wordOn(page, job, dropping);
    const [site, path] = address(page);
    return html`
      <a id=${`tile-${page.id}`} class=${`tile ${current ? "current" : ""} ${selected ? "selected" : ""}`}
        href=${`#/${encodeURIComponent(state.agent)}/${state.filter}/${page.id}`} tabindex=${current ? 0 : -1}
        aria-label=${`${site}${path}: ${word || LABELS[page.status]}`} title=${page.url} onClick=${(event) => onPick(event, page)}>
        <span class=${`frame ${page.file ? "" : "unexposed"} ${dropping ? "waiting" : job ? job.state : ""}`}>
          ${page.file ? html`<img class=${fresh ? "fresh" : ""} key=${page.file} src=${fileUrl(page, "thumbnail")} alt=""
              loading="lazy" decoding="async" draggable=${false} />`
            : html`<span class="reason"><b>${word}</b>${!job && !dropping && !["accepted", "pending"].includes(page.status) && html`<span>${reasonOf(page)}</span>`}
                <q>${page.cited_for}</q></span>`}
          ${page.file && word && html`<span class=${`word ${whose}`}>${word}</span>`}
          <${MarkOn} page=${page} />
          <span class="pick" role="checkbox" aria-checked=${selected} aria-label="Select" data-pick></span>
        </span>
        <span class="site">${site}</span>
        <span class="path">${path || "/"}</span>
      </a>`;
  }
}

/** Open a page, or select it: with Ctrl or Cmd, at its box, or with Shift up to it. */
function pick(event, page) {
  const box = event.target.closest("[data-pick]");
  if (event.button || (!box && !event.shiftKey && !event.metaKey && !event.ctrlKey)) {
    event.preventDefault();
    openPage(page.id);
    return;
  }
  event.preventDefault();
  const selected = new Set(state.selected);
  if (event.shiftKey && state.current) {
    const order = [...document.querySelectorAll(".tile")].map((tile) => tile.id.slice(5));
    const [from, to] = [order.indexOf(state.current), order.indexOf(page.id)].sort((a, b) => a - b);
    for (const id of order.slice(Math.max(from, 0), to + 1)) selected.add(id);
  } else if (!selected.delete(page.id)) selected.add(page.id);
  set({ selected, current: page.id });
}

/** Go to another page of the sheet: `across` pages further, or to the nearest one `down` rows further. */
export function move(sections, across, down, select) {
  const order = sections.flatMap(({ pages }) => pages);
  if (!order.length) return;
  const at = order.findIndex((page) => page.id === state.current);
  let next = order[0];
  if (at >= 0 && across) next = order[Math.min(Math.max(at + across, 0), order.length - 1)];
  else if (at >= 0) {
    const placeOf = (page) => document.getElementById(`tile-${page.id}`).getBoundingClientRect();
    const here = placeOf(order[at]);
    let best = null;
    for (let i = at + down; order[i]; i += down) {
      const { top, left } = placeOf(order[i]);
      if (Math.abs(top - here.top) < 20) continue; // the same row
      if (best && Math.abs(top - best.top) > 20) break; // the row after the next
      const off = Math.abs(left - here.left);
      if (!best || off < best.off) best = { top, off, page: order[i] };
    }
    next = best?.page ?? order[at];
  }
  const selected = select ? new Set([...state.selected, state.current ?? next.id, next.id]) : state.selected;
  set({ selected });
  goTo(next.id);
}

/** Make a page of the sheet the current one. */
export function goTo(id) {
  set({ current: id });
  const tile = document.getElementById(`tile-${id}`);
  tile?.focus({ preventScroll: true });
  tile?.scrollIntoView({ block: "nearest" });
}

/** The pages of a task.  Under "To look at" these are few, so that several tasks share a row of `columns` tiles. */
function Section({ task, pages, columns, over }) {
  const attention = pages.filter((page) => page.attention).length;
  const all = state.filter === "all";
  return html`
    <section id=${`task-${task.id}`} aria-label=${task.id} style=${{ gridColumn: `span ${all ? columns : Math.min(pages.length, columns)}` }}>
      <header>
        <h2 title=${task.id}>${task.id}</h2>
        ${all && html`
          <span class="quiet">${count(pages.length, "page")}${attention ? html`, <b>${attention} to look at</b>` : ""}</span>
          <button class="plain" onClick=${() => set({ dialog: { name: "add", task: task.id } })}>Add a page</button>`}
      </header>
      ${pages.map((page) => html`<${Tile} key=${page.id} page=${page} job=${underWay(page.id)} onPick=${pick}
        current=${page.id === state.current} selected=${state.selected.has(page.id)} fresh=${state.fresh.has(page.id)}
        dropping=${page.id === over} />`)}
    </section>`;
}

function Rail({ sections, at }) {
  const go = (event, id) => {
    event.preventDefault();
    document.getElementById(`task-${id}`).scrollIntoView();
  };
  const list = useRef();
  useEffect(() => list.current?.querySelector("[aria-current=true]")?.scrollIntoView({ block: "nearest" }), [at]);
  return html`
    <nav class="rail" aria-label="Tasks" ref=${list}>
      ${sections.map(({ task }) => {
        const attention = task.pages.filter((page) => page.attention).length;
        return html`<a key=${task.id} href=${`#task-${task.id}`} aria-current=${String(at === task.id)}
          onClick=${(event) => go(event, task.id)}><span>${task.id}</span>${attention > 0 && html`<b>${attention}</b>`}</a>`;
      })}
    </nav>`;
}

function Copyable({ children }) {
  const copy = () => navigator.clipboard.writeText(children).then(() => notify("Copied the command"));
  return html`<p class="command"><code>${children}</code><button onClick=${copy}>Copy</button></p>`;
}

function Nothing() {
  const total = allPages().length;
  if (state.query) {
    return html`<div class="nothing"><h2>No page or task matches “${state.query}”</h2>
      <button onClick=${() => set({ query: "" })}>Clear the search</button></div>`;
  }
  if (!total) {
    return html`<div class="nothing"><h2>${state.agent} has no pages yet</h2>
      <p>Its answers cite none, and nothing is in its cache. If the answers are somewhere else, start the app with the option <code>--answers-dir</code>.</p></div>`;
  }
  return html`
    <div class="nothing">
      <${Mark} kind="accepted" drawn />
      <h2>${total === 1 ? "The page is ready" : `All ${total.toLocaleString("en")} pages are ready`}</h2>
      <p>Look over them once more if you like: a page can be wrong although nothing seems wrong with it, for example if a cookie banner hides it. Then evaluate the answers.</p>
      <${Copyable}>uv run mind2web2 evaluate ${state.agent}<//>
      <button onClick=${() => show({ filter: "all" })}>Show all pages</button>
    </div>`;
}

export function Sheet({ sections }) {
  const sheet = useRef();
  const [at, setAt] = useState(null);
  const follow = () => { // the first task of which something can be seen
    const top = sheet.current?.scrollTop + 60;
    setAt([...(sheet.current?.children ?? [])].find((section) => section.offsetTop + section.offsetHeight > top)?.id.slice(5) ?? null);
  };
  const [columns, setColumns] = useState(1);
  useEffect(follow, [sections.length, state.filter, columns]);
  useLayoutEffect(() => {
    if (!sheet.current) return;
    const look = () => setColumns(getComputedStyle(sheet.current).gridTemplateColumns.split(" ").length);
    const watch = new ResizeObserver(look);
    watch.observe(sheet.current);
    addEventListener("tilesize", look);
    return () => { watch.disconnect(); removeEventListener("tilesize", look); };
  }, [!sections.length]);
  useLayoutEffect(() => { if (!state.open) goTo(state.current); }, [state.open]); // back at the sheet: where the person left it
  const [over, setOver] = useState(null); // the page on whose tile the person holds a file
  const pageAt = ({ target }) => pageOf(target.closest(".tile")?.id.slice(5));
  const drag = (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    setOver(pageAt(event)?.id ?? null);
  };
  const drop = (event) => {
    setOver(null);
    const { files } = event.dataTransfer;
    if (!files.length) return;
    event.preventDefault();
    if (pageAt(event)) storeFiles(pageAt(event), files);
    else notify("Drop the file on the page that it shows", { problem: true });
  };
  if (!sections.length) return html`<main class="sheet"><${Nothing} /></main>`;
  return html`
    ${sections.length > 1 && html`<${Rail} sections=${sections} at=${at} />`}
    <main class="sheet" ref=${sheet} onScroll=${follow} onDragEnter=${drag} onDragOver=${drag} onDrop=${drop}
      onDragLeave=${(event) => hasLeft(event) && setOver(null)}>
      ${sections.map(({ task, pages }) => html`<${Section} key=${task.id} task=${task} pages=${pages} columns=${columns} over=${over} />`)}
    </main>`;
}
