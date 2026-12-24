"""Settings of the framework that affect scores and are the same for every eval script."""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class EvaluatorConfig:
    """How checks are decided, and how much of a page the judge sees.

    A check is decided by the majority of ``votes`` judge requests; voting
    stops as soon as one side has it, so three votes usually take two requests.

    Page text is cut off after ``max_text_bytes`` bytes of UTF-8.  A token
    covers about four bytes, of English as of Chinese, so 400,000 bytes are
    about 100,000 tokens.  A screenshot is scaled down to ``image_max_width``
    pixels wide and split into parts of at most ``image_part_height`` pixels,
    each overlapping the previous one by ``image_part_overlap`` pixels: a part
    of 1100 by 2000 pixels is within the size that OpenAI's models read at
    ``detail: "high"`` without scaling it down, while a whole long screenshot
    would be scaled down until its text is hard to read.  At most
    ``image_max_parts`` parts are sent per screenshot, so the judge sees the
    top 9,600 pixels of a long page.  With these limits a request stays below
    the 272,000 input tokens from which OpenAI charges twice the price.
    """

    votes: int = 3
    max_text_bytes: int = 400_000
    image_max_width: int = 1100
    image_part_height: int = 2000
    image_part_overlap: int = 100
    image_max_parts: int = 5
    jpeg_quality: int = 85

    def __post_init__(self) -> None:
        if self.votes < 1 or self.votes % 2 == 0:
            raise ValueError(f"votes must be odd, so that a check always has a majority; got {self.votes}")

    @property
    def image_max_height(self) -> int:
        """How much the judge sees of a long screenshot that is ``image_max_width`` pixels wide, in pixels from its top."""
        return self.image_part_height + (self.image_max_parts - 1) * (self.image_part_height - self.image_part_overlap)

    def as_dict(self) -> dict:
        """The settings by name, as recorded in each evaluation result."""
        return asdict(self)
