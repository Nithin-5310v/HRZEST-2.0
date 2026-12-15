import React, { useMemo } from "react";
import { View, Text, StyleSheet } from "react-native";

import { useTheme } from "../../store/ThemeContext";

// The same fills AttendanceCalendar marks the days with (orange and purple
// have no fill token; see there).
const legends = (colors) => [
  {
    label: "Present",
    fill: colors.success,
  },
  {
    label: "Absent",
    fill: colors.danger,
  },
  {
    label: "Late",
    fill: colors.warning,
  },
  {
    label: "Half Day",
    fill: "#C2410C",
  },
  {
    label: "Holiday",
    fill: "#7C3AED",
  },
];

export default function AttendanceLegend() {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const LEGENDS = legends(colors);
  return (
    <View style={styles.card}>
      <Text style={styles.title}>
        Attendance Legend
      </Text>

      <View style={styles.container}>
        {LEGENDS.map((item) => (
          <View
            key={item.label}
            style={styles.item}
          >
            <View
              style={[
                styles.dot,
                {
                  backgroundColor: item.fill,
                },
              ]}
            />

            <Text style={styles.label}>
              {item.label}
            </Text>
          </View>
        ))}
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  card: {
    marginTop: 18,

    backgroundColor: colors.card,

    borderRadius: 20,

    paddingHorizontal: 18,
    paddingVertical: 18,

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: "#000",
    shadowOpacity: 0.05,
    shadowRadius: 10,
    shadowOffset: {
      width: 0,
      height: 5,
    },
    elevation: 3,
  },

  title: {
    fontSize: 16,
    fontWeight: "700",
    color: colors.primaryText,

    marginBottom: 14,
  },

  container: {
    flexDirection: "row",
    flexWrap: "wrap",
    justifyContent: "space-between",
  },

  item: {
    width: "48%",

    flexDirection: "row",
    alignItems: "center",

    marginBottom: 14,
  },

  dot: {
    width: 14,
    height: 14,
    borderRadius: 7,

    marginRight: 10,
  },

  label: {
    fontSize: 14,
    fontWeight: "600",
    color: colors.textSecondary,
  },
});