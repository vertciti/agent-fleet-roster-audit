"""Run with:  python3 -m unittest discover -s tests -v"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "fleet_roster_audit.py"


def run(roster, ledger, config=None, extra=()):
    cmd = [sys.executable, str(TOOL), "--roster", str(roster),
           "--ledger", str(ledger), "--format", "json", *extra]
    if config:
        cmd += ["--config", str(config)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return proc, (json.loads(proc.stdout) if proc.stdout.strip() else None)


class ExampleData(unittest.TestCase):
    def setUp(self):
        self.proc, self.report = run(ROOT / "examples/roster.csv",
                                     ROOT / "examples/quota_ledger.csv",
                                     ROOT / "examples/config.json")

    def test_totals_are_recomputed_not_trusted(self):
        quota = self.report["quota"]
        self.assertEqual(quota["recomputed_total_units"], 93)
        self.assertEqual(quota["published_total_units"], 90)
        self.assertEqual(quota["counted_rows"], 17)
        self.assertEqual(quota["orphans"], ["old-prototype"])

    def test_paper_backups_do_not_count_as_cover(self):
        backup = self.report["backups"]
        self.assertEqual(backup["active_seats"], 17)
        # Four seats claim an activated formal backup; only two survive
        # the evidence and roster checks.
        self.assertEqual(backup["by_category"]["formal_activated"], 4)
        self.assertEqual(backup["usable_backups"], 4)
        self.assertNotIn("finance-reconciler", backup["usable_seats"])
        self.assertNotIn("security-review", backup["usable_seats"])

    def test_concentration_is_named(self):
        codes = {a["code"] for a in self.report["anomalies"]}
        self.assertIn("backup-concentration", codes)
        self.assertIn("inactive-seat-counted", codes)
        self.assertIn("duplicate-seat-id", codes)

    def test_fail_on_anomaly_exits_one(self):
        proc, _ = run(ROOT / "examples/roster.csv", ROOT / "examples/quota_ledger.csv",
                      ROOT / "examples/config.json", extra=("--fail-on-anomaly",))
        self.assertEqual(proc.returncode, 1)


class CleanFleet(unittest.TestCase):
    def test_a_tidy_roster_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "roster.csv").write_text(
                "seat_id,level,quota_units,status,criticality,backup_type,"
                "backup_activated,backup_seat_id,backup_evidence,backup_review_by\n"
                "a,one,2,active,critical,formal,yes,b,drill 2026-01-02,\n"
                "b,one,2,active,standard,formal,yes,a,drill 2026-01-02,\n",
                encoding="utf-8")
            (tmp / "ledger.csv").write_text(
                "seat_id,level,base_units,performance_factor,issued_units,amount,group\n"
                "a,one,2,1.0,2,10,core\n"
                "b,one,2,1.0,2,10,core\n", encoding="utf-8")
            (tmp / "config.json").write_text(json.dumps({
                "as_of": "2026-01-15", "amount_per_unit": 5.0,
                "published_total_units": 4, "published_counted_rows": 2,
                "published_groups": {"core": 4}}), encoding="utf-8")
            proc, report = run(tmp / "roster.csv", tmp / "ledger.csv",
                               tmp / "config.json", extra=("--fail-on-anomaly",))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(report["anomalies"], [])
            self.assertEqual(report["backups"]["coverage"], 1.0)

    def test_missing_file_exits_two(self):
        proc, _ = run(ROOT / "examples/nope.csv", ROOT / "examples/quota_ledger.csv")
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
