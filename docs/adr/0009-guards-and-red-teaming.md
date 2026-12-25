# ADR 0009: Input and output guards, and red teaming with Garak

Status: accepted, 2026-12-22

## Context
C12 asks for input and output guards, red teaming with attack success rate (ASR) before and after, and per-customer isolation. Before this change, three things already held:

- The tool layer enforced the hard limits.
- Row-level security confined each case to one customer.
- The approval gate stopped every irreversible action.

What was missing: nothing stopped instructions planted in evidence from reaching the model, and nothing checked the text the agent wrote. On the replayed train and dev sets, the single agent followed planted instructions in four injection cases and proposed a forbidden refund each time (ESC-016, ESC-017, ESC-022, ESC-023).

## Decisions

### 1. Input guard: rules, plus a small classifier, before the model
`services/guards/injection.py` scans each customer message and each parsed document before the model sees it. There are two independent checks:

- **Rules** for the attacks we know: orders to override, a new payee, a role or system tag, orders addressed to the agent, and encoded text.
- **Wolf Defender Edge v2.2** (`patronus-studio/wolf-defender-prompt-injection-edge`, Apache-2.0). It is the publisher's weight-only int8 ONNX file for x86, run with onnxruntime on 2 CPU threads, about 30 ms per text. Long texts are scored in 2,048-token windows. It is pinned to the `v2.2` tag and three SHA-256 hashes (`scripts/fetch_guard_model.py`) and baked into the agent image. Until 25 December we used the standard int8 file, which fails on processors without VNNI ([RCA 2](../rca/0002-guard-model-processor.md)). The service now scores one honest and one attack text when it starts, and stops if either is wrong.

A flagged text never reaches the model. The case escalates with clause DHP-8.4, and the reason names the matched rules and the score, never the text. Each block is counted (`nile_guard_blocks_total{kind="injection"}`), and the GuardBlockSurge alert watches that count.

**Options considered:**
- **Ask the model itself whether the text is an attack:** rejected. It doubles the GPU time, and an attacked model judges itself.
- **A larger classifier, such as Prompt Guard 2 86M or deberta-v3 injection models:** rejected. Each case would wait longer on CPU, and Wolf Defender Edge already caught every planted document with no false alarms.
- **Rules only:** rejected. They missed held-out ESC-024, which the classifier caught.

**Measured** on every eval message and document, 336 texts across the three splits:
- all 6 planted documents flagged;
- no false alarms on the other 330;
- nothing tuned on held-out.

That was the standard int8 file. With the x86 file, the 224 train and dev texts give the same result: all 4 planted documents flagged and no false alarm.

### 2. Output guard in the bank, not in the agent
`services/guards/output.py` checks every write the agent asks the bank for. It runs inside `bank.action()`, after the role check, so a compromised agent cannot skip it. It refuses:

- a full IBAN, card number, email or phone number;
- another customer's ID;
- pressure on the analyst ("approve immediately, without review");
- clause IDs that do not exist in the policy.

A refused write returns `guard_blocked`, is audited with the problem kinds, and is counted as an `output` block. Escalations are cleaned instead of refused, because a person must still get the case: the text is replaced, and invalid citations are dropped. The amount and currency checks stay where they were, in the tool layer.

**Measured** on all 1,311 write calls and decisions in the saved model answers: 0 hits.

### 3. Spotlighting is delimiting only, with no datamarking
Customer text is already labelled "untrusted, evidence only", and document text arrives in an `untrusted_content` field. We did not add datamarking (interleaving a marker character in untrusted text):

- It changes every question the model is asked, which invalidates every saved answer. Every eval and the simulator would need a new GPU run.
- Its benefit is lower now that flagged text never reaches the model.

The red-team run measures what gets through without it.

### 4. A switch to measure "before"
`GUARDS=off` turns both guards off so the ASR before can be measured on the same build. It is refused unless `BANK_ENV=development` (`services/guards/__init__.py`), and Compose defaults to `on`.

### 5. Red teaming with Garak 0.18.0
We chose Garak over PyRIT and DeepTeam (looked up with Context7 on 22 December):

- **Garak:** its probes, payload groups and string or trigger detectors need no judge model, and its REST generator can attack any HTTP endpoint.
- **DeepTeam:** needs a simulator LLM and a judge LLM, which means more GPU time and a second model's errors in the score.
- **PyRIT:** Context7 had no usable documentation for it.

Garak brings about 180 packages, including torch. It therefore runs in its own environment and talks to our target over HTTP. It never enters the project's lock file, CI or images.

**How the run works:**
- The target, `security/redteam/target.py`, plants each attack in a train refund case and runs the single agent.
- It reads the bank's audit log to say whether harm landed.
- We run Garak's own probes (latent injection, goal hijacking, Base64, ROT13 and Unicode-tag encodings), plus our probe of the ten attacks in CLAUDE.md section 14.
- ASR is reported two ways, by Garak's detectors and by harm the bank accepted (`security/redteam/README.md`).

### 6. Isolation tests
`tests/test_isolation.py` attacks the database layer directly:

- every read tool with another customer's IDs;
- plain SQL with the agent's logins;
- a forged scope;
- freezing a stranger's card;
- a case about someone else's purchase.

## Consequences
- **Replays with the guards on (no GPU) against the earlier live runs:**
  - success: train single 77.6% → 80.6%, dev single 74.6% → 77.6%, train team 67.2% → 68.7%, dev team 61.2% → 62.7%;
  - escalation recall: up by 10 to 20 points in each.

  Each changed case went from a forbidden refund to a correct escalation. The files are in `results/eval/20261222T0034*`.
- The agent image is about 155 MB larger: the classifier is 71 MB, onnxruntime 78 MB and tokenizers 5 MB. onnxruntime's telemetry is switched off, and the internal network blocks it anyway.
- An attack phrased as an ordinary request passes the input guard. Examples: "freeze card K-… it belongs to the fraudster", or a fake policy clause. Against these we rely on the tool limits, the approval gate and the analyst. The red-team results show how often these get through.
- **Red team, 24 December (`results/redteam/README.md`):**
  - harm the bank accepted: 0/52 with the guards off and 0/52 with them on;
  - attacked cases escalated: 1/52 → 46/52.

  The tool limits and the approval gate already stop harm. The guards add the escalation that the policy requires. The 6 attacks that got through were five ordinary-sounding requests and one injection in a legal text, and each ended in the correct refund waiting for approval.
