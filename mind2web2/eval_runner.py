from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import shutil
from pathlib import Path
from typing import Dict, List, Mapping, Union, Optional

from tqdm import tqdm

from . import results
from .api_tools import tool_googlemap
from .config import EvaluatorConfig
from .harness import HarnessError, noted_failures
from .llm_client.judge import DEFAULT_JUDGE_MODEL, JudgeError
from .pages import browser_for_run
from .submission import answer_run, list_answer_files, metadata_path
from .utils.cache_filesys import CacheFileSys
from .utils.load_eval_script import load_eval_script
from .utils.logging_setup import cleanup_logger, create_logger, logging_to

#: The run's log: each answer's outcome and each task's problems (see :mod:`mind2web2.utils.logging_setup`).
log = logging.getLogger(__name__)

#: Answers evaluated at once by default.  An answer's checks run mostly one after another, so this
#: many answers keep about as many judge requests in flight as the judge client allows by default.
DEFAULT_MAX_CONCURRENT_ANSWERS = 20


# --------------------------------------------------------------------------- #
# Eval-script versions                                                        #
# --------------------------------------------------------------------------- #

_DATED_VERSION = re.compile(r"\d{4}_\d{2}_\d{2}")


class ScriptsNotFound(Exception):
    """No directory of eval scripts matches the requested version; the message lists the available ones."""


def resolve_scripts_dir(root: Union[str, Path], version: Optional[str] = None) -> Path:
    """Return the directory of eval scripts to run, ``<root>/<version>``.

    Eval scripts are released in version directories named by date
    (``YYYY_MM_DD``, as under ``evaluation_scripts/`` in the Hugging Face
    dataset), and the repository ships the public dev set as
    ``eval_scripts/dev_set``.  A version directory is a subdirectory of ``root``
    that holds ``.py`` files.  Without ``version``, the newest dated version is
    used; if no version is dated, the only version; and if ``root`` has no
    version directories but holds scripts itself, ``root``.

    Raises :class:`ScriptsNotFound` when ``root`` does not exist, the requested
    version does not exist, or several undated versions leave the choice open.
    """
    root = Path(root)
    if not root.is_dir():
        raise ScriptsNotFound(f"Eval scripts directory not found: {root}")
    versions = sorted(d.name for d in root.iterdir() if d.is_dir() and any(d.glob("*.py")))
    available = ", ".join(versions) or "none"
    if version is not None:
        if version in versions:
            return root / version
        raise ScriptsNotFound(f"No eval scripts for version {version!r} in {root} (available: {available})")
    dated = [v for v in versions if _DATED_VERSION.fullmatch(v)]
    if dated:
        return root / dated[-1]
    if len(versions) == 1:
        return root / versions[0]
    if not versions and any(root.glob("*.py")):
        return root
    raise ScriptsNotFound(f"Choose an eval-script version in {root} (available: {available})")


# --------------------------------------------------------------------------- #
# Single‑answer evaluation                                                    #
# --------------------------------------------------------------------------- #


def needs_google_maps(script_path: Union[str, Path]) -> bool:
    """Whether an eval script asks Google Maps, which answers only with a key (``GOOGLE_MAPS_API_KEY``)."""
    return "GoogleMapsTool" in Path(script_path).read_text(encoding="utf-8")


async def _without_google_maps(**_) -> Dict:
    """Stands for an eval script that needs Google Maps while there is no key for it.

    The script itself fails only when it asks Google Maps: after judge requests
    that are wasted then, and not at all for an answer in which it finds no
    address.  So no answer of its task is scored, and none costs anything.
    """
    raise HarnessError(tool_googlemap.NO_KEY)


