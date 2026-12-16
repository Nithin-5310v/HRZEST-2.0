import React, { useRef, useState } from "react";
import {
  ScrollView,
  StyleSheet,
  RefreshControl,
  Text,
} from "react-native";
import { LinearGradient } from "expo-linear-gradient";

import { fetchEmployeeAttendance } from "../../api/client";
import useLiveRefresh, { formatUpdated } from "../../utils/useLiveRefresh";

import { useTheme } from "../../store/ThemeContext";

import LoadingSkeleton from "../../components/ui/LoadingSkeleton";
import AttendanceScannerModal from "../AttendanceScannerModal";

import MonthYearPicker from "../../components/attendance/MonthYearPicker";
import AttendanceSummaryCard from "../../components/attendance/AttendanceSummaryCard";
import AttendanceStatusCard from "../../components/attendance/AttendanceStatusCard";
import AttendanceCalendar from "../../components/attendance/AttendanceCalendar";
import AttendanceLegend from "../../components/attendance/AttendanceLegend";
import AttendanceHistoryCard from "../../components/attendance/AttendanceHistoryCard";
import AttendanceEmptyState from "../../components/attendance/AttendanceEmptyState";
import AttendanceReportButton from "../../components/attendance/AttendanceReportButton";

import ProfileHeader from "../../components/profile/ProfileHeader";
import { localISODate } from "../../utils/dates";
import { reportError } from "../../utils/crashReporting";

