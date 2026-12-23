/**
 * Task panel: the tasks with their counts, a search field, and a filter.
 */
import { getState, setState, subscribe } from '../store.js';
import { selectTask, $, esc } from '../actions.js';

export function initTaskPanel() {
    $('#task-search').addEventListener('input', (e) => setState({ taskSearch: e.target.value }));
    $('#task-issues-only').addEventListener('change', (e) => setState({ taskIssuesOnly: e.target.checked }));
    $('#task-list').addEventListener('click', (e) => {
        const item = e.target.closest('.task-item');
        if (item) selectTask(item.dataset.taskId);
    });
    subscribe(render, ['tasks', 'selectedTaskId', 'taskSearch', 'taskIssuesOnly']);
}

function render(s) {
    const query = s.taskSearch.toLowerCase();
    const shown = s.tasks.filter((t) => t.task_id.toLowerCase().includes(query)
        && (!s.taskIssuesOnly || t.issue_count > 0));
    $('#task-list').innerHTML = shown.map((t) => taskItem(t, t.task_id === s.selectedTaskId)).join('');
    $('#task-list .selected')?.scrollIntoView({ block: 'nearest' });

    const total = (count) => s.tasks.reduce((sum, t) => sum + t[count], 0);
    $('#task-stats').textContent = s.tasks.length
        ? `${s.tasks.length} tasks · ${total('total_urls')} URLs · ${total('issue_count')} issues`
        : 'No tasks loaded';
}

function taskItem(task, isSelected) {
    const { issue_count: issues, issue_reviewed_count: settled } = task;
    const allSettled = settled === issues;
    let detail = `${task.total_urls} URLs`;
    if (issues > 0) {
        const count = allSettled ? `${issues} issues (all reviewed)`
            : settled > 0 ? `${settled}/${issues} issues reviewed` : `${issues} issues`;
        detail += ` &middot; <span class="task-issue-count${allSettled ? ' settled' : ''}">${count}</span>`;
    }
    return `<div class="task-item${isSelected ? ' selected' : ''}" data-task-id="${esc(task.task_id)}">
        <span class="task-dot ${allSettled ? 'clean' : task.issue_severity}"></span>
        <div class="task-info">
            <div class="task-name">${esc(task.task_id)}</div>
            <div class="task-detail">${detail}</div>
        </div>
    </div>`;
}
