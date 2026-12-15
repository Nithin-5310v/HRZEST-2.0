import React, { useMemo } from "react";

import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import SALARY_THEME from "../../../constants/salaryTheme";
import { useTheme } from "../../../store/ThemeContext";

function StatCard({
  title,
  value,
  icon,
  color,
  backgroundColor,
  styles,
}) {
  return (
    <View style={styles.card}>

      <View
        style={[
          styles.iconContainer,
          {
            backgroundColor,
          },
        ]}
      >

        <Ionicons
          name={icon}
          size={22}
          color={color}
        />

      </View>

      <Text
        numberOfLines={1}
        style={styles.value}
      >
        {value}
      </Text>

      <Text style={styles.title}>
        {title}
      </Text>

    </View>
  );
}

export default function SalaryStatsGrid({
  totalEmployees,
  grossSalary,
  deductions,
  netSalary,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>

      <StatCard
        styles={styles}
        title="Employees"
        value={totalEmployees}
        icon="people-outline"
        color={colors.primaryText}
        backgroundColor={
          colors.primaryLight
        }
      />

      <StatCard
        styles={styles}
        title="Gross Salary"
        value={`₹ ${grossSalary.toLocaleString()}`}
        icon="wallet-outline"
        color={colors.successText}
        backgroundColor={
          colors.greenBg
        }
      />

      <StatCard
        styles={styles}
        title="Deductions"
        value={`₹ ${deductions.toLocaleString()}`}
        icon="remove-circle-outline"
        color={colors.dangerText}
        backgroundColor={
          colors.redBg
        }
      />

      <StatCard
        styles={styles}
        title="Net Salary"
        value={`₹ ${netSalary.toLocaleString()}`}
        icon="cash-outline"
        color={colors.warningText}
        backgroundColor={
          colors.yellowBg
        }
      />

    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    flexDirection: "row",
    flexWrap: "wrap",
    justifyContent: "space-between",
    marginBottom: 20,
  },

  card: {
    width: "48%",

    backgroundColor:
      colors.card,

    borderRadius:
      SALARY_THEME.radius.lg,

    padding: 18,

    marginBottom: 16,

    borderWidth: 1,

    borderColor:
      colors.border,

    ...SALARY_THEME.shadow,
  },

  iconContainer: {
    width: 48,

    height: 48,

    borderRadius: 14,

    justifyContent: "center",

    alignItems: "center",
  },

  value: {
    marginTop: 16,

    fontSize: 22,

    fontWeight: "800",

    color:
      colors.text,
  },

  title: {
    marginTop: 6,

    fontSize: 13,

    fontWeight: "600",

    color:
      colors.textSecondary,
  },
});