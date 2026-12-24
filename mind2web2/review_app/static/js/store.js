// What the server has told, what the person looks at, and what they can do with it.

export const state = {
  agent: "",
  agents: [],
  judge: null, // how much of a page the judge sees
  command: "uv run mind2web2 review", // starts the app again
  connected: true,
  tasks: null, // [{id, runs, answers, pages, problem}]
  jobs: new Map(), // page ID → its last capture
  filter: "", // "attention" or "all"
  query: "",
  current: null, // ID of the page at which the person is
  open: false, // whether that page is open, or else the sheet
  selected: new Set(),
  settled: new Set(), // pages that stay listed under "attention" although they need none any more
  fresh: new Set(), // pages captured since the app was opened
  drawn: new Set(), // pages decided about since then
  notices: [],
  dialog: null,
};

const listeners = new Set();

export function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function set(change) {
  Object.assign(state, change);
  for (const listener of listeners) listener();
}

// ---------------------------------------------------------------- what the server tells

let events;

/** Show the pages of an agent; without a name, those of the one that the command was started for. */
export async function connect(agent) {
  if (!agent) agent = (await (await fetch("/api/agents")).json()).start;
  undoable.length = 0;
  set({ agent, tasks: null, jobs: new Map(), selected: new Set(), settled: new Set(), fresh: new Set(), drawn: new Set(), notices: [] });
  listen();
}

/** Hear what changes, but only while this page can be seen: all pages of the app in a browser share six connections,
    of which each one that listens takes one. */
function listen() {
  events?.close();
  if (document.hidden || !state.agent) return;
  events = new EventSource(`/api/events?agent=${encodeURIComponent(state.agent)}`);
  events.onopen = () => set({ connected: true });
  events.onerror = () => (events.readyState === EventSource.CLOSED ? tryAgain(events) : set({ connected: false }));
  const on = (name, take) => events.addEventListener(name, (event) => take(JSON.parse(event.data)));
  on("agent", ({ agents, judge, command }) => set({ agents, judge, command }));
  on("jobs", takeJobs);
  on("tasks", takeTasks);
}
document.addEventListener("visibilitychange", listen);

/** Go on once the server answers, after the browser has given up on it; it may have been started for other agents. */
async function tryAgain(closed) {
  const response = await fetch("/api/agents").catch(() => null);
  const known = response?.ok ? (await response.json()).agents : null;
  if (closed !== events) return; // the person has gone on to another agent
  if (!known) {
    set({ connected: false });
    setTimeout(tryAgain, 2000, closed);
  } else if (known.includes(state.agent)) {
    listen();
  } else {
    const { agent } = state;
    await connect();
    show({ filter: "", open: false, current: null });
    notify(`There is no agent “${agent}”`, { problem: true });
  }
}

const isActive = (job) => ["queued", "loading", "waiting"].includes(job.state);

function takeJobs(told) {
  const wasActive = [...state.jobs.values()].some(isActive);
  set({ jobs: new Map(told.map((job) => [job.id, job])) }); // the last one of each page
  const jobs = [...state.jobs.values()];
  if (!wasActive || !jobs.length || jobs.some(isActive)) return;
  const of = (state) => jobs.filter((job) => job.state === state).length;
  const parts = [`Captured ${of("stored")} of ${jobs.length} page${jobs.length === 1 ? "" : "s"}`];
  if (of("failed")) parts.push(`${of("failed")} could not be captured`);
  if (of("skipped")) parts.push(`${of("skipped")} skipped`);
  notify(parts.join(", "));
}

function takeTasks({ order, changed }) {
  const tasks = new Map((state.tasks ?? []).map((task) => [task.id, task]));
  const first = state.tasks === null;
  const { settled, fresh } = state;
  for (const task of changed) {
    const known = new Map((tasks.get(task.id)?.pages ?? []).map((page) => [page.id, page]));
    task.pages = task.pages.map((page) => {
      const before = known.get(page.id);
      page.task = task.id;
      if (!before) return page;
      if (JSON.stringify(before) === JSON.stringify(page)) return before; // so that its tile need not be drawn again
      if (before.attention && !page.attention) settled.add(page.id);
      if (page.file && page.file !== before.file) fresh.add(page.id);
      return page;
    });
    tasks.set(task.id, task);
  }
  set({ tasks: order.map((id) => tasks.get(id)) });
  if (first && !state.filter) show({ filter: allPages().some((page) => page.attention) ? "attention" : "all" });
}

