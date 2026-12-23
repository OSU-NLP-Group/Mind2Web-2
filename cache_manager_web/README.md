# Cache Manager

Some pages that an agent cites cannot be captured by `mind2web2 cache`: they show a CAPTCHA, need a login, or refuse automated browsers. The Cache Manager lists the cached pages of every task, points out the ones that look broken, and lets you capture those again in your own Chrome, one by one or all in a batch.

<div align="center">
  <img src="../assets/cache_manager_ui.png" alt="The Cache Manager: tasks, the pages of a task, and a page's screenshot" width="900"/>
</div>

## Setup

Start the server for an agent whose pages you have cached; the Cache Manager opens in your browser:

```bash
uv run python cache_manager_web/run.py <agent_name>              # the folder cache/<agent_name>
uv run python cache_manager_web/run.py /path/to/cache/<agent_name>
```

`--help` lists the options, such as `--port`, `--cache-dir`, and `--answers-dir`.

To capture pages, install the Chrome extension once:

1. Open `chrome://extensions` and turn on **Developer mode**.
2. Click **Load unpacked**, select the folder `cache_manager_web/extension/`, and pin the extension's icon.
3. If the Cache Manager does not run at `http://127.0.0.1:8000`, enter its address under **Settings** in the extension's popup.

After an update of this repository, click the extension's reload button in `chrome://extensions`.

## Reviewing pages

Press `n` to go from issue to issue, and `Space` to switch between a page's screenshot and its text. `?` shows all shortcuts.

| Color | Meaning | What to do |
|---|---|---|
| Red | The capture failed, the page is not captured yet, somebody flagged it, or it is surely not the page's content: it has no text, or it is short and reads like a refusal | Capture it again, or accept it with `r` |
| Yellow | Its text has suspicious wording, which an article may use too | Look at it, which marks it as reviewed; flag it with `f` if it is wrong |
| Blue | A batch captured it | Look at it, and accept it with `r` if it is right |
| Green | Reviewed, or captured by hand | |
| Grey | Not reviewed, no issue found | |

### Capturing all red pages

1. Click **Batch Recapture**.
2. Click the extension's icon and one of the two **Start Batch** buttons. The extension opens the pages one after another in a tab of its own and captures each. When it meets a CAPTCHA, the *auto* mode goes on, and the *pause* mode waits until you have solved it. If it does not notice that you have, press `Alt+Shift+C` in that tab.
3. Review the blue pages.

You can keep working meanwhile: pages that you capture, accept, rename, or delete are left out of the batch. If you close the batch's tab, start the batch again from the popup, and it goes on with the page it was at.

### Capturing one page

1. Select the page and click **Recapture Live** (`u`), which opens it in a new tab.
2. Solve the CAPTCHA or log in.
3. Press `Alt+Shift+C` in that tab, or click the extension's icon and **Capture This Page**.

The capture is stored for the page that is selected in the Cache Manager. The extension therefore refuses a tab of another site; if the page redirected there, its popup offers **Capture anyway**.

You can also drop a PDF, or a page that you saved as MHTML ("Webpage, Single File"), on the preview.

### Editing the list

- **Flag** (`f`) marks a page to be captured again.
- **Reset** (`x`) deletes what is stored for a page. The page stays listed as not captured.
- **Edit** (`e`) changes a page's URL.
- **Add** (`a`) lists a page that the crawl missed.
- **Delete** (`d`) removes a page from the list, with what is stored for it.

## What evaluation sees

Evaluation uses the stored pages, whatever you decided about them, treats a page whose capture failed as unavailable, and captures any other page itself, also one that you reset or added and have not captured yet. So before you evaluate, leave no page red that a person can open. Answers that were evaluated already are evaluated again if a page they used has been captured again since.

The next `mind2web2 cache` captures the pages you reset or added, too.

## Notes

- The extension captures a page as the crawler does: 1,100 pixels wide, scrolled to its end and back, with a screenshot of the whole page (its first 16,000 pixels, if it is longer). For that it attaches Chrome's debugger to the tab, and Chrome shows a bar that says so. If that fails, for example because you clicked **Cancel** on the bar, only the visible part is stored, and the page stays red.
- The server has no password. It answers only this machine, and it refuses requests from other web pages. `--host 0.0.0.0` lets anyone who can reach this machine read and change the cache, so use it only in a network you trust.