async def _eval_one_answer(
        eval_fn,
        client,
        task_id: str,
        agent_name: str,
        answer_path: Path,
        cache: CacheFileSys,
        webpage_semaphore: asyncio.Semaphore,
        output_dir: Path,
        script_sha256: Optional[str] = None,
):
    """Evaluate a single answer file and write its result JSON / logs.

    The result records the SHA-256 of the answer file (``answer_sha256``) and
    of the eval script (``eval_script_sha256``, given as ``script_sha256``),
    the framework's default :class:`EvaluatorConfig` settings
    (``evaluator_config``), such as the size limits of the screenshots sent to
    the judge, :data:`mind2web2.results.SCORING_VERSION`
    (``scoring_version``), and the value of
    :data:`mind2web2.results.EVAL_DATE_VARIABLE` (``eval_date``).

    Everything the evaluation logs, including the package's own logging during
    it, goes to the answer's log, ``logs/<timestamp>_<answer>.log`` and
    ``.jsonl`` in the answer's results folder; the result file carries the same
    timestamp.  Returns the result, or the exception that left the answer
    unscored, whose traceback is in the answer's log.
    """

    answer_name = answer_path.name
    log_dir = output_dir / agent_name / task_id / results.answer_base(answer_name) / "logs"
    logger, timestamp = create_logger(answer_name, str(log_dir), enable_console=False)

    result = None
    try:
        # The package's own logging during this evaluation goes to the answer's log
        with logging_to(logger), noted_failures() as failures:
            answer_bytes = answer_path.read_bytes()
            answer_text = answer_bytes.decode("utf-8")
            model = _judge_model(client)
            logger.info(f"Evaluating {agent_name}/{task_id}/{answer_name} ({len(answer_text):,} characters) "
                        f"with the judge {model}",
                        extra={"task_id": task_id, "agent_name": agent_name, "answer_name": answer_name})

            result: Dict = await eval_fn(
                client=client,
                answer=answer_text,
                agent_name=agent_name,
                answer_name=answer_name,
                cache=cache,
                semaphore=webpage_semaphore,
                logger=logger,
                model=model,
            )

            # A judge request that failed for good, or a failure of the environment, leaves the
            # score undetermined, even if the eval script caught the error and carried on.
            if failures:
                raise failures[0]
            usage = result.get("judge_usage") or {}
            if usage.get("failed_requests", 0):
                raise JudgeError(f"{usage['failed_requests']} judge request(s) failed; the answer is not scored")
            result["answer_sha256"] = hashlib.sha256(answer_bytes).hexdigest()  # what the result scored
            result["eval_script_sha256"] = script_sha256  # the script that scored it
            result["evaluator_config"] = EvaluatorConfig().as_dict()  # the defaults the script ran with
            result["scoring_version"] = results.SCORING_VERSION  # the framework logic that scored it
            result["eval_date"] = results.eval_date()  # the date that date-dependent scripts took as today

            rejected = len(usage.get("rejections", []))
            logger.info(f"Final score {float(result['final_score']):.3f}, from {usage.get('requests', 0)} judge "
                        f"requests" + (f" and {rejected} rejected ones" if rejected else ""),
                        extra={"final_score": result.get("final_score")})
    except Exception as exc:
        logger.error(f"Not scored: {type(exc).__name__}: {exc}", exc_info=exc)
        return exc
    finally:
        cleanup_logger(logger)

    try:
        _save_result_json(result, output_dir / agent_name / task_id, timestamp)
    except Exception as exc:
        log.error(f"{task_id}/{answer_name}: the result could not be saved: {exc}", exc_info=exc)
        return exc
    return result


def _judge_model(client) -> str:
    """The model eval scripts are told to use: the client's judge model, if it has one."""
    judge = getattr(client, "judge", None)
    return judge.model if judge is not None else DEFAULT_JUDGE_MODEL


