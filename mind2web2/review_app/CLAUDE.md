# review_app: The App of `mind2web2 review`

`docs/page-review.md` describes what a person sees and does. There is no build step.

```
server.py            # Desk (what every open page shares), the events, the API
guard.py             # which requests are answered
static/
├── js/store.js      # the state: what the server tells, the address bar, what a person can do
├── js/main.js       # the header, the keyboard, the dialogs
├── js/sheet.js      # all pages as thumbnails
├── js/loupe.js      # one open page, with the passages that cite it
├── js/parts.js      # what they share
├── app.css
└── vendor/, fonts/  # htm 3.1.1 with preact (preact/standalone.module.js of the package), and Archivo
```

## Rules

- **All lasting state is in the tasks' caches.** The server changes it only through `AgentPages` (`review.py`), as `mind2web2 pages` does. `Desk` holds nothing but the capture window and its jobs, so a restart loses nothing.
- **The page draws what the server tells, and assumes nothing.** The answer to a request says only whether it was carried out; the change arrives through `/api/events`, like those of other programs. What is wrong with a page and whether it needs attention is decided in `review.py` alone.
- **What a person decides or stores is final.** So `accept` and `store` end a capture of the page that is under way, and the page sends decisions one after another, in the order in which they were made. If the decision was made with another program, `AgentPages.store()` drops the capture.
- **What to capture is decided in Chrome**, in the panel of the tab (see `capture_window.py` in `mind2web2/CLAUDE.md`), where the person sees what they get. The app only leads there.
- **Only a visible page listens to the server.** All open pages of the app share the browser's six connections to it, and each one that listens takes one of them.
- **A page is named by its ID**, never by its URL.
- **A file is named by its content**, so the browser may keep forever what `/files/` sends. Only the files of earlier versions are named by their URL (`_kept()`). What is made of a file (thumbnail, text, pages of a PDF) must depend on nothing else, or its address must say so.
- **A file is gone once its page is stored anew**, also for a request that was under way then, such as the one for the picture that the app showed until then. `read()` answers it with 404, as for a name that never was. The tests do not count this as an error of the page (`is_error()`).
- **Other web pages must not reach the server.** They run in the same browser, and the agents under review wrote the answers. `LocalRequestGuard` checks `Host` and `Origin`; do not add CORS headers. The Content Security Policy admits only files of the app, so nothing is loaded from the internet. Texts are inserted as texts: do not use `dangerouslySetInnerHTML`. Addresses of pages go through `webUrl()`, which admits only http(s).
- **Work that reads files or images runs in a thread**, one question at a time (`Desk.ask`). Keep each question short: a decision waits for the ones before it.

## Design

- The captured pages are the interface, and everything around them is a neutral gray. Three colors stand for three actors: blue for the person (what they selected, decided, or have to do), red for what the program found wrong, yellow for where the agent cites a page. Do not use them for anything else.
- An action has one name everywhere, and its button shows its key. Every action can be undone or repeated, so nothing asks "Are you sure?". That is why pages can be deleted only from the command line.
- Look at every change in light and dark, at half a screen (720 px), and with thousands of pages.
