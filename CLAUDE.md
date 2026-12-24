# Mind2Web 2

A benchmark for agentic search systems. An agent answers a task in Markdown and cites its sources. A judge agent, written for this task, scores the answer with a rubric tree and checks its claims against the cited webpages (**Agent-as-a-Judge**).

Paper: "Mind2Web 2: Evaluating Agentic Search with Agent-as-a-Judge" (NeurIPS'25 D&B)

Read `README.md` for the steps of an evaluation, `docs/evaluation.md` for their rules and options, `docs/page-review.md` for getting the captured pages right, and `docs/development.md` for the tests.

## Layout

```
mind2web2/                   # Core Python package
├── evaluator.py             # Evaluator: the API of eval scripts
├── eval_toolkit.py          # Extractor & Verifier: the prompts, votes, and choice of sources
├── pages.py                 # The pages as the judge sees them (cache, live capture, text and image limits)
├── config.py                # EvaluatorConfig: settings that affect scores
├── verification_tree.py     # VerificationNode: the rubric tree, and how scores combine
├── eval_runner.py           # Evaluates the answers to one task or several
├── crawl.py                 # Finds the pages that answers cite, and captures them into the cache
├── review.py                # The captured pages, what is wrong with them, and what is decided about them
├── citations.py             # Where an answer cites its pages
├── capture_window.py        # Captures pages in a visible browser, where a person can help
├── capture_files.py         # Reads captures that were made in another browser
├── review_app/              # The app in which a person reviews the captured pages
├── submission.py            # Layout of the answers, task lists, validation
├── results.py               # Layout of the results
├── metrics.py               # The metrics of the paper and the leaderboard
├── report.py                # HTML report of an agent's results
├── thumbnails.py            # Small pictures of captured pages, for the app, the report, and coding agents
├── harness.py               # HarnessError: failures of the environment, which leave an answer unscored
├── cli/                     # The `mind2web2` command (validate, cache, review, pages, evaluate, metrics, report)
├── api_tools/               # Services that eval scripts ask (Google Maps)
├── llm_client/              # The judge's client: model, prices, retries, prompt caching
└── utils/                   # The page cache, the browser, PDFs, URLs, logs

eval_scripts/dev_set/        # Eval scripts of the public dev set (all scripts: Hugging Face dataset)
tests/                       # Test suite; needs no API key and no network access

answers/                     # Agents' answers: <agent>/<task_id>/answer_<k>.md
cache/                       # Captured webpages: <agent>/<task_id>/
eval_results/                # Results, logs, metrics, and reports: <agent>/
```

## How an Answer Is Scored

An eval script defines `async def evaluate_answer(...)`, which builds a rubric tree with the `Evaluator`:

```python
evaluator = Evaluator()
root = evaluator.initialize(task_id=..., agent_name=..., answer_name=...)

# Extract structured information from the answer
info = await evaluator.extract(prompt, TemplateClass)

# Verify a claim, by itself or against webpages
await evaluator.verify(claim="...", node=leaf_node, sources="https://...")

return evaluator.get_summary()
```

- A leaf passes (1) or fails (0).
- Any other node scores 0 if one of its **critical** children does not score 1, and otherwise the average of its other children.
- The children of a `SEQUENTIAL` node build on each other: after the first that does not score 1, the rest count as 0. Those of a `PARALLEL` node are independent.

## Commands

```bash
uv sync
uv run patchright install --no-shell chromium
uv run pytest -q -n 4 --dist worksteal

uv run mind2web2 validate example
uv run mind2web2 cache example                     # needs no API key
uv run mind2web2 pages list example                # the captured pages that need attention
uv run mind2web2 review example                    # the same in an app, for a person
uv run mind2web2 evaluate example                  # needs OPENAI_API_KEY
uv run mind2web2 metrics example
uv run mind2web2 report example
```

## Rules

- **Test set**: this repository has only the dev set. Never commit eval scripts, names, or contents of test-set tasks. Changes to eval scripts go to the Hugging Face dataset as pull requests.
- **Released eval scripts must keep working.** They import the package under the names, paths, and parameters of their release. `docs/development.md` tells how to check them all.
- **Only the answer may lower a score.** An outage of the judge (`JudgeError`), a failure of the environment (`HarnessError`), or an unexpected error leaves the answer unscored, and the next run evaluates it. Only `JudgeContentError`, which one request's content causes, fails the check that made the request.
- **Judge**: every request goes to the configured judge (`DEFAULT_JUDGE_MODEL` in `llm_client/judge.py`), whatever model an eval script names.
- **Cost**: what a run costs depends on the prompt cache, and so on the order of a prompt's parts. Read `mind2web2/llm_client/CLAUDE.md` before you change a prompt.
- **URLs**: one page's URL can be spelled in many ways, so pages are identified by `url_tools.page_key(url)`. Do not compare URLs as strings, or add another rule for when two are the same page.
- **Concurrency**: everything is `asyncio`. Three limits hold across a whole run: the answers evaluated at once (`evaluate_tasks`), the judge requests in flight (`LLMClient`), and the pages captured live at once (the `semaphore` that eval scripts get). A run shares one browser (`pages.shared_browser()`).
