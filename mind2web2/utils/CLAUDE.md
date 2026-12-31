# utils — Shared Utilities

## Modules

### cache_filesys.py — The Page Cache of a Task
`CacheFileSys(task_dir)`; the module docstring shows the files. `index.json` has one `Entry` per page: `web` or `pdf` (stored), `failed` (with the reason), or `pending` (somebody asked for it to be captured).
- `lookup(url)`: what evaluation uses: the stored page, or else the failure; `None` if the page is still to be captured. A page is also found by the URL that its capture was redirected to. `entry(url)` is the entry of `url` itself, whatever its type.
- `text(entry)`, `screenshot(entry)`, `pdf(entry)`: the content.
- `put_web()`, `put_pdf()`, `record_failure()`, `add()`, `set_reviews()`, `remove()`: changes. Each is on disk when it returns, and several processes can change one task at once.
- What a person decided (`Entry.review`) belongs to one capture, so a new one starts without it. Only a failure that follows a failure keeps it.
- Pages are identified by `url_tools.page_key(url)`, never by comparing URLs.
- `Entry.version` changes when the page's content does. Results record it, and are not reused once it differs.
- A cache written in the earlier format (`index.json` with a content type per URL) is read as it is, and converted by the first change.

### page_info_retrieval.py — Browser Capture
**`BatchBrowserManager`**: captures pages concurrently in Chromium (patchright). Its docstring says which failures are retried. A page that a site refuses is tried in up to three kinds of browser (`_SharedBrowser`), since sites differ in what they refuse. Try a change to how a browser is started on pages of many sites, Reddit and sites behind Cloudflare among them: what one site wants, another may refuse.
- `capture(url, logger)` → `Capture`: `pdf`, if the URL serves one, or else `text` (Markdown) and `screenshot` (PNG images of its parts, from top to bottom), and `final_url`, the URL after redirects. After a failure `error` says why, and `blocked` is true if the site refused the browser: with a page (`detect_block`), or by breaking off the connection (`REFUSAL_ERRORS`).
- The browser's own error page is never stored. A page may show it also after it has loaded, by leading on to an address that fails, so `Tab.read()` looks for it again.
- Every kind is the full Chromium with its own user agent, also without a window. Do not make it claim to be another browser: sites compare what a browser says with how it behaves, and refuse those that do not match.
- Each document that a page receives is paused, to read its status and to take PDFs (`Tab.watch_documents()`). So each URL is requested once, and a PDF is found however it is served.
- What waits or scrolls is a loop in Python: timers do not run in a page that may not run scripts.
- A page is captured once it has loaded, shows text, and has fetched nothing for a moment (`Tab.settle()`, at most `FETCH_SECONDS`). A web app shows its frame at once, which has text, and what it is about only when its own requests have been answered. Only the main frame's requests for documents, styles, scripts, and data count (`FETCHES`): media, event streams, and sockets may stay open as long as the page does.
- `Tab` is one page while it is captured. The crawler and the window for people (`capture_window.py`) both capture with it, so that a page is stored the same way by either.
- `Tab.watch_input()` notices what a person does in a page, through a function that the page's own scripts cannot see. The browser reports a click before the document to which it leads. Do not ask the page instead: `page.evaluate()` gets no answer while the next document is on its way.
- A tab that crashes gives no answer any more, not even an error, so `Tab` closes it at once.
- `stop()` closes a browser only when no capture has one of its slots any more (`_SharedBrowser.slot()`). After an interruption, the cancelled captures still close their pages while their caller already stops the browser, and a browser that is asked to close meanwhile sometimes does not close until the time for it is up.

### pdf.py — PDF Files
`is_pdf(data)`, `pdf_is_readable(source)`, and `pdf_pages(data, width)`: the text of each page (up to 1000), with an image of it (up to 50). `pdf_sizes()` and `pdf_page_image()` give the sizes and a single page, for the app. All of them are synchronous, so run them in a worker thread. PDFium must not run in two threads at once, so every call holds a lock.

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

### load_eval_script.py — Loading Eval Scripts
`load_eval_script(path)`: runs a Python file and returns its `evaluate_answer`, after checking that it is an `async def` with the parameters that `eval_runner` passes.
