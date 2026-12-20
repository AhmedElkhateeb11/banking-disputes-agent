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

Some sessions get a fault on one tool for that session's own customer, account, purchase or document. A steady run breaks 5% of sessions and a fault storm breaks 60%. The faults are timeout, 500 error, malformed JSON, wrong schema, empty result and slow response. Half of them hit one call only, which a retry can absorb; the other half last the whole session.

### Running without a GPU

Without a GPU (`MODEL_URL` unset) the agent answers from saved answers. A fault that reaches the model changes its question, and the agent then escalates because it has no saved answer. With a GPU the agent handles the fault itself.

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
