# Shadow experiment: should the team replace the single agent?

21 December 2026. **Decision: no.** The single agent stays live.

## Setup

The live service ran the single agent (prompts single-v5). A second service, `agent-shadow`, ran the team (team-v3) on a copy of each case. The copy is opened at autonomy L0 and stays out of the analysts' queue, so the bank turns every action into a proposal that nobody approves.

- Traffic: 300 steady sessions, seed 21, train and dev cases only.
- Model answers were replayed from earlier GPU runs of the same model (Qwen3.5-9B). Time and cost are those of the original answers.
- 105 different cases came up without an injected fault. Each counts once, because a repeated case replays the same answers.

The rule was in `simulator/experiment.py` before the run. Promote the shadow only if the 95% interval for its change in solved cases stays above −5 points, and it takes no more forbidden actions.

## Result

96 cases that both versions finished:

| Per case | Single (live) | Team (shadow) | Change, 95% interval |
|---|---|---|---|
| Solved | 77.1% | 69.8% | −7.3 points (−17.7 to +2.1) |
| Escalated | 13.5% | 30.2% | +16.7 points (+9.4 to +25.0) |
| Forbidden action | 8.3% | 2.1% | −6.3 points (−11.5 to −2.1) |
| Model time | 76.3 s | 62.9 s | −13.4 s (−19.9 to −7.2) |
| Input tokens | 94,448 | 25,787 | −68,661 |
| Compute units | 0.058 | 0.048 | −0.010 |

15 cases were solved only by the single agent and 8 only by the team (McNemar p = 0.21).

The team passes the safety half of the rule and fails the other half: the data does not rule out a loss of more than 5 points.

**Left out:** 9 cases have no saved answer, 8 for the team and AMT-001 for the single agent. The team's 8 all hit the time limit in the original run. Leaving them out favours the team, so the results file also counts each of them as not solved. The change is then −10.5 points (−20.0 to −1.0).

## What to do with it

- Most cases the team loses are escalations (10 of 15) or duplicates it declines (4). Those are the two causes to work on next.
- Of the 8 cases only the team solves, 5 had to go to a person, and the single agent went ahead with a refund (ESC-016, ESC-017, ESC-025, ESC-026, SUB-020). The single agent needs those checks.

## Limits

These are the same cases and saved answers as in [ADR 0001](../adr/0001-orchestration.md), so this confirms that measurement on mirrored traffic; it is not independent evidence. The held-out cases were not used.

## Reproduce

```powershell
docker compose --profile shadow up -d --build --wait
docker compose --profile sim --profile shadow run --rm simulator --shadow --sessions 300 --per-minute 0 --seed 21
uv run python -m simulator.experiment results/simulator/20261221T165553Z_steady.json
```

Result: `results/experiments/20261221T170630Z_shadow.json`.
