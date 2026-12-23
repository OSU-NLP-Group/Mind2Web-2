"""The API of eval scripts: build a rubric tree, extract what an answer says, and verify it.

A script creates one :class:`Evaluator` per answer::

    evaluator = Evaluator()
    root = evaluator.initialize(task_id="...", client=client, answer=answer, ...)
    event = await evaluator.extract("Extract the event the answer names.", Event)
    leaf = evaluator.add_leaf(id="date", desc="The event's date is correct.", parent=root, critical=True)
    await evaluator.verify(f"The event is on {event.date}.", leaf, sources=event.url)
    return evaluator.get_summary()
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple, Type, Union

from pydantic import BaseModel

from .eval_toolkit import Extractor, Verifier, create_evaluator
from .llm_client.judge import DEFAULT_JUDGE_MODEL
from .verification_tree import AggregationStrategy, VerificationNode

#: What a claim is verified against: one URL, several, or nothing.
Sources = Union[str, Sequence[str], None]


class Evaluator:
    """Evaluates one answer: holds its rubric tree, and extracts and verifies with the LLM judge.

    The tree is built with :meth:`add_parallel`, :meth:`add_sequential`,
    :meth:`add_leaf`, and :meth:`add_custom_node`, each under ``parent``, by
    default the root.  A node id that is already taken gets a number appended.
    """

    def __init__(self) -> None:
        self.root: Optional[VerificationNode] = None
        self.extractor: Optional[Extractor] = None
        self.verifier: Optional[Verifier] = None
        self._summary: Dict[str, Any] = {}  # the fields of the summary known from the start
        self._info: Dict[str, List[Dict[str, Any]]] = {"extraction": [], "ground_truth": [], "custom": []}
        self._used_node_ids: set[str] = set()

    async def close(self) -> None:
        """Stop the browser this evaluator created for live captures, if it created one.

        A browser that was passed in, or shared through
        :func:`mind2web2.pages.shared_browser`, keeps running: its creator stops it.
        """
        if self.extractor:
            await self.extractor.pages.close()

    def initialize(
            self,
            task_id: str,
            strategy: AggregationStrategy = AggregationStrategy.PARALLEL,
            agent_name: Optional[str] = None,
            answer_name: Optional[str] = None,
            **evaluator_kwargs: Any,
    ) -> VerificationNode:
        """Prepare the evaluation of one answer; returns the root of its rubric tree.

        ``strategy`` is how the root combines its children.  The other keyword
        arguments, such as ``client``, ``answer``, and ``global_cache``, are
        those of :func:`mind2web2.eval_toolkit.create_evaluator`.
        """
        evaluator_kwargs.setdefault("task_description", f"Evaluation for {task_id}")
        self.root = VerificationNode(id="root", desc=evaluator_kwargs["task_description"], strategy=strategy)
        self._used_node_ids.add("root")
        self.extractor, self.verifier = create_evaluator(**evaluator_kwargs)

        # An LLMClient sends every request to its judge, whatever model the eval script names
        judge = getattr(evaluator_kwargs.get("client"), "judge", None)
        default_model = evaluator_kwargs.get("default_model", DEFAULT_JUDGE_MODEL)
        self._summary = {
            "agent_name": agent_name or "unknown_agent",
            "answer_name": answer_name or "unknown_answer",
            "judge_model": judge.model if judge else evaluator_kwargs.get("verify_model") or default_model,
            "extract_model": judge.model if judge else evaluator_kwargs.get("extract_model") or default_model,
            "judge": judge.describe() if judge else None,
        }
        return self.root

    # ------------------------------------------------------------------ the rubric tree

    def _add(self, id: str, parent: Optional[VerificationNode], **fields: Any) -> VerificationNode:
        unique_id, number = id, 0
        while unique_id in self._used_node_ids:
            number += 1
            unique_id = f"{id}_{number}"
        node = VerificationNode(id=unique_id, **fields)
        (parent or self.root).add_node(node)
        self._used_node_ids.add(unique_id)
        return node

    def add_parallel(self, id: str, desc: str, parent: Optional[VerificationNode] = None,
                     **kwargs: Any) -> VerificationNode:
        """Add a node whose children are scored independently of each other."""
        return self._add(id, parent, desc=desc, strategy=AggregationStrategy.PARALLEL, **kwargs)

    def add_sequential(self, id: str, desc: str, parent: Optional[VerificationNode] = None,
                       **kwargs: Any) -> VerificationNode:
        """Add a node whose children depend on each other: after the first that is not fully passed, the rest count as 0."""
        return self._add(id, parent, desc=desc, strategy=AggregationStrategy.SEQUENTIAL, **kwargs)

    def add_leaf(self, id: str, desc: str, parent: Optional[VerificationNode] = None, critical: bool = False,
                 score: float = 0.0, status: str = "initialized", **kwargs: Any) -> VerificationNode:
        """Add a leaf, whose outcome :meth:`verify` then writes into it."""
        if score not in (0.0, 1.0):
            raise ValueError(f"Leaf nodes must have binary scores (0.0 or 1.0), got {score}")
        return self._add(id, parent, desc=desc, critical=critical, score=score, status=status, **kwargs)

    def add_custom_node(self, result: bool, id: str, desc: str, parent: Optional[VerificationNode] = None,
                        critical: bool = True) -> VerificationNode:
        """Add a leaf whose outcome the script determined itself, without the judge.

        Examples::

            evaluator.add_custom_node(info.name is not None, "name_given", "The answer names an advisor", parent=root)
            evaluator.add_custom_node(200 <= total <= 600, "within_budget", "The total is within the budget")
        """
        return self._add(id, parent, desc=desc, critical=critical, score=1.0 if result else 0.0,
                         status="passed" if result else "failed")

    # ------------------------------------------------------------------ information kept with the result

    def add_ground_truth(self, gt_info: dict, gt_type: str = "ground_truth") -> None:
        """Keep reference information about the task with the result."""
        self._info["ground_truth"].append({gt_type: gt_info})

    def add_custom_info(self, info: dict, info_type: str = "custom", info_name: Optional[str] = None) -> None:
        """Keep any other information with the result, under ``info_name``, or else ``info_type``."""
        self._info["custom"].append({info_name or info_type: info})

    # ------------------------------------------------------------------ the judge

    async def extract(
            self,
            prompt: str,
            template_class: Type[BaseModel],
            extraction_name: str = "extraction",
            source: Optional[str] = None,
            additional_instruction: Optional[str] = None,
            use_screenshot: bool = True,
    ) -> BaseModel:
        """Fill in ``template_class`` as ``prompt`` says, from the answer, or from the page at ``source``.

        The result is kept with the evaluation's result as ``extraction_name``.
        If the page is unavailable, its fields are empty (see
        :func:`mind2web2.eval_toolkit.empty_extraction`).
        """
        if not self.extractor:
            raise ValueError("Evaluator not initialized. Call initialize() first.")
        result = await self.extractor.extract(prompt, template_class, source,
                                              additional_instruction=additional_instruction,
                                              use_screenshot=use_screenshot)
        self._info["extraction"].append({extraction_name: result.model_dump()})
        return result

    async def verify(
            self,
            claim: str,
            node: Optional[VerificationNode],
            sources: Sources = None,
            *,
            extra_prerequisites: Optional[List[VerificationNode]] = None,
            additional_instruction: Optional[str] = None,
            use_screenshot: bool = True,
    ) -> bool:
        """Have the judge verify ``claim``, write the outcome into ``node``, and return it.

        With ``sources``, the claim holds if one of these pages supports it; a
        page that cannot be loaded does not.  Without them (``None`` or an empty
        list), the judge decides whether the claim is correct by itself, given
        the task and the answer.

        A node whose outcome cannot matter any more is skipped, without asking
        the judge, and counts as failed.  That is the case once a leaf it
        depends on has failed or was skipped: a leaf below a critical sibling
        of the node or of one of its ancestors, below an earlier sibling under
        a sequential parent, or below one of ``extra_prerequisites``.

        Raises :class:`~mind2web2.llm_client.JudgeError` if a judge request
        failed for good, or the evaluation environment did; the answer then
        cannot be scored.
        """
        if not self.verifier:
            raise ValueError("Evaluator not initialized. Call initialize() first.")
        urls = _source_urls(sources)
        if node is not None:
            failed = self._failed_prerequisite(node, extra_prerequisites or [])
            if failed is not None:
                node.score, node.status = 0.0, "skipped"
                node.evidence = {"claim": claim, "sources": urls, "checks": [], "skipped_because": failed.id}
                self.verifier.logger.info(
                    f"Check {node.id} skipped: check {failed.id}, which it depends on, did not pass",
                    extra={"node_id": node.id, "claim": claim, "skipped_because": failed.id})
                return False

        checks = await self.verifier.verify(claim, urls, additional_instruction=additional_instruction,
                                            use_screenshot=use_screenshot, node_id=node.id if node else None)
        passed = any(check["passed"] for check in checks)
        if node is not None:
            node.score, node.status = (1.0, "passed") if passed else (0.0, "failed")
            node.evidence = {"claim": claim, "sources": urls, "checks": checks}
        return passed

    async def batch_verify(
            self,
            claims_and_sources: Sequence[Tuple[str, Sources, Optional[VerificationNode], Optional[str]]],
            **kwargs: Any,
    ) -> List[bool]:
        """Verify several claims at once; each is given as ``(claim, sources, node, additional_instruction)``.

        ``kwargs`` are passed to every :meth:`verify`.  Whether a node is
        skipped is decided when the batch starts, so claims that depend on each
        other belong in separate batches.
        """
        outcomes = await asyncio.gather(
            *(self.verify(claim, node, sources, additional_instruction=instruction, **kwargs)
              for claim, sources, node, instruction in claims_and_sources),
            return_exceptions=True)  # so that no check is still running when an error is raised
        for outcome in outcomes:
            if isinstance(outcome, BaseException):
                raise outcome
        return outcomes

    def _failed_prerequisite(self, node: VerificationNode,
                             extra: Sequence[VerificationNode]) -> Optional[VerificationNode]:
        """A failed or skipped leaf that ``node`` depends on, as :meth:`verify` describes, or ``None``."""
        if any(other is node for other in extra):
            raise ValueError("A node cannot depend on itself.")
        prerequisites = list(extra)
        path = _path(self.root, node)
        for parent, child in reversed(list(zip(path, path[1:]))):  # from the node up to the root
            earlier = parent.strategy is AggregationStrategy.SEQUENTIAL
            for sibling in parent.children:
                if sibling is child:
                    earlier = False
                elif sibling.critical or earlier:
                    prerequisites.append(sibling)
        return next((leaf for prerequisite in prerequisites for leaf in _leaves(prerequisite)
                     if leaf.status in ("failed", "skipped")), None)

    # ------------------------------------------------------------------ the result

    def score(self) -> float:
        """The answer's score as of now, computed from the outcomes of the leaves."""
        return self.root.compute_score() if self.root else 0.0

    def get_summary(self) -> dict:
        """The result of the evaluation, as ``evaluate_answer`` returns it, once every leaf has its outcome."""
        if not self.root:
            raise ValueError("Evaluator not initialized. Call initialize() first.")
        score = self.root.compute_score(mutate=True)
        depths = list(_depths(self.root))
        return {
            **self._summary,
            "final_score": score,
            "judge_usage": self.extractor.usage.as_dict(),
            "pages": self.extractor.pages.versions,
            "eval_breakdown": [{
                "info": [*self._info["extraction"], *self._info["ground_truth"], *self._info["custom"]]
                        or [{"no_info": "No information recorded"}],
                "verification_tree": self.root.model_dump(),
            }],
            "tree_statistics": {"depth": max(depths), "total_nodes": len(depths),
                                "leaf_nodes": len(list(_leaves(self.root)))},
        }


def _source_urls(sources: Sources) -> List[str]:
    """``sources`` as a list; a missing URL in it stays, as an empty one, since it cannot support the claim."""
    if sources is None:
        return []
    if isinstance(sources, str):
        return [sources]
    return [str(url) if url else "" for url in sources]


def _leaves(node: VerificationNode) -> Iterator[VerificationNode]:
    if not node.children:
        yield node
    for child in node.children:
        yield from _leaves(child)


def _depths(node: VerificationNode, depth: int = 0) -> Iterator[int]:
    """The depth of every node in the tree below ``node``, which is at ``depth``."""
    yield depth
    for child in node.children:
        yield from _depths(child, depth + 1)


def _path(node: VerificationNode, target: VerificationNode) -> List[VerificationNode]:
    """The nodes from ``node`` down to ``target``, or nothing if it is not below ``node``."""
    if node is target:
        return [node]
    for child in node.children:
        if below := _path(child, target):
            return [node, *below]
    return []
