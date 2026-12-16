import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

// The company's comp-off rules (Overtime settings on the website), from
// /api/employee/compoff; the defaults are the website's own defaults.
export default function CompOffInfoCard({ minOtMinutes = 120, minutesPerDay = 480 }) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.card}>
      <View style={styles.iconContainer}>
        <Ionicons
          name="information-circle"
          size={24}
          color={colors.primaryText}
        />
      </View>

      <View style={styles.content}>
        <Text style={styles.title}>
          Comp-off Policy
        </Text>

        <Text style={styles.description}>
          Employees who work more than{" "}
          <Text style={styles.highlight}>
            {minOtMinutes} minutes
          </Text>{" "}
          of approved overtime in a day become eligible for
          comp-off credit.
        </Text>

        <View style={styles.divider} />

        <View style={styles.rule}>
          <Ionicons
            name="checkmark-circle"
            size={16}
            color={colors.successText}
          />

          <Text style={styles.ruleText}>
            Every{" "}
            <Text style={styles.highlight}>
              {minutesPerDay} OT minutes
            </Text>{" "}
            ({+(minutesPerDay / 60).toFixed(1)} hours) earns{" "}
            <Text style={styles.highlight}>
              1 Comp-off Day
            </Text>.
          </Text>
        </View>

        <View style={styles.rule}>
          <Ionicons
            name="time-outline"
            size={16}
            color={colors.warningText}
          />

          <Text style={styles.ruleText}>
            Overtime must be approved before credit is
            added.
          </Text>
        </View>
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  card: {
    backgroundColor: colors.card,

    borderRadius: 24,

    padding: 20,

    marginBottom: 22,

    flexDirection: "row",
    alignItems: "flex-start",

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: "#101828",
    shadowOpacity: 0.05,
    shadowRadius: 14,
    shadowOffset: {
      width: 0,
      height: 6,
    },

    elevation: 4,
  },

  iconContainer: {
    width: 52,
    height: 52,

    borderRadius: 16,

    backgroundColor: colors.primaryLight,

    justifyContent: "center",
    alignItems: "center",
  },

  content: {
    flex: 1,
    marginLeft: 16,
  },

  title: {
    fontSize: 18,
    fontWeight: "800",
    color: colors.text,
  },

  description: {
    marginTop: 8,

    color: colors.textSecondary,

    fontSize: 14,

    lineHeight: 22,
  },

  highlight: {
    color: colors.primaryText,
    fontWeight: "800",
  },

  divider: {
    height: 1,

    backgroundColor: colors.divider,

    marginVertical: 16,
  },

  rule: {
    flexDirection: "row",
    alignItems: "flex-start",

    marginBottom: 12,
  },

  ruleText: {
    flex: 1,

    marginLeft: 10,

    color: colors.textSecondary,

    fontSize: 13,

    lineHeight: 20,

    fontWeight: "500",
  },
});