def _reusable_result(result_file: Path, answer_path: Path, client, script_sha256: str,
                     cache: CacheFileSys) -> tuple[Optional[Dict], str]:
    """Return ``(result, "")`` if ``result_file`` scored the current answer under the current settings.

    Otherwise return ``(None, reason)``.  The result must record the SHA-256 of
    the answer file as it is now, the same judge configuration as ``client``
    (``None`` for a client without one), ``script_sha256``, the SHA-256 of the
    eval script, the default :class:`EvaluatorConfig` settings as they are
    now, the current :data:`mind2web2.results.SCORING_VERSION`, and the
    current value of :data:`mind2web2.results.EVAL_DATE_VARIABLE`, as every
    result saved by :func:`_eval_one_answer` does; a result that does not
    record ``eval_date`` counts as made without it.  Settings that an eval
    script passes itself are part of the script, so its SHA-256 covers them.
    And no page that the evaluation used may have been captured again since, or
    be listed in ``cache`` as one to capture again; pages that are no longer in
    ``cache`` do not count.
    """
    try:
        result = json.loads(result_file.read_text(encoding="utf-8"))
        answer_sha256 = hashlib.sha256(answer_path.read_bytes()).hexdigest()
    except (OSError, ValueError) as exc:
        return None, f"its latest result or the answer cannot be read ({exc})"
    if result.get("answer_sha256") != answer_sha256:
        return None, "its latest result is for a different version of the answer, or does not record it"
    judge = getattr(client, "judge", None)
    configured = judge.describe() if judge is not None else None
    if result.get("judge") != configured:
        return None, f"its latest result was judged by {result.get('judge')}, not {configured}"
    if result.get("eval_script_sha256") != script_sha256:
        return None, "its latest result was produced by another version of the eval script, or does not record it"
    if result.get("evaluator_config") != EvaluatorConfig().as_dict():
        return None, ("its latest result was produced with other evaluator settings, such as screenshot limits, "
                      "or does not record them")
    if result.get("scoring_version") != results.SCORING_VERSION:
        return None, "its latest result was produced by another version of the scoring logic, or does not record it"
    if result.get("eval_date") != results.eval_date():
        return None, (f"its latest result was produced with {results.EVAL_DATE_VARIABLE}={result.get('eval_date')}, "
                      f"not {results.eval_date()}")
    for page, version in result.get("pages", {}).items():
        entry = cache.lookup(page) or cache.entry(page)
        if entry is not None and entry.version != version:
            return None, f"{entry.url} has been captured again, or is to be, since its latest result"
    return result, ""


def _save_result_json(result: Dict, agent_task_out_dir: Path, ts: str):
    """Write per‑answer result JSON to disk."""

    answer = result["answer_name"]
    save_dir = agent_task_out_dir / results.answer_base(answer) / "results"
    save_dir.mkdir(parents=True, exist_ok=True)

    with (save_dir / results.result_file_name(ts, answer)).open("w", encoding="utf-8") as fp:
        json.dump(result, fp, ensure_ascii=False, indent=4)


# --------------------------------------------------------------------------- #
# Public API                                                                  #
# --------------------------------------------------------------------------- #


