# Development

`uv sync` installs the package with the exact versions in `uv.lock`, and the tools for the tests. To run the tests:

```bash
uv run patchright install --no-shell chromium   # the tests of the page capture are skipped without it
uv run pytest -q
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
SCRIPTS=osunlp/Mind2Web-2/evaluation_scripts/2025_10_23
uv run pytest tests/test_eval_scripts_offline.py --eval-scripts-dir $SCRIPTS --golden-dir <private_dir> --update-golden   # before
uv run pytest tests/test_eval_scripts_offline.py --eval-scripts-dir $SCRIPTS --golden-dir <private_dir>                   # after
```

## Changes that can alter scores

A result is reused as long as nothing that decides the score has changed. So if you change a prompt, how pages are shown to the judge, or how scores are combined, raise `SCORING_VERSION` in `mind2web2/results.py`.

What an evaluation costs depends on the order of the parts of a prompt. Read [mind2web2/llm_client/CLAUDE.md](../mind2web2/llm_client/CLAUDE.md) before you change a prompt.

## Eval scripts

This repository has only the scripts of the public dev set. Do not add scripts, names, or contents of test-set tasks. Propose changes to the scripts as a pull request to the [Hugging Face dataset](https://huggingface.co/datasets/osunlp/Mind2Web-2).

The scripts import the package under the names and paths that existed when they were released. The offline test above shows whether a change breaks one of them.
