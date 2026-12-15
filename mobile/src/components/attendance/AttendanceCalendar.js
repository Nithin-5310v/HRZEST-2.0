import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";
import { Calendar } from "react-native-calendars";

import { useTheme } from "../../store/ThemeContext";

export default function AttendanceCalendar({
  records = [],
  month,
  year,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const markedDates = useMemo(() => {
    const marks = {};

    records.forEach((item) => {
      if (!item.date) return;

      const statusStr = (item.status || item.attendance_type || item.login_status || "").toLowerCase();
      // Status fills behind a white day number. Orange and the two purples
      // have no fill token: these fixed shades keep white at 4.5:1 or more
      // in both modes. An unknown status gets a neutral fill with main text.
      let color = colors.borderStrong;
      let textColor = colors.onPrimary;

      if (statusStr.includes("present") || statusStr.includes("full day")) {
        color = colors.success;
      } else if (statusStr.includes("late")) {
        color = colors.warning;
      } else if (statusStr.includes("half")) {
        color = "#C2410C";
      } else if (statusStr.includes("holiday") || statusStr.includes("week off")) {
        color = "#7C3AED";
      } else if (statusStr.includes("absent")) {
        color = colors.danger;
      } else if (statusStr.includes("leave")) {
        color = "#9333EA";
      } else {
        color = colors.borderStrong;
        textColor = colors.text;
      }

      marks[item.date] = {
        selected: true,
        selectedColor: color,
        selectedTextColor: textColor,
      };
    });

    return marks;
  }, [records, colors]);

  return (
    <View style={styles.card}>
      <View style={styles.header}>
        <Text style={styles.title}>
          Attendance Calendar
        </Text>

        <Text style={styles.subtitle}>
          Monthly Attendance Overview
        </Text>
      </View>

      <Calendar
        // react-native-calendars builds its styles from `theme` once, on
        // mount: remount it when light/dark changes.
        key={colors.mode}
        current={`${year}-${String(month).padStart(2, "0")}-01`}
        markedDates={markedDates}
        enableSwipeMonths
        firstDay={1}
        hideExtraDays={false}
        theme={{
          calendarBackground: colors.card,

          monthTextColor: colors.primaryText,
          textMonthFontWeight: "800",
          textMonthFontSize: 18,

          textDayFontSize: 15,
          textDayFontWeight: "700",

          textDayHeaderFontWeight: "700",
          textDayHeaderFontSize: 13,

          textSectionTitleColor: colors.textLight,

          dayTextColor: colors.text,

          todayTextColor: colors.primaryText,

          selectedDayTextColor: colors.onPrimary,

          arrowColor: colors.primaryText,

          textDisabledColor: colors.borderStrong,
        }}
        style={styles.calendar}
      />
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  card: {
    backgroundColor: colors.card,

    borderRadius: 26,

    marginTop: 22,

    overflow: "hidden",

    shadowColor: "#000",
    shadowOpacity: 0.06,
    shadowRadius: 14,
    shadowOffset: {
      width: 0,
      height: 6,
    },

    elevation: 5,
  },

  header: {
    paddingHorizontal: 22,
    paddingTop: 22,
    paddingBottom: 12,
  },

  title: {
    fontSize: 20,
    fontWeight: "800",
    color: colors.text,
  },

  subtitle: {
    marginTop: 4,
    color: colors.textSecondary,
    fontSize: 13,
    fontWeight: "600",
  },

  calendar: {
    paddingBottom: 18,
  },
});