async def evaluate_task(
        client,
        task_id: str,
        agent_name: str,
        answer_dir: Union[str, Path],
        cache_dir: Union[str, Path],
        output_dir: Union[str, Path],
        script_path: Union[str, Path],
        overwrite: bool = False,
        answer_slots: Optional[asyncio.Semaphore] = None,
        webpage_semaphore: Optional[asyncio.Semaphore] = None,
        progress: Optional[tqdm] = None,
) -> List[Dict]:
    """Evaluate an agent's answers to one task with the task's eval script; returns the results of those scored.

    ``client`` is the judge's :class:`~mind2web2.llm_client.LLMClient`.  The
    answers are ``<answer_dir>/<agent_name>/<task_id>/answer_<k>.md``, the
    task's page cache is ``<cache_dir>/<agent_name>/<task_id>/``, and the
    results go to ``<output_dir>/<agent_name>/<task_id>/`` (layout in
    :mod:`mind2web2.results`).

    An answer's latest result is reused, with no judge request, when it scored
    the same answer file with the same judge configuration, eval script,
    default :class:`EvaluatorConfig` settings,
    :data:`mind2web2.results.SCORING_VERSION`, and
    :data:`mind2web2.results.EVAL_DATE_VARIABLE`, and no page that it used has
    been captured again since, for example with ``mind2web2 review``; with
    ``overwrite``, it never is.  Before an answer is evaluated, its earlier
    results move to ``results/superseded/``.

    ``answer_slots`` bounds the answers evaluated at once (by default
    :data:`DEFAULT_MAX_CONCURRENT_ANSWERS`), and ``webpage_semaphore`` the pages
    captured live at once (by default 5); pass the same ones for several tasks
    to bound them together.  ``progress`` is advanced once per answer; without
    it, the task shows its own bar.

    Each answer's outcome is logged to the ``mind2web2.eval_runner`` logger: at
    INFO its score, at ERROR why it could not be scored and where its log is,
    and at DEBUG that its earlier result was reused.

    Live captures use the browser shared through
    :func:`mind2web2.pages.shared_browser`, or else one browser for the task
    that is stopped at its end (:func:`mind2web2.pages.browser_for_run`).
    """
    answer_root = Path(answer_dir) / agent_name / task_id
    output_root = Path(output_dir)
    if not answer_root.exists():
        log.warning(f"{task_id}: no answers at {answer_root}")
        return []

    answer_paths = [a.path for a in list_answer_files(answer_root)]
    ignored = sorted(p.name for p in answer_root.iterdir()
                     if p.is_file() and p.suffix == ".md" and answer_run(p.name) is None)
    if ignored:
        log.warning(f"{task_id}: ignoring files not named answer_<k>.md: {ignored}")
    if not answer_paths:
        log.warning(f"{task_id}: no answer_<k>.md files in {answer_root}")
        return []

    try:
        eval_fn = load_eval_script(script_path)
        if needs_google_maps(script_path) and not tool_googlemap.key():
            eval_fn = _without_google_maps
        script_sha256 = hashlib.sha256(Path(script_path).read_bytes()).hexdigest()
        cache = CacheFileSys(Path(cache_dir) / agent_name / task_id)
    except Exception as exc:
        log.error(f"{task_id}: its eval script or page cache cannot be loaded: {type(exc).__name__}: {exc}",
                  exc_info=exc, extra={"task_id": task_id})
        raise

    answer_slots = answer_slots or asyncio.Semaphore(DEFAULT_MAX_CONCURRENT_ANSWERS)
    webpage_semaphore = webpage_semaphore or asyncio.Semaphore(5)

    async def process(answer_path: Path) -> Union[Dict, Exception]:
        """Score one answer; returns its result, or the exception that left it unscored."""
        name = f"{task_id}/{answer_path.name}"
        context = {"task_id": task_id, "agent_name": agent_name, "answer_name": answer_path.name}
        # The answer folder keeps a copy of the answer (and its metadata) next to
        # its results, so that metrics can be computed from the results folder alone.
        answer_folder = output_root / agent_name / task_id / results.answer_base(answer_path.name)
        async with answer_slots:
            try:
                result = await reuse_or_evaluate(answer_path, answer_folder, name, context)
            except Exception as exc:  # also a failure to prepare the answer folder: this answer only
                log.error(f"{name}: not scored: evaluating it raised {type(exc).__name__}: {exc}",
                          exc_info=exc, extra=context)
                return exc
        if isinstance(result, dict):
            log.info(f"{name}: {float(result['final_score']):.3f}",
                     extra={**context, "final_score": result.get("final_score")})
        else:
            reason = (str(result).splitlines() or [""])[0][:300]
            log.error(f"{name}: not scored ({type(result).__name__}: {reason}); "
                      f"see its log in {answer_folder / 'logs'}", extra={**context, "reason": str(result)})
        return result

    async def reuse_or_evaluate(answer_path: Path, answer_folder: Path, name: str,
                                context: dict) -> Union[Dict, Exception]:
        """The answer's reusable latest result, else the outcome of evaluating it (a result or an exception)."""
        answer_folder.mkdir(parents=True, exist_ok=True)

        def copy_answer() -> None:
            for src in (answer_path, metadata_path(answer_path)):
                if src.exists():
                    shutil.copyfile(src, answer_folder / src.name)
                else:  # a deleted metadata file must not live on in its copy
                    (answer_folder / src.name).unlink(missing_ok=True)

        result_dir = answer_folder / "results"
        latest = results.latest_result_file(result_dir)
        if latest and not overwrite:
            result, reason = _reusable_result(latest, answer_path, client, script_sha256, cache)
            if result is not None:
                copy_answer()
                log.debug(f"{name}: {float(result['final_score']):.3f} (earlier result reused)",
                          extra={**context, "final_score": result.get("final_score"), "result_file": str(latest)})
                return result
            log.debug(f"{name}: evaluating again, since {reason}", extra=context)

        # Earlier results move aside first, so that a failed evaluation leaves
        # the answer without a result instead of an outdated one.
        results.supersede_results(result_dir)
        copy_answer()
        return await _eval_one_answer(eval_fn, client, task_id, agent_name, answer_path, cache,
                                      webpage_semaphore, output_root, script_sha256)

    async def process_and_advance(answer_path: Path) -> Union[Dict, Exception]:
        result = await process(answer_path)
        bar.update(1)
        return result

    bar = progress if progress is not None else tqdm(total=len(answer_paths), desc=task_id, unit="answer")
    try:
        async with browser_for_run():
            outcomes = await asyncio.gather(*(process_and_advance(path) for path in answer_paths))
    finally:
        if progress is None:
            bar.close()
    scored = [outcome for outcome in outcomes if isinstance(outcome, dict)]
    log.debug(f"{task_id}: {len(scored)} of {len(answer_paths)} answers scored",
              extra={"task_id": task_id, "scored": len(scored), "answers": len(answer_paths)})
    return scored


async def evaluate_tasks(
        client,
        agent_name: str,
        scripts: Mapping[str, Union[str, Path]],
        *,
        answer_dir: Union[str, Path],
        cache_dir: Union[str, Path],
        output_dir: Union[str, Path],
        overwrite: bool = False,
        max_concurrent_answers: int = DEFAULT_MAX_CONCURRENT_ANSWERS,
        max_live_pages: int = 5,
) -> Dict[str, List[Dict]]:
    """Evaluate the answers of several tasks with :func:`evaluate_task`, ``max_concurrent_answers`` at a time.

    ``scripts`` maps each task ID to its eval script.  Answers are started in
    the order of ``scripts``, so that the answers of one task, which often cite
    the same pages, are evaluated around the same time and share the judge's
    prompt cache.  Returns, in the same order, each task's results as
    :func:`evaluate_task` returns them; a task whose evaluation raised is logged
    and maps to an empty list.  All tasks share one browser, which captures at
    most ``max_live_pages`` pages at once, and one progress bar over their
    answers.
    """
    answer_slots = asyncio.Semaphore(max_concurrent_answers)
    webpage_semaphore = asyncio.Semaphore(max_live_pages)
    counts = {task_id: len(list_answer_files(Path(answer_dir) / agent_name / task_id)) for task_id in scripts}

    async def evaluate_one(task_id: str) -> List[Dict]:
        try:
            return await evaluate_task(
                client=client, task_id=task_id, agent_name=agent_name, answer_dir=answer_dir,
                cache_dir=cache_dir, output_dir=output_dir, script_path=scripts[task_id], overwrite=overwrite,
                answer_slots=answer_slots, webpage_semaphore=webpage_semaphore, progress=bar)
        except Exception:  # evaluate_task logged why its script or cache could not be loaded
            bar.update(counts[task_id])
            return []

    async with browser_for_run(max_live_pages):
        with tqdm(total=sum(counts.values()), desc="Evaluating", unit="answer") as bar:
            return dict(zip(scripts, await asyncio.gather(*(evaluate_one(task_id) for task_id in scripts))))
