# mind2web2 Package

Core evaluation framework for the Mind2Web-2 benchmark.

## Module Responsibilities

### evaluator.py — The API of Eval Scripts
`Evaluator`: one per answer. `initialize()` creates the rubric tree and the extractor and verifier; `add_parallel()` / `add_sequential()` / `add_leaf()` / `add_custom_node()` build the tree; `extract()` and `verify()` / `batch_verify()` ask the judge; `get_summary()` returns the result.
- `verify()` skips a node, without asking the judge, once a leaf it depends on has failed: one below a critical sibling (of the node or of an ancestor), below an earlier sibling under a sequential parent, or below an `extra_prerequisites` node.
- The released eval scripts call these methods, so names, parameters, and the fields of the result must keep working. `tests/test_eval_scripts_offline.py --eval-scripts-dir` checks a whole script release.

### eval_toolkit.py — Extractor & Verifier
- `Extractor.extract(prompt, template_class, url=None)`: from the answer, or from a page.
- `Verifier.verify(claim, urls)`: by itself, or against the pages in `urls` until one supports it: the likeliest page first, then two, four, ... at once. Each check is decided by a majority of `EvaluatorConfig.votes`; only as many votes are requested as the leading side still needs.
- Prompt layout: the rules (system message), then what many requests repeat (task and page, then the answer), then the claim or the instruction. Read `llm_client/CLAUDE.md` before changing the order.
- The rules (`ANSWER_RULES`, `PAGE_RULES`, `CLAIM_RULES`) hold for every eval script. Three of them come from runs with the real judge, which reads an instruction more literally than its author meant it: the items "mentioned in the answer" are those that it gives in response to the task, not what it mentions in passing; a source given for several items at once is a source of each; a place is the same with or without its region or country. Put what holds for every task there and not into each script, and raise `SCORING_VERSION`.
- Errors: a `JudgeContentError` fails its check (or empties its extraction) and is recorded in `JudgeUsage.rejections`. Every other error propagates, and `eval_runner` leaves the answer unscored, also if the eval script caught the error.

### pages.py — The Pages the Judge Sees
- `PageLoader.load(url)`: the page from the task's cache, or captured live and stored; `None` if its capture failed. `versions` records which capture of each page was used, and `get_summary()` puts it into the result as `pages`. The text is cut after `EvaluatorConfig.max_text_bytes`, and screenshots are split into parts that the judge reads at full scale. An error of the environment (browser, disk) raises `HarnessError`.
- `shared_browser(manager)`: evaluators created inside it (also in asyncio tasks started inside it) capture with `manager`. `browser_for_run()` shares a new browser for its block unless one is already shared.

### harness.py — Failures of the Environment
`HarnessError`, a `JudgeError`: raise it for anything that keeps an answer from being scored and is not the answer's fault. Eval scripts may catch it, so each one is also noted for the evaluation in which it is created (`noted_failures()`); the answer is then not scored, and no more pages are loaded and no more judge requests sent for it.

### config.py — Settings That Affect Scores
`EvaluatorConfig`: votes, text and image limits. Its defaults are recorded in every result, and a result made with other ones is not reused.

### verification_tree.py — Rubric Tree
`VerificationNode` and `compute_score()`, whose docstring defines how scores combine. `evidence` on a verified leaf holds the claim, its sources, and one record per check; it never affects the score.

### eval_runner.py — Async Execution Engine
- `resolve_scripts_dir(root, version)`: The eval-script version directory to run: `version` if given, else the newest dated (`YYYY_MM_DD`) subdirectory, else the only one; raises `ScriptsNotFound` listing the available versions
- `evaluate_tasks()`: Evaluates several tasks with one limit on the answers evaluated at once, one browser, and one progress bar
- `evaluate_task()`: Evaluates the `answer_<k>.md` files of one task and keeps a copy of each answer and its `.meta.json` next to its results. An answer's latest result is reused if nothing that decides the score has changed since: `_reusable_result()` compares the answer, the judge, the eval script, the `EvaluatorConfig` defaults, `results.SCORING_VERSION`, `MIND2WEB2_EVAL_DATE`, and the pages that the evaluation used. Raise `SCORING_VERSION` in any framework change that can change scores without changing a script or an `EvaluatorConfig` default. Before an answer is evaluated again, its earlier results move to `results/superseded/`
- `_eval_one_answer()`: Evaluates a single answer file

### crawl.py — Capturing Pages
- `cited_pages()`: the pages that a task's answers cite, each with the spellings of its URL, the best one first
- `capture_page()`: captures a page in the browser, trying one spelling after another, and stores it (text and screenshot, or the PDF) or the reason of the failure. Live captures during an evaluation use it too
- `cache_answers()`: captures the cited and the pending pages of many tasks through one browser, and tries what failed once more at the end; returns a `TaskCrawl` per task

