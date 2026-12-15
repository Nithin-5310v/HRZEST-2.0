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

export default function SalaryHeader({
  month,
  year,
  onSettingsPress,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View style={styles.leftSection}>
        <View style={styles.iconContainer}>
          <Ionicons
            name="wallet"
            size={24}
            color={colors.primaryText}
          />
        </View>

        <View style={styles.textContainer}>
          <Text style={styles.title}>
            Salary & Payslips
          </Text>

          <Text style={styles.subtitle}>
            {month} {year} Payroll Management
          </Text>
        </View>
      </View>

      <TouchableOpacity accessibilityRole="button"
        activeOpacity={0.8}
        style={styles.settingsButton}
        onPress={onSettingsPress}
      >
        <Ionicons
          name="settings-outline"
          size={20}
          color={colors.primaryText}
        />

        <Text style={styles.settingsText}>
          Payroll Settings
        </Text>
      </TouchableOpacity>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginTop: 12,
    marginBottom: 22,

    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",
  },

  leftSection: {
    flex: 1,

    flexDirection: "row",

    alignItems: "center",
  },

  iconContainer: {
    width: 54,

    height: 54,

    borderRadius: 16,

    backgroundColor:
      colors.primaryLight,

    justifyContent: "center",

    alignItems: "center",

    marginRight: 14,
  },

  textContainer: {
    flex: 1,
  },

  title: {
    fontSize: 28,

    fontWeight: "800",

    color:
      colors.text,
  },

  subtitle: {
    marginTop: 4,

    fontSize: 14,

    color:
      colors.textSecondary,

    lineHeight: 20,
  },

  settingsButton: {
    height: 44,

    paddingHorizontal: 16,

    borderRadius: 14,

    backgroundColor:
      colors.card,

    borderWidth: 1,

    borderColor:
      colors.border,

    flexDirection: "row",

    alignItems: "center",

    justifyContent: "center",

    ...SALARY_THEME.shadow,
  },

  settingsText: {
    marginLeft: 8,

    fontSize: 14,

    fontWeight: "700",

    color:
      colors.primaryText,
  },
});