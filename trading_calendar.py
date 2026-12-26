"""TWSE scheduled cash-market calendar (Taiwan local dates).

Reviewed official schedules:
2026: https://www.twse.com.tw/holidaySchedule/holidaySchedule?queryYear=115&response=html
Oct 23 (typhoon): https://wwwc.twse.com.tw/zh/announcement/announcement/detail.html?233B3393D1E411F19A80005056BE3760=
Actual sessions: https://www.twse.com.tw/indicesReport/MI_5MINS_HIST?date=20261013&response=html
Dec 25: https://www.twse.com.tw/zh/announcement/announcement/detail.html?1406F680F50611F19A80005056BE3760=
2027: https://www.twse.com.tw/holidaySchedule/holidaySchedule?queryYear=116&response=html
TPEx 2027: https://dsp.tpex.org.tw/storage/eb_data/11511/115008038711-1.pdf

This includes reviewed historical closures, not a real-time typhoon/unscheduled closure
feed. Update the relevant year's closed dates if exchanges announce changes,
and add the official next-year schedule before year-end. Unknown years fail
closed (never silently use weekdays). Weekends are non-trading.
"""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import argparse

# Weekday closures only, including settlement-only days before Lunar New Year.
_CLOSED = {
    2026: "01-01 02-12 02-13 02-16 02-17 02-18 02-19 02-20 02-27 "
          "04-03 04-06 05-01 06-19 09-25 09-28 10-09 10-23 10-26 12-25",
    2027: "01-01 02-02 02-03 02-04 02-05 02-08 02-09 02-10 03-01 "
          "04-05 04-06 04-30 06-09 09-15 09-28 10-11 10-25 12-24 12-31",
}

def taiwan_today():
    return datetime.now(ZoneInfo("Asia/Taipei")).date()

def is_session(day):
    if day.year not in _CLOSED:
        raise ValueError(f"交易日曆尚未核對 {day.year} 年，停止預測；請更新 trading_calendar.py")
    return day.weekday() < 5 and day.strftime("%m-%d") not in _CLOSED[day.year].split()

def previous_session(day):
    prior = day - timedelta(days=1)
    while not is_session(prior):
        prior -= timedelta(days=1)
    return prior

def plan(day):
    return previous_session(day) if is_session(day) else None

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-date", type=date.fromisoformat, default=taiwan_today())
    args = parser.parse_args()
    base = plan(args.run_date)
    print(f"run_date={args.run_date.isoformat()}")
    print(f"should_run={'true' if base else 'false'}")
    print(f"base_date={base.isoformat() if base else ''}")

if __name__ == "__main__":
    main()