### review.py, citations.py — The Captured Pages, for Whoever Checks Them
- `AgentPages(agent, cache_dir, answers_dir)`: the pages of an agent (`CapturedPage`) with what seems wrong with them (`Finding`), the passages that cite them, and the changes that a person or an agent makes. The app and `mind2web2 pages` do everything through it, so they agree. It keeps no state of its own: all of it is in the tasks' caches.
- `find_in_page()` tells by the text of a page whether it is a bot check, a login, or an error. Only short pages are searched, since articles use the same words. A page with hardly any text always needs a look, since the known wordings are not those of every site and language. It decides what a person has to look at and when a tab of the window is captured, but never affects a score.
- `read_answer()` gives an answer without its markup, and `passages()` the lines that cite a page, also through a list of references.

### capture_window.py, capture_files.py — Captures with the Help of a Person
- `CaptureWindow`: opens pages in tabs of a visible browser with a profile of its own. A page that shows its content is captured at once, with the crawler's `Tab`; one that asks for a person waits for them. Pages of one site wait for its first one, so that a check has to be passed only once, and then load one after another: a site may break off the connections of a browser that asks for several of its pages at once (bestbuy.com does).
- **A waiting tab is the person's.** The program looks at it, but never leads it anywhere unasked. It captures the tab unasked only if `_doubt()` finds no doubt that the tab shows the cited page: after a login, sites go on to their start page or ask for one more step, and nothing of that may be stored for the page. Otherwise the person clicks in the panel that `capture_panel.js` shows in the tab. Then exactly the document in which they clicked is captured, or nothing. A person may also be quicker than a page loads: from their first click on, its tab counts as theirs (`Tab.used`). Do not add clever exceptions: each earlier one led to wrong evidence.
- `read_files()`: the capture that a PDF, a saved page, or pictures hold. A saved page comes from a website and is opened on the person's computer, so it is always rendered as MHTML, in which Chrome runs no script and loads nothing from outside the file.

### review_app/ — The App of `mind2web2 review`
See `review_app/CLAUDE.md`.

### thumbnails.py — Small Pictures of Pages
`top_of_page()` draws the top of a page for the app and the report, and `write_sheets()` puts many on a sheet, so that a coding agent can look over a whole cache in a few pictures (`mind2web2 pages list --images`).

### submission.py, results.py, metrics.py, report.py — Submissions, Results, Metrics, Report
- `submission.py`: the answers layout (`<agent>/<task_id>/answer_<k>.md` with k = 1, 2, 3, ..., optional `answer_<k>.meta.json`), task lists (CSV with a `task_id` column, text file, or eval-script directory), and `validate_submission()`
- `results.py`: the results layout (`<results>/<agent>/<task_id>/answer_<k>/results/<timestamp>_answer_<k>.md.json`) and lookup of an answer's latest result
- `metrics.py`: Partial Completion, Success Rate, Pass@k, Time, and Answer Length over a task list; a missing answer or result counts as 0 in the first three and is listed
- `report.py`: `write_report()` renders an agent's results as one self-contained HTML page (`<results>/<agent>/report.html`): the saved metrics and charts (inline SVG), every task's score in every run, and for each answer its failed checks first, then its rubric tree with the evidence of its checks next to the answer text. With `cache_root`, failed page checks show a thumbnail of the cached screenshot (`Thumbnails`: one SVG symbol per page, within a size budget); the cache is only read. All text from answers and the judge is escaped, only http(s) URLs become links, and a Content Security Policy with a per-report nonce admits only the page's own script

### cli/ — The `mind2web2` Command
One module per subcommand (`validate`, `cache`, `review`, `pages`, `evaluate`, `metrics`, `report`); each defines `register(subparsers)` and `run(args) -> int`. Shared options live in `cli/_common.py`.

## Data Flow

```
mind2web2 evaluate (cli/evaluate.py)
  → eval_runner.resolve_scripts_dir() → the eval-script version directory
  → eval_runner.evaluate_tasks(), inside pages.shared_browser()
    → eval_runner.evaluate_task(), per task
      → load_eval_script() → dynamically load per-task evaluate_answer()
      → _eval_one_answer(), per answer
        → eval_fn(client, answer, cache, semaphore, logger, model)
          → Evaluator.initialize() + extract() + verify()
          → Evaluator.get_summary() → result dict
      → save the answer's result JSON
```

## Eval Script Contract
Each task's eval script must define:
```python
async def evaluate_answer(client, answer, agent_name, answer_name, cache, semaphore, logger, model) -> dict
```
It typically creates an `Evaluator`, builds a verification tree, runs extractions/verifications, and returns `evaluator.get_summary()`. `eval_runner` passes the configured judge's name as `model`; the default in a released script's signature (`"o4-mini"`) is not used. `semaphore` bounds the pages captured live at once.
