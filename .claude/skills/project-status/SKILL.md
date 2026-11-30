---
name: project-status
description: Refresh STATUS.md, the one-page project status and next item. Use after landing a feature or fix, after a commit or merge, when a design-log decision or next action changes, when a blocker clears, or when the user asks "where are we" or "what's next".
---

# Update STATUS.md

`STATUS.md` at the repo root is the one page someone reads to pick up the project. It must stay **short (under about 45 lines), plain, and true**.

## Steps

1. Read `STATUS.md`, and note the `Last commit` hash it records.
2. See what changed since then:
   - `git log --oneline <last-hash>..HEAD`
   - `git status --short`
   - the `## Next actions` and `## Open questions` sections of `docs/design-log.md`, plus any new `D<n>` entries
3. Update only the sections that changed:
   - **Updated** line: today's date and the current `HEAD` hash and subject.
   - **Where we are:** one bold sentence for the phase, plus at most one more sentence.
   - **Works today:** move an item here only once it is merged and tested.
   - **Not proven yet:** built, but not checked against real services or real data.
   - **Blocked on:** external inputs only (client, owner decisions). Remove an item as soon as it clears.
   - **Next up:** at most 3 numbered items, with the current priority first and marked `←`. Keep the "Not blocked, can start now" line if item 1 is blocked.
4. Keep `docs/design-log.md` → `## Next actions` consistent: tick `[x]` anything finished, and add new actions there too.
5. Show the user the diff in 2–3 lines. Don't commit unless asked.

## Rules

- One line per bullet. No paragraphs, no history; the design log and git hold those.
- Write for someone new to the project: say what a thing does, not just its D-number.
- Never claim something works without evidence (tests, a measured run or a merged commit). If unsure, put it under "Not proven yet".
- English only.
