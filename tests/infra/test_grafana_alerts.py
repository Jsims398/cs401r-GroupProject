"""infrastructure/grafana/alerts.py: the committed alerts.json matches the code and is well formed."""
import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("alerts", ROOT / "infrastructure" / "grafana" / "alerts.py")
alerts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(alerts)


def test_committed_json_is_generated_from_the_code():
    committed = json.loads((ROOT / "infrastructure" / "grafana" / "alerts.json").read_text(encoding="utf-8"))
    assert committed == json.loads(json.dumps(alerts.group())), "run: python infrastructure/grafana/alerts.py build"


def test_rules_are_well_formed():
    rules = alerts.group()["rules"]
    uids = [r["grafana_alert"]["uid"] for r in rules]
    assert len(uids) == len(set(uids)) and all(len(u) <= 40 for u in uids)
    for r in rules:
        ga = r["grafana_alert"]
        refs = [d["refId"] for d in ga["data"]]
        assert refs == ["A", "B", "C"] and ga["condition"] == "C"
        assert ga["data"][0]["datasourceUid"] in (alerts.LOKI, alerts.CLOUDWATCH)
        assert ga["notification_settings"]["receiver"] == alerts.RECEIVER
        assert r["annotations"]["summary"] and r["annotations"]["how_to_test"]
        expr = ga["data"][0]["model"].get("expr", "")
        if expr:
            assert 'env="dev"' in expr  # never a bare {} selector on the shared Loki stack


def test_no_contact_details_in_the_repo():
    text = (ROOT / "infrastructure" / "grafana" / "alerts.json").read_text(encoding="utf-8")
    assert "@" not in text
