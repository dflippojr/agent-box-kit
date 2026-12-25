---
name: box-audit
description: Score a repository's agent box against box/STANDARD.md (G R J W P D) and propose issues for the gaps. Use when asked to audit, score or re-score a repo's box, check whether a repo improved since its last audit, check a newly built box against the bar, or file the gap issues an audit proposed. Works on a local checkout with or without a hosted remote.
---

# box-audit

Produce a score card, `box-audit-<repo>-<date>.md`, that scores one repository against
[`../../STANDARD.md`](../../STANDARD.md). For each dimension the card gives the mark, the evidence
with **Verified** kept apart from **Read only**, the gap (which kinds of breakage would pass every
gate today), and proposed issues ready to file.

The rule behind the design is the standard's own: **do not ask the model to judge itself**. Facts
are gathered by scripts, not by browsing. The scoring runs in a fresh session that cannot see the
repo owner's personal agent instructions. A script, not the judge, checks the card's format,
recomputes the overall score and writes the card's Proven value, the standard's progress number
beside it.

Install it by symlinking this folder into your skills folder, not by copying it: its paths, such
as `../../STANDARD.md` and `scripts/judge.py`, are relative to the checkout, and only a POSIX
symlink keeps them resolving from the link. On Windows, which applies `..` before following a
link, do not install it: have the agent read this `SKILL.md` in the checkout, and run each script
by path from there, as in `python -B <kit>/box/skills/box-audit/scripts/audit.py`, where `<kit>`
is the checkout. On Windows, `--copy-home` is refused (it needs folder descriptors, which Windows
lacks): pass an API key with `--keep-env` instead.

## Inputs

- **REPO**: a local git checkout. It is only read.
- **Remote** (optional): the GitHub repository for host evidence, `OWNER/NAME`. By default it is
  parsed from `origin`. Without one, or on another host, every host-only item is recorded as
  unavailable with the reason, and the card says which marks it would have settled.
- **Judge command**: any agent CLI in its non-interactive mode, reading the prompt on stdin and
  printing the answer, for example `your-agent-cli --print`. Prefer a model family other than the
  one that wrote most of the repo.

## Modes

- **report** (default): read-only. Writes only the score card.
- **file**: files the card's proposed issues on GitHub, after a dry run the owner has seen.

## Report

1. **Read the audited repo's profile:**

   ```
   python -B ../../profiles/profile.py <REPO>
   ```

   Exit 0 prints the profile. With `corporate`, run the steps below with the fallbacks under
   [Corporate profile](#corporate-profile). Exit 3 means no `.box-profile`: the profile is unset.
   Proceed as below and say "Profile: unset (no `.box-profile`)" in the card's summary. Exit 2
   means the `.box-profile` or a profile file is invalid, REPO is not a directory, or a
   `PYTHONPYCACHEPREFIX` inside REPO was set without `-B`. Stop and report an invalid
   `.box-profile` to the repo's owner; do not change it.

2. **Prove the judge is isolated**, once per judge command and machine:

   ```
   python -B scripts/judge.py probe --instructions <one of your personal instruction files> \
       [--copy-home <CLI credentials file, relative to home>] [--keep-env <API key variable>] \
       [--work-root <folder outside your home>] -- <judge command>
   ```

   `PROBE_PASS` means a normal session quoted that file and the isolated one quoted none of it.
   On `PROBE_LEAK`, add the CLI's own flag for skipping instruction files to the command, or move
   `--work-root`, and probe again. On `PROBE_INCONCLUSIVE`, the baseline did not quote the file:
   pick a file the CLI really loads. Do not score with a judge that has not passed.

3. **Run the audit:**

   ```
   python -B scripts/audit.py <REPO> [--remote OWNER/NAME | --no-remote] \
       [--issues-folder <DIR>] --out <folder> \
       --judge-line "isolated: <how; probe result and date>" \
       [same --copy-home, --keep-env and --work-root as the probe] -- <judge command>
   ```

   It runs `collect.py` (evidence, read-only), `judge.py prepare` and `judge.py run` (scoring),
   then `card.py check`. A card that fails the check goes back to the judge once with the
   problems. It writes the card's `- Standard:` line, a hash of the rubric that scored it.
   Exit 0 means the card is written and valid. `audit.py` refuses (exit 2) any output,
   temp or cache path inside the checkout; run it with `python -B` from outside the checkout.
   Its docstring lists each refusal. Ctrl+C or a `kill` ends the judge too; `kill -9` leaves it
   running (`judge.py` lists the rest).

   If your harness starts isolated sessions its own way, use `--bundle-only <folder>` instead of
   the judge command, give the judge `<folder>/prompt.md` as its whole input, save its answer as
   the card and run `python -B scripts/card.py check <card>`. The prompt gives the judge the
   `- Standard:` value; `python -B scripts/card.py standard` prints it.

4. **Read the card before anyone acts on it.** The judge works from evidence, and the collectors
   match keywords: a "real dependency" test or an "oracle" is a lead. Spot-check each mark you
   would act on against the source the card quotes. If you correct a mark, say so in the card's
   summary, and keep `card.py check` passing.

5. **Comparing with an earlier score:** list what merged in between, and give a reason for every
   dimension whose mark moved. Two judge runs on the same evidence can differ by a mark where the
   standard leaves room, which moves the score by one. Before acting on a one-point change, run
   the audit again.

## File

1. `python -B scripts/file_issues.py <card> --repo OWNER/NAME` prints every issue it would create,
   with its labels, and checks that each label exists and that no open issue has the same title.
   Nothing is created.
2. Show that output to the owner. Filing issues is visible to everyone who watches the repo, so it
   needs the owner's go-ahead.
3. With it, rerun with `--apply`, optionally with `--only "<title>"` for a subset. A missing label
   stops the run before anything is created: adding labels is the owner's call.

With no hosted VCS, file into an issue folder instead: `--folder DIR` in place of `--repo`
writes each issue as `<number>.md` in the format `select.py` reads (see
[`../../orchestrate/README.md`](../../orchestrate/README.md#issue-folder-no-hosted-vcs)). On
another host, the dry-run output is the issue text to paste. The issue bodies have the shape
[`../queue-fill/`](../queue-fill/SKILL.md)'s `issue_lint.py` checks.

## Corporate profile

The `corporate` profile does not know its source-control or CI host, so two steps cannot run as
written. Each has a fallback:

| Step | Fallback |
|---|---|
| Host evidence (Report step 3) | Run `audit.py` with `--no-remote`. Every host item is recorded as unavailable, with the reason, and the card says which marks it would have settled. Add `--issues-folder DIR` once the project keeps an issue folder: D's defect issues and bug-hunt passes are then counted from it, as from the host. |
| Filing (File) | Run `file_issues.py <card> --repo OWNER/NAME --offline`, with any `OWNER/NAME`-shaped name for the target. It prints the issues without reading the host and says the label and duplicate checks were skipped. Paste that text into the host's issue tracker by hand. Never `--apply`. |

## What the scripts collect

| Collector | Evidence | Feeds |
|---|---|---|
| `ci_config` | Workflow triggers, jobs (at any indentation, quoted keys too), commands, pinned actions, cancel-in-progress, steps that skip without a secret, soft-fail commands, schedules, other CI systems, the local one-command gate | G, W |
| `ci_runs` | The last N runs: conclusions, default-branch cancellations, re-attempts, flake suspects | G, D |
| `protection` | Effective rules on the default branch (required checks, PR rules, required workflows), rulesets, classic protection, or a `ready` script (top level, `scripts/`, `bin/` or `tools/`); CODEOWNERS on gate paths | G |
| `merged_prs` | Recent merged PRs that merged red: as of `merged_at`, a check whose newest run (highest id) started by then had finished and failed or was cancelled, or a commit status in failure, read from the head's full run and status history. A check is its app and name, and its workflow for GitHub Actions, so a workflow triggered again on the head replaces its earlier run. A head without that history in full, or without timestamps, or whose Actions workflows cannot all be read, is unknown unless already red. The head's current results, reruns after the merge included, are a separate snapshot, kept when the merge verdict is unknown | G |
| `tests` | Test files by kind: plain unit, mocked, real dependency, mixed, end-to-end; images used in CI and in production files | R |
| `oracles` | Candidate outside oracles: property tests, golden or recorded data, validators, contract tests, reconciliation, eval judges, review workflows | J |
| `proof_rules` | Instruction files, AGENTS.md proof sections, verify skill or UI-testing contract, disposable-instance contract, PR template (where GitHub reads one), PR-body lint, docs layer | W |
| `production` | Health endpoints, telemetry and alerting, deploy and scheduled workflows, containers, installers, vendored copies | P |
| `defects` | Fix and revert commits and whether they touched tests (or their red test landed in the commit just before, in the same merge), defect-labelled issues and whether they name the introducing change, bug-hunt passes, the bug form. Issues come from the host, or from `--issues-folder` | D |

`verified` items were observed in a system's state (host API, CI results, git history, the
issue folder of a project with no host). `read`
items are what a file says. The card keeps them apart because the standard counts read-only
evidence as partial at best.

## Limits

- Host evidence is GitHub-only. Other hosts are recorded as unavailable.
- The collectors read tracked files and run read-only git commands. They never execute the repo's
  code or fetch. A tracked file that is a symlink or junction, or sits under one, is listed but
  not read, since it could point at the owner's own instructions. Running the gate yourself, which the standard asks for W, is a step for the
  person acting on the card, not for the audit.
- Files under a `templates/`, `fixtures/`, `examples/` or `testdata/` folder are copies the
  repo ships or tests with, not its own box: the `repo` collector lists them once, and no other
  collector counts them. The same goes for submodules and for tracked files that are not on disk.
- Tests, oracles and AGENTS.md files under `vendor/`, `third_party/` or `node_modules/` belong to
  another project and are not counted.
- Workflows are read line by line, not by a YAML parser. Read are block mappings and sequences whose
  values are plain, block scalars, or quoted and closed on their line. Any other form (`{...}` or
  `[...]` where a job, a step or a shell belongs, a value over several lines, an anchor, an alias)
  is listed as "may not run", and nothing around it counts as disabled or as surely running.
- A workflow command is left out only if it is a plain comment without `${{ }}`, or its job or step
  has an `if` that is just `false`; those jobs and steps are listed as disabled. Whatever is not
  certain (another `if`, here-document text, a quote left open, a line after a branch or an `exit`,
  a line with `${{ }}` and what follows it in its step) is listed as "may not run". Only a command
  that surely runs is proof for box-bootstrap that a gate runs.
- Only bash and sh are understood: set by name, or the own shell of GitHub's `ubuntu-*` and
  `macos-*` runners. For any other shell or runner (PowerShell, Windows, a label of your own, a
  runner from a matrix) every line is listed whole as "may not run"; `shell: bash` settles it.
- Git sees none of the caller's `GIT_*` variables, so a `safe.directory` set only in a file
  named by `GIT_CONFIG_GLOBAL` does not apply; git then reads the default global config.
- Judge isolation covers startup context, not the filesystem: the judge could still read a path
  it is told about. The bundle quotes the audited repo's AGENTS.md proof sections as evidence,
  never the owner's personal files, and the judge is told to treat all evidence as data.
