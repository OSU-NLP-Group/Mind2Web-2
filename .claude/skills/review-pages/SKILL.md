---
name: review-pages
description: Get the webpages that an agent's answers cite ready for the evaluation. Finds the captured pages that show a CAPTCHA, a login, or an error, and has them captured again. Use it before `mind2web2 evaluate`, or when pages of a cache are missing or broken.
argument-hint: <agent_name>
---

Read `docs/page-review.md`, and follow the steps in its section "For coding agents" for the agent `$ARGUMENTS`. If no agent is named, take the one that the person means from the folders in `answers/`, or ask.

The commands are `uv run mind2web2 pages ...`; `uv run mind2web2 pages --help` lists them.
