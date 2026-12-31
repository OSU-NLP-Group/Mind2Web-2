# Mind2Web 2 [NeurIPS'25 D&B]

Mind2Web 2 is a benchmark for agentic search systems, such as deep research agents. It has 130 realistic, **long-horizon** tasks that require **real-time web browsing and information synthesis**. Every task comes with its own judge agent (**Agent-as-a-Judge**), which scores an answer with a tree-structured rubric and checks its claims against the webpages that it cites.

<div align="center">
  <img src="./assets/mind2web2_overview.jpg" alt="Mind2Web 2 Overview" width="800"/>
  <p><em>Mind2Web 2 features realistic and diverse long-horizon web search tasks and a novel Agent-as-a-Judge framework to evaluate complex, time-varying, and citation-backed answers.</em></p>
</div>

## 🔗 Links

- [🏠 Homepage](https://osu-nlp-group.github.io/Mind2Web-2)
- [🏆 Leaderboard](https://osu-nlp-group.github.io/Mind2Web-2/#leaderboard)
- [📖 Paper](https://arxiv.org/abs/2506.21506)
- [😊 Dataset (Tasks) and Evaluation Scripts (Judge Agents)](https://huggingface.co/datasets/osunlp/Mind2Web-2)

## 🆕 Updates

- **2026/12/24**: `mind2web2 review` shows the webpages that an agent cites as they were captured, and lets you [capture the broken ones again](docs/page-review.md). `mind2web2 pages` does the same for scripts and coding agents. They replace the Cache Manager.
- **2026/12/23**: The judge is now `gpt-6.1-terra`, because OpenAI has shut down `o4-mini`, the judge of the paper. A single command, `mind2web2`, now checks answers, caches webpages, evaluates, and reports the results.
- **2025/10/23**: To improve accessibility and adoption of Mind2Web 2, all evaluation scripts are released for both public dev set and test set. Check out the [Run Evaluation Locally Yourself](#-run-evaluation-locally-yourself) section for instructions.
- **2025/07/17**: Check out our [submission guideline](#-submission-guideline). We welcome all submissions and look forward to your participation!
- **2025/07/14**: The scripts of the public development set are released. Give them a try!
- **2025/06/26**: The GitHub repo is live. The manuscript is now on arXiv.

## ⚡ Quickstart

These commands evaluate the answers in [`answers/example/`](answers/example): three answers to each of three tasks. You need [uv](https://docs.astral.sh/uv/) and an OpenAI API key.

```bash
git clone https://github.com/OSU-NLP-Group/Mind2Web-2.git
cd Mind2Web-2
uv sync

# Install the browser that captures webpages (on Linux, add --with-deps)
uv run patchright install --no-shell chromium

# Store the webpages that the answers cite
uv run mind2web2 cache example

# Score the answers
export OPENAI_API_KEY="YOUR_OPENAI_KEY"
uv run mind2web2 evaluate example
```

The last command prints the scores and writes `eval_results/example/report.html`. Open this file in your browser to see why an answer got its score: the rubric, the cited pages, and the judge's reasoning.

<details>
<summary>Installation without uv</summary>

```bash
conda create -n mind2web2 python=3.11
conda activate mind2web2
pip install -e .
patchright install --no-shell chromium
```

Leave out `uv run` in the commands of this README.

</details>

## 🚀 Run Evaluation Locally Yourself

This section shows the steps. [docs/evaluation.md](docs/evaluation.md) explains each of them, with all rules and options.

### 1. Collect Answers

The tasks are in the gated [Hugging Face dataset](https://huggingface.co/datasets/osunlp/Mind2Web-2): 10 in `dev_set.csv` and 120 in `test_set.csv`. Accept its terms on its page, and download it:

```bash
uvx --from huggingface_hub hf auth login
uvx --from huggingface_hub hf download osunlp/Mind2Web-2 \
    --repo-type dataset --local-dir osunlp/Mind2Web-2
```

Run your agent on each task, three times for the leaderboard, and save its answers as Markdown:

```
answers/
└── <agent_name>/
    └── <task_id>/
        ├── answer_1.md
        ├── answer_1.meta.json   # optional: {"time_seconds": 512.3}
        ├── answer_2.md
        └── answer_3.md
```

An answer must cite the **URLs of its sources**, since the judge checks its claims against these pages. Tell your agent so in its prompt if necessary. To check the files:

```bash
uv run mind2web2 validate <agent_name>
```

### 2. Set API Keys

```bash
export OPENAI_API_KEY="YOUR_OPENAI_KEY"
export GOOGLE_MAPS_API_KEY="YOUR_GOOGLE_MAPS_API_KEY"
```

The judge uses the OpenAI key. [Azure OpenAI and OpenAI-compatible servers](docs/evaluation.md#choosing-the-judge) work as well.

Only 11 tasks need the Google Maps key, 2 of them in the dev set. They check distances, travel times, or addresses. Without the key, their answers get no score, and cost nothing. Enable the Routes API and the Geocoding API in the key's Google Cloud project.

### 3. Cache the Cited Webpages

```bash
uv run mind2web2 cache <agent_name>
```

This stores every page that the answers cite, so that the judge sees it as it was when your agent answered. Run it soon after you have collected the answers.

Some pages show a CAPTCHA, need a login, or refuse automated browsers. This opens an app that shows them, and that captures them in a window of Chrome, where you can help:

```bash
uv run mind2web2 review <agent_name>
```

<div align="center">
  <img src="./assets/review_sheet.jpg" alt="The app with the pages that an agent's answers cite" width="900"/>
</div>

Scripts and coding agents can do the same with `mind2web2 pages`. [docs/page-review.md](docs/page-review.md) explains both.

### 4. Evaluate

```bash
# The dev set, whose eval scripts are in this repository
uv run mind2web2 evaluate <agent_name>

# The test set, with the eval scripts of the dataset
uv run mind2web2 evaluate <agent_name> \
    --eval-scripts-dir osunlp/Mind2Web-2/evaluation_scripts \
    --task-list osunlp/Mind2Web-2/test_set.csv --num-runs 3
```

The command prints the [metrics](docs/evaluation.md#metrics) of the paper and saves everything in `eval_results/<agent_name>/`: the result and the log of each answer, `metrics.json`, and `report.html`.

If the evaluation of some answers fails, for example because the judge cannot be reached, run the command again. It evaluates only what is missing.

We estimate that the judge costs $0.10 to $0.30 per answer, so $40 to $110 for three runs on the test set. In a measurement on the dev set, an answer cost $0.18 on average ([details](docs/evaluation.md#cost)). How long a run takes depends on your OpenAI account's limit of tokens per minute: about four hours for three runs on the test set at 1 million ([details](docs/evaluation.md#tasks-and-eval-scripts)).

## 📥 Submission Guideline

We welcome all submissions to the leaderboard. Collect three answers to each task of the [test set](https://huggingface.co/datasets/osunlp/Mind2Web-2/viewer/default/private_test_set) as described [above](#1-collect-answers), and check that they are complete:

```bash
uv run mind2web2 validate <agent_name> --task-list osunlp/Mind2Web-2/test_set.csv --num-runs 3
```

Then send us one of the following:

- **Answers and webpage cache (recommended)**: `answers/<agent_name>/`, and `cache/<agent_name>/` as created in [step 3](#3-cache-the-cited-webpages). We run the evaluation and pay for it. The cache makes sure that your answers are judged with the pages that your agent saw.
- **Evaluation results (also recommended)**: `eval_results/<agent_name>/`, after you have run the whole evaluation yourself with the default judge.
- **Answers only**: `answers/<agent_name>/`. We cache the pages and run the evaluation.

Compress the directories, and email them to m2w2-leaderboard@googlegroups.com.

If you develop a model and have no agent framework at hand, you may start from one such as [Hugging Face's Open Deep Research](https://huggingface.co/blog/open-deep-research).

## ❓ Questions

**What is the relationship with Online-Mind2Web?**
They are two separate benchmarks from the same group, for different kinds of agents.

| | [Online-Mind2Web](https://github.com/OSU-NLP-Group/Online-Mind2Web) | Mind2Web 2 |
| --- | --- | --- |
| Evaluates | Web agents that operate a website | Agentic search systems that research a question across many websites |
| Tasks | 300, each on a given website, short (fewer than 10 actions on average) | 130, on any websites, long (more than 50 actions on average) |
| What is judged | The agent's trajectory on the website | The final answer and the webpages it cites |
| Judge | One LLM-as-a-Judge method for all tasks | One judge agent with its own rubric per task |

Their tasks, evaluation code, and leaderboards are separate.

**Can I compare my scores with those in the paper?**
Only roughly. The paper's scores come from `o4-mini`, which OpenAI has shut down, and another judge may decide some checks differently. For an exact comparison of two agents, evaluate the answers of both with the same judge.

## 🧪 Development

[docs/development.md](docs/development.md) describes the test suite and how to check a change against all eval scripts.

## 📝 Citation

If you find this work useful, please consider starring our repo and citing our papers:

```bibtex
@inproceedings{
    gou2025mind2web2,
    title={Mind2Web 2: Evaluating Agentic Search with Agent-as-a-Judge},
    author={Boyu Gou and Zanming Huang and Yuting Ning and Yu Gu and Michael Lin and Botao Yu and Andrei Kopanev and Weijian Qi and Yiheng Shu and Jiaman Wu and Chan Hee Song and Bernal Jimenez Gutierrez and Yifei Li and Zeyi Liao and Hanane Nour Moussa and TIANSHU ZHANG and Jian Xie and Tianci Xue and Shijie Chen and Boyuan Zheng and Kai Zhang and Zhaowei Cai and Viktor Rozgic and Morteza Ziyadi and Huan Sun and Yu Su},
    booktitle={The Thirty-ninth Annual Conference on Neural Information Processing Systems Datasets and Benchmarks Track},
    year={2025},
    url={https://openreview.net/forum?id=AUaW6DS9si}
}
```
