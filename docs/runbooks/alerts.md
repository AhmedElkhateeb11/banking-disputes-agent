# Alerts and the traffic simulator

The rules are in `monitoring/alerts.yaml`, and Prometheus evaluates them every 15 seconds. Grafana lists them under **Alerting → Alert rules**, at http://127.0.0.1:3000/alerting/list. `make alerts-test` checks each rule against fixed data with promtool.

## Start the stack with faults allowed

```powershell
$env:FAULTS_ENABLED = "1"; $env:FAULT_ADMIN_KEY = "local-check"
docker compose up -d --build --wait
```

## Send traffic

```powershell
make simulate                                   # 300 sessions, steady
make simulate MODE=fault_storm SESSIONS=300     # a tool outage: errors, escalations, slow cases
make simulate MODE=drift SESSIONS=150           # a wave of fraud claims and large sums
```

Without `make`: `docker compose --profile sim run --rm simulator --mode fault_storm`.

Each run writes `results/simulator/<time>_<mode>.json`. The file holds the seed, the mode, the git SHA, a summary and one row per session.

### What the simulator does

The simulator opens a real bank case for each session, from the train and dev eval cases only. The mix is 65% normal, 25% edge and 10% adversarial; drift mode raises the adversarial share and adds fraud claims and large sums. The agent service then works the case over HTTP, as it would for an analyst.

Some sessions get a fault on one tool for that session's own customer, account, purchase or document. A steady run breaks 5% of sessions and a fault storm breaks 90%. The faults are timeout, 500 error, malformed JSON, wrong schema, empty result and slow response. Some hit one call only, which a retry can absorb; the rest last the whole session. In a steady run half the faults last; in a storm 80% do, which is what pushes tool errors past the 5% alert line.

### Running without a GPU

Without a GPU (`MODEL_URL` unset) the agent answers from saved answers. A fault that reaches the model changes its question, and the agent then escalates because it has no saved answer. With a GPU the agent handles the fault itself.

Which alerts a random storm fires depends on the seed. To show the tool alert for certain, break one tool completely, as in the [rehearsal](../rehearsal.md).

## The alerts

### ToolErrorRateHigh
More than 5% of tool calls failed over 5 minutes, for 1 minute, because a tool timed out, was unavailable or sent a bad response. Calls the agent got wrong, such as an unknown merchant ID, count as `cause="request"` and do not trigger it: in steady traffic they are about 5% of calls. The "Tool errors" panel on *Agent internals* shows which tool. To clear a stuck fault, run `docker compose exec banking python -m scripts.inject_fault banking clear`.

### EscalationSpike
The share of cases escalated over 5 minutes is more than twice the share over the last hour, with at least 5 cases. A tool outage or a wave of unusual claims causes this. Check the escalation reasons on the *Cases* dashboard.

### CaseLatencyP95High
The p95 time per case is above the S1 target of 30 seconds. This happens with slow or timed-out tools, or a slow model server.

### CaseErrorRateHigh
More than 5% of cases ended in an error instead of a decision or an escalation. That is a bug, because every failure should end in an escalation. Open a failing trace in Tempo from the *Cases* dashboard.

### GuardBlockSurge
The guards blocked more than 5 inputs or outputs in 10 minutes. That points to an attack, such as a batch of documents with injected instructions.

The *Agent internals* dashboard splits the blocks by kind:
- `injection`: a customer message or document was flagged before the model saw it;
- `output`: the bank refused text the agent wrote.

The audit log tells you which cases: search `case_events` for `guard`. The escalation reason names the matched rules and the classifier's score, never the attacker's text. See `docs/security/maestro.md`.

### DriftDetected
New traffic no longer looks like normal traffic: claim types, merchant categories, claim sizes or the agent's confidence have shifted. It fires for 15 minutes after a drift test finds a shift. The alert names the feature. Check whether the new claims are real, then whether the eval set covers them. See [rollout_and_drift.md](rollout_and_drift.md).

## Proof that the alerts fire

On 21 December 2026 (no GPU, saved answers), one hour of steady traffic was followed by a fault storm:

1. Steady: `--mode steady --sessions 900 --per-minute 15 --seed 11`. Escalation 15.6%, case errors 0.9%. Result: `results/simulator/20261221T000010Z_steady.json`.
2. Fault storm: `--mode fault_storm --sessions 240 --per-minute 30 --seed 12`. 210 of 240 sessions had a fault, escalation 73.8%, p95 12.6 s. Result: `results/simulator/20261221T010904Z_fault_storm.json`.

EscalationSpike fired at 01:04 UTC, during the earlier storm described below, and stayed firing through this one. ToolErrorRateHigh fired at 01:10, with tool errors at 7.1%. The storm result file records SHA 63f3b22 because it ran before the heavier storm settings were committed; those settings are in the commit that adds this section. The alert states are in `results/simulator/20261221T011101Z_alerts_firing.json`, the hour of `ALERTS` history in `results/simulator/20261221T011717Z_alerts_history.json`, and the Grafana page in the screenshot below.

![Grafana alert rules with ToolErrorRateHigh and EscalationSpike firing](img/alerts_firing.png)

An earlier storm with 60% faulty sessions (`results/simulator/20261221T010013Z_fault_storm.json`) fired EscalationSpike but only reached 4.4% tool errors, so the storm was made heavier.

CaseLatencyP95High fired at 02:01 UTC on 25 December 2026 (no GPU, saved answers). A slow bank was the only change. Each tool call waited 3.5 seconds, just under the 4-second timeout, so its answer was still correct:

| | p95 per case | Case errors | Result |
|---|---:|---:|---|
| Normal, 45 sessions | 0.4 s | 0 | `results/simulator/20261225T015407Z_steady.json` |
| Slow bank, 80 sessions | 35.3 s | 0 | `results/simulator/20261225T015711Z_steady.json` |
| After the repair, 90 sessions | 0.3 s | 0 | `results/simulator/20261225T020327Z_steady.json` |

It fired about four and a half minutes after the slowdown began and cleared about four and a half minutes after the repair, because the rule looks at the last 5 minutes. The other alerts for broken tools and failed cases stayed quiet. The alert state is in `results/monitoring/20261225T020147Z_case_latency_firing.json`, and the p95 curve and alert history are in `results/monitoring/20261225T021000Z_case_latency_history.json`. Prometheus shows a p95 of up to 52 s, because it estimates inside the 30 to 60 second bucket.

With a live model a case takes 60 to 77 s, so this alert should fire in any live run: one L4 does not meet the 30-second target. That was not tested here.

To repeat it, on a stack with faults allowed:

```powershell
docker compose exec banking python -m scripts.inject_fault banking slow --delay 3.5
docker compose --profile sim run --rm simulator --sessions 80 --per-minute 14 --workers 8 --seed 22
docker compose exec banking python -m scripts.inject_fault banking clear
```

GuardBlockSurge also fired near the end. Steady traffic holds 10% attacks, and at this pace that is more than 5 blocks in 10 minutes.

![Grafana alert rules with CaseLatencyP95High firing](img/case_latency_firing.png)

DriftDetected fired at 16:59 UTC on 21 December 2026, for claim type, merchant category and claim size, after 300 sessions in drift mode. The alert states are in `results/monitoring/20261221T165948Z_alerts_firing.json`.

![Grafana alert rules with DriftDetected firing](img/drift_firing.png)

GuardBlockSurge fired at 00:56 UTC on 22 December 2026, after 60 sessions in drift mode (`make simulate MODE=drift SESSIONS=60`, no GPU). The run was `results/simulator/20261222T005406Z_drift.json`. Drift mode sends 30% adversarial cases, and the input guard stopped about six documents with planted instructions within 10 minutes (Prometheus' `increase` estimate: 6.4). The alert states are in `results/monitoring/20261222T005706Z_guard_block_surge.json`.

![Grafana alert rules with GuardBlockSurge firing](img/guard_block_surge_firing.png)
