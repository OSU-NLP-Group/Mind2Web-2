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
- Errors: a `JudgeContentError` fails its check (or empties its extraction) and is recorded in `JudgeUsage.rejections`. Every other error propagates, and `eval_runner` leaves the answer unscored, also if the eval script caught the error (`JudgeUsage.failed_requests` and `harness_failures`).

### pages.py — The Pages the Judge Sees
- `PageLoader.load(url)`: the page from the task's cache, or captured live and stored; `None` if its capture failed. The text is cut after `EvaluatorConfig.max_text_bytes`, and screenshots are split into parts that the judge reads at full scale. An error of the environment (browser, disk) raises `HarnessError`, a `JudgeError`.
- `shared_browser(manager)`: evaluators created inside it (also in asyncio tasks started inside it) capture with `manager`. `browser_for_run()` shares a new browser for its block unless one is already shared.

### config.py — Settings That Affect Scores
`EvaluatorConfig`: votes, text and image limits. Its defaults are recorded in every result, and a result made with other ones is not reused.

### verification_tree.py — Rubric Tree
`VerificationNode` and `compute_score()`, whose docstring defines how scores combine. `evidence` on a verified leaf holds the claim, its sources, and one record per check; it never affects the score.

### eval_runner.py — Async Execution Engine
- `resolve_scripts_dir(root, version)`: The eval-script version directory to run: `version` if given, else the newest dated (`YYYY_MM_DD`) subdirectory, else the only one; raises `ScriptsNotFound` listing the available versions
- `evaluate_tasks()`: Evaluates several tasks with one limit on the answers evaluated at once, one browser, and one progress bar
- `evaluate_task()`: Evaluates the `answer_<k>.md` files of one task (loads eval script, manages cache, runs answers concurrently) and keeps a copy of each answer and its `.meta.json` next to its results. It reuses an answer's latest result only when the result records the same answer (SHA-256 of the file), the same judge configuration, the same eval script (SHA-256), the same default `EvaluatorConfig` settings, the same `results.SCORING_VERSION`, and the same value of `MIND2WEB2_EVAL_DATE` (`results.EVAL_DATE_VARIABLE`, recorded as `eval_date`; the date that date-dependent eval scripts take as today); raise `SCORING_VERSION` in any framework change that can change scores without changing a script or an `EvaluatorConfig` default; changes to cached pages are not detected; before evaluating an answer again it moves the earlier results to `results/superseded/`
- `_eval_one_answer()`: Evaluates a single answer file

### crawl.py — Caching the Pages Answers Cite
- `cited_pages()`: The URLs in a task's answers (`url_tools.regex_find_urls`), with the spellings of one page grouped (`group_url_variants`, by `cache_filesys.page_form`, the form the Cache Manager also keeps one pending entry per: spellings that differ in letter case stay apart, and so does `?q=C%23` from `?q=C`), `https` spellings first, then the shortest
- `crawl_one_page()`: Downloads a PDF or captures the page in the browser, trying the page's other spellings in turn when a capture fails; records a failure in the cache's `failures.json` only when every spelling failed. A page is stored under the spelling captured, with the URL it ended at after redirects recorded as its final URL, so a later lookup of either URL finds it. It skips a page that the cache holds, or has a failure record for, looked up with `ignore_case=False`, so a page stored under another letter case does not count
- `cache_answers()`: Captures the pages that the answers of many tasks cite through one browser, `max_concurrent_urls` URLs at a time (which bounds the PDF checks and downloads outside the browser), retries this crawl's non-refusal failures once (with `retry_failed`, also every failure record of the task, such as those evaluation wrote for URLs it captured live), and returns a `TaskCrawl` report per task (page count, outcomes, and an error when the task's answers or cache could not be read, which fails only that task)

### submission.py, results.py, metrics.py, report.py — Submissions, Results, Metrics, Report
- `submission.py`: the answers layout (`<agent>/<task_id>/answer_<k>.md` with k = 1, 2, 3, ..., optional `answer_<k>.meta.json`), task lists (CSV with a `task_id` column, text file, or eval-script directory), and `validate_submission()`
- `results.py`: the results layout (`<results>/<agent>/<task_id>/answer_<k>/results/<timestamp>_answer_<k>.md.json`) and lookup of an answer's latest result
- `metrics.py`: Partial Completion, Success Rate, Pass@k, Time, and Answer Length over a task list; a missing answer or result counts as 0 in the first three and is listed
- `report.py`: `write_report()` renders an agent's results as one self-contained HTML page (`<results>/<agent>/report.html`): the saved metrics and charts (inline SVG), every task's score in every run, and for each answer its failed checks first, then its rubric tree with the evidence of its checks next to the answer text. With `cache_root`, failed page checks show a thumbnail of the cached screenshot (`Thumbnails`: one SVG symbol per page, within a size budget); the cache is only read. All text from answers and the judge is escaped, only http(s) URLs become links, and a Content Security Policy with a per-report nonce admits only the page's own script

### cli/ — The `mind2web2` Command
One module per subcommand (`validate`, `cache`, `evaluate`, `metrics`, `report`); each defines `register(subparsers)` and `run(args) -> int`. Shared options live in `cli/_common.py`.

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
