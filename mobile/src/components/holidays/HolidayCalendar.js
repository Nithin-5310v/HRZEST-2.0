import React, { useMemo } from "react";
import {
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
} from "react-native";

import { useTheme } from "../../store/ThemeContext";

const WEEK_DAYS = [
  "Sun",
  "Mon",
  "Tue",
  "Wed",
  "Thu",
  "Fri",
  "Sat",
];

export default function HolidayCalendar({
  month = 5, // June (0 = January)
  year = 2026,
  holidays = [],
  selectedDate = null,
  onDatePress = () => {},
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);

  const calendar = useMemo(() => {
    const firstDay = new Date(year, month, 1).getDay();

    const totalDays = new Date(
      year,
      month + 1,
      0
    ).getDate();

    const days = [];

    for (let i = 0; i < firstDay; i++) {
      days.push(null);
    }

    for (let d = 1; d <= totalDays; d++) {
      days.push(d);
    }

    return days;
  }, [month, year]);

  const today = new Date();

  return (
    <View style={styles.container}>
      <Text style={styles.title}>
        Monthly Calendar
      </Text>

      <View style={styles.weekRow}>
        {WEEK_DAYS.map((day) => (
          <Text
            key={day}
            style={[
              styles.weekText,
              day === "Sun" &&
                styles.sundayText,
            ]}
          >
            {day}
          </Text>
        ))}
      </View>

      <View style={styles.grid}>
        {calendar.map((day, index) => {
          if (!day) {
            return (
              <View
                key={index}
                style={styles.emptyCell}
              />
            );
          }

          const holiday = holidays.find(
            (h) => h.day === day
          );

          const isToday =
            today.getDate() === day &&
            today.getMonth() === month &&
            today.getFullYear() === year;

          const isSelected =
            selectedDate === day;

          let background = colors.card;
          let textColor = colors.text;

          if (holiday) {
            background =
              holiday.type === "Public"
                ? colors.redBg
                : holiday.type ===
                  "Company"
                ? colors.blueBg
                : colors.purpleBg;

            textColor =
              holiday.type === "Public"
                ? colors.dangerText
                : holiday.type ===
                  "Company"
                ? colors.primaryText
                : colors.purple;
          }

          if (isToday) {
            background = colors.success;
            textColor = colors.onPrimary;
          }

          if (isSelected) {
            background = colors.primary;
            textColor = colors.onPrimary;
          }

          // On a filled (today / selected) cell the marker takes the
          // label colour, so it shows on the fill in both modes.
          const filled = isToday || isSelected;

          return (
            <TouchableOpacity accessibilityRole="button"
              key={index}
              activeOpacity={0.8}
              style={[
                styles.dayCell,
                {
                  backgroundColor:
                    background,
                },
              ]}
              onPress={() =>
                onDatePress(day)
              }
            >
              <Text
                style={[
                  styles.dayText,
                  {
                    color: textColor,
                  },
                ]}
              >
                {day}
              </Text>

              {holiday && (
                <View
                  style={[
                    styles.dot,
                    {
                      backgroundColor:
                        filled
                          ? colors.onPrimary
                          : holiday.type ===
                            "Public"
                          ? colors.dangerText
                          : holiday.type ===
                            "Company"
                          ? colors.primaryText
                          : colors.purple,
                    },
                  ]}
                />
              )}
            </TouchableOpacity>
          );
        })}
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginTop: 24,

    backgroundColor: colors.card,

    borderRadius: 22,

    padding: 18,

    borderWidth: 1,

    borderColor: colors.border,

    shadowColor: "#000",

    shadowOpacity: 0.04,

    shadowRadius: 10,

    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 2,
  },

  title: {
    fontSize: 20,

    fontWeight: "800",

    color: colors.text,

    marginBottom: 18,
  },

  weekRow: {
    flexDirection: "row",

    justifyContent: "space-between",

    marginBottom: 12,
  },

  weekText: {
    width: "14.2%",

    textAlign: "center",

    fontSize: 14,

    fontWeight: "700",

    color: colors.textSecondary,
  },

  sundayText: {
    color: colors.dangerText,
  },

  grid: {
    flexDirection: "row",

    flexWrap: "wrap",
  },

  emptyCell: {
    width: "14.2%",

    aspectRatio: 1,
  },

  dayCell: {
    width: "14.2%",

    aspectRatio: 1,

    justifyContent: "center",

    alignItems: "center",

    borderRadius: 14,

    marginBottom: 10,
  },

  dayText: {
    fontSize: 16,

    fontWeight: "700",
  },

  dot: {
    marginTop: 3,

    width: 6,

    height: 6,

    borderRadius: 3,
  },
});