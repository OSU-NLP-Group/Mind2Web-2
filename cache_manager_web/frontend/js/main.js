/**
 * The Cache Manager's page: toolbar, keyboard shortcuts, file drops, and events from the server.
 */
import { getState, setState, subscribe } from './store.js';
import * as api from './api.js';
import { refresh, showOverview, selectTask, selectUrl, filterUrls, isStored, toast, $ } from './actions.js';
import { initTaskPanel } from './components/task-panel.js';
import { initUrlList } from './components/url-list.js';
import { initPreview } from './components/preview.js';

document.addEventListener('DOMContentLoaded', async () => {
    initTaskPanel();
    initUrlList();
    initPreview();
    initToolbar();
    initKeyboardShortcuts();
    initFileDrop();
    api.subscribeEvents(onServerEvent);

    const status = await api.getStatus();
    if (status.loaded) await load(status.agent_path);
});

// ---------------------------------------------------------------- the loaded folder

async function load(path) {
    $('#agent-info').textContent = 'Reading the cached pages...';
    try {
        const result = await api.loadCache(path);
        setState({ loaded: true, agentName: result.agent_name, agentPath: result.agent_path });
        showOverview(result);
        showBatch(await api.getBatchStatus());  // one keeps running while its folder is loaded again
        await refresh();
        const skipped = result.total_tasks - result.loaded_tasks;
        if (skipped) toast(`${skipped} of ${result.total_tasks} folders hold no readable cache (see the server's log)`, 'warning');
    } catch (err) {
        toast(`Cannot load ${path}: ${err.message}`, 'error');
    }
    showFolder(getState());
}

function showFolder(s) {
    $('#agent-info').textContent = s.loaded ? s.agentName : 'No cache loaded';
    $('#agent-info').title = s.agentPath;
}

async function onOpenFolder() {
    const path = prompt('Path of an agent\'s cache folder:', getState().agentPath)?.trim();
    if (!path) return;
    if (path !== getState().agentPath) setState({ selectedTaskId: null, selectedUrl: null, urls: [], answers: [] });
    await load(path);
}

// ---------------------------------------------------------------- edits of the selected page

/** Run `change(taskId, page)`, then show its effect and the message `done`, or why it was refused. */
async function edit(change, done) {
    const { selectedTaskId, selectedUrl, urls } = getState();
    const page = urls.find((u) => u.url === selectedUrl);
    if (!page) return;
    try {
        await change(selectedTaskId, page);
        toast(done, 'success');
    } catch (err) {
        toast(err.message, 'error');
    }
    await refresh();
}

const onAccept = () => edit((taskId, page) => api.acceptUrl(taskId, page.url), 'Marked as reviewed');
const onFlag = () => edit((taskId, page) => api.flagUrl(taskId, page.url), 'Flagged; its stored content is kept');
const onReset = () => confirmed('It stays listed as not captured, and evaluation captures it live until you capture it.')
    && edit((taskId, page) => api.resetUrl(taskId, page.url), 'Reset: the page is not captured');
const onDelete = () => confirmed('It is no longer listed. This cannot be undone.')
    && edit((taskId, page) => api.deleteUrl(taskId, page.url), 'Deleted');

/** Ask before something recorded about the selected page is deleted. */
function confirmed(consequence) {
    const s = getState();
    const page = s.urls.find((u) => u.url === s.selectedUrl);
    if (!page || page.content_type === 'pending') return true;
    const record = isStored(page) ? 'stored content' : 'record of the failed capture';
    return confirm(`Delete the ${record} of ${page.url}?\n\n${consequence}`);
}

function onRename() {
    const url = getState().selectedUrl;
    const newUrl = url && prompt('New URL of this page:', url)?.trim();
    if (!newUrl || newUrl === url) return;
    edit(async (taskId, page) => {
        const renamed = await api.renameUrl(taskId, page.url, newUrl);
        setState({ selectedUrl: renamed.url });
    }, 'URL changed');
}

async function onAdd() {
    const taskId = getState().selectedTaskId;
    const url = taskId && prompt('URL of the page to add:')?.trim();
    if (!url) return;
    try {
        const added = await api.addUrl(taskId, url);
        await refresh();
        await selectUrl(added.url);
        toast('Added as not captured', 'success');
    } catch (err) {
        toast(err.message, 'error');
    }
}

function onUpload(file) {
    const kind = /\.pdf$/i.test(file.name) ? 'pdf' : /\.(mhtml|mht)$/i.test(file.name) ? 'mhtml' : null;
    if (!getState().selectedUrl) toast('Select a URL first', 'error');
    else if (!kind) toast('Only .pdf, .mhtml, and .mht files can be stored', 'error');
    else edit((taskId, page) => api.uploadFile(taskId, page.url, kind, file), `Stored ${file.name}`);
}

/** Open the selected page in a new tab, to be captured there with the extension. */
async function onRecapture() {
    const { selectedTaskId, selectedUrl } = getState();
    if (!selectedUrl) return;
    if (!/^https?:\/\//i.test(selectedUrl)) {  // URLs come from the answers: a javascript: one would run in this page
        toast(`Not an http(s) URL: ${selectedUrl}`, 'error');
        return;
    }
    await api.setCaptureTarget(selectedTaskId, selectedUrl).catch(() => {});
    window.open(selectedUrl, '_blank', 'noopener');  // without window.opener, the page cannot navigate this tab
    toast('Once the page shows its content, capture it with the extension (Alt+Shift+C).');
}

// ---------------------------------------------------------------- batch capture

function showBatch({ active, total = 0, completed = 0 }) {
    setState({ batchActive: active, batchTotal: total, batchCompleted: completed });
}

async function onStartBatch() {
    try {
        const { total } = await api.startBatch();
        if (total) toast(`${total} pages are queued. Click the extension's icon to capture them.`, 'success');
        else toast('No page needs a capture.');
    } catch (err) {
        toast(err.message, 'error');
    }
}

/** End the batch; the extension notices when it next asks for the batch's status. */
async function onStopBatch() {
    if (!confirm('Stop the batch? The pages it has not captured yet stay red.')) return;
    try {
        await api.stopBatch();
    } catch (err) {
        toast(err.message, 'error');
    }
}

function onServerEvent({ type, ...data }) {
    if (type === 'capture_complete') {
        if (data.warning) toast(`Stored ${data.url}, but ${data.warning}.`, 'warning');
        else if (!getState().batchActive) toast(`Captured ${data.url}`, 'success');
        refresh();
    }
    if (type === 'batch_started' || type === 'batch_progress') showBatch({ active: true, ...data });
    if (type === 'batch_complete' || type === 'batch_stopped') {
        showBatch({ active: false });
        toast(type === 'batch_stopped' ? 'The batch was stopped.'
            : `The batch is complete (${data.total} pages). Review the blue pages.`, 'success');
    }
    if (type === 'batch_captcha') {
        toast(`The batch waits for you to solve a CAPTCHA (${data.captcha_type}) in its tab.`, 'warning');
    }
}

// ---------------------------------------------------------------- toolbar

function initToolbar() {
    const buttons = {
        '#btn-open': onOpenFolder, '#btn-refresh': () => load(getState().agentPath),
        '#btn-prev-issue': () => visitIssue(-1), '#btn-next-issue': () => visitIssue(1),
        '#btn-batch': onStartBatch, '#btn-batch-stop': onStopBatch,
        '#btn-mark-reviewed': onAccept, '#btn-flag-issue': onFlag, '#btn-reset-url': onReset,
        '#btn-edit-url': onRename, '#btn-delete-url': onDelete, '#btn-add-url': onAdd,
        '#btn-recapture': onRecapture, '#btn-upload': () => $('#file-picker').click(),
    };
    for (const [selector, onClick] of Object.entries(buttons)) $(selector).addEventListener('click', onClick);
    $('#file-picker').addEventListener('change', (e) => {
        if (e.target.files[0]) onUpload(e.target.files[0]);
        e.target.value = '';  // so that picking the same file again is a change
    });

    subscribe((s) => {
        const enable = (selectors, enabled) => {
            for (const element of document.querySelectorAll(selectors)) element.disabled = !enabled;
        };
        enable('#btn-refresh', s.loaded);
        enable('#btn-prev-issue, #btn-next-issue', s.issues.length > 0);
        enable('#btn-batch', !s.batchActive && s.issues.some((i) => i.severity === 'definite'));
        enable('#btn-add-url', s.selectedTaskId);
        enable('#btn-mark-reviewed, #btn-flag-issue, #btn-reset-url, #btn-edit-url, #btn-delete-url, #btn-upload, '
               + '#btn-recapture', s.selectedUrl);
        $('#btn-batch-stop').style.display = s.batchActive ? '' : 'none';
        $('#batch-status').textContent = s.batchActive ? `Batch: ${s.batchCompleted}/${s.batchTotal}` : '';
        const settled = s.tasks.reduce((sum, t) => sum + t.issue_reviewed_count, 0);
        $('#review-progress').textContent = s.issues.length ? `${settled}/${s.issues.length} issues reviewed` : '';
        $('#issue-counter').textContent = !s.issues.length ? ''
            : s.issueCursor < 0 ? `${s.issues.length} issues` : `Issue ${s.issueCursor + 1}/${s.issues.length}`;
        showFolder(s);
    }, ['loaded', 'agentName', 'agentPath', 'tasks', 'issues', 'issueCursor', 'selectedTaskId', 'selectedUrl',
        'batchActive', 'batchCompleted', 'batchTotal']);
}

// ---------------------------------------------------------------- moving between pages

/** Select the next or previous issue, in whichever task it is. */
async function visitIssue(direction) {
    const { issues, issueCursor } = getState();
    if (!issues.length) return;
    const start = issueCursor < 0 && direction < 0 ? 0 : issueCursor;
    const cursor = (start + direction + issues.length) % issues.length;
    const { task_id: taskId, url } = issues[cursor];
    setState({ issueCursor: cursor });
    if (taskId !== getState().selectedTaskId) await selectTask(taskId);
    await selectUrl(url);
}

/** Select the next or previous page of the list, or of the adjacent task at its end. */
async function visitPage(direction) {
    const s = getState();
    if (!s.selectedTaskId) return;
    const shown = filterUrls(s);
    const current = shown.findIndex((u) => u.url === s.selectedUrl);
    const next = current < 0 ? (direction > 0 ? 0 : shown.length - 1) : current + direction;
    if (shown[next]) {
        await selectUrl(shown[next].url);
        return;
    }
    const task = s.tasks.findIndex((t) => t.task_id === s.selectedTaskId) + direction;
    await selectTask(s.tasks[(task + s.tasks.length) % s.tasks.length].task_id);
    const pages = filterUrls(getState());
    if (pages.length) await selectUrl(pages.at(direction > 0 ? 0 : -1).url);
}

// ---------------------------------------------------------------- keyboard and file drops

const togglePreview = () => setState({ previewMode: getState().previewMode === 'text' ? 'screenshot' : 'text' });

const SHORTCUTS = {
    r: onAccept, f: onFlag, d: onDelete, Backspace: onDelete, x: onReset, e: onRename, a: onAdd,
    o: onRecapture, u: onRecapture,
    n: () => visitIssue(1), N: () => visitIssue(-1),
    j: () => visitPage(1), ArrowDown: () => visitPage(1), k: () => visitPage(-1), ArrowUp: () => visitPage(-1),
    1: () => setState({ previewMode: 'screenshot' }), 2: () => setState({ previewMode: 'text' }),
    3: () => setState({ previewMode: 'answer' }), ' ': togglePreview,
    '?': () => showHelp(true), Escape: () => showHelp(false),
};
const CTRL_SHORTCUTS = { Enter: onAccept, u: onRecapture, o: onOpenFolder };  // these also work in a text field

function initKeyboardShortcuts() {
    document.addEventListener('keydown', (e) => {
        const ctrl = e.ctrlKey || e.metaKey;
        if (!ctrl && ['INPUT', 'SELECT', 'TEXTAREA'].includes(e.target.tagName) && e.key !== 'Escape') return;
        const action = (ctrl ? CTRL_SHORTCUTS : SHORTCUTS)[e.key];
        const helpShown = $('#shortcuts-modal').style.display !== 'none';
        if (!action || e.altKey || (helpShown && e.key !== 'Escape')) return;
        e.preventDefault();
        action();
    });
    $('#btn-shortcuts-help').addEventListener('click', () => showHelp(true));
    $('#shortcuts-close').addEventListener('click', () => showHelp(false));
    $('#shortcuts-modal').addEventListener('click', (e) => { if (e.target.id === 'shortcuts-modal') showHelp(false); });
}

function showHelp(shown) {
    $('#shortcuts-modal').style.display = shown ? '' : 'none';
}

function initFileDrop() {
    const panel = $('#preview-panel');
    panel.addEventListener('dragover', (e) => {
        e.preventDefault();
        panel.classList.add('drop-target');
    });
    panel.addEventListener('dragleave', (e) => {
        if (!panel.contains(e.relatedTarget)) panel.classList.remove('drop-target');
    });
    panel.addEventListener('drop', (e) => {
        e.preventDefault();
        panel.classList.remove('drop-target');
        if (e.dataTransfer.files[0]) onUpload(e.dataTransfer.files[0]);
    });
}
