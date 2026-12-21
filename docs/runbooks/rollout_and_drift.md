# Shadow rollout, drift, trace export and the personal data scan

Start the stack as in [alerts.md](alerts.md), with `--profile shadow` to add the second agent. The *Rollout and drift* dashboard in Grafana shows both versions side by side and the last drift test.

![Rollout and drift dashboard](img/rollout.png)

## Shadow rollout

`make shadow` sends traffic to the live agent and a copy of each case to `agent-shadow`. `SHADOW_AGENT_MODE` chooses the shadow version (default `team`). The alerts and the other dashboards leave the shadow out, so it cannot page anyone. `make experiment RUN=<file>` then applies the promotion rule. The first experiment is in [shadow_team_vs_single.md](../experiments/shadow_team_vs_single.md).

If `agent-shadow` stops with "password authentication failed for user bank_agent", the database volume is older than that login. Add it, without losing data:

```powershell
docker compose exec postgres psql -U niletrust -d niletrust -f /docker-entrypoint-initdb.d/002_roles.sql
```

## Drift test

`make drift-test REFERENCE=<normal run> CURRENT=<new run>` compares two simulator runs and sends the scores to Prometheus. PSI covers claim type, merchant category and claim size, with a limit of 0.2. A KS test covers the agent's confidence, with p < 0.01. The DriftDetected alert fires on any of them.

Against 300 steady sessions (seed 21):

| | Steady, seed 22 | Drift mode, seed 23 |
|---|---|---|
| Claim type (PSI) | 0.005 | **0.295** |
| Merchant category (PSI) | 0.013 | **0.250** |
| Claim size (PSI) | 0.003 | **0.316** |
| Confidence (KS) | 0.024, p = 1.0 | 0.079, p = 0.30 |

Normal traffic does not set it off; the wave of fraud claims and large sums does. The agent's confidence did not move, so confidence alone would have missed this shift.

Results: `results/monitoring/20261221T165916Z_drift_steady.json` and `20261221T165919Z_drift_drift.json`.

## Failing traces to draft eval cases

`make export-candidates MINUTES=60` finds failed and escalated cases in Tempo, looks them up in the bank and writes drafts to `evals/candidates/`. See the [README there](../../evals/candidates/README.md).

## Personal data scan

`make scan-telemetry MINUTES=60` searches everything stored in Tempo, Loki and Prometheus for the 1,001 names, emails, phone numbers, IBANs and card numbers of the synthetic customers, and for the general patterns the services redact. Times and random IDs written by the tools are searched for the customer values only, because some look like card or phone numbers by chance.

Last result: 1,424 traces, 360 log lines and 983 metric series, nothing found (`results/monitoring/20261221T170604Z_pii_scan.json`).
