# Development

`uv sync` installs the package with the exact versions in `uv.lock`, and the tools for the tests. To run the tests:

```bash
uv run patchright install --no-shell chromium   # the tests of the page capture are skipped without it
uv run pytest -q -n 4 --dist worksteal          # four tests at a time, since many wait for a browser
```

The tests need no API key and no network access.

How the package is built is described next to the code, in the module docstrings and the `CLAUDE.md` files. Start with [mind2web2/CLAUDE.md](../mind2web2/CLAUDE.md).

## Checking that scores stay the same

`tests/test_eval_scripts_offline.py` runs every eval script of the public dev set with a simulated judge, under four policies: every check passes, some fail, the answer lists nothing, or it lists more items than asked for. It compares the resulting rubric trees with the files in `tests/golden/offline/`. If a change alters a tree on purpose, write the files again, and review the difference:

```bash
uv run pytest tests/test_eval_scripts_offline.py --update-golden
```

Before you change the evaluator, the judge, or the rubric tree, record the trees of all scripts of the dataset, and compare them afterwards. Keep these files outside the repository, since they contain the names of test-set tasks:

```bash
SCRIPTS=osunlp/Mind2Web-2/evaluation_scripts/<release>
uv run pytest tests/test_eval_scripts_offline.py --eval-scripts-dir $SCRIPTS --golden-dir <private_dir> --update-golden   # before
uv run pytest tests/test_eval_scripts_offline.py --eval-scripts-dir $SCRIPTS --golden-dir <private_dir>                   # after
```

## Changes that can alter scores

A result is reused as long as nothing that decides the score has changed. So if you change a prompt, how pages are shown to the judge, or how scores are combined, raise `SCORING_VERSION` in `mind2web2/results.py`.

What an evaluation costs depends on the order of the parts of a prompt. Read [mind2web2/llm_client/CLAUDE.md](../mind2web2/llm_client/CLAUDE.md) before you change a prompt.

## Eval scripts

This repository has only the scripts of the public dev set. Do not add scripts, names, or contents of test-set tasks. Propose changes to the scripts as a pull request to the [Hugging Face dataset](https://huggingface.co/datasets/osunlp/Mind2Web-2).

The scripts import the package under the names and paths that existed when they were released. The offline test above shows whether a change breaks one of them.

`tests/test_dev_set_scoring.py` scores constructed answers with the dev-set scripts: a right one, which must get the full score, and some with typical mistakes, which must get less. Test a script in the same way when you write or change it. These are the mistakes that scripts have had most often:

- A requirement of the task is not checked at all. Go through the text of the task, and find the check for each requirement.
- `verify()` has no `sources`, although the claim is about the world. The judge then answers from its own knowledge, which may be wrong or outdated.
- An item counts several times if the answer lists it several times.
- Details are extracted also for an item that is missing. The judge may then return those of another item.
- Names, URLs, or amounts are compared as strings, although they can be written in several ways.
- The code names a year although the task says "last year" or "the latest". Compute it from the evaluation date, as `evaluation_now()` in the dev-set scripts does.
- A field that is `None` or an empty string, or a list that is shorter or longer than asked for, makes the script fail.
- The script needs a page itself, such as a ranking to compare with, and the answer loses points if this page cannot be loaded. Raise an error instead, which says that the answer cannot be scored. It then stays unscored.
- Independent items are checked one after the other, which makes the evaluation slow. Check them at the same time with `asyncio.gather()`, and create the node of each item before its first `await`, so that the order of the nodes stays the same.

A constructed answer and a simulated judge do not show everything. Run a script also with the real judge on the answer of a real agent, and read why each point was lost (the report shows the judge's reason for every failed check). In such runs, about four of ten scripts lowered the score of a right answer, for these reasons:

- An instruction asks the page for more than a person would. The judge reads it literally: told that an author "should have published at least one book", it fails a page that calls the person an author but names no book. Say what on the page counts as evidence.
- The page words a fact in another way than the claim does: it has a "last updated" date where the claim says "released", or calls somebody a "member" where the claim says "employee". Name the page's wording in `additional_instruction`.
- A phrase of the task has two readings, such as "last year": the last calendar year, or the last twelve months. Accept both.
- The website has changed since the script was written, and shows what the script looks for under another heading.
- An expected value in the script's own table is wrong. Check a doubtful one against the sources that a right answer cites.

What holds for every task belongs in the judge's rules, `Extractor.ANSWER_RULES` and `Verifier.PAGE_RULES` in `mind2web2/eval_toolkit.py`, not in each script. They already say that an item which an answer only mentions in passing is not one of its items, that a source given for several items at once is a source of each, and that a place is the same place with or without its region or country.
