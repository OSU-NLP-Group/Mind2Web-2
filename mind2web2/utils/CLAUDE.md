# utils — Shared Utilities

## Modules

### cache_filesys.py — The Page Cache of a Task
`CacheFileSys(task_dir)`; the module docstring shows the files. `index.json` has one `Entry` per page: `web` or `pdf` (stored), `failed` (with the reason), or `pending` (a person asked for it in the Cache Manager).
- `lookup(url)`: what evaluation uses: the stored page, or else the failure; `None` if the page is still to be captured. A page is also found by the URL that its capture was redirected to. `entry(url)` is the entry of `url` itself, whatever its type.
- `text(entry)`, `screenshot(entry)`, `pdf(entry)`: the content.
- `put_web()`, `put_pdf()`, `record_failure()`, `set_pending()`, `set_review()`, `rename()`, `remove()`: changes. Each is on disk when it returns, and several processes can change one task at once.
- Pages are identified by `url_tools.page_key(url)`, never by comparing URLs.
- `Entry.version` changes when the page's content does. Results record it, and are not reused once it differs.
- A cache written in the earlier format (`index.json` with a content type per URL) is read as it is, and converted by the first change.

### page_info_retrieval.py — Browser Capture
**`BatchBrowserManager`**: one shared Chromium browser (patchright) for concurrent captures.
- `capture(url, logger)` → `Capture`: `screenshot_b64` (PNG), `text` (the HTML converted to Markdown with `html2text`), and `final_url` (the URL of the page captured, after redirects) on success; otherwise `error`, with `blocked=True` when the site refused the browser.
- At most `max_concurrent_pages` captures run at once. Each attempt gets a fresh browser context and `page_timeout` seconds (default 90), counted from when it gets a slot. Exceptions and timeouts are retried up to `max_retries` attempts in total; a disconnected browser is restarted, and the first attempt of a capture during which the browser disconnected does not count (another page may have crashed it). The context is closed outside the page timeout, so a finished capture is never lost to a slow close.
- Reported as failures without retrying: pages that did not load (DNS or connection errors, a download instead of a page, no response within `navigation_timeout`), refusals (`detect_block`), and HTTP 429 and 5xx error pages. Both apply only to pages with less than 3000 characters of text (`SHORT_PAGE_CHARS`): such a page is a refusal if its status is 401/403/407/999 or it reads like a bot check or access-denied notice, and an error page if its status is 429 or 5xx. A rate limit (429) is therefore an ordinary failure, which the crawler retries at the end of its run, not a refusal. A longer page is captured whatever its status, since some sites send real content with such statuses. A page still loading after `navigation_timeout` is captured as far as it loaded; pages with other statuses, such as 404, are captured as they render.
- Waits up to 15 s for a JavaScript bot check ("Just a moment...") to pass by itself, scrolls to trigger lazy loading, and captures through CDP (a screenshot of the whole page, and `outerHTML`).

### logging_setup.py — Log Files and Console Output
Every log is written twice: a readable `.log` file (INFO and above) and a `.jsonl` file (DEBUG and above, one JSON object per record with every field passed in `extra`).
- `create_logger(name, log_folder)` → `(logger, timestamp)`: an answer's log, `<log_folder>/<timestamp>_<name>.log` and `.jsonl`; the logger does not propagate. `cleanup_logger(logger)` closes its files.
- `configure_run_logging(log_dir, name, console=True)` / `close_run_logging()`: a command's run log, `<log_dir>/<timestamp>_<name>.log` and `.jsonl`, fed by the `mind2web2` package logger, plus the console (stderr, through `tqdm.write` so that it prints above progress bars). A record with `extra={"console": False}` goes to the files only. WARNING and higher records of loggers outside the package (the OpenAI SDK, the browser library, an eval script's module logger) are routed the same way, through a handler on the root logger. `close_run_logging()` removes that handler and restores the package logger's level and propagation.
- `logging_to(logger)`: inside the block (and in asyncio tasks created in it and functions it runs with `asyncio.to_thread`, not in threads started with `threading.Thread`), records of the package's module loggers go to `logger`, the answer's log, instead of the run log.
- `ReadableFormatter`: `HH:MM:SS.mmm LEVEL message`, then the detail fields `claim`, `reasoning`, `result`, `error` (cut after `MAX_DETAIL_CHARS`) and the traceback, indented below the line. Other `extra` fields appear only in the `.jsonl` file, so a message must say what happened on its own.
- `ConsoleFormatter`: the message alone, with a `warning:` or `error:` prefix, colored only on a terminal without `NO_COLOR`.

### url_tools.py — URLs
- `web_url(url)`: the form to open: with a scheme, and without Markdown escapes and tracking parameters. `ValueError` for anything that is not the URL of a web page, such as `N/A`.
- `page_key(url)`: the identity of a page. Spellings that differ in the scheme, `www.`, percent-encoding, a trailing slash, tracking parameters, or the fragment have the same key; those that differ in the letter case of the path or query do not.
- `regex_find_urls(text)`: the URLs in Markdown or plain text.

### load_eval_script.py — Dynamic Script Loading
`load_eval_script(path)`: Dynamically imports a Python file and returns its `evaluate_answer` coroutine.
- Validates the function exists, is async, and has required parameters
- Uses unique module names to avoid namespace collisions
