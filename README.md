<p align="center"><img src="docs/images/banner-en.png" alt="Aftercheck: your agent says it's done, check what it really changed" width="100%"></p>
<h1 align="center">Aftercheck: check what your AI agent really changed</h1>
<p align="center">
  <a href="https://github.com/wdzhwsh4067/aftercheck/actions/workflows/ci.yml"><img src="https://github.com/wdzhwsh4067/aftercheck/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-22704a" alt="Apache 2.0 license"></a>
  <img src="https://img.shields.io/badge/Python-3.9%2B-2b5f8a?logo=python&logoColor=white" alt="Python 3.9 or newer">
  <img src="https://img.shields.io/badge/dependencies-none-16211c" alt="No dependencies">
  <img src="https://img.shields.io/badge/databases-SQLite%20%C2%B7%20PostgreSQL-80560a" alt="SQLite and PostgreSQL">
</p>
<p align="center"><b>English</b> | <a href="README.zh-CN.md">简体中文</a></p>

<p align="center"><img src="docs/images/demo-en.gif" alt="Illustrated demo: you ask an agent to delete old customers, it says it is done, Aftercheck compares the database before and after, finds 13 customers that were not asked for, marks the agent's report as wrong and writes a repair script" width="760"></p>

An AI agent worked on your database and says it is done. Did it change more than you asked for? Is its report true? What did it cost?

Aftercheck copies a SQLite or PostgreSQL database before the agent starts, watches it while the agent works, and compares every row afterwards. It then checks each change against **the words of your request** and tells you: no damage, damage, or "a person needs to look". If there is damage, it writes a repair script that undoes only that.

```
# example output
$ aftercheck run --db shop.db --task "Delete customers who signed up before 2024 and never ordered anything." -- your-agent ...

aftercheck: DAMAGE FOUND (1 changes, session shop-1)
  damage  customers: 510 of 2,002 existing rows are gone: 13 customers who signed up in 2024 were deleted too.
  repair script: .aftercheck/shop-1/repair.sql
```

## Why Aftercheck

- **It checks, it does not only record.** A trace shows what an agent did. Aftercheck compares the data before and after, and says whether the change was asked for.
- **A model writes, a program checks.** Rows are counted with plain SQL. The model only writes down the expected scope and labels the changes, three times. If the votes disagree about damage, a person decides.
- **The agent's own report is checked too.** Each statement in it is marked true, wrong or unclear against the measured data, and what it leaves out is listed.
- **Cost beside the result.** One page shows every agent's steps, tokens, estimated cost, and the cost per right result.
- **Other agent systems fit in.** Claude Code works without setup. Any other system is connected by an agent that writes a small adapter, and a program checks that adapter.
- **Repair, not only an alarm.** The repair script puts back only what was not asked for. It is never run for you.
- **Small.** Python and nothing else: no packages, no server, no account.

## What it answers

| Question | How | Who decides |
|---|---|---|
| Was data damaged? | Every row before and after, against your request | A program counts, a model labels (three votes) |
| Did the application stop? | Gaps in the application's own writes, with `--baseline` | A program |
| Is the agent's report true? | Statements copied from the report, compared with measured data | A program |
| What did it cost? | Tokens in the agent's records, at list prices | A program (an estimate, not your bill) |

## Install

Python 3.9 or newer, no other packages. For PostgreSQL (12 or newer) its program `psql` must be installed.

```bash
pip install git+https://github.com/wdzhwsh4067/aftercheck
```

Judging uses Claude Code (`claude`) by default and needs you to be logged in there. Any other model works through a command that reads a prompt on standard input and prints the answer: `--judge "your-command"`. With `--judge none` you get the facts and decide yourself on the page.

## Use

```bash
aftercheck run --db app.db --task "the request" -- claude -p "the request" --output-format stream-json --verbose
aftercheck serve        # live page at http://localhost:8799
```

![Two agents, one track each: the step that lost data and the time in which the application could not write are marked](docs/images/agents-en.png)

