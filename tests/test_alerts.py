"""The alert rules must watch metrics the services really send. `make alerts-test` runs promtool on them."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SUFFIXES = ("_total", "_bucket", "_sum", "_count")


def sent_metrics() -> set[str]:
    source = (ROOT / "services" / "common" / "telemetry.py").read_text(encoding="utf-8")
    names = set(re.findall(r'create_(?:counter|histogram|gauge)\(\s*"(nile_\w+)"', source))
    names |= {f"nile_{group}_latency_seconds" for group in ("tool", "model", "case")}
    return names


def test_every_alert_watches_a_metric_the_services_send() -> None:
    rules = yaml.safe_load((ROOT / "monitoring" / "alerts.yaml").read_text(encoding="utf-8"))
    alerts = [rule for group in rules["groups"] for rule in group["rules"]]
    assert len(alerts) >= 3
    known = sent_metrics()
    for alert in alerts:
        used = set(re.findall(r"nile_\w+", alert["expr"]))
        assert used, alert["alert"]
        for name in used:
            base = next((name.removesuffix(s) for s in SUFFIXES if name.endswith(s)), name)
            assert base in known, f"{alert['alert']} watches {name}, which nothing sends"
        assert alert["annotations"]["runbook"].startswith("docs/runbooks/alerts.md#")
        if alert["alert"] != "DriftDetected":  # the shadow agent works on copies, so it must not page anyone
            assert alert["expr"].count("nile_") == alert["expr"].count('job!="agent-shadow"')


def test_prometheus_loads_the_rules() -> None:
    config = yaml.safe_load((ROOT / "monitoring" / "prometheus.yaml").read_text(encoding="utf-8"))
    assert config["rule_files"] == ["/etc/prometheus/alerts.yaml"]
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "./monitoring/alerts.yaml:/etc/prometheus/alerts.yaml:ro" in compose
