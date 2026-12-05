---
id: teach
version: 0.1.0
requires-template: >=2.8.0
tools: claude-code, codex, copilot, gemini, cursor
license: MIT
contains-code: no
---

# teach — lessons and slides

## Contents

The two teaching skills the template used to carry itself: `act-teach` (short Markdown lessons with exercises and a
learning record, on the project's own code where possible) and `act-slides` (a slide deck about the project as
versioned Markdown, exported to HTML or PDF). The skills keep their names. A template that still has them gets
these copies instead of its own; one that no longer has them gets them added. The package also carries the setting
`teach-lessons` and extends the template skill `act-audit-docs` with the check of the versioned lessons. The package
contains no code.

## settings

- teach-lessons: Where does act-teach keep its lessons: local (default, under .act-local/learn/<topic>/ in language-chat, not versioned) or docs (under docs/learn/<topic>/ in language-docs, versioned and checked by act-audit-docs; the learning record stays local)?