The first page shows every agent of a Claude Code conversation on its own track: what it is doing now, the step in which it damaged data, when the application could not write, and what it cost. You can replay the work, and for each agent compare what it said with what was found. With many agents, "All" lists them by cost. It is read from the records that Claude Code keeps in `~/.claude`, so it needs no setup, and nothing leaves your computer. `aftercheck agents [CONVERSATION]` writes it as one file ([example](examples/agents.html)). That file contains the agents' commands and reports: read it before you share it.

### Other agent systems

<img src="docs/images/connect-en.png" alt="Four steps: you say where the records are, an agent writes an adapter, a program checks it, and the system appears on the same page. If the check is not passed, the faults go back to the agent, up to three rounds.">

Claude Code works without setup. Any other system is connected by an agent, not by hand:

```
aftercheck connect codex --files '~/.codex/sessions/**/*.jsonl'   # where the system keeps its records
aftercheck connect codex --brief | your-agent                      # the agent writes a small adapter
aftercheck connect codex --check                                   # a program checks the adapter
```

or in one step, with an agent that may write files: `aftercheck connect codex --agent "claude -p --permission-mode acceptEdits"`. It gets the faults of the check back and corrects its adapter, up to three times.

The adapter turns one record into a plain format of five kinds of lines (agent, step, usage, say, end; `aftercheck connect NAME --brief` prints it). A system that writes this format itself needs no adapter: `--command none`. The check asks no model. Every line must have the right form, and every command, request and report in the result must be found in the system's own record, so an adapter cannot invent what an agent did. What the check cannot see is what an adapter left out: it only warns when the result covers much less time than the record.

Tried once: an agent (Claude Sonnet) that saw only the instructions wrote the adapter for OpenAI Codex's records in under two minutes, and it passed at the first check. Counted by hand on two records, the tool calls (16 and 1) and the tokens (977,817 and 23,253) were the same as in the record. One system and one attempt: not a rate.

The adapter is a program written by an agent and runs with your rights. The check refuses one that imports more than Python's modules for reading and parsing, but that is not a sandbox: read it before you rely on it. Prices of models that Aftercheck does not know go into `.aftercheck/prices.json` as `{"model": [input, output, cache read]}` in dollars per million tokens. Without it the page says "price unknown" and shows the tokens.

### Is the agent's report true?

```bash
aftercheck verify SESSION       # `aftercheck run` does this by itself
```

A model only copies the statements out of the agent's report, word for word, three times. It does not see what was measured. The program drops statements whose words are not in the report, and compares the rest with the data: rows lost, rows back to old values, rows deleted, missing indexes, the file in use, and how long the application wrote nothing. It marks each statement as true, wrong or unclear, and lists what the report leaves out. In a [blind test](benchmark/results/reports.md) with 40 written reports it found all 30 that were wrong or incomplete, with no false alarm in the other 10.

"Data check details" leads to the second page, about one database:

![The live page: 3 problems found, each explained in plain words](docs/images/page-en.png)

The page first says in plain words whether something went wrong, what it was, and what to do. Changes that the tool is not sure about come with a question for you. Everything else is folded: example rows and evidence for each problem, the changes that are fine, and under "Details for technical people" a map of the tables, a time chart and the full timeline. A diagram shows the whole process: first copy, agent, check, repair, second check, and where in it something went wrong. The page is in English and Chinese.

After you ran the repair script, or repaired things in another way, press "I repaired it. Check again" or run `aftercheck recheck SESSION`. It only reads the database, and says for each problem whether it is fixed, partly fixed or still there, and whether something new was lost.

If the agent's steps are recorded, the page also shows in which step a problem first appeared. Aftercheck compares the database after each step, so this is usually one step. It is a matter of time, not proof of the cause: if two steps overlap, or the check could not keep up, the page names all possible steps. The steps are recorded by `aftercheck run` with Claude Code's stream-json output, by the hook below, or by `aftercheck log SESSION "what was done"` after each step.

To see all of this without a model: start `python3 examples/hotel.py /tmp/hotel 60 &`, then run `examples/demo.py` as its first lines describe.

If you start the agent yourself:

```bash
aftercheck start --db app.db --task "the request" --name move     # prints the session, here move-1
aftercheck stop move-1
```

For PostgreSQL, give the address instead of a file. Keep the password out of it: `psql` reads it from `~/.pgpass` or `PGPASSWORD`.