export const allPages = () => (state.tasks ?? []).flatMap((task) => task.pages);
export const pageOf = (id) => allPages().find((page) => page.id === id);
export const taskOf = (page) => state.tasks.find((task) => task.id === page.task);

export const underWay = (id) => {
  const job = state.jobs.get(id);
  return job && isActive(job) ? job : null;
};

/** The pages listed in the sheet, by task. */
export function listed() {
  const query = state.query.trim().toLowerCase();
  const sections = [];
  for (const task of state.tasks ?? []) {
    const pages = task.pages.filter((page) =>
      (state.filter === "all" || page.attention || state.settled.has(page.id) || underWay(page.id)) &&
      (!query || page.url.toLowerCase().includes(query) || task.id.toLowerCase().includes(query)));
    if (pages.length) sections.push({ task, pages });
  }
  return sections;
}

const answers = new Map(); // what /api/answers sent, or a promise of it, by the state of the task's answers and pages

/** The answers to a task, and where they cite its pages; null until they have been loaded, which draws the app again. */
export function answersOf(task) {
  const key = `${state.agent}/${task.id}/${task.answers}/${task.pages.length}`;
  if (!answers.has(key)) {
    answers.set(key, null);
    fetch(`/api/answers?agent=${encodeURIComponent(state.agent)}&task=${encodeURIComponent(task.id)}`)
      .then((response) => (response.ok ? response.json() : Promise.reject(new Error(response.statusText))))
      .then((loaded) => { answers.set(key, loaded); set({}); }, () => answers.delete(key));
  }
  return answers.get(key);
}

export function fileUrl(page, what) {
  return `/files/${[state.agent, page.task, page.file].map(encodeURIComponent).join("/")}/${what}`;
}

// ---------------------------------------------------------------- where the person is, which the address bar shows

export function show(change, { replace = true } = {}) {
  if (change.filter && change.filter !== state.filter) {
    state.settled = new Set();
    change.selected = new Set();
  }
  set(change);
  const path = [state.agent, state.filter || "attention", ...(state.open ? [state.current] : [])];
  history[replace ? "replaceState" : "pushState"](null, "", `#/${path.map(encodeURIComponent).join("/")}`);
}

export const openPage = (id) => show({ current: id, open: true }, { replace: state.open });
export const closePage = () => show({ open: false }, { replace: false });

export function followAddress() {
  const [agent, filter, id] = location.hash.replace(/^#\/?/, "").split("/").map(decodeURIComponent);
  if (agent && agent !== state.agent) connect(agent);
  set({ filter: ["attention", "all"].includes(filter) ? filter : "", open: Boolean(id), current: id || state.current });
  return Boolean(agent);
}

// ---------------------------------------------------------------- what the person does

async function post(path, body) {
  const options = body instanceof FormData ? { body }
    : { headers: { "Content-Type": "application/json" }, body: JSON.stringify({ agent: state.agent, ...body }) };
  const response = await fetch(`/api/${path}`, { method: "POST", ...options }).catch(() => {
    throw new Error("The app does not answer. Is its command still running?");
  });
  if (response.ok) return response.status === 204 ? null : response.json();
  const { detail } = await response.json().catch(() => ({}));
  throw new Error(typeof detail === "string" ? detail : `The app failed with the status ${response.status}`);
}

let noticeCount = 0;

export function notify(text, { undo, problem = false } = {}) {
  const notice = { id: ++noticeCount, text, undo, problem };
  set({ notices: [...state.notices.slice(-2), notice] });
  setTimeout(dismiss, problem || text.length > 150 ? 15000 : 7000, notice);
}

export const dismiss = (notice) => set({ notices: state.notices.filter((other) => other !== notice) });

/** Do something that may fail, and say so if it does. */
export async function attempt(action) {
  try {
    return await action();
  } catch (error) {
    notify(error.message, { problem: true });
  }
}

const DONE = { accept: "Kept", flag: "Flagged", clear: "Took back the decision about" };
export const nameOf = (page) => decodeURI_(page.url.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, ""));

