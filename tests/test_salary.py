"""Tests for salary/attendance calculations: classification, working days."""
import datetime


# ── Attendance classification (classify_by_worked_minutes) ───────────────────
# Signature: classify_by_worked_minutes(login_status, total_minutes, s_start, s_end, min_half_minutes=None)
# Returns "Full Day", "Late - Full Day", "Half Day" or "Absent"
# Logic: total_minutes >= 75% of the shift → Full Day / Late - Full Day;
# >= the half-day minimum (company setting, default 3 h) → Half Day; else Absent

class TestClassifyByWorkedMinutes:
    S_START = datetime.time(9, 0)
    S_END = datetime.time(18, 0)   # 540-minute shift

    def _classify(self, login_status, total_minutes):
        from utils.attendance_utils import classify_by_worked_minutes
        return classify_by_worked_minutes(login_status, total_minutes, self.S_START, self.S_END)

    def test_full_day_on_normal_login(self):
        assert self._classify("Normal", 480) == "Full Day"

    def test_late_full_day_on_late_login(self):
        assert self._classify("Late Login", 480) == "Late - Full Day"

    def test_half_day_when_below_75_percent(self):
        # 75% of 540 min = 405 min; 400 < 405 → Half Day
        result = self._classify("Normal", 400)
        assert result == "Half Day"

    def test_full_day_at_exactly_75_percent(self):
        # 540 * 0.75 = 405 min
        result = self._classify("Normal", 405)
        assert result == "Full Day"

    def test_full_day_above_threshold(self):
        result = self._classify("Normal", 540)
        assert result == "Full Day"

    def test_zero_minutes_is_absent(self):
        assert self._classify("Normal", 0) == "Absent"

    def test_exactly_three_hours_is_half_day(self):
        assert self._classify("Normal", 180) == "Half Day"

    def test_just_under_three_hours_is_absent(self):
        assert self._classify("Normal", 179) == "Absent"
        assert self._classify("Late Login", 179) == "Absent"

    def test_minimum_follows_the_company_setting(self, mocker):
        mocker.patch("utils.config._settings", return_value={"half_day_min_hours": 4})
        assert self._classify("Normal", 239) == "Absent"
        assert self._classify("Normal", 240) == "Half Day"

    def test_explicit_minimum_wins(self):
        from utils.attendance_utils import classify_by_worked_minutes
        assert classify_by_worked_minutes("Normal", 60, self.S_START, self.S_END, min_half_minutes=60) == "Half Day"
        assert classify_by_worked_minutes("Normal", 59, self.S_START, self.S_END, min_half_minutes=60) == "Absent"

    def test_overnight_shift_uses_its_real_length(self):
        from utils.attendance_utils import classify_by_worked_minutes
        start, end = datetime.time(22, 0), datetime.time(6, 0)       # 480-minute night shift
        assert classify_by_worked_minutes("Normal", 360, start, end) == "Full Day"
        assert classify_by_worked_minutes("Normal", 200, start, end) == "Half Day"
        assert classify_by_worked_minutes("Normal", 100, start, end) == "Absent"


class TestHalfDayMinMinutes:
    def test_default_is_three_hours(self, mocker):
        import utils.config as cfg
        mocker.patch("utils.config._settings", return_value={})
        assert cfg.half_day_min_minutes() == 180

    def test_bad_or_out_of_range_values(self, mocker):
        import utils.config as cfg
        for raw, want in (("abc", 180), (None, 180), (-2, 0), (99, 720), ("2.5", 150)):
            mocker.patch("utils.config._settings", return_value={"half_day_min_hours": raw})
            assert cfg.half_day_min_minutes() == want, raw


# ── get_working_days ──────────────────────────────────────────────────────────
# Signature: get_working_days(year, month) → list[datetime.date]
# Excludes whichever weekdays this company's Settings -> Working Days isn't
# configured for (company_settings.working_days, default "Mon,Tue,Wed,Thu,Fri"
# -- a 5-day week). It used to hardcode "every day except Sunday" (a 6-day
# week) regardless of what was actually configured; these tests assume the
# column's own stated default (Mon-Fri) is in effect, which is the ambient
# state unless some other test has left company_settings.working_days set
# to something else and not cleaned up after itself.

class TestGetWorkingDays:
    def test_returns_list_of_dates(self):
        from utils.attendance_utils import get_working_days
        days = get_working_days(2025, 1)
        assert isinstance(days, list)
        assert all(isinstance(d, datetime.date) for d in days)

    def test_no_sundays_in_result(self):
        from utils.attendance_utils import get_working_days
        days = get_working_days(2025, 1)
        assert not any(d.weekday() == 6 for d in days), "Sundays must be excluded"

    def test_january_2025_day_count(self):
        from utils.attendance_utils import get_working_days
        # Jan 2025: 31 days, 4 Sundays (5,12,19,26) + 4 Saturdays (4,11,18,25)
        # -> 23 working days under the default Mon-Fri week.
        days = get_working_days(2025, 1)
        assert len(days) == 23

    def test_february_2025_day_count(self):
        from utils.attendance_utils import get_working_days
        # Feb 2025: 28 days, 4 Sundays + 4 Saturdays (1,8,15,22) -> 20 working
        # days under the default Mon-Fri week.
        days = get_working_days(2025, 2)
        assert len(days) == 20

    def test_all_days_within_month(self):
        from utils.attendance_utils import get_working_days
        days = get_working_days(2025, 3)
        assert all(d.month == 3 and d.year == 2025 for d in days)
