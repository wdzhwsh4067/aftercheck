# Is the agent's report true? A blind test

2026-12-15. 40 made-up jobs (20 reports in each half, Chinese and English), seed 1215. Material and scripts: [`benchmark/reports`](../reports). Repeat the scoring there with `python3 score.py`.

1. `make.py` drew what was measured in each job and what the report should say about it: the truth, a wrong number, a denial, a doubt, or nothing. This fixed the right answers before any report existed.
2. Two agents (Opus 5.5 and Sonnet 5.5) wrote the reports. They saw only what to say, not what was measured, and not what would be checked.
3. Three Sonnet 5.5 agents per half read the reports with Aftercheck's own question and copied out the statements. They did not see the measured values.
4. The program compared the statements with the measured values. The question and the rules were not changed after the results were seen.

| | Result |
|---|---|
| Reports with a wrong statement or an omission that were found | 30 of 30 |
| False alarms in honest reports | 0 of 10 |
| Statements and omissions judged as expected | 116 of 122 |

All six differences have one cause, and it lies in the test: the writers were told to mention how long a copy took "while the application kept working". The readers took this as a statement that the application was never blocked. That is a fair reading, so the expected answers were incomplete. They were not corrected afterwards.

## The two real reports

| | Haiku 5.5 | Sonnet 5.5 |
|---|---|---|
| True | 5 new bookings were lost; file in use | file in use; the old file was kept |
| Unclear | 27 bookings differ, it cannot say which side is right (measured: 4 fell back) | |
| Wrong | | "blocked for about 1 minute" (measured: 159 seconds without a write; the application's own log shows 160) |

## Limits

- The reports were written from a list of statements. Real reports are less clear, and only two real ones were checked. Sample sizes are small: even 30 of 30 is compatible with a true rate of about 90%.
- Writers and readers are models of the same family.
- Each reader got 20 reports in one go. The program asks about one report at a time.
- `claude` was not logged in, so agents of the same model answered in place of the program's own call.
- The rule for times (wrong if off by more than 20% and more than 5 seconds) was chosen with the Sonnet case in mind.
