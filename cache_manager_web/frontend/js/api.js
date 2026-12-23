/**
 * Client of the Cache Manager's HTTP API.  A request that the server refuses throws an Error with its reason.
 */

const enc = encodeURIComponent;

async function request(method, path, body) {
    const isForm = body instanceof FormData;
    const response = await fetch(path, {
        method,
        body: body === undefined || isForm ? body : JSON.stringify(body),
        headers: body === undefined || isForm ? {} : { 'Content-Type': 'application/json' },
    });
    if (!response.ok) {
        const { detail } = await response.json().catch(() => ({}));
        throw new Error(detail || `HTTP ${response.status}`);
    }
    return response;
}

const json = async (...args) => (await request(...args)).json();

export const getStatus = () => json('GET', '/api/status');
export const loadCache = (path) => json('POST', '/api/load', { path });
export const getTasks = () => json('GET', '/api/tasks');
export const getUrls = (taskId) => json('GET', `/api/tasks/${enc(taskId)}/urls`);
export const getAnswers = (taskId) => json('GET', `/api/answers/${enc(taskId)}`);

/** The address of a page's `part`: "text", "screenshot", or "pdf". */
export const contentUrl = (taskId, part, page) =>
    `/api/content/${enc(taskId)}/${part}?url=${enc(page.url)}&version=${enc(page.version)}`;
export const getText = async (taskId, page) => (await request('GET', contentUrl(taskId, 'text', page))).text();

export const acceptUrl = (taskId, url) => json('POST', `/api/review/${enc(taskId)}`, { url });
export const flagUrl = (taskId, url) => json('POST', `/api/flag/${enc(taskId)}`, { url });
export const resetUrl = (taskId, url) => json('POST', `/api/reset/${enc(taskId)}`, { url });
export const addUrl = (taskId, url) => json('POST', `/api/urls/${enc(taskId)}`, { url });
export const renameUrl = (taskId, oldUrl, newUrl) =>
    json('POST', `/api/urls/${enc(taskId)}/rename`, { old_url: oldUrl, new_url: newUrl });
export const deleteUrl = (taskId, url) => json('DELETE', `/api/urls/${enc(taskId)}?url=${enc(url)}`);

/** Store a file for a page; `kind` is "pdf" or "mhtml". */
export function uploadFile(taskId, url, kind, file) {
    const form = new FormData();
    form.append('file', file);
    return json('POST', `/api/upload-${kind}/${enc(taskId)}?url=${enc(url)}`, form);
}

export const setCaptureTarget = (taskId, url) => json('POST', '/api/capture/target', { task_id: taskId, url });
export const startBatch = () => json('POST', '/api/capture/batch/start');
export const getBatchStatus = () => json('GET', '/api/capture/batch/status');
export const stopBatch = () => json('POST', '/api/capture/batch/stop');

/** Call `onEvent` with every event the server sends; the browser reconnects by itself. */
export function subscribeEvents(onEvent) {
    new EventSource('/api/events').onmessage = (e) => onEvent(JSON.parse(e.data));
}
