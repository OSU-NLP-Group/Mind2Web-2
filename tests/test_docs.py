"""The documentation's links lead somewhere, and its commands exist."""
from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest

from mind2web2.cli import build_parser

ROOT = Path(__file__).parent.parent
DOCUMENTS = [ROOT / "README.md", ROOT / "CLAUDE.md", ROOT / "AGENTS.md", ROOT / "eval_scripts" / "README.md",
             *sorted(ROOT.glob("docs/*.md")), *sorted(ROOT.glob("mind2web2/**/CLAUDE.md")),
             *sorted(ROOT.glob(".claude/skills/*/SKILL.md"))]


def anchors(document: Path) -> set[str]:
    """The names under which GitHub makes the headings of ``document`` available."""
    text = re.sub(r"```.*?```", "", document.read_text(encoding="utf-8"), flags=re.DOTALL)
    headings = re.findall(r"^#+ (.+)$", text, flags=re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-") for heading in headings}


@pytest.mark.parametrize("document", DOCUMENTS, ids=lambda path: str(path.relative_to(ROOT)))
def test_links_lead_to_files_and_headings_that_exist(document):
    text = document.read_text(encoding="utf-8")
    for link in re.findall(r"\]\(([^)\s]+)\)|src=\"([^\"]+)\"", text):
        target, _, anchor = "".join(link).partition("#")
        if target.startswith(("http://", "https://")):
            continue
        file = (document.parent / target).resolve() if target else document
        assert file.exists(), f"{link} does not exist"
        assert not anchor or anchor in anchors(file), f"{link} names no heading"


@pytest.mark.parametrize("document", DOCUMENTS, ids=lambda path: str(path.relative_to(ROOT)))
def test_commands_exist_with_their_options(document):
    text = document.read_text(encoding="utf-8").replace("\\\n", " ")
    blocks = "\n".join(re.findall(r"```bash\n(.*?)```", text, flags=re.DOTALL))
    commands = re.findall(r"^(?:uv run )?mind2web2 (.+)$", blocks, flags=re.MULTILINE)
    commands += re.findall(r"`(?:uv run )?mind2web2 ([a-z]+(?: [a-z]+)? <agent_name>[^`]*)`", text)
    for command in commands:
        build_parser().parse_args(shlex.split(re.sub(r"<(\w+)>", r"\1", command), comments=True))
