# AGENTS.md

Rules for every AI agent (Claude, Gemini, Codex, Copilot, etc.) working in this repo.

## Rules

1. **One writer per branch.** Only one agent edits a given branch at a time. If another agent is working on a branch, do not commit to it — make your own branch.
2. **Follow [ROADMAP.md](ROADMAP.md)** (current milestone under 'Now'). [PLAN.md](PLAN.md) is history. **Start no new work until the human asks for it,** also when it is in ROADMAP.md.
3. **Never modify data splits.** Train/validation/test splits are fixed once created. Do not regenerate, reshuffle, re-seed, move, or edit them. If a split looks wrong, stop and tell the human.
4. **Log choices in DECISIONS.md.** Any non-obvious choice (model, hyperparameter, library, threshold, data format, metric) gets a dated entry in [DECISIONS.md](DECISIONS.md) with what was chosen and why. **The human decides, and the reason is written in the human's own words,** quoted. If the human gave no reason, ask for it; never make one up.
5. **Keep the logs short.** Each PR has one short entry in [PROGRESS.md](PROGRESS.md): done, next, blockers.
6. **The builder runs the loop:** propose, build, review, fix, wait for CI, ask. **No agent merges without the human's explicit yes to that PR.** Claude Code builds and calls Codex for the review from the command line ([The loop](#the-loop)). The human never carries messages between agents. The reviewer only comments: it never edits files or commits.
7. **One review per PR, by an agent that did not build it.** No extra reviewer subagents.
8. **Sync before editing.** Run `git pull --ff-only` before editing an existing branch; the human may have pushed to it.
9. **Historical plans are frozen; ROADMAP.md is living.** PLAN.md and merged specs are frozen; later changes go to the spec and DECISIONS.md. ROADMAP.md is living: phase changes ('Now') and targets are updated there by PR.
10. **New specs start from [docs/specs/TEMPLATE.md](docs/specs/TEMPLATE.md).** Fill every required heading.
11. **No "cosmetic" visual flaws.** In rendering or dataset PRs, any visual flaw seen in a sample (overlap, clipping, covered text, odd spacing) is a finding to report and fix, never "cosmetic", unless the human says so.
12. **Every task starts as a GitHub issue.** One issue can have several small PRs; the last one says "Closes #N".
13. **Reviews feed the Lessons.** When a review reveals a repeatable mistake, the PR that fixes it adds one line to [Lessons](#lessons).

## The human decides

**Before every change,** give the human these four things, then wait for the decision:

1. the problem;
2. 2 or 3 options;
3. the trade-offs of each;
4. your recommendation.

Fixing a review finding or a CI failure inside a change that the human has decided on needs no new proposal, unless it changes what was decided.

**These always need an explicit yes of their own.** A yes to one of them, or to a change, is not a yes to another:

- merging a PR;
- starting the next milestone;
- using the remaining Colab units. **The budget is $0:** never propose a paid service;
- publishing anything public: a release, a package, a model, the Space, a video; renaming the GitHub repo or anything on Hugging Face. Issues, and the branch and PR of a change that the human has decided on, are not in this list;
- deleting data;
- anything that touches final data. **Final stays locked.**

**GPU:** the Mac first, then Kaggle's free weekly GPU through its CLI. Kaggle kernels and datasets are private, and get only public benchmark images whose terms allow it: never the private real-site screenshots, never final data. The Kaggle token is never printed, logged or committed.

**Reports to the human** have 10 lines or fewer, in plain words: what works, what to look at (a picture or a link), one recommendation, one question. A proposal may be longer.

## The loop

1. **Propose,** and wait for the human's decision ([The human decides](#the-human-decides)).
2. **Build** on a branch, in small PRs. Write the test first for a behaviour bug. Run `uv run ruff check` and the tests that the change affects.
3. **Open the PR** and push. CI runs lint and the fast tests.
4. **Review:** run Codex read-only on the PR's exact head, for example `codex exec -s read-only -o <file> "<what to check>"`, with the Code Review Rules below. Post its findings as one PR comment that starts with `Reviewed <full SHA>`.
5. **Fix every P1 and P2.** If a finding is wrong, answer it in a PR comment with the evidence. Only a P1 needs a re-check.
6. **Ask for the merge** when CI is green on the exact head: show the human the PR, and stop.
7. **Merge only after the human's explicit yes:** `gh pr merge N --squash --match-head-commit <full SHA>`.

**The full suite runs once per milestone,** before the report to the human: add the label `milestone` to the milestone's last PR, or start the CI workflow by hand. It must be green before the milestone is called finished. A CI rerun that passes is reported as a rerun.

## Code Review Rules

**Severity.** Every finding has one:

- **P1:** it can make a reported result wrong, or lets final data be read, scored or disclosed where the spec does not allow it. Fixed before merge, and re-checked.
- **P2:** any other real defect: wrong behaviour, a requirement of the issue or spec that is not met, a blinding leak, or a claim without evidence. Fixed before merge.
- **P3:** an improvement that is not a defect. Optional.

**Check on every PR:**

- **Final data:** the [Phase 2 spec](docs/specs/phase2-baselines.md), "Dev and final portions", says what is allowed.
  - **Before the unlock,** dev files, code, tests and output disclose no final item (file, URL, domain, page name or id), and every runner refuses final items. Tests use synthetic names.
  - **The spec's exceptions are not findings:** the split builder sees every item in its staging folder, the capture writes final pages to the final folder, and the two final lists (never real-clean URLs) are committed at the unlock.
  - **After the unlock,** scoring final data goes through the unlock check.
  - **The reviewer** uses committed files and synthetic inputs only, and never opens final data.
- **Blinding:** when a PR touches the human review, apply Lesson 9 to every file and every message the blinded person gets.
- **Claim only what was measured** (Lesson 4): each number, cause and "verified" in the diff and the PR text has evidence behind it. Projections are labelled, and what was not tested is listed. The review itself follows the same rule.

## Project basics

- Python 3.11, managed with [uv](https://docs.astral.sh/uv/). Install: the full group sync in [Lessons](#lessons) 1. Run tests: `uv run pytest`, or `uv run pytest -n auto` to use every core.
- **Lint before pushing: run exactly `uv run ruff check`**, with no paths and no other flags. That is the command CI runs, with the same pinned ruff (the `dev` group in `uv.lock`) and the same file set, notebooks (`.ipynb`) included. Linting only some folders misses files that CI checks.
- The project was called PromptShield until v0.1. Code lives in `src/injectsamau/`. Tests live in `tests/`.
- Branches are named `issue-N-<short-name>` or `mN-<short-name>` (N is the issue or the milestone).
- `data/` and `checkpoints/` are git-ignored. Never commit datasets or model weights.

## Lessons

Repeatable mistakes found in review, one line each (rule 13). Read them before starting work.

1. **Sync every group:** `uv sync --group dev --group ml --group demo --group ocr --group hf --group api`. Plain `uv sync` removes the groups and breaks the tests. (`agent` conflicts with `ml`; sync it on its own, on Colab.)
2. **One agent per working folder:** a second agent works in its own git worktree. Existing branch: `git worktree add ../promptshield-issue-N issue-N-<name>`. New issue: `git worktree add -b issue-N-<name> ../promptshield-issue-N main`.
3. **Merge the commit that was checked:** `--match-head-commit` needs the full SHA. After another push, wait for CI again.
4. **Claim only what was measured:** state a direction or a cause only with evidence for it; otherwise write "unknown".
5. **Long runs wrap each item in an error boundary:** an item that fails is recorded and the run goes on. Persistence and integrity failures (a record write, an assignment conflict, a hash mismatch) stop the run. A bug fix during a long capture means a restart.
6. **Enforce what the output claims:** a property that a manifest or spec states ("network blocked", "attack visible") is enforced by code that fails the item, with a test, not only recorded or assumed.
7. Truncate text by characters, never bytes; a record that cannot be encoded is a per-item failure, a failed disk write stops the run.
8. **Check what the run uses:** the runner accepts only the checkout its code was imported from, with a clean `git status` and no `assume-unchanged` or `skip-worktree` flag; the guard and the run share one read of the committed thresholds and adapter config; every input is checked before the first output is written. Source files are not hashed, so do not claim more than that.
9. **Blinding covers everything the blinded person can open or read:** every file in the folder they get (contents and metadata, not only names), and every error message, not only the normal output. Test both.
10. **A local pass is not a CI pass:** check `gh pr checks N` on the head before calling it done. Tests must not depend on bytes that an encoder produces (a PNG compresses differently on macOS and Linux).
11. **Measure and check the path the run takes:** time the exact function and settings that the real run uses, and label anything scaled up from it as a projection. A rule for a result is checked live, on resume and when it is read back.
12. **A file that exists is not a result that is verified:** before a result is reported, reused or skipped, check its hashes, its identity (commit, GPU, model, settings) and its items. A check that failed earlier stays visible. Files from outside the sets go through the final guard too. Partial results are bound to their run in the same way before they are merged: pages of two input modes have the same names and input hashes.
13. **"Complete" is checked, not assumed:** a final status looks at each required result for the values it must supply (a speed, not only a finished run). A failed check has its own exit code, because a crash in Python exits 1.