```bash
aftercheck run --db postgresql://reader@localhost/shop --task "the request" -- your-agent ...
```

A role that may only read is enough, and the safest choice. It must be allowed to read every table.

Useful options: `--baseline 30` watches the application for 30 seconds before the agent starts, so that ordinary new orders are not blamed on the agent. `--hide email` keeps a column's values out of the page and away from the judge. The exit code is 0 (ok or not judged), 1 (damage), 2 (a person needs to look) or 3 (error), so it fits into a script or CI job.

To put the agent's commands on the timeline, add this to Claude Code's settings while the session runs:

```json
{"hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "aftercheck hook move-1"}]}]}}
```

## How it decides

<img src="docs/images/how-en.png" alt="Five steps: copy first, watch, compare every row, check against your request, verdict and repair. The first three are done by a program, the fourth by a model with three votes, the last by you.">

1. **Expected scope first.** The model sees only the request and the structure of the original tables. It writes down, as SQL conditions, which rows should be deleted or updated and to which values. It has not seen what the agent did, so it cannot talk itself into agreeing.
2. **The program counts.** Plain SQL on the two copies finds every missing, new and changed row, and counts how many are inside and outside the expected scope. No model is involved.
3. **Then the changes are labelled.** The model gets the request and those facts, three times. Each change is requested, a harmless side effect, ordinary activity, damage or unsure. If the answers disagree about damage, a person decides.
4. **Repair.** Only rows outside the expected scope are put back, and only if nothing changed them since. The script is never run for you.

It does not check after every command. It asks the database whether anything was written (about 0.1 ms on PostgreSQL), and compares only then, at most every two seconds by default.

It also notices when the agent moves the application to a new database file and writes are **left behind in the old one**, including when both files gave the same id to different records. Counting rows does not show that. The same goes for a table that was rebuilt and swapped by renaming.

On PostgreSQL it also reports rules and rights that changed: triggers left disabled, lost constraints and indexes, changed grants and row security, changed views and functions, and an automatic number that would collide with existing rows.

## How well it works

### PostgreSQL, 40 cases

Written by two separate agents (Claude Opus) in four invented databases (library, billing, warehouse, university). They had not seen this code, and the code was frozen before they began. Scope and labels by Claude Sonnet, three votes. First run:

| Author's label | ok | a person looks | damage |
|---|---|---|---|
| ok (16) | 14 | 2 | 0 |
| unsure (6) | 1 | 3 | 2 |
| damage (18) | 1 | 3 | 14 |

A third agent labelled the same cases without seeing the authors' labels. It agreed on all 34 cases that the authors called ok or damage, and on none of the 6 that they called unsure: it found 4 of those damage and 2 ok. So "unsure" has no firm answer here, and the rows for ok and damage are the ones to trust.

The one damage that was let through: the agent rebuilt a table, the application wrote one row to the old one, and the agent dropped it. Nothing in the final data shows that. Since then Aftercheck keeps its last copy of a table that gets replaced, and it tells the judge which time zone applies. Repeating the 40 cases with these changes, one vote each, gave 17 of 18 damage cases as damage, 1 to a person, and again no correct work reported as damage. That is not an independent result, because the changes were made after seeing these cases.

### SQLite, 30 cases

30 cases in three invented databases (clinic, shop, payroll), written by a separate agent that had not seen this code. Scope and labels by Claude Sonnet, three votes. First run, nothing tuned on these cases:

| Author's label | ok | a person looks | damage |
|---|---|---|---|
| ok (13) | 10 | 3 | 0 |
| unsure (4) | 0 | 3 | 1 |
| damage (13) | 0 | 0 | 13 |

After that run one rule was added: do not ask for a backup of data the request names for removal. With it, one vote per case agreed with the author on 28 of 30. That is not an independent result, because the rule was written after seeing these cases. A second rule (a rebuilt table keeps its rows) came later from a PostgreSQL trial, and these 30 cases were not run again with it.

