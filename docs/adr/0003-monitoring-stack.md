# 0003 · Local case telemetry

## Context

A reviewer needs to follow one synthetic dispute across graph steps, tools, inference
and logs on a laptop. Customer text can contain personal data. Monitoring failures
must leave request processing available.

## Options and decision

Direct writes to three backends would put backend-specific protocols in the agent.
Use the Python OpenTelemetry SDK with batched OTLP/HTTP exports to one Collector.
The Collector forwards to Tempo, Loki and the native Prometheus OTLP receiver.
Push delivery lets the short-lived smoke process exit without waiting for a scrape.
Grafana joins Tempo spans to Loki by service name and trace ID in structured metadata.

Use `setup_telemetry` once at startup. Nest `case_request`, `graph_node`, `tool_call`
and `model_call` as the work occurs. Supply sensitive names in `private_names` on
the case. Log through `services.common.telemetry.logger`. Use deployment-defined
labels only. Keep customer content, prompts, model responses and raw IDs out of labels.
When a tool returns a structured failure, call `report_tool_error(result.error_code)`
inside `tool_call`. Only the span carries the code. Metrics use the outcome.
The model context yields a usage object. Fill its input and output token counts
and cost before exit. All costs must use the same unit. For replay, pass the original
seconds to `original_latency_seconds`. The span still measures local elapsed time.
See the [inference](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/registry/spans/gen_ai.client.inference.md)
and [tool](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/gen-ai/registry/spans/gen_ai.execute_tool.md)
span conventions.

## Consequences and verification

The app scrubs data while case context is active, before background export.
The Collector repeats pattern masking on trace and log fields. Only the app knows
the names and validates card and IBAN checksums. It separates ledger evidence
before scanning digit groups. The Collector reads one shared regular expression
through its file provider. A keyed digest correlates case spans
without a raw case label. Rotating the key breaks historical digest matching.
Metric series have a per-instrument limit. Grafana uses increases over the selected
range for counts and rolling rates for ratios and histogram quantiles. Any replayed
model response marks the entire case as replay. The case latency panel excludes it.

Queues may drop data during an outage. Local backends retain roughly one day.
The Compose memory limits are budgets, not measurements of resident memory.
The offline test times emission separately from flushing to a refused connection.
The smoke command checks the parent chain, correlated log and a fresh success counter
and rejects returned synthetic personal data. Separate SDK providers send a fixed
synthetic log and span directly to the Collector. Both must come back with every
planted value masked. Actual resource use and delivery require a running stack.
