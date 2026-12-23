/**
 * Popup script for Cache Manager Capture extension.
 *
 * Handles single capture, batch start/stop, live batch status display, and
 * the backend URL setting (getBackend and setBackend come from settings.js).
 */

const statusEl = document.getElementById('status');
const backendInput = document.getElementById('backend-input');
const backendSaveBtn = document.getElementById('backend-save');
const backendError = document.getElementById('backend-error');
const batchSection = document.getElementById('batch-section');
const batchRunningSection = document.getElementById('batch-running-section');
const singleSection = document.getElementById('single-section');
const targetSection = document.getElementById('target-section');
const captureBtn = document.getElementById('capture-btn');
const batchStartBtn = document.getElementById('batch-start-btn');
const batchStartPauseBtn = document.getElementById('batch-start-pause-btn');
const batchStopBtn = document.getElementById('batch-stop-btn');
const batchStopBtn2 = document.getElementById('batch-stop-btn-2');
const batchInfoEl = document.getElementById('batch-info');

let currentTarget = null;
let pollTimer = null;

const STATUS_LABELS = {
    loading: 'Loading',
    capturing: 'Capturing',
    retrying: 'Retrying',
    captcha: 'CAPTCHA',
    timeout: 'Timeout',
    advancing: 'Next...',
    done: 'Done',
};

function showSection(name) {
    batchSection.classList.remove('active');
    batchRunningSection.classList.remove('active');
    singleSection.classList.remove('active');
    document.getElementById(`${name}-section`).classList.add('active');
}

function updateBatchRunningUI(state) {
    const done = state.done || 0;  // the server's count: captured, skipped, or left out
    const total = state.total || 0;
    const completed = state.completed || 0;
    const skipped = state.skipped || 0;
    const status = state.status || 'loading';
    const currentUrl = state.currentUrl || '';
    const log = state.log || [];

    // Progress count: queued pages that are done, and what this run did
    document.getElementById('br-completed').textContent = done;
    document.getElementById('br-total').textContent = total;
    document.getElementById('br-skipped').textContent =
        completed || skipped ? `(this run: ${completed} captured, ${skipped} skipped)` : '';

    // Status badge
    const badgeEl = document.getElementById('br-status');
    badgeEl.textContent = STATUS_LABELS[status] || status;
    badgeEl.className = 'batch-status-badge ' + status;

    // Mode indicator
    const modeEl = document.getElementById('br-mode');
    if (modeEl) {
        modeEl.textContent = state.pauseOnCaptcha ? 'Mode: pause on CAPTCHA' : 'Mode: auto (skip CAPTCHA)';
    }

    // Progress bar
    const pct = total > 0 ? Math.round((done / total) * 100) : 0;
    document.getElementById('br-progress-fill').style.width = pct + '%';

    // Current URL
    document.getElementById('br-url-text').textContent = currentUrl || '—';

    // Log entries
    const logEl = document.getElementById('br-log');
    const html = log.map(e =>
        `<div class="log-entry ${e.type || ''}">` +
        `<span class="log-time">${escHtml(e.time)}</span>` +
        `<span class="log-msg">${escHtml(e.msg)}</span>` +
        `</div>`
    ).join('');
    logEl.innerHTML = html;
    // Auto-scroll to bottom
    logEl.scrollTop = logEl.scrollHeight;
}

function startPolling() {
    if (pollTimer) return;
    pollTimer = setInterval(async () => {
        try {
            const state = await chrome.runtime.sendMessage({ action: 'get-batch-status' });
            if (!state?.batchMode) {
                // Batch ended
                stopPolling();
                updateBatchRunningUI(state);
                return;
            }
            updateBatchRunningUI(state);
        } catch {
            // Extension might have been reloaded
            stopPolling();
        }
    }, 1000);
}

function stopPolling() {
    if (pollTimer) {
        clearInterval(pollTimer);
        pollTimer = null;
    }
}

async function init() {
    const backend = await getBackend();
    backendInput.value = backend;
    try {
        // Check backend connection
        const res = await fetch(`${backend}/api/status`);
        const data = await res.json();

        if (data.loaded) {
            statusEl.className = 'status connected';
            statusEl.textContent = `Connected — ${data.agent_name}`;
        } else {
            statusEl.className = 'status connected';
            statusEl.textContent = 'Connected (no cache loaded)';
        }

        // Check if batch mode is running in the background service worker
        const bgStatus = await chrome.runtime.sendMessage({ action: 'get-batch-status' });
        if (bgStatus?.batchMode) {
            showSection('batch-running');
            updateBatchRunningUI(bgStatus);
            startPolling();
            return;
        }

        // Check if batch is queued on the backend
        const batchRes = await fetch(`${backend}/api/capture/batch/status`);
        const batch = await batchRes.json();

        if (batch.active) {
            batchInfoEl.innerHTML = `
                <div>Batch capture queued:</div>
                <div><span class="batch-count">${batch.remaining}</span> URLs to recapture</div>
                ${batch.completed > 0 ? `<div>${batch.completed}/${batch.total} completed</div>` : ''}
            `;
            showSection('batch');
            return;
        }

        // Normal single-capture mode
        showSection('single');

        // Load capture target
        const targetRes = await fetch(`${backend}/api/capture/target`);
        const target = await targetRes.json();

        if (target.active) {
            currentTarget = target;
            targetSection.innerHTML = `
                <div class="target-info">
                    <div class="label">Capture target:</div>
                    <div class="value task-id">${escHtml(target.task_id)}</div>
                    <div class="value">${escHtml(target.url)}</div>
                </div>
            `;
            captureBtn.disabled = false;
        } else {
            targetSection.innerHTML = `
                <div class="no-target">
                    No capture target set.<br>
                    Select a page in the Cache Manager and click "Recapture Live" first.
                </div>
            `;
            captureBtn.disabled = true;
        }
    } catch (err) {
        statusEl.className = 'status disconnected';
        statusEl.textContent = `Cannot connect to ${backend} (is the Cache Manager running? The URL can be changed under Settings.)`;
        captureBtn.disabled = true;
    }
}

// Backend URL setting
async function onSaveBackend() {
    backendError.textContent = '';
    try {
        await setBackend(backendInput.value);
    } catch (err) {
        backendError.textContent = err.message;
        return;
    }
    statusEl.className = 'status disconnected';
    statusEl.textContent = 'Checking connection...';
    await init();
}
backendSaveBtn.addEventListener('click', onSaveBackend);
backendInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') onSaveBackend(); });

// Single capture.  A tab of another site than the capture target is refused
// first; the refusal is shown, and the button then captures anyway.
let allowOtherSite = false;
captureBtn.addEventListener('click', async () => {
    if (!currentTarget) return;
    captureBtn.disabled = true;
    captureBtn.textContent = 'Capturing...';

    try {
        const result = await chrome.runtime.sendMessage({ action: 'capture', allowOtherSite });
        allowOtherSite = false;
        if (result?.success && result.warning) {
            captureBtn.textContent = 'Captured, but not marked fixed';
            captureBtn.className = 'capture-btn error';
            targetSection.insertAdjacentHTML('beforeend', `<div class="no-target">${escHtml(result.warning)}</div>`);
            setTimeout(() => {  // the warning stays; the page can be captured again
                captureBtn.textContent = 'Capture Again';
                captureBtn.className = 'capture-btn';
                captureBtn.disabled = false;
            }, 3000);
        } else if (result?.success) {
            captureBtn.textContent = 'Captured!';
            captureBtn.className = 'capture-btn success';
            setTimeout(() => window.close(), 500);
        } else if (result?.otherSite) {
            targetSection.insertAdjacentHTML('beforeend', `<div class="no-target">${escHtml(result.error)}</div>`);
            allowOtherSite = true;
            captureBtn.textContent = 'Capture anyway';
            captureBtn.className = 'capture-btn error';
            captureBtn.disabled = false;
        } else {
            throw new Error(result?.error || 'Capture failed');
        }
    } catch (err) {
        captureBtn.textContent = 'Failed: ' + err.message;
        captureBtn.className = 'capture-btn error';
        setTimeout(() => {
            captureBtn.textContent = 'Capture This Page';
            captureBtn.className = 'capture-btn';
            captureBtn.disabled = false;
        }, 3000);
    }
});

// Start batch (shared logic)
async function onStartBatch(pauseOnCaptcha, btn) {
    btn.disabled = true;
    btn.textContent = 'Starting...';

    try {
        const result = await chrome.runtime.sendMessage({
            action: 'start-batch',
            pauseOnCaptcha,
        });
        if (result?.success) {
            showSection('batch-running');
            const state = await chrome.runtime.sendMessage({ action: 'get-batch-status' });
            updateBatchRunningUI(state);
            startPolling();
        } else {
            throw new Error(result?.error || 'Failed to start batch');
        }
    } catch (err) {
        btn.textContent = 'Failed: ' + err.message;
        btn.className += ' error';
        setTimeout(() => {
            btn.textContent = pauseOnCaptcha ? 'Start Batch (pause on CAPTCHA)' : 'Start Batch (auto)';
            btn.className = pauseOnCaptcha ? 'capture-btn batch-pause' : 'capture-btn batch';
            btn.disabled = false;
        }, 3000);
    }
}

batchStartBtn.addEventListener('click', () => onStartBatch(false, batchStartBtn));
batchStartPauseBtn.addEventListener('click', () => onStartBatch(true, batchStartPauseBtn));

// Stop batch (both buttons)
async function onStopBatch() {
    stopPolling();
    await chrome.runtime.sendMessage({ action: 'stop-batch' });
    window.close();
}
batchStopBtn.addEventListener('click', onStopBatch);
batchStopBtn2.addEventListener('click', onStopBatch);

function escHtml(str) {
    const div = document.createElement('div');
    div.textContent = str || '';
    return div.innerHTML;
}

init();
