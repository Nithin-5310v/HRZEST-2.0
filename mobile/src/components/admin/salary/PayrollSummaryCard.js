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

export default function PayrollSummaryCard({
  month,
  year,
  totalEmployees,
  totalGross,
  totalNet,
  totalDeductions,
  payrollStatus,
  onGeneratePayroll,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.card}>

      {/* Header */}

      <View style={styles.header}>

        <View>

          <Text style={styles.title}>
            Payroll Summary
          </Text>

          <Text style={styles.subTitle}>
            {month} {year}
          </Text>

        </View>

        <View
          style={[
            styles.statusChip,

            payrollStatus === "Completed"
              ? styles.completedChip
              : styles.draftChip,
          ]}
        >

          <View
            style={[
              styles.statusDot,

              payrollStatus === "Completed"
                ? {
                    backgroundColor:
                      colors.successText,
                  }
                : {
                    backgroundColor:
                      colors.warningText,
                  },
            ]}
          />

          <Text
            style={[
              styles.statusText,

              payrollStatus === "Completed"
                ? {
                    color:
                      colors.successText,
                  }
                : {
                    color:
                      colors.warningText,
                  },
            ]}
          >
            {payrollStatus}
          </Text>

        </View>

      </View>

      {/* Net Salary */}

      <Text style={styles.netLabel}>
        Total Net Payroll
      </Text>

      <Text style={styles.netSalary}>
        ₹ {totalNet.toLocaleString()}
      </Text>

      {/* Progress */}

      <View style={styles.progressBackground}>

        <View
          style={styles.progressFill}
        />

      </View>

      {/* Statistics */}

      <View style={styles.statsRow}>

        <View style={styles.statItem}>

          <Ionicons
            name="people-outline"
            size={20}
            color={
              colors.primaryText
            }
          />

          <Text style={styles.statValue}>
            {totalEmployees}
          </Text>

          <Text style={styles.statLabel}>
            Employees
          </Text>

        </View>

        <View style={styles.divider} />

        <View style={styles.statItem}>

          <Ionicons
            name="wallet-outline"
            size={20}
            color={
              colors.successText
            }
          />

          <Text style={styles.statValue}>
            ₹ {totalGross.toLocaleString()}
          </Text>

          <Text style={styles.statLabel}>
            Gross
          </Text>

        </View>

        <View style={styles.divider} />

        <View style={styles.statItem}>

          <Ionicons
            name="remove-circle-outline"
            size={20}
            color={
              colors.dangerText
            }
          />

          <Text style={styles.statValue}>
            ₹
            {totalDeductions.toLocaleString()}
          </Text>

          <Text style={styles.statLabel}>
            Deductions
          </Text>

        </View>

      </View>

      {/* Generate Button */}

      <TouchableOpacity accessibilityRole="button"
        activeOpacity={0.85}
        style={styles.button}
        onPress={onGeneratePayroll}
      >

        <Ionicons
          name="flash-outline"
          size={20}
          color={colors.onPrimary}
        />

        <Text style={styles.buttonText}>
          Generate Payroll
        </Text>

      </TouchableOpacity>

    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  card: {
    backgroundColor:
      colors.card,

    borderRadius:
      SALARY_THEME.radius.lg,

    padding: 20,

    borderWidth: 1,

    borderColor:
      colors.border,

    marginBottom: 20,

    ...SALARY_THEME.shadow,
  },

  header: {
    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",
  },

  title: {
    fontSize: 18,

    fontWeight: "700",

    color:
      colors.text,
  },

  subTitle: {
    marginTop: 4,

    fontSize: 13,

    color:
      colors.textSecondary,
  },

  statusChip: {
    flexDirection: "row",

    alignItems: "center",

    paddingHorizontal: 12,

    paddingVertical: 6,

    borderRadius: 30,
  },

  draftChip: {
    backgroundColor:
      colors.yellowBg,
  },

  completedChip: {
    backgroundColor:
      colors.greenBg,
  },

  statusDot: {
    width: 8,

    height: 8,

    borderRadius: 4,

    marginRight: 6,
  },

  statusText: {
    fontSize: 13,

    fontWeight: "700",
  },

  netLabel: {
    marginTop: 24,

    fontSize: 13,

    color:
      colors.textSecondary,
  },

  netSalary: {
    marginTop: 6,

    fontSize: 34,

    fontWeight: "800",

    color:
      colors.text,
  },

  progressBackground: {
    marginTop: 22,

    height: 8,

    backgroundColor:
      colors.divider,

    borderRadius: 10,

    overflow: "hidden",
  },

  progressFill: {
    width: "72%",

    height: "100%",

    backgroundColor:
      colors.primary,

    borderRadius: 10,
  },

  statsRow: {
    marginTop: 24,

    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",
  },

  statItem: {
    flex: 1,

    alignItems: "center",
  },

  divider: {
    width: 1,

    height: 58,

    backgroundColor:
      colors.divider,
  },

  statValue: {
    marginTop: 10,

    fontSize: 18,

    fontWeight: "800",

    color:
      colors.text,
  },

  statLabel: {
    marginTop: 4,

    fontSize: 12,

    color:
      colors.textSecondary,
  },

  button: {
    marginTop: 26,

    height: 52,

    borderRadius:
      SALARY_THEME.radius.md,

    backgroundColor:
      colors.primary,

    flexDirection: "row",

    justifyContent: "center",

    alignItems: "center",
  },

  buttonText: {
    marginLeft: 10,

    fontSize: 15,

    fontWeight: "700",

    color: colors.onPrimary,
  },
});