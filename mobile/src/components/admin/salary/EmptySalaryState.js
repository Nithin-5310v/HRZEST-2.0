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

export default function EmptySalaryState({
  title = "No Payroll Records",
  subtitle = "Generate payroll to create salary records for your employees.",
  buttonText = "Generate Payroll",
  onPress,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>

      <View style={styles.iconContainer}>

        <Ionicons
          name="wallet-outline"
          size={60}
          color={colors.primaryText}
        />

      </View>

      <Text style={styles.title}>
        {title}
      </Text>

      <Text style={styles.subtitle}>
        {subtitle}
      </Text>

      <TouchableOpacity accessibilityRole="button"
        activeOpacity={0.85}
        style={styles.button}
        onPress={onPress}
      >

        <Ionicons
          name="flash-outline"
          size={20}
          color={colors.onPrimary}
        />

        <Text style={styles.buttonText}>
          {buttonText}
        </Text>

      </TouchableOpacity>

    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    backgroundColor:
      colors.card,

    borderRadius:
      SALARY_THEME.radius.lg,

    paddingVertical: 40,

    paddingHorizontal: 24,

    alignItems: "center",

    borderWidth: 1,

    borderColor:
      colors.border,

    ...SALARY_THEME.shadow,
  },

  iconContainer: {
    width: 110,

    height: 110,

    borderRadius: 55,

    justifyContent: "center",

    alignItems: "center",

    backgroundColor:
      colors.primaryLight,

    marginBottom: 24,
  },

  title: {
    fontSize: 22,

    fontWeight: "800",

    color:
      colors.text,

    textAlign: "center",
  },

  subtitle: {
    marginTop: 12,

    fontSize: 15,

    lineHeight: 24,

    color:
      colors.textSecondary,

    textAlign: "center",

    marginBottom: 30,
  },

  button: {
    height: 52,

    minWidth: 220,

    borderRadius:
      SALARY_THEME.radius.md,

    backgroundColor:
      colors.primary,

    flexDirection: "row",

    justifyContent: "center",

    alignItems: "center",

    ...SALARY_THEME.shadow,
  },

  buttonText: {
    marginLeft: 10,

    fontSize: 15,

    fontWeight: "700",

    color: colors.onPrimary,
  },
});