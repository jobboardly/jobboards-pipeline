# Job board pipeline on GitHub Actions

Self-contained: Python 3.12 standard library + Playwright (Chromium). No Hark dependency.
Push the whole `pipeline/` folder as the root of a **private** repo (workflows live in `.github/workflows/`).

## What runs
| Workflow | When | Steps |
|---|---|---|
| `daily.yml` | 6:00 am America/Vancouver every day (two UTC crons + a gate step for PST/PDT) | `build.py DATE` -> `gha/sweep.py` (expire jobs closed at source) -> `gha/upload.py DATE` (CSV Importer, each board) -> `gha/health.py` -> commit `out/DATE`, `posted.json`, `posted_log.csv`, `run_log.csv`, `removals_log.csv` |
| `weekly-validate.yml` | Mondays 10:00 UTC | `gha/validate_sources.py`: drop ATS tokens that 404 / have 0 jobs two weeks running; append counts to `sources_log.csv` |

A GitHub issue (label `pipeline-alert`) opens only when: a step fails, a board got 0 jobs on each of the last 3 runs,
the closed-job sweep finds more than `SWEEP_CAP` (200) closed jobs, or weekly validation fails / leaves < 300 sources.
An open issue with the same title is not duplicated. Playwright screenshots are attached as a run artifact on failure.

## Setup (once)
1. Create a private repo, push the contents of `pipeline/` (the `.gitignore` keeps mail logs / business notes out).
2. Repo Settings -> Secrets and variables -> Actions: add `JOBBOARDLY_EMAIL` and `JOBBOARDLY_PASSWORD`.
3. Settings -> Actions -> General -> Workflow permissions: "Read and write".
4. First test: Actions -> daily-jobs -> Run workflow with `skip_upload` ticked (build + sweep check only, no Jobboardly changes).
   Then run `python gha/upload.py DATE seattletechjobs.com` once by hand (or `DRY_RUN=1` to only log in and switch boards).
5. Turn off the Hark-run daily import the same day, otherwise each board is imported twice.

## Files
- `jb.py` login / board switch helpers and the selectors (documented at the top).
- `upload.py DATE [board..]` idempotent per day (`out/DATE/uploads.json`), calls `mark_posted.py` per board, appends `run_log.csv`.
- `sweep.py [--check-only]` `SWEEP_MODE=expire|delete` (default expire; auto-delete-expired is on in Jobboardly), `SWEEP_CAP=200`,
  `SWEEP_WJ=1` to also HEAD-check WhatJobs apply links (off by default: they are click-tracking links; paid rows expire after 14 days anyway).
- `validate_sources.py`, `health.py`, `requirements.txt`.

## Expiry
`build.py` writes Post length per row: 14 days for WhatJobs paid rows, 30 for ATS rows, or fewer when Greenhouse gives an
`application_deadline` (jobs whose deadline already passed are skipped). Jobboardly counts it from Date posted.
