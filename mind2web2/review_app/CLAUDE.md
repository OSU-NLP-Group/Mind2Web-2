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
- **The page draws what the server tells, and assumes nothing.** A request that changes something has no answer; the change arrives through `/api/events`, like those of other programs. What is wrong with a page and whether it needs attention is decided in `review.py` alone.
- **A page is named by its ID**, never by its URL.
- **A file is named by its content**, so what `/files/` sends may be kept forever. What is made of a file (thumbnail, text, pages of a PDF) must depend on nothing else, or its address must say so.
- **Other web pages must not reach the server.** They run in the same browser, and the agents under review wrote the answers. `LocalRequestGuard` checks `Host` and `Origin`; do not add CORS headers. The Content Security Policy admits only files of the app, so nothing is loaded from the internet. Texts are inserted as texts: do not use `dangerouslySetInnerHTML`. Addresses of pages go through `webUrl()`, which admits only http(s).
- **Work that reads files or images runs in a thread**, one question at a time (`Desk.ask`).

## Design

- The captured pages are the interface, and everything around them is a neutral gray. Three colors stand for three actors: blue for the person (what they selected, decided, or have to do), red for what the program found wrong, yellow for where the agent cites a page. Do not use them for anything else.
- An action has one name everywhere, and a key, which its button shows. Every action can be undone or repeated, so nothing asks "Are you sure?". That is why pages can be deleted only from the command line.
- Look at every change in light and dark, at half a screen (720 px), and with thousands of pages.
