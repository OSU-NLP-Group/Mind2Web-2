/**
 * Minimal reactive state store for the Cache Manager UI.
 *
 * Supports selective subscriptions: subscribers can specify which state keys
 * they care about, and will only be notified when those keys change.
 */

const state = {
    // The loaded folder
    loaded: false,
    agentName: '',
    agentPath: '',
    tasks: [],                  // rows of /api/tasks
    issues: [],                 // [{task_id, url, severity}], the pages with an issue in every task
    issueCursor: -1,            // the issue last visited with n / N

    // The selected task and page
    selectedTaskId: null,
    urls: [],                   // rows of /api/tasks/{id}/urls
    answers: [],                // [{name, content}]
    selectedUrl: null,
    currentText: null,          // what the Text view shows; null while it loads
    previewMode: 'screenshot',  // 'screenshot' | 'text' | 'answer'

    // Filters
    taskSearch: '',
    taskIssuesOnly: false,
    urlSearch: '',
    urlContentFilter: 'all',    // 'all' | 'web' | 'pdf'
    urlIssuesFilter: false,
    urlTodoFilter: false,

    // Batch capture
    batchActive: false,
    batchTotal: 0,
    batchCompleted: 0,

    // Zoom
    fitToWidth: true,
    zoomLevel: 1.0,
};

// Listeners: {fn, keys: Set | null}
// If keys is null, the listener fires on any change (global listener).
const listeners = [];

export function getState() {
    return state;
}

export function setState(partial) {
    const changedKeys = new Set();
    for (const key of Object.keys(partial)) {
        if (state[key] !== partial[key]) {
            changedKeys.add(key);
        }
    }
    Object.assign(state, partial);
    if (changedKeys.size > 0) {
        notify(changedKeys);
    }
}

/**
 * Subscribe to state changes.
 * @param {function} fn - callback(state)
 * @param {string[]} [keys] - optional list of state keys to watch.
 *   If omitted, the listener fires on any state change.
 * @returns {function} unsubscribe function
 */
export function subscribe(fn, keys = null) {
    const entry = { fn, keys: keys ? new Set(keys) : null };
    listeners.push(entry);
    return () => {
        const idx = listeners.indexOf(entry);
        if (idx >= 0) listeners.splice(idx, 1);
    };
}

function notify(changedKeys) {
    for (const { fn, keys } of listeners) {
        try {
            if (!keys || setsOverlap(keys, changedKeys)) {
                fn(state);
            }
        } catch (e) {
            console.error('Store listener error:', e);
        }
    }
}

function setsOverlap(a, b) {
    for (const k of b) {
        if (a.has(k)) return true;
    }
    return false;
}
