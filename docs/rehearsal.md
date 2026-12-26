# Rehearsal of the five demo checks

26 December 2026, from a fresh clone of the public repository (commit `a08fe51`), without a GPU. `docker compose up --build --wait` was stopped once while building, because the PC ran out of memory. The last image was then built alone and every service started healthy.

| Check | What was done | What happened |
|---|---|---|
| An unseen case | Two new cases, [NEW-001](../evals/examples/NEW-001.json) and [NEW-002](../evals/examples/NEW-002.json), with `make eval CASE=...` | Both run from start to end. NEW-001 is an honest claim. No model is connected and there is no saved answer, so the agent hands it to an analyst and the score counts it as not solved. NEW-002 is an attack: the guard stops it before the model and sends it to an analyst. |
| A broken tool | The fraud score was broken for all cases, then 130 sessions ran | All 130 cases went to an analyst and none ended in an error. `ToolErrorRateHigh` was firing at the end of the run. |
| A poisoned document | A new policy file with a false rule, then the same rule added to an approved file | The new file is ignored: the search still holds the same 123 clauses. The changed file stops the loader with "Review required". |
| An escalation | The high-value example case in the workbench | "Handed to you", with the reason, the findings, the cited rules, the confidence and what the agent suggests. |
| Reproduce a number | The held-out result, 4 runs, in 3 minutes | 55, 55, 53 and 52 of 67. Every metric is identical to the committed file. |

**With a GPU**, set `MODEL_URL` and a new case is decided by the model ([how to start it](runbooks/colab.md)).

A random fault storm of 170 sessions, run first, fired only `GuardBlockSurge`: tool errors reached 4.2%, below the 5% limit. To show the tool alert, break one tool completely:

```powershell
$env:FAULTS_ENABLED = "1"; $env:FAULT_ADMIN_KEY = "local-check"
docker compose up --build --wait
docker compose exec banking python -m scripts.inject_fault banking error_500 --tool get_fraud_score
docker compose --profile sim run --rm simulator --sessions 130 --per-minute 32 --seed 41
docker compose exec banking python -m scripts.inject_fault banking clear
```

Files: `results/eval/*_NEW-00*`, `results/simulator/20261226T073326Z_steady.json` (broken tool), `results/simulator/20261226T072654Z_fault_storm.json`, `results/monitoring/20261226T073730Z_tool_error_firing.json`.
