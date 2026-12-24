import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOTS = ROOT / "data/snapshots"


class ConfigureDashboardTests(unittest.TestCase):
    def configure(self, app, snapshot):
        return subprocess.run([sys.executable, ROOT / "scripts/configure_dashboard.py", "--app", app,
                               "--snapshot", SNAPSHOTS / snapshot, "--complete"], capture_output=True, text=True)

    def test_snapshot_must_cover_every_week(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "src/data.json"
            target.parent.mkdir()
            target.write_text('{"id": "app"}', encoding="utf-8")
            rejected = self.configure(directory, "dashboard-week10-release-2026-11-16.json")
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn("no season schedule", rejected.stderr)
            self.assertEqual(target.read_text(encoding="utf-8"), '{"id": "app"}')
            accepted = self.configure(directory, "dashboard-tracker-review-2026-11-16.json")
            self.assertEqual(accepted.returncode, 0, accepted.stderr)
            configured = json.loads(target.read_text(encoding="utf-8"))
            self.assertEqual((configured["id"], len(configured["seasonSchedule"])), ("app", 18))


if __name__ == "__main__":
    unittest.main()
