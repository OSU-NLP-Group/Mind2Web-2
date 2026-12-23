"""The rubric tree of an answer, and how the outcomes of its leaves combine into a score."""
from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator


class AggregationStrategy(str, Enum):
    """How a parent node combines its children (see :meth:`VerificationNode.compute_score`)."""

    PARALLEL = "parallel"
    SEQUENTIAL = "sequential"


class VerificationNode(BaseModel):
    """One evaluation item in a rubric tree.

    ``evidence`` records what decided a leaf that :meth:`Evaluator.verify
    <mind2web2.evaluator.Evaluator.verify>` checked, and is ``None`` on every
    other node (aggregating nodes, custom nodes) and in results saved before it
    was recorded.  It never affects the score.  Its keys:

    - ``claim``: the claim verified; ``sources``: the URLs it was verified against (empty for none).
    - ``checks``: one record per page checked, or the only one of a claim without sources: ``url`` (``None``
      without a source), ``passed``, ``votes``, ``reasoning`` (of a vote that decided), and, for a page that is
      unavailable, a ``note`` instead of votes.  Once a source supports the claim, the others are not checked.
    - ``skipped_because``: the id of the prerequisite whose failure skipped the check, either before it was
      verified or, after it was verified, when its sequential parent counted it as 0 (see :meth:`compute_score`).
    """

    id: str
    desc: str
    critical: bool = False
    score: float = 0.0
    status: Literal["passed", "failed", "partial", "skipped", "initialized"] = "initialized"
    strategy: AggregationStrategy = AggregationStrategy.PARALLEL
    children: List["VerificationNode"] = Field(default_factory=list)
    evidence: Optional[Dict[str, Any]] = None

    @field_validator("score")
    @classmethod
    def _score_in_range(cls, v: float) -> float:
        assert 0.0 <= v <= 1.0, "Score must lie in [0.0, 1.0]"
        return v

    @field_validator("status")
    @classmethod
    def _status_matches_score(cls, v: str, info) -> str:
        score = info.data.get("score")
        if score is None:
            return v
        if v == "passed":
            assert score == 1.0
        elif v == "partial":
            assert 0.0 < score < 1.0
        elif v in ("failed", "skipped"):
            assert score == 0.0
        return v

    def add_node(self, node: "VerificationNode") -> None:
        """Append ``node`` as the last child; the children of a critical node must be critical, too."""
        assert isinstance(node, VerificationNode), "Child must be a VerificationNode"
        assert node is not self, "A node cannot be its own child"
        if self.critical and not node.critical:
            raise ValueError(f"Critical node '{self.id}' cannot have non-critical child '{node.id}'. "
                             f"All children of critical nodes must also be critical.")
        self.children.append(node)

    @property
    def aggregated_score(self) -> float:
        """The node's score as of now, as :meth:`compute_score` returns it."""
        return self.compute_score()

    def compute_score(self, *, mutate: bool = False) -> float:
        """The node's score, computed from the outcomes of the leaves below it.

        A leaf scores 1 if it passed, else 0.  Any other node scores 0 if one of
        its critical children does not score 1, and otherwise the average of its
        non-critical children, or 1 if it has none.  Under a ``SEQUENTIAL`` node,
        the children after the first that does not score 1 count as 0.

        With ``mutate``, the scores and statuses of this node and of all nodes
        below it are written into the tree, which includes setting the children
        that count as 0 to ``skipped``.  So use it only once every leaf has its
        outcome.
        """
        if not self.children:
            return self.score
        scores = [child.compute_score(mutate=mutate) for child in self.children]

        if self.strategy is AggregationStrategy.SEQUENTIAL:
            imperfect = next((i for i, score in enumerate(scores) if score < 1.0), len(scores))
            for i in range(imperfect + 1, len(scores)):
                scores[i] = 0.0
                if mutate:
                    self.children[i]._count_as_skipped(because=self.children[imperfect].id)

        critical = [score for score, child in zip(scores, self.children) if child.critical]
        others = [score for score, child in zip(scores, self.children) if not child.critical]
        if any(score < 1.0 for score in critical):
            total = 0.0
        else:
            total = sum(others) / len(others) if others else 1.0

        if mutate:
            self.score = total
            if total == 1.0:
                self.status = "passed"
            elif total > 0.0:
                self.status = "partial"
            else:
                self.status = "failed" if any(child.status == "failed" for child in self.children) else "skipped"
        return total

    def _count_as_skipped(self, because: str) -> None:
        self.score, self.status = 0.0, "skipped"
        if self.evidence is not None and not self.evidence.get("skipped_because"):
            self.evidence = {**self.evidence, "skipped_because": because}
