# Evaluating an Agent

This page explains the steps of the [README](../README.md#-run-evaluation-locally-yourself) in detail. `uv run mind2web2 <command> --help` lists all options of a command.

- [Answers](#answers)
- [Webpage cache](#webpage-cache)
- [Judge](#judge)
- [Evaluation](#evaluation)
- [Metrics](#metrics)
- [Report](#report)

## Answers

`answers/<agent_name>/<task_id>/answer_<k>.md` is the agent's answer in run `k`, in Markdown. Runs are independent attempts, numbered 1, 2, 3, and so on, without leading zeros. Files with other names are ignored.

`answer_<k>.meta.json` is optional. Its field `time_seconds` is the time that the agent took for the answer, and it is the source of the metric Time.

`mind2web2 validate <agent_name>` reports empty answers, answers that cite no URL, files that would be ignored, and invalid metadata. With `--task-list osunlp/Mind2Web-2/test_set.csv --num-runs 3`, it also reports the tasks and runs that have no answer.

Every command takes `--answers-dir`, `--cache-dir`, or `--results-dir` if the folders `answers/`, `cache/`, or `eval_results/` are somewhere else.

## Webpage cache

`mind2web2 cache <agent_name>` finds the URLs in the answers, and stores each page in `cache/<agent_name>/<task_id>/`: its text and a screenshot, or the file if the URL serves a PDF. A page is stored once, also if the answers spell its URL differently, for example with and without `www.` or tracking parameters.

- **Running it again** captures only the pages that are not stored yet. Pages whose capture failed are left out, unless you add `--retry-failed`.
- **Pages that need attention**, for example because a site refused the browser or asked for a login, are counted at the end of the run. A claim that needs such a page usually fails, whether it is right or not. So before you evaluate, [review the captured pages](page-review.md), and have the broken ones captured again with your help.
- **Pages that are missing** when the evaluation needs them, for example because the answer splits a URL across two lines, are captured then, and stored in the cache too.

`--max-pages` sets how many pages are open at once.

## Judge

### Choosing the judge

The judge is `gpt-6.1-terra`. The paper used `o4-mini`, which OpenAI has shut down. Another judge may decide some checks differently, so compare only scores that come from one judge.

| Option | Meaning |
| --- | --- |
| `--judge-model` | Another model. It must accept images and support structured outputs. |
| `--judge-reasoning-effort` | The `reasoning_effort` of every request. By default it is not sent, so the model uses its own default: `medium` for `gpt-6.1-terra`. |
| `--judge-temperature` | The `temperature` of every request, for models without reasoning. By default it is not sent. |
| `--judge-base-url` | An OpenAI-compatible server, such as a LiteLLM proxy. The variable `OPENAI_BASE_URL` does the same. |
| `--llm-provider azure_openai` | Azure OpenAI. Set `AZURE_OPENAI_API_KEY`, `AZURE_OPENAI_ENDPOINT_URL`, and `AZURE_OPENAI_API_VERSION`, and pass the name of your deployment as `--judge-model`. |

The eval scripts of the dataset name `o4-mini` in their code. This has no effect: every request goes to the judge you choose.

### What the judge sees

The judge gets the text of a page and its screenshot, or the text and images of a PDF's pages. Long pages are cut:

- The text ends after 400,000 bytes, which are about 100,000 tokens.
- The screenshot is scaled to a width of at most 1,100 pixels, and only its top 9,600 pixels are sent. They are split into parts that the model reads at full resolution.

Each check is decided by a majority of three votes. If the first two votes agree, the third is not requested.

### Cost

`mind2web2 evaluate` prints the tokens it used and their price at the end. Each result file has them as well, under `judge_usage`.

Expect about $130 for three runs on the test set, which are 360 answers. This follows from two measurements with the real judge, at the list prices of `gpt-6.1-terra` (December 2026):

| Answers | Cost per answer | Cheapest | Most expensive |
| --- | --- | --- | --- |
| 19 answers to nine tasks: the example and the dev set | $0.18 | $0.01, an answer without what the task asks for | $0.59, an answer with five products at three shops each |
| 16 answers to 16 tasks of the test set, chosen at random | $0.37 | $0.03 | $1.45, an answer with a list of 52 items |

An answer costs more if it lists many items, since each item is checked. A few such answers decide the average, so the figure for the test set is a rough one.

Most of the input is repeated, because several claims are checked against one page, and each by several votes. The requests are laid out so that OpenAI's prompt cache recognizes the repeated part, which then costs a twentieth of the normal price. In the measurement, 84% of the input was read from the cache.

## Evaluation

### Tasks and eval scripts

`mind2web2 evaluate <agent_name>` evaluates the tasks that have both answers and an eval script. `--task-list` evaluates the tasks of a list instead, and `--task <task_id>` a single task.

The scripts are read from `eval_scripts/`, which has those of the public dev set, or from the folder given with `--eval-scripts-dir`. The scripts of the dataset are in folders named by their date, such as `evaluation_scripts/2025_10_23/`. The newest is used, unless `--eval-version` names another one. A later release corrects the scripts of an earlier one. So name the release when you report scores, and compare only scores of the same release.

Some rubrics depend on the current date, for example if a task asks for events in the next two months. So evaluate the answers soon after you have collected them, or set `MIND2WEB2_EVAL_DATE=YYYY-MM-DD` to the date on which your agent answered. The scripts take it as today's date, except those of the dataset's release `2025_10_23`, which do not read it.

`--max-answers`, `--max-llm-requests`, and `--max-pages` limit how much happens at once.

If the run reaches the rate limit of your OpenAI account, it says so once and goes on as fast as the limit allows. No request fails because of it, and the scores are the same. Only a single request that is larger than the limit of tokens per minute cannot be sent: its answer is left without a score, and the reason names the limit.

This limit, more than the options above, decides how long a run takes. In the measurements, an answer to the dev set needed 0.7 million input tokens on average, and one to the test set 1.4 million, between 50 thousand and 11 million. Tokens that are read from the prompt cache count towards the limit as well. At a limit of 1 million tokens per minute, the 22.6 million tokens of the 16 test-set answers took 23 minutes. So three runs on the test set, about 500 million tokens, take about nine hours at this limit.

### Answers without a score

Only the answer itself can lower its score. If the evaluation fails for another reason, the answer gets no score. Such reasons are, for example, that the judge or Google Maps cannot be reached, a key is refused, or an eval script has a bug. The command then lists the answer with the reason and exits with status 1. Run it again to evaluate these answers.

There is one exception. If the judge refuses a request because of its content, or cannot finish its reply, sending it again would not help. The check then fails, the answer is scored, and the metrics list the answers concerned.

### Evaluating again

An answer that has a result is not evaluated again as long as everything that decides its score is the same:

- the answer, the eval script, and the captures of the pages that were used
- the judge's model, reasoning effort, and temperature
- the settings and the version of this framework's scoring
- `MIND2WEB2_EVAL_DATE`

If one of them has changed, the answer is evaluated again, and the earlier result moves to `results/superseded/`. `--overwrite` evaluates all answers again. Use it if you switch to a server that offers a different model under the same name, because this change is not noticed.

### Results and logs

```
eval_results/<agent_name>/
├── metrics.json
├── report.html
├── logs/                          # what the command printed, and more
└── <task_id>/answer_<k>/
    ├── answer_<k>.md              # a copy of the answer
    ├── results/<time>_answer_<k>.md.json
    └── logs/<time>_answer_<k>.md.log, .jsonl
```

A result file holds the score (`final_score`), the rubric tree with the evidence of each check (`eval_breakdown`), and what was used to produce them.

An answer's log has a line per extraction and per check, with the claim and the judge's reasoning below it. The `.jsonl` file has the same events with all details, one JSON object per line. For example, this lists the failed checks, each with the page it was checked against:

```bash
jq -r 'select(.passed == false) | [.node_id, .url // "-"] | @tsv' <log>.jsonl
```

A claim with several sources has a line for each page that does not support it, and a line with `-` if none does.

## Metrics

`mind2web2 evaluate` prints the metrics at its end, unless you use `--task`. `mind2web2 metrics <agent_name>` computes them again from the saved results. For the numbers of a whole split, pass its list to either command: `--task-list osunlp/Mind2Web-2/test_set.csv --num-runs 3`.

Run `k` consists of all `answer_<k>.md`. A task's score in a run is the score of the root of its rubric tree, from 0 to 1.

| Metric | Definition |
| --- | --- |
| Partial Completion | Mean score over the tasks of a run |
| Success Rate | Fraction of the tasks of a run with score 1 |
| Pass@k | Fraction of the tasks with score 1 in at least one of the k runs (Pass@3 on the leaderboard) |
| Time (min) | Mean time per answer of a run, from `answer_<k>.meta.json` |
| Answer Length | Mean number of words per answer of a run |

All but Pass@k are computed per run, and reported as the mean ± population standard deviation over the runs.

- **Missing answers and answers without a result count as 0** in the first three metrics, and are listed. The same holds for an answer that was changed after its evaluation. Time and Answer Length cover the answers that exist.
- **The number of runs** is the highest one found, unless you pass `--num-runs`.
- **`metrics.json`** also has the values per run, task, and domain. It has a `leaderboard_entry` only if you passed a task list, there are three runs, and one judge produced all results.

## Report

`eval_results/<agent_name>/report.html` shows the results in your browser. `mind2web2 evaluate` writes it at its end, and `mind2web2 report <agent_name>` writes it again.

It starts with the metrics, charts, and a table of all scores. Below, each answer can be opened. It starts with the checks that failed: the claim, the page with a picture of its cached screenshot, the votes, and the judge's reasoning. Next to the answer's text follows the rubric tree with the evidence of every other check.

The keys `j` and `k` go to the next and the previous answer, and `/` filters the tasks. The report is a single file that loads nothing from the network, so you can share it. Its pictures are limited to 8 MB. For a report on a few tasks with all their pictures, use `--task` and `--output`.
