# Cache Manager

A web page and a Chrome extension for reviewing the cached pages of an agent and capturing the broken ones again. `README.md` describes what a user sees.

```
run.py                 # command line, server
backend/
├── app.py             # create_app(), LocalRequestGuard
├── session.py         # Folder (the caches of an agent), Session (target, batch, events)
├── issues.py          # what is wrong with a page, judged by its text
└── routes.py          # the HTTP API
frontend/js/
├── main.js            # toolbar, shortcuts, file drops, server events
├── actions.js         # what main.js and the components share
├── api.js, store.js   # requests; state with subscriptions by key
└── components/        # the three panels
extension/
├── background.js      # captures, the batch, CAPTCHA detection
├── popup.html, popup.js
└── settings.js        # the server's address
```

## Rules

- **All lasting state is in the tasks' caches** (`CacheFileSys`), including a person's decisions (`Entry.review`: `ok`, `fixed`, `recaptured`, `flagged`; constants in `session.py`). `Session` holds only the capture target, the batch, and the open event streams. So a restart loses nothing, and what an evaluation or a crawl stores meanwhile is shown.
- **Pages are named by any spelling of their URL.** The routes find the entry, and go on with `entry.url`, the URL that the task lists. Do not compare URLs as strings elsewhere.
- **The page keeps no copy of what the server derives.** After every edit or capture, `refresh()` loads the overview and the selected task again. Texts are scanned once per content file (`Folder._issues_in_text`), so that is fast.
- **A capture is stored for the page it was made for, or not at all.** By hand, that is the page selected in the Cache Manager (`/api/capture/target`), and the extension refuses a tab of another site. In a batch, it is the page that the batch waits for; the server refuses anything else with 409, for example when a person has captured the page meanwhile.
- **Only `Folder.needs_capture()` decides what a batch captures**, both when the batch starts and when it gets to a page.
- **A capture that cannot be right stays a definite issue**: one without text, or with a screenshot of only the visible part. The response and the `capture_complete` event then have a `warning`.
- **Other web pages must not reach the API.** Captured pages run in the same browser. `LocalRequestGuard` checks `Host` and `Origin`; do not add CORS headers. Answers are written by the agents under review: they are sanitized with DOMPurify, and other text is escaped with `esc()`. Never open a URL that is not http(s).
- **The extension captures as the crawler does** (`captureFullPage()`, compare `page_info_retrieval.py`): the same width, scrolling, and screenshot of the whole page. The functions that it runs in the page, `SCROLL_TO` and `PAGE_HTML`, are the crawler's; a test compares them. It sends the HTML, which the server converts with the crawler's `html_to_markdown()`.

## Development

There is no build step. After a change to `extension/`, reload it in `chrome://extensions` and raise the version in `manifest.json`. `tests/test_cache_manager.py` tests the API; use `TestClient(create_app(folder), base_url="http://127.0.0.1:8000")`, since the guard refuses the client's default host. FastAPI serves a list of the routes at `/docs`.
