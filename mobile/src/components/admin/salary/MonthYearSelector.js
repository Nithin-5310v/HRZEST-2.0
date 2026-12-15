import React, { useMemo } from "react";

import {
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import SALARY_THEME from "../../../constants/salaryTheme";
import { useTheme } from "../../../store/ThemeContext";

export default function MonthYearSelector({
  selectedMonth,
  selectedYear,
  onMonthPress,
  onYearPress,
  onGeneratePress,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>

      <View style={styles.selectorRow}>

        {/* Month */}

        <TouchableOpacity accessibilityRole="button"
          activeOpacity={0.8}
          style={styles.selectorCard}
          onPress={onMonthPress}
        >

          <Text style={styles.label}>
            Month
          </Text>

          <View style={styles.valueRow}>

            <Text style={styles.value}>
              {selectedMonth}
            </Text>

            <Ionicons
              name="chevron-down"
              size={18}
              color={colors.textSecondary}
            />

          </View>

        </TouchableOpacity>

        {/* Year */}

        <TouchableOpacity accessibilityRole="button"
          activeOpacity={0.8}
          style={styles.selectorCard}
          onPress={onYearPress}
        >

          <Text style={styles.label}>
            Year
          </Text>

          <View style={styles.valueRow}>

            <Text style={styles.value}>
              {selectedYear}
            </Text>

            <Ionicons
              name="chevron-down"
              size={18}
              color={colors.textSecondary}
            />

          </View>

        </TouchableOpacity>

      </View>

      <TouchableOpacity accessibilityRole="button"
        activeOpacity={0.85}
        style={styles.generateButton}
        onPress={onGeneratePress}
      >

        <Ionicons
          name="document-text-outline"
          size={20}
          color={colors.onPrimary}
        />

        <Text style={styles.generateText}>
          Generate Payroll Report
        </Text>

      </TouchableOpacity>

    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginBottom: 20,
  },

  selectorRow: {
    flexDirection: "row",
    justifyContent: "space-between",
    marginBottom: 14,
  },

  selectorCard: {
    width: "48.5%",

    backgroundColor:
      colors.card,

    borderRadius:
      SALARY_THEME.radius.lg,

    padding: 16,

    borderWidth: 1,

    borderColor:
      colors.border,

    ...SALARY_THEME.shadow,
  },

  label: {
    fontSize: 12,

    color:
      colors.textSecondary,

    marginBottom: 10,

    fontWeight: "600",
  },

  valueRow: {
    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",
  },

  value: {
    fontSize: 16,

    fontWeight: "700",

    color:
      colors.text,
  },

  generateButton: {
    height: 52,

    borderRadius:
      SALARY_THEME.radius.md,

    backgroundColor:
      colors.primary,

    flexDirection: "row",

    justifyContent: "center",

    alignItems: "center",

    ...SALARY_THEME.shadow,
  },

  generateText: {
    marginLeft: 10,

    color: colors.onPrimary,

    fontSize: 15,

    fontWeight: "700",
  },
});