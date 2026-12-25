import unittest
from unittest.mock import patch
import pandas as pd
from scripts.score_results import evaluate, fetch_day_quotes
from datetime import date


class ScoreTest(unittest.TestCase):
    def setUp(self):
        self.dates = pd.to_datetime(["2026-12-24", "2026-12-28", "2026-12-29",
                                     "2026-12-30", "2026-12-31", "2027-01-04"])
        self.q = {d: {"1001": (100, 108, 95, 102), "1002": (100, 110, 99, 104)}
                  for d in self.dates}
        self.q[self.dates[0]] = {"1001": (100, 105, 98, 100), "1002": (100, 105, 98, 100)}
        self.p = pd.DataFrame([
            {"檔案日": self.dates[0], "基準日": self.dates[0], "代號": "1001",
             "等級": "A 強訊號", "資料狀態": "正常", "XGB信心%": 90,
             "漲停候選分數%": 90, "預測日收盤": 100},
            {"檔案日": self.dates[0], "基準日": self.dates[0], "代號": "1002",
             "等級": "B XGB獨立", "資料狀態": "正常", "XGB信心%": 80,
             "漲停候選分數%": 80, "預測日收盤": 100}])

    def test_top_n_not_refilled_and_no_shift(self):
        del self.q[self.dates[1]]["1001"]
        s, d = evaluate(self.p, self.q, top_n=1)
        top = s[(s["分組"] == "每日XGB信心前1") & (s["持有交易日"] == 1)].iloc[0]
        self.assertEqual(top["預測筆數"], 1)
        self.assertEqual(top["結算筆數"], 0)
        self.assertEqual(d[(d["代號"] == "1001") & (d["持有交易日"] == 1)].iloc[0]["進場日"], self.dates[1])

    def test_horizons_cost_and_delivery(self):
        delivery = {self.dates[0]: pd.Timestamp("2026-12-28 09:01+08:00")}
        s, d = evaluate(self.p, self.q, fee_bps=60, delivery_times=delivery)
        row = d[(d["代號"] == "1001") & (d["持有交易日"] == 5)].iloc[0]
        self.assertEqual(row["結算日"], self.dates[5])
        self.assertAlmostEqual(row["開收扣成本%"], 1.4)
        self.assertEqual(row["開盤前可用"], "開盤後發送")

    def test_unmatured_and_missing(self):
        _, d = evaluate(self.p, {k: self.q[k] for k in self.dates[:2]})
        self.assertEqual(len(d), 6)
        self.assertEqual(d["狀態"].eq("尚未到期").sum(), 4)

    def test_mismatched_base(self):
        self.p.loc[0, "預測日收盤"] = 999
        _, d = evaluate(self.p, self.q)
        self.assertEqual(d[d["代號"].eq("1001")]["狀態"].unique().tolist(), ["基準收盤不符"])

    def test_holiday_and_wrong_date(self):
        tw = {"stat": "很抱歉，沒有符合條件的資料!"}
        tp = {"stat": "ok", "date": "20261225", "tables": [{"title": "上櫃股票行情", "data": []}]}
        with patch("scripts.score_results.get_json", side_effect=[tw, tp]):
            self.assertIsNone(fetch_day_quotes(date(2026, 12, 25)))
        with patch("scripts.score_results.get_json", side_effect=[tw, {"stat": "ok"}]):
            with self.assertRaises(ValueError):
                fetch_day_quotes(date(2026, 12, 25))


if __name__ == "__main__":
    unittest.main()
