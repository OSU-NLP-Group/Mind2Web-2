/**
 * URL list: the selected task's pages with their issues and review state, a search field, and filters.
 */
import { getState, setState, subscribe } from '../store.js';
import { selectUrl, filterUrls, isSettled, $, esc } from '../actions.js';

export function initUrlList() {
    $('#url-search').addEventListener('input', (e) => setState({ urlSearch: e.target.value }));
    for (const button of document.querySelectorAll('#url-panel .filter-btn')) {
        button.addEventListener('click', () => onFilter(button.dataset.filter));
    }
    $('#url-list').addEventListener('click', (e) => {
        const item = e.target.closest('.url-item');
        if (item) selectUrl(item.dataset.url);
    });
    subscribe(render, ['urls', 'selectedUrl', 'selectedTaskId', 'urlSearch', 'urlContentFilter', 'urlIssuesFilter',
                       'urlTodoFilter']);
}

function onFilter(filter) {
    const s = getState();
    if (filter === 'issues') setState({ urlIssuesFilter: !s.urlIssuesFilter });
    else if (filter === 'todo') setState({ urlTodoFilter: !s.urlTodoFilter });
    else setState({ urlContentFilter: filter });
}

function render(s) {
    for (const button of document.querySelectorAll('#url-panel .filter-btn')) {
        const filter = button.dataset.filter;
        button.classList.toggle('active', filter === 'issues' ? s.urlIssuesFilter
            : filter === 'todo' ? s.urlTodoFilter : s.urlContentFilter === filter);
    }

    const shown = filterUrls(s);
    const empty = !s.selectedTaskId ? 'Select a task to view URLs'
        : s.urls.length ? 'No URLs match the current filters' : 'No URLs in this task';
    $('#url-list').innerHTML = shown.map((u) => urlItem(u, u.url === s.selectedUrl)).join('')
        || `<div class="empty-state">${empty}</div>`;
    $('#url-list .selected')?.scrollIntoView({ block: 'nearest' });

    const issues = s.urls.filter((u) => u.issues.length > 0);
    const count = (type) => s.urls.filter((u) => u.content_type === type).length;
    $('#url-stats').textContent = s.selectedTaskId
        ? [[s.urls.length, 'URLs'], [count('web'), 'web'], [count('pdf'), 'PDF'], [count('failed'), 'failed'],
           [count('pending'), 'not captured'], [issues.length, 'issues']]
            .filter(([n], i) => n > 0 || i === 0).map(([n, what]) => `${n} ${what}`).join(' · ')
        : 'Select a task';

    const settled = issues.filter(isSettled).length;
    $('#url-progress-bar').style.display = issues.length ? '' : 'none';
    $('#url-progress-bar .progress-fill').style.width = `${issues.length ? 100 * settled / issues.length : 0}%`;
    $('#url-progress-bar .progress-text').textContent = `${settled}/${issues.length} issues reviewed`;
}

function urlItem(page, isSelected) {
    const color = page.reviewed === 'recaptured' ? 'recaptured' : isSettled(page) ? 'reviewed' : page.severity || 'clean';
    return `<div class="url-item${isSelected ? ' selected' : ''}" data-url="${esc(page.url)}" title="${esc(page.url)}">
        <div class="url-border ${color}"></div>
        <div class="url-info">
            <div class="url-top-row">
                <span class="url-domain">${esc(page.domain)}</span>
                <span class="url-badge">${esc(page.content_type)}</span>
                ${isSettled(page) ? '<span class="url-reviewed-check">&#10003;</span>' : ''}
            </div>
            <div class="url-path">${esc(page.path)}</div>
        </div>
    </div>`;
}