export function decodeURI_(text) {
  try {
    return decodeURI(text);
  } catch {
    return text;
  }
}

const undoable = []; // what takes back each decision, the last one last
let sent = Promise.resolve(); // the last decision that was sent: the next one waits for it, so that they arrive in order

const send = (decision, agent, ids) => (sent = sent.catch(() => {}).then(() => post(decision, { agent, ids })));

/** Accept or flag pages, or take that back ("clear"). */
export function decide(decision, pages) {
  if (!pages.length) return;
  const { agent } = state;
  const before = { accept: [], flag: [], clear: [] };
  for (const page of pages) before[{ accepted: "accept", flagged: "flag" }[page.status] ?? "clear"].push(page.id);
  for (const page of pages) state.drawn.add(page.id);
  const forget = () => {
    undoable.splice(undoable.indexOf(undo), 1);
    state.notices.filter((notice) => notice.undo === undo).forEach(dismiss);
  };
  const undo = () => {
    forget();
    attempt(() => Promise.all(Object.entries(before).filter(([, ids]) => ids.length).map(([was, ids]) => send(was, agent, ids))));
    return pages;
  };
  undoable.push(undo);
  notify(`${DONE[decision]} ${pages.length === 1 ? nameOf(pages[0]) : `${pages.length} pages`}`, { undo });
  attempt(() => send(decision, agent, pages.map((page) => page.id)).catch((error) => {
    if (undoable.includes(undo)) forget();
    throw error;
  }));
}

export const isLast = (undo) => undoable.at(-1) === undo;

/** Take back the last decision; returns the pages that it was about. */
export const undoLast = () => undoable.at(-1)?.() ?? [];

export const capture = (pages) => attempt(async () => {
  const ids = pages.filter((page) => !underWay(page.id)).map((page) => page.id);
  if (ids.length) await post("capture", { ids });
});
export const showInChrome = (id) => attempt(() => post("capture/show", { ids: [id] }));
export const skip = (ids) => attempt(() => post("capture/skip", { ids }));

export const addPage = (task, url) => post("add", { task, url });

/** What a person drops, as [name, file].  The name of what is in a folder is its path, beginning with the folder. */
export async function droppedFiles({ dataTransfer }) {
  const get = (from, method) => new Promise((resolve, reject) => from[method](resolve, reject));
  const inside = async (entry, path) => {
    if (entry.isFile) return [[path + entry.name, await get(entry, "file")]];
    const reader = entry.createReader();
    const found = [];
    for (let some; (some = await get(reader, "readEntries")).length;) found.push(...some); // it gives a hundred at a time
    return (await Promise.all(found.map((each) => inside(each, `${path}${entry.name}/`)))).flat();
  };
  const dropped = [...dataTransfer.items].filter(({ kind }) => kind === "file")
    .map((item) => [item.webkitGetAsEntry(), item.getAsFile()]); // which it tells only until the event is over
  if (dropped.length && dropped.every(([entry]) => entry?.isDirectory)) { // perhaps one with thousands of files
    throw new Error("To store a page that was saved with a folder, drop its HTML file together with the folder");
  }
  return (await Promise.all(dropped.map(([entry, file]) =>
    (entry?.isDirectory ? inside(entry, "") : [[file.name, file]])))).flat();
}

/** Store files, given as [name, file] or as a promise of these, as the content of a page. */
export const storeFiles = (page, given) => attempt(async () => {
  const files = [...await given].sort(([a], [b]) => a.localeCompare(b, "en", { numeric: true })); // pictures from top to bottom
  const form = new FormData();
  for (const [name, file] of files) form.append("files", file, name);
  const { hint } = await post(`store?agent=${encodeURIComponent(state.agent)}&id=${page.id}`, form);
  const names = files.map(([name]) => name).filter((name) => !name.includes("/"));
  notify(`Stored ${names.length === 1 ? names[0] : `${names.length} files`} for ${nameOf(page)}${hint && `. ${hint}`}`);
});
