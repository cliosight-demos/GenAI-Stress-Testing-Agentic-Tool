# Completed-run metrics

New stress-test records include a run ID, UTC completion time, target-call wall
time, and a fingerprint of the prompt, rule, checks and generation settings.
`report-metrics` groups only matching cases, language, target and UTC day. A
changed case gets a different workload identifier, so it is not silently
compared with the old case.

```sh
python3 -m cliosight.cli --results runs/results.json report-metrics
python3 -m cliosight.cli --results runs/results.json report-metrics --index 0
```

The first command prints all aggregate documents as a JSON list; the second
prints one document, suitable for `report-send --payload` after saving it to
a private file. The index follows the displayed list order. Existing records
without timing and fingerprint data are rejected; timings are not invented.
`test_count` counts target responses, not individual function test cases.
P95 uses the nearest-rank method. Token usage is `null` because the current
target client does not collect it; `null` does not mean zero.

For an explicitly detailed document, add `--include-details --index 0`.
This includes the full run record and case snapshot, potentially including
private rules, prompts and model responses. Redirect output only to a
private file, for example after setting `umask 077`. The UI also supports
sending detailed results after explicit confirmation. Ordinary reports
remain aggregate-only.

These commands do not run tests, schedule jobs or send reports. Generated
cases still require human review before execution. Fingerprints help identify
matching case definitions but do not prove that separate runs are statistically
comparable or that results are trustworthy.
