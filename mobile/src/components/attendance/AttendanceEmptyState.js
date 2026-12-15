import React, { useMemo } from "react";
import { View, Text, StyleSheet } from "react-native";
import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function AttendanceEmptyState() {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <Ionicons
        name="calendar-outline"
        size={70}
        color={colors.borderStrong}
      />

      <Text style={styles.title}>
        No Attendance Found
      </Text>

      <Text style={styles.subtitle}>
        Attendance records for this month are not available.
      </Text>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginTop: 40,
    alignItems: "center",
    justifyContent: "center",
    paddingHorizontal: 30,
  },

  title: {
    marginTop: 16,
    fontSize: 18,
    fontWeight: "700",
    color: colors.primaryText,
  },

  subtitle: {
    marginTop: 8,
    textAlign: "center",
    color: colors.textSecondary,
    fontSize: 14,
    lineHeight: 22,
  },
});