/**
 * What the components and main.js share: selecting tasks and pages, loading what they show, and messages.
 *
 * The server holds everything that an edit or a capture changes, so refresh()
 * loads it again after each of them.
 */
import { getState, setState } from './store.js';
import * as api from './api.js';

/** Whether a person has dealt with a page: accepted it, or captured or uploaded it. */
export const isSettled = (page) => page.reviewed === 'ok' || page.reviewed === 'fixed';
export const isStored = (page) => page.content_type === 'web' || page.content_type === 'pdf';

/** `load`, except that a call resolves to undefined if a later call has resolved before it. */
function inOrder(load) {
    let called = 0, resolved = 0;
    return async (...args) => {
        const number = ++called;
        const result = await load(...args);
        if (number < resolved) return undefined;
        resolved = number;
        return result;
    };
}

const loadTasks = inOrder(api.getTasks);
const loadUrls = inOrder(api.getUrls);

/** Show the state on the server: every task's counts, the issues, and the pages of the selected task. */
export async function refresh() {
    const taskId = getState().selectedTaskId;
    try {
        const [overview, list] = await Promise.all([loadTasks(), taskId ? loadUrls(taskId) : undefined]);
        if (overview) showOverview(overview);
        if (list && getState().selectedTaskId === taskId) setState({ urls: list.urls });
        await showSelectedPage();
    } catch (err) {
        toast(`Cannot refresh: ${err.message}`, 'error');
    }
}

export function showOverview({ tasks, issues }) {
    setState({ tasks, issues, issueCursor: Math.min(getState().issueCursor, issues.length - 1) });
}

export async function selectTask(taskId) {
    setState({ selectedTaskId: taskId, selectedUrl: null, urls: [], currentText: null, answers: [] });
    api.getAnswers(taskId).then(({ files }) => {
        if (getState().selectedTaskId === taskId) setState({ answers: files });
    }).catch((err) => toast(`Cannot load the answers: ${err.message}`, 'error'));
    await refresh();
}

export async function selectUrl(url) {
    const { selectedTaskId, previewMode } = getState();
    setState({ selectedUrl: url, currentText: null, previewMode: previewMode === 'answer' ? 'screenshot' : previewMode });
    api.setCaptureTarget(selectedTaskId, url).catch(() => {});  // for the extension
    await showSelectedPage();
}

let shownText = '';  // identifies the capture that currentText is for

/**
 * Load the selected page's text, and accept the page unless it has a definite issue or a batch captured it.
 *
 * Seeing a page is enough to accept it: the reviewer flags it if something is
 * wrong.  If another page is selected before the text arrives, this one is neither
 * shown nor accepted.
 */
async function showSelectedPage() {
    const { selectedTaskId: taskId, selectedUrl, urls, currentText } = getState();
    const page = urls.find((u) => u.url === selectedUrl);
    if (!page) return;
    const capture = JSON.stringify([taskId, page.url, page.version]);
    if (currentText === null || capture !== shownText) {
        const text = page.content_type === 'web'
            ? await api.getText(taskId, page).catch((err) => `The text cannot be shown: ${err.message}`)
            : noTextNotice(page);
        if (getState().selectedTaskId !== taskId || getState().selectedUrl !== page.url) return;
        shownText = capture;
        setState({ currentText: text });
    }
    if (isStored(page) && page.severity !== 'definite' && !page.reviewed) {
        try {
            await api.acceptUrl(taskId, page.url);
        } catch (err) {
            toast(`Cannot mark the page as reviewed: ${err.message}`, 'error');
            return;
        }
        await refresh();
    }
}

function noTextNotice(page) {
    if (page.content_type === 'pdf') return 'A PDF: see the Screenshot view.';
    const lines = [captureNotice(page)];
    if (page.failure?.blocked) lines.push('The site refused the automated browser; it may load in your own.');
    if (page.failure) lines.push('Evaluation treats the page as unavailable.');
    else lines.push('Evaluation captures the page itself if it needs it.');
    lines.push('', 'Open the page and capture it with the extension, or upload it as a PDF or MHTML file.');
    return lines.join('\n');
}

/** Why nothing is stored for a page. */
export function captureNotice({ failure }) {
    if (!failure) return 'Not captured yet.';
    return `Capturing this page failed${failure.attempts > 1 ? ` ${failure.attempts} times` : ''}: ${failure.reason}.`;
}

/** The selected task's pages that pass the filters. */
export function filterUrls(s) {
    const query = s.urlSearch.toLowerCase();
    return s.urls.filter((u) => u.url.toLowerCase().includes(query)
        && (s.urlContentFilter === 'all' || u.content_type === s.urlContentFilter)
        && (!s.urlIssuesFilter || u.issues.length > 0)
        && (!s.urlTodoFilter || !isSettled(u)));
}

let toastTimer;

/** Show a message for a few seconds; `type` is '', 'success', 'warning', or 'error'. */
export function toast(message, type = '') {
    const el = $('#toast');
    el.textContent = message;
    el.className = `toast visible ${type}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = 'toast'; }, type === 'warning' || type === 'error' ? 8000 : 3000);
}

export const $ = (selector) => document.querySelector(selector);

/** `text` for use in HTML, also in a quoted attribute. */
export function esc(text) {
    return String(text ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
}
