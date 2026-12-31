# Reviewing the Captured Pages

The judge sees the sources of an answer only as they were captured. If a site showed a CAPTCHA or a login instead of its page, every claim that needs this page fails, whether it is right or not. So look at the captured pages before you evaluate, and capture the broken ones again.

There is an [app](#the-app) for people, and there are [commands](#the-commands) for scripts and [coding agents](#for-coding-agents). You can use both at the same time: each shows what was changed with the other.

## The app

```bash
uv run mind2web2 review <agent_name>
```

<div align="center">
  <img src="../assets/review_sheet.jpg" alt="The pages that an agent's answers cite, as a sheet of thumbnails" width="900"/>
</div>

The app opens in your browser with the pages that need attention. Each says what is wrong with it and, in yellow, what the answer cites it for.

1. **Click "Capture … in Chrome".** A window of Google Chrome opens and loads the pages. A page that shows its content is captured at once, and its tab closes. The pages of one site load one after another, since some sites refuse a browser that asks for several pages at once.
2. **Help with the tabs that stay open.** Each one has a blue panel that says why it waits. Pass the site's check, or log in. Once the tab certainly shows the cited page, it is captured by itself. Otherwise, you tell what to do, in the panel:<br>
   <img src="../assets/review_panel.jpg" alt="A tab with the panel: “The tab shows another page than the cited one”, and the buttons “Open the cited page” and “Capture this tab”" width="640"/>
   - **Open the cited page** leads the tab back to it, for example if the site shows its start page after a login.
   - **Capture this tab** captures what the tab shows, for example if the page has little text, or has moved to another address.
3. **Decide about the rest.** Click a page to see it next to the passages that cite it.
   - If you can open the page in another browser, save it there as PDF or MHTML, or take a picture of it. Then drop the file on the open page, or on its thumbnail. If the browser saved a folder with the page, drop both.
   - If nobody can open the page, press <kbd>A</kbd> to keep it as it is. It then no longer needs attention. The judge gets what was captured, or learns that the page is unavailable if its capture failed.
4. **Look over all pages.** Problems are found by the text of a page, so some go unnoticed, for example a banner that covers the content. Press <kbd>X</kbd> to flag such a page, and <kbd>C</kbd> to capture it again. Since only you know what is wrong with it, its tab waits until you click **Capture this tab**.

<div align="center">
  <img src="../assets/review_page.jpg" alt="An open page: the passages that cite it on the left, its screenshot on the right" width="900"/>
</div>

An open page shows what the judge gets: the screenshot down to where it is cut, and the text. You can do nearly everything with the keyboard, and <kbd>?</kbd> lists the keys.

**Logins.** The Chrome window has a profile of its own, in `~/.mind2web2/browser`. What you do there counts for all pages that follow, also on other days. It saves no passwords. To forget everything else, delete the folder. Without Google Chrome, the window is that of Chromium.

**Servers without a screen.** Start the app there with `--no-browser`, forward its port with `ssh -L 8642:127.0.0.1:8642 <server>`, and open `http://127.0.0.1:8642` on your computer. You can then look at pages, decide about them, and store files. The Chrome window needs a screen. To use it, copy `answers/<agent_name>/` and `cache/<agent_name>/` to your computer, and start the app there.

## The commands

```bash
uv run mind2web2 pages list <agent_name>                          # the pages that need attention
uv run mind2web2 pages capture <agent_name>                       # capture them again
uv run mind2web2 pages capture <agent_name> --window              # in Chrome, where a person can help
uv run mind2web2 pages show <agent_name> 1a2b3c4d                 # what was captured, and what cites it
uv run mind2web2 pages accept <agent_name> 1a2b3c4d               # keep a page as it is
uv run mind2web2 pages list <agent_name> --all --images sheets    # look over all, in small pictures
```

| Action | What it does |
| --- | --- |
| `list` | Lists the pages that need attention with their ID, status, and problem. `--all` lists every page, with its main heading if nothing is wrong. `--images <folder>` writes small pictures of the listed pages there, 15 on a sheet and each under its ID. |
| `show <page>` | Prints what is known about a page, the passages that cite it, and the beginning of its text (`--text` prints all). `--images <folder>` writes its pictures there, as the judge gets them. |
| `capture [<page> ...]` | Captures the given pages again, or all that need attention. With `--window`, a page waits for a person, and fails once nobody has done anything in the window for 5 minutes, or for the seconds given with `--wait`. |
| `store <page> <file> ...` | Stores files as the content of a page: a PDF, a page saved as MHTML or HTML, or pictures from top to bottom, best with a file of the text. The folder that a browser saves next to an HTML file is stored with it. |
| `accept`, `flag`, `clear` | Keep pages as they are, mark them to be captured again, or take either back. |
| `add <url> --task <task_id>` | Lists a page whose URL was not recognized in the answer, or not to its end, for example because it is split over two lines. |
| `remove <page> ...` | Deletes what is stored for pages. |

- `<page>` is an ID from `list`, which always stands for the same page, or the page's URL in any spelling.
- If a cited page led to another one that is cited, too, its capture is used for both, and only the first one is listed. `store` and `remove` still change exactly the page that you name. The other commands then act on the listed one, and say so.
- No command asks a question. With `--json`, all but `remove` print data instead of text.
- The exit status is 1 if a page is not known, or if `capture` leaves a page that still needs attention or could not be captured again.
- `--task <task_id>` limits a command to one task.

### For coding agents

These steps make a cache ready for the evaluation:

1. Run `pages list <agent_name>`. If nothing needs attention, go on with step 5.
2. Run `pages capture <agent_name>`. Some sites refuse a browser only now and then.
3. If pages are left and the computer has a screen, run `pages capture <agent_name> --window`.
   - If a person is at the computer, tell them first that a window of Chrome opens, that they pass checks and log in there, and that a blue panel in each waiting tab says what it needs. The command can take long, so run it in the background.
   - If nobody is there, add `--wait 20`. Some sites accept Chrome without any help.
4. Look at each page that is left with `pages show`.
   - Accept it if it will not get better, for example because the address does not exist, or because it is a page with hardly any text.
   - Otherwise, ask the person to save the page in their browser, and store the file. If you cannot ask anybody, leave the page as it is, and name it in step 6.
5. Look over the pages that seem right, too, since problems are found by the text of a page.
   - Run `pages list <agent_name> --all --images <folder>`, and view the sheets. If there are many tasks, take one at a time with `--task`.
   - If a page shows something else than its URL and its heading say, look at it with `pages show <agent_name> <page> --images <folder>`. Then flag it, and capture it again. With `--window`, the person tells when such a page looks as it should.
   - A cookie notice or an advertisement over a part of a page does no harm, because the judge also reads the text.
6. Tell the person which pages you could not fix, and why.

The cache is the evidence by which answers are scored. So store only what the site itself shows at the page's address. Do not write or edit the content of a page, do not take it from another page, and do not judge the answers. Leave CAPTCHAs and logins to the person.

In Claude Code, `/review-pages <agent_name>` starts these steps.

## Statuses

| Status | Meaning | Needs attention |
| --- | --- | --- |
| `ready` | Nothing seems wrong. | no |
| `pending` | Nobody has tried to capture the page yet. The evaluation does so when a check needs it. | yes |
| `refused` | The site refused the browser. | yes |
| `failed` | The page could not be loaded, or its PDF cannot be read. | yes |
| `check` | The capture reads like a bot check or a refusal. | yes |
| `login` | The capture asks to log in. | yes |
| `consent` | The capture asks about cookies instead of showing the page. | yes |
| `error` | The capture reads like an error message. | yes |
| `empty` | The capture has no text, or less than 400 characters. It may be a check or a login in another language. | yes |
| `flagged` | Somebody marked the page to be captured again. Until then, the judge gets the old capture. | yes |
| `missing` | The site says that the page does not exist, or shows its start page instead. The judge should see that. | no |
| `accepted` | Somebody decided to keep the page as it is. | no |

If a page is captured again after an evaluation, `mind2web2 evaluate` evaluates the answers that used it once more.
