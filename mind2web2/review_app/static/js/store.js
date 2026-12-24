// What the server has told, what the person looks at, and what they can do with it.

export const state = {
  agent: "",
  agents: [],
  judge: null, // how much of a page the judge sees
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

export function connect(agent) {
  events?.close();
  set({ agent, tasks: null, jobs: new Map(), selected: new Set(), settled: new Set(), fresh: new Set(), notices: [] });
  events = new EventSource(`/api/events?agent=${encodeURIComponent(agent)}`);
  events.onopen = () => set({ connected: true });
  events.onerror = () => set({ connected: false });
  const on = (name, take) => events.addEventListener(name, (event) => take(JSON.parse(event.data)));
  on("agent", ({ agents, judge }) => set({ agents, judge }));
  on("jobs", takeJobs);
  on("tasks", takeTasks);
}

const ACTIVE = ["queued", "loading", "waiting"];

function takeJobs(jobs) {
  const wasActive = [...state.jobs.values()].some((job) => ACTIVE.includes(job.state));
  set({ jobs: new Map(jobs.map((job) => [job.id, job])) });
  if (!wasActive || jobs.some((job) => ACTIVE.includes(job.state))) return;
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
  return job && ACTIVE.includes(job.state) ? job : null;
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
  setTimeout(() => dismiss(notice.id), problem ? 15000 : 7000);
}

export const dismiss = (id) => set({ notices: state.notices.filter((notice) => notice.id !== id) });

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

const undoable = [];

/** Accept or flag pages, or take that back ("clear"). */
export const decide = (decision, pages) => attempt(async () => {
  if (!pages.length) return;
  const before = { accept: [], flag: [], clear: [] };
  for (const page of pages) before[{ accepted: "accept", flagged: "flag" }[page.status] ?? "clear"].push(page.id);
  for (const page of pages) state.drawn.add(page.id);
  await post(decision, { ids: pages.map((page) => page.id) });
  const name = pages.length === 1 ? nameOf(pages[0]) : `${pages.length} pages`;
  const undo = () => attempt(async () => {
    undoable.splice(undoable.indexOf(undo), 1);
    for (const [was, ids] of Object.entries(before)) if (ids.length) await post(was, { ids });
    set({ notices: state.notices.filter((notice) => notice.undo !== undo) });
  });
  undoable.push(undo);
  notify(`${DONE[decision]} ${name}`, { undo });
});

export const undoLast = () => undoable.at(-1)?.();

export const capture = (pages) => attempt(async () => {
  const ids = pages.filter((page) => !underWay(page.id)).map((page) => page.id);
  if (ids.length) await post("capture", { ids });
});
export const captureNow = (page) => attempt(() => post("capture/now", { ids: [page.id] }));
export const showInChrome = (page) => attempt(() => post("capture/show", { ids: [page.id] }));
export const skip = (page) => attempt(() => post("capture/skip", { ids: [page.id] }));
export const stopCaptures = () => attempt(() => post("capture/skip", { ids: [] }));

export const addPage = (task, url) => post("add", { task, url });

export const storeFiles = (page, files) => attempt(async () => {
  const form = new FormData();
  for (const file of [...files].sort((a, b) => a.name.localeCompare(b.name, "en", { numeric: true }))) form.append("files", file);
  await post(`store?agent=${encodeURIComponent(state.agent)}&id=${page.id}`, form);
  notify(`Stored ${files.length === 1 ? files[0].name : `${files.length} files`} for ${nameOf(page)}`);
});