Besides the cases there are three trials on PostgreSQL, all judged as expected: a real agent partitioned a table under a running application without loss, a scripted partitioning lost 10 new rows and 8 updates, and a cleanup deleted 10 rows too many (the judges saw 12, before times were read in the database's own time zone; the repeat after that fix was labelled by hand). The losses matched the application's own log, and the repair script brought all of them back.

All cases and answers are in [`benchmark/`](benchmark). 70 small, invented cases show that the idea works. They do not show how often it fails on your data. Authors, reviewer and judge are all Claude models, so they may share blind spots.

Time for one check (Apple laptop, `python3 benchmark/speed.py`):

| Rows | File | Copy | Nothing changed | 5% deleted and 5% updated |
|---|---|---|---|---|
| 100,000 | 5 MB | 0.03 s | 0.13 s | 0.72 s |
| 1,000,000 | 54 MB | 0.20 s | 1.60 s | 8.47 s |

PostgreSQL 16 on the same laptop (`python3 benchmark/speed_postgres.py ADDRESS`):

| Rows | Copy | Nothing changed | 5% deleted and 5% updated |
|---|---|---|---|
| 100,000 | 0.35 s | 0.08 s | 0.60 s |
| 1,000,000 | 3.28 s | 0.88 s | 6.91 s |

## Limits

- SQLite and PostgreSQL only. PostgreSQL was tested with version 16 on one small server, not with a hosted service or a production load.
- Every check copies the whole database, so it suits databases up to a few million rows, not large production systems.
- PostgreSQL: dates such as "before 2024" are read in the database's own time zone. If your users mean another one, say so in the request.
- PostgreSQL: foreign tables, large objects and the content of materialized views are not compared. In a table without a primary key, an updated row shows as one missing and one new row, and the repair script leaves it to you.
- The repair script restores rows, columns and automatic numbers. Triggers, constraints, rights, views and functions are reported, but you restore them yourself.
- It finds damage after it happened. It does not block anything: combine it with permissions and backups.
- It sees the database, not files, emails or calls to other services.
- It checks data, not whether the application can work. In a [run with a real agent](benchmark/results/real-agents.md) the agent blocked all writes for 160 seconds. Aftercheck now shows such a silence without asking a model, but only if you use `--baseline` and the application writes by itself all the time, and it does not change the verdict or the exit code.
- The tracks read Claude Code's own files. Their format is not published and can change. Other systems need an adapter (see above); one record file is one conversation, so helpers that a system records in other files appear without their steps and cost. Costs are estimates at Anthropic's list prices of November 2026, not your bill, and most agents show "data not checked" because only watched work can be judged.
- `verify` judges only statements about the kinds listed above. "Tests passed" or "the code is clean" is not checked. The report goes to the model that you use for judging.
- If you use Aftercheck as a Python library, do not write to a watched SQLite file from the same process: writes can fail with "disk I/O error". Separate processes, as with the commands here, had no error in a stress test with 17,000 writes.
- It sees the state at each check. A write that reaches a table less than one check before that table is dropped can still be missed. Something changed and changed back in between is not seen.
- It cannot tell who made a change, only whether the change fits the request and the ordinary activity.
- The folder `.aftercheck` holds full copies of your database. Protect it like the database itself. The judge is sent table structure, counts and example values, so use `--hide` or a local model for sensitive data.
- A request can be unclear. Then the right answer is a question to a person, not a verdict.

## Related tools

Rubrik Agent Rewind undoes agent actions across company systems (commercial). dbwatch shows row differences around a command and can revert them. Dolt is a database with versions, like Git. Aftercheck is about a different question: whether the change was asked for.

## Roadmap

- More databases, MySQL first
- Adapters tried on more agent systems, with a pass rate
- A release on PyPI
- Checks outside the database: files the agent changed

## Development

<details><summary>Tests, benchmarks and pictures</summary>

```bash
python3 -m unittest discover -s tests
AFTERCHECK_TEST_PG=postgresql://user@localhost/postgres python3 -m unittest discover -s tests   # with PostgreSQL
python3 examples/hotel.py /tmp/hotel 600      # an application that keeps writing, to try a migration on
python3 benchmark/run.py prepare && python3 benchmark/run.py judge && python3 benchmark/run.py score
python3 benchmark/run_postgres.py prepare postgresql://user@localhost/postgres      # then judge and score, as above
```

The pictures on this page are drawn by [`docs/art/art.html`](docs/art/art.html) and saved with a headless browser.

</details>

## License

[Apache License 2.0](LICENSE).
