"""The end-of-run reports list the devices the inventory source had but could not collect."""

import json

from nornir_sot.tasks.report import print_summary_report, save_summary_report


def test_skipped_devices_are_reported_with_their_reason(tmp_path, capsys):
    skipped = {"DC02-PE-LL3-02": "platform 'cisco_iosxe' → no inventory group", "R9": "no IP"}

    print_summary_report({}, {}, 1.0, skipped)
    out = capsys.readouterr().out
    assert "Skipped         : " in out
    assert "DC02-PE-LL3-02" in out and "platform 'cisco_iosxe' → no inventory group" in out
    assert "R9" in out and "no IP" in out

    path = tmp_path / "report.json"
    save_summary_report({}, {}, 1.0, str(path), skipped=skipped)
    report = json.loads(path.read_text())
    assert report["totals"]["skipped"] == 2
    assert report["skipped_hosts"] == {
        "DC02-PE-LL3-02": {"reason": "platform 'cisco_iosxe' → no inventory group"},
        "R9": {"reason": "no IP"},
    }