export default function AttendanceScreen() {
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);

  const today = new Date();

  const [month, setMonth] = useState(today.getMonth() + 1);
  const [year, setYear] = useState(today.getFullYear());

  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [showScanner, setShowScanner] = useState(false);

  const [attendance, setAttendance] = useState([]);

  // Which month the list on screen belongs to: a failed background refresh
  // keeps showing that month's records instead of blanking the screen.
  const loadedMonth = useRef(null);

  const loadAttendance = async () => {
    const key = `${year}-${month}`;
    let ok = false;
    try {
      const res = await fetchEmployeeAttendance(year, month);
      if (res.data?.ok) {
        setAttendance(res.data.records || []);
        loadedMonth.current = key;
        ok = true;
      }
    } catch (e) { reportError(e, { where: "AttendanceScreen" }); }
    if (!ok && loadedMonth.current !== key) {
      setAttendance([]);
      loadedMonth.current = key;
    }

    setLoading(false);
    setRefreshing(false);
    return ok;
  };

  // Reloads on opening the screen and every 30 s while it's open, so a
  // check-in made on Home shows here straight away (useLiveRefresh.js).
  const { lastUpdated } = useLiveRefresh(loadAttendance, [month, year]);

  const previousMonth = () => {
    if (month === 1) {
      setMonth(12);
      setYear((y) => y - 1);
    } else {
      setMonth((m) => m - 1);
    }
  };

  const nextMonth = () => {
    if (month === 12) {
      setMonth(1);
      setYear((y) => y + 1);
    } else {
      setMonth((m) => m + 1);
    }
  };

  const present = attendance.filter((x) => {
    const s = (x.attendance_type || x.login_status || x.status || "").toLowerCase();
    return s.includes("present") || s.includes("full day") || s.includes("half day");
  }).length;

  const absent = attendance.filter((x) => {
    const s = (x.attendance_type || x.login_status || x.status || "").toLowerCase();
    return s.includes("absent");
  }).length;

  const late = attendance.filter((x) => {
    const s = (x.attendance_type || x.login_status || x.status || "").toLowerCase();
    return s.includes("late");
  }).length;

  const totalMarked = attendance.length;
  const percentage = totalMarked === 0 ? 0 : Math.round((present / totalMarked) * 100);

  // Today's or latest attendance record
  const todayIso = localISODate();
  const todayRecord = attendance.find((x) => x.date === todayIso) || attendance[0] || {};

  const checkInTime = todayRecord.login_time || todayRecord.check_in || "--:--";
  const checkOutTime = todayRecord.logout_time || todayRecord.check_out || "--:--";
  const statusVal = todayRecord.attendance_type || todayRecord.login_status || todayRecord.status || "Not Marked";

  let hoursVal = "--";
  if (todayRecord.worked_minutes) {
    const h = Math.floor(todayRecord.worked_minutes / 60);
    const m = todayRecord.worked_minutes % 60;
    hoursVal = `${h}h ${m}m`;
  } else if (todayRecord.hours) {
    hoursVal = `${todayRecord.hours} hrs`;
  } else if (todayRecord.login_time && !todayRecord.logout_time) {
    hoursVal = "In Progress";
  }

  if (loading) {
    return (
      <LinearGradient
        colors={colors.screenGradient}
        style={{ flex: 1 }}
      >
        <LoadingSkeleton />
      </LinearGradient>
    );
  }

  return (
    <LinearGradient
      colors={colors.screenGradient}
      style={styles.container}
    >
      <AttendanceScannerModal
        visible={showScanner}
        onClose={() => setShowScanner(false)}
        onSuccess={() => loadAttendance()}
      />

      <ProfileHeader title="Attendance Logs" subtitle="EMPLOYEE PORTAL" />

      <ScrollView
        showsVerticalScrollIndicator={false}
        contentContainerStyle={styles.content}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={() => {
              setRefreshing(true);
              loadAttendance();
            }}
            colors={[colors.primary]}
            tintColor={colors.primaryText}
          />
        }
      >
        <MonthYearPicker
          month={month}
          year={year}
          onPrevious={previousMonth}
          onNext={nextMonth}
        />
        {lastUpdated && (
          <Text testID="attendanceUpdated" style={styles.updatedText}>
            {formatUpdated(lastUpdated)}
          </Text>
        )}
        <AttendanceReportButton year={year} month={month} />

        <AttendanceSummaryCard
          percentage={percentage}
          present={present}
          absent={absent}
          late={late}
        />

        <AttendanceStatusCard
          checkIn={checkInTime}
          checkOut={checkOutTime}
          workingHours={hoursVal}
          status={statusVal}
          onCheckIn={() => setShowScanner(true)}
        />

        {attendance.length > 0 ? (
          <>
            <AttendanceCalendar
              month={month}
              year={year}
              records={attendance}
            />

            <AttendanceLegend />

            <AttendanceHistoryCard
              records={attendance}
            />
          </>
        ) : (
          <AttendanceEmptyState />
        )}
      </ScrollView>
    </LinearGradient>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  updatedText: { fontSize: 11, color: colors.textLight, textAlign: "right", marginTop: 4, marginBottom: 2 },
  container: {
    flex: 1,
  },

  header: {
    paddingHorizontal: 20,
    paddingTop: 56,
    paddingBottom: 18,

    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
  },

  menuButton: {
    width: 46,
    height: 46,
    borderRadius: 14,

    backgroundColor: colors.card,

    justifyContent: "center",
    alignItems: "center",

    elevation: 4,

    shadowColor: colors.shadow,
    shadowOpacity: 0.05,
    shadowRadius: 8,
    shadowOffset: {
      width: 0,
      height: 3,
    },
  },

  profile: {
    width: 46,
    height: 46,
    borderRadius: 14,

    backgroundColor: colors.card,

    justifyContent: "center",
    alignItems: "center",

    elevation: 4,

    shadowColor: colors.shadow,
    shadowOpacity: 0.05,
    shadowRadius: 8,
    shadowOffset: {
      width: 0,
      height: 3,
    },
  },

  smallTitle: {
    fontSize: 13,
    color: colors.textSecondary,
    textAlign: "center",
    fontWeight: "600",
  },

  title: {
    marginTop: 3,
    fontSize: 28,
    color: colors.text,
    fontWeight: "800",
    textAlign: "center",
  },

  content: {
    paddingHorizontal: 18,
    paddingBottom: 120,
  },
});