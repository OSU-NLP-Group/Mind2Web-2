/**
 * Preview panel: the selected page's screenshot (or PDF) and text, and the task's answers.
 */
import { getState, setState, subscribe } from '../store.js';
import * as api from '../api.js';
import { captureNotice, isStored, $, esc } from '../actions.js';

// DOMPurify settings for rendered answers, on top of its defaults (which drop scripts and event handlers)
const ANSWER_SANITIZER = {
    FORBID_TAGS: ['style', 'form', 'input', 'button', 'select', 'option', 'optgroup', 'textarea'],
    FORBID_ATTR: ['style'],
};

export function initPreview() {
    for (const button of document.querySelectorAll('.mode-btn')) {
        button.addEventListener('click', () => setState({ previewMode: button.dataset.mode }));
    }
    $('#btn-fit-width').addEventListener('click', () => setState({ fitToWidth: !getState().fitToWidth, zoomLevel: 1.0 }));
    $('#btn-zoom-in').addEventListener('click', () => zoom(1.15));
    $('#btn-zoom-out').addEventListener('click', () => zoom(1 / 1.15));
    $('#view-screenshot').addEventListener('wheel', (e) => {
        if (!e.ctrlKey && !e.metaKey) return;
        e.preventDefault();
        zoom(e.deltaY < 0 ? 1.1 : 1 / 1.1);
    }, { passive: false });
    $('#answer-file-select').addEventListener('change', () => renderAnswer(getState()));

    subscribe(render, ['previewMode', 'selectedUrl', 'selectedTaskId', 'urls', 'currentText', 'answers', 'fitToWidth',
                       'zoomLevel']);
}

function zoom(factor) {
    setState({ fitToWidth: false, zoomLevel: Math.min(5, Math.max(0.1, getState().zoomLevel * factor)) });
}

function render(s) {
    for (const button of document.querySelectorAll('.mode-btn')) {
        button.classList.toggle('active', button.dataset.mode === s.previewMode);
    }
    for (const mode of ['screenshot', 'text', 'answer']) {
        $(`#view-${mode}`).classList.toggle('active', mode === s.previewMode);
    }
    $('#screenshot-controls').style.display = s.previewMode === 'screenshot' ? '' : 'none';
    $('#answer-controls').style.display = s.previewMode === 'answer' ? '' : 'none';
    $('#btn-fit-width').classList.toggle('active', s.fitToWidth);
    $('#zoom-label').textContent = s.fitToWidth ? 'Fit' : `${Math.round(s.zoomLevel * 100)}%`;

    const page = s.urls.find((u) => u.url === s.selectedUrl);
    $('#preview-url').textContent = $('#preview-url').title = page?.url ?? 'No URL selected';
    if (s.previewMode === 'screenshot') renderScreenshot(s, page);
    if (s.previewMode === 'text') {
        $('#text-content').textContent = page ? s.currentText ?? 'Loading text...' : 'Select a URL to view text content';
    }
    if (s.previewMode === 'answer') renderAnswer(s);
    renderStatus(page);
}

let shownContent = null;  // what the Screenshot view shows, so that a render does not load it again

function renderScreenshot(s, page) {
    const container = $('#screenshot-container');
    const content = !page ? 'Select a URL to preview'
        : isStored(page) ? api.contentUrl(s.selectedTaskId, page.content_type === 'pdf' ? 'pdf' : 'screenshot', page)
        : captureNotice(page);
    if (content !== shownContent) {
        shownContent = content;
        $('#screenshot-info').textContent = '';
        if (page?.content_type === 'web') {
            const image = new Image();
            image.alt = 'Screenshot';
            image.onload = () => {
                if (content !== shownContent) return;  // another page was selected meanwhile
                container.replaceChildren(image);
                $('#screenshot-info').textContent = `${image.naturalWidth} x ${image.naturalHeight}`;
                applyZoom(getState());
            };
            image.onerror = () => {
                if (content !== shownContent) return;
                container.innerHTML = '<div class="placeholder">The screenshot cannot be shown</div>';
            };
            container.innerHTML = '<div class="placeholder">Loading screenshot...</div>';
            image.src = content;
        } else if (page?.content_type === 'pdf') {
            container.innerHTML = `<iframe src="${esc(content)}" class="pdf-embed"></iframe>`;
        } else {
            container.innerHTML = `<div class="placeholder">${esc(content)}</div>`;
        }
    }
    applyZoom(s);
}

function applyZoom(s) {
    const image = $('#screenshot-container img');
    if (!image) return;
    image.style.maxWidth = s.fitToWidth ? '100%' : 'none';
    image.style.width = s.fitToWidth ? '100%' : `${Math.round(image.naturalWidth * s.zoomLevel)}px`;
    image.classList.toggle('original-size', !s.fitToWidth);
}

function renderAnswer(s) {
    const select = $('#answer-file-select');
    const names = s.answers.map((a) => a.name);
    if (names.join('\n') !== [...select.options].map((o) => o.value).join('\n')) {
        select.innerHTML = names.map((name) => `<option value="${esc(name)}">${esc(name)}</option>`).join('');
    }
    const el = $('#answer-content');
    const answer = s.answers.find((a) => a.name === select.value);
    if (!answer) {
        el.textContent = s.selectedTaskId ? 'No answer files found for this task.' : 'Select a task to view answers.';
        return;
    }
    const text = s.selectedUrl
        ? answer.content.replaceAll(s.selectedUrl, () => `**>>> ${s.selectedUrl} <<<**`) : answer.content;
    if (window.marked && window.DOMPurify) {
        // Answers come from the agents under review: keep their Markdown, drop scripts and event handlers,
        // styles that could lay content over the UI, and forms and their controls, which could send
        // requests to this server from its own origin
        el.innerHTML = window.DOMPurify.sanitize(window.marked.parse(text), ANSWER_SANITIZER);
    } else {  // offline: they come from a CDN
        el.innerHTML = `<pre>${esc(text)}</pre>`;
    }
}

function renderStatus(page) {
    const el = $('#preview-status');
    if (!page) {
        el.textContent = 'Ready';
        el.className = 'status-text';
        return;
    }
    const parts = [page.issues.length ? `Issues: ${page.issues.join(', ')}` : 'No issues detected'];
    if (isStored(page) && page.time) parts.push(`captured ${new Date(page.time).toLocaleString()}`);
    if (page.final_url) parts.push(`redirected to ${page.final_url}`);
    el.textContent = el.title = parts.join(' · ');
    el.className = `status-text ${page.issues.length ? 'warning' : 'success'}`;
}
