# Mind2Web-2: Evaluation Framework for Agentic Search

## Project Overview

Mind2Web-2 is a benchmark and evaluation toolkit for agentic search systems (e.g., OpenAI Deep Research). It evaluates how well AI agents can autonomously browse the web, gather information, and synthesize long-form answers with proper source attribution.

The core innovation is **Agent-as-a-Judge**: task-specific LLM judge agents that use tree-structured rubrics to automatically assess answer correctness and source attribution.

**Paper**: "Mind2Web 2: Evaluating Agentic Search with Agent-as-a-Judge" (NeurIPS'25 D&B)

## Architecture Overview

```
mind2web2/                   # Core Python package
├── evaluator.py             # Evaluator: the API of eval scripts
├── eval_toolkit.py          # Extractor & Verifier: the prompts, votes, and choice of sources
├── pages.py                 # The pages as the judge sees them (cache, live capture, text and image limits)
├── config.py                # EvaluatorConfig: settings that affect scores
├── verification_tree.py     # VerificationNode tree with aggregation strategies
├── eval_runner.py           # Async task/answer evaluation orchestrator, eval-script version resolution
├── crawl.py                 # URL discovery in answers and page capture into the cache
├── submission.py            # Answers layout, answer metadata, task lists, submission validation
├── results.py               # Results layout and latest-result lookup
├── metrics.py               # Leaderboard metrics (Partial Completion, Success Rate, Pass@k, Time, Answer Length)
├── report.py                # HTML report of an agent's results, with the evidence of each check
├── cli/                     # The `mind2web2` command (validate, cache, evaluate, metrics, report)
├── api_tools/               # External API integrations (arXiv, Google Maps, PDF)
├── llm_client/              # The judge's client: model, prices, retries, prompt caching
└── utils/                   # Shared utilities (caching, logging, browser, URLs)

answers/                     # Agent answer files (markdown), organized by agent/task
eval_scripts/dev_set/        # Eval scripts of the public dev set (all scripts: Hugging Face dataset)
cache/                       # Cached webpage content (text + screenshots)
eval_results/                # Evaluation output (JSON results + logs)
cache_manager_web/           # Cache Manager: web UI and Chrome extension for reviewing and recapturing cached pages
tests/                       # Test suite (`uv run pytest`); needs no API keys
```

## Key Concepts

### Evaluation Pipeline
1. **Agent produces answers** as markdown files with URL citations in `answers/<agent>/<task>/answer_*.md`
2. **Webpages are cached** (text + screenshots, or PDFs) by `mind2web2 cache` (`mind2web2/crawl.py`) to ensure reproducibility. URLs whose capture fails are recorded in the task's `failures.json`; evaluation treats them as unavailable and does not capture them again. `mind2web2 cache --retry-failed` crawls them again (every failure record, including those evaluation wrote for URLs it captured live), and the Cache Manager lists each one as an issue for a person to capture
3. **Evaluation scripts** (one per task) define `async def evaluate_answer(...)` that builds a verification tree; `mind2web2 evaluate` runs them
4. **The judge agent** extracts claims from answers, then verifies each claim against source URLs using LLM calls
5. **Metrics** (`mind2web2 metrics`) aggregate the per-answer scores into the leaderboard metrics

### Verification Tree
- Tree-structured rubric where each node is a `VerificationNode`
- Leaf nodes get binary pass/fail scores via LLM verification
- Two aggregation strategies: `PARALLEL` (weighted average) and `SEQUENTIAL` (short-circuit on failure)
- **Critical nodes**: if any critical child fails, the parent scores 0.0 (acts as a gate)

### Evaluator API (used in eval scripts)
```python
evaluator = Evaluator()
root = evaluator.initialize(task_id=..., agent_name=..., answer_name=...)

# Extract structured info from answer
info = await evaluator.extract(prompt, TemplateClass)

# Verify claims (with optional URL sources)
await evaluator.verify(claim="...", node=leaf_node, sources="https://...")

# Get final result
return evaluator.get_summary()
```

### Concurrency Model
- Async throughout (`asyncio`)
- Three limits, each across the whole run: the answers evaluated at once (`evaluate_tasks`), the judge requests in flight (inside `LLMClient`), and the pages captured live at once (the `semaphore` given to eval scripts)
- A run shares one browser for live captures: `mind2web2 evaluate` wraps the run in `pages.shared_browser()`, `eval_runner.evaluate_task()` and `evaluate_tasks()` share one through `pages.browser_for_run()` when none is shared, and evaluators created inside use that browser instead of starting their own

## Environment Setup

```bash
uv sync                         # Install dependencies
patchright install               # Install browsers
export OPENAI_API_KEY="..."     # Required for evaluation
```

## Running Evaluation

```bash
uv run mind2web2 validate example                  # check the answers layout
uv run mind2web2 cache example                     # cache the cited pages (no API key needed)
uv run mind2web2 evaluate example                  # the tasks with answers and dev-set scripts
uv run mind2web2 evaluate example --task yu_lineage
uv run mind2web2 metrics example --task-list <split.csv> --num-runs 3
```

`mind2web2 <command> --help` lists every option with its default.

## Key Dependencies
- **patchright**: Stealth browser automation for webpage capture (undetected Playwright fork)
- **openai**: LLM API calls (OpenAI / Azure OpenAI)
- **pydantic**: Structured output parsing from LLM responses
- **PyMuPDF (fitz)**: PDF parsing and rendering
- **html2text**: HTML to markdown conversion

## Notes for Developers

- Eval scripts are per-task Python files released in the gated Hugging Face dataset (`evaluation_scripts/<YYYY_MM_DD>/`). This repo ships only the dev set (`eval_scripts/dev_set/`); never commit test-set scripts, task names, or their contents here. Changes to them go to the Hugging Face dataset as pull requests.
- The judge is `gpt-6.1-terra` (`DEFAULT_JUDGE_MODEL` in `llm_client/judge.py`, or `mind2web2 evaluate --judge-model`); the paper used `o4-mini`, which OpenAI has shut down. Every request goes to the configured judge, and each result records the judge and its token usage.
- What a run costs depends on the prompt cache, and so on the order of a prompt's parts. Read `mind2web2/llm_client/CLAUDE.md` before changing a prompt.
- Cache lookups accept surface variants of a stored URL (scheme, `www.`, UTM parameters, encoding, trailing slash); the rules are in `CacheFileSys.lookup()` and `url_tools.normalize_url_simple()`. Cache writes are on disk as soon as `put_web` / `put_pdf` / `remove` return.
- Only the answer may lower a score. A judge outage (`JudgeError`), a failure of the environment (`HarnessError`), or an unexpected error leaves the answer unscored, to be evaluated again on the next run. Only `JudgeContentError`, which one request's content causes, fails the check that made the request.
