import os
import subprocess
import sys
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from trading_calendar import plan

ROOT = Path(__file__).resolve().parent

class CalendarTest(unittest.TestCase):
    def test_market_dates(self):
        cases = {
            "2026-10-23": None,  # typhoon closure
            "2026-10-27": "2026-10-22",
            "2026-12-25": None,
            "2026-12-28": "2026-12-24",
            "2027-01-01": None,
            "2027-01-04": "2026-12-31",
            "2027-02-02": None,
            "2027-02-03": None,
            "2027-02-11": "2027-02-01",
            "2027-06-09": None,
            "2027-06-10": "2027-06-08",
            "2026-12-26": None,
        }
        for run, expected in cases.items():
            with self.subTest(run=run):
                result = plan(date.fromisoformat(run))
                self.assertEqual(result.isoformat() if result else None, expected)

    def test_unknown_calendar_fails(self):
        with self.assertRaises(ValueError):
            plan(date(2028, 1, 3))

    def test_predict_closed_day_does_not_touch_old_workbook(self):
        with TemporaryDirectory() as directory:
            output = Path(directory)
            old = output / "v4主力_20261224.xlsx"
            old.write_bytes(b"historical")
            env = {**os.environ, "PREDICTION_RUN_DATE": "2026-12-25",
                   "PREDICTION_OUTPUT_DIR": directory}
            env.pop("FINMIND_TOKEN", None)
            run = subprocess.run([sys.executable, str(ROOT / "predict.py")],
                                 cwd=ROOT, env=env, capture_output=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(list(output.iterdir()), [old])
            self.assertEqual(old.read_bytes(), b"historical")

    def test_predict_rejects_mismatched_date(self):
        env = {**os.environ, "PREDICTION_RUN_DATE": "2026-12-28",
               "PREDICTION_BASE_DATE": "2026-12-25"}
        env.pop("FINMIND_TOKEN", None)
        run = subprocess.run([sys.executable, str(ROOT / "predict.py")],
                             cwd=ROOT, env=env, capture_output=True)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("預測基準日與交易日曆不一致", run.stderr.decode())

if __name__ == "__main__":
    unittest.main()
