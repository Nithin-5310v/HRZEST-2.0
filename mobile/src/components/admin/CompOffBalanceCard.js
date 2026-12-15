import React, { useMemo } from "react";

import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function CompOffBalanceCard({
  employeeName,
  department,
  availableDays,
  usedDays,
  remainingDays,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const total =
    availableDays + usedDays;

  const percentage =
    total > 0
      ? (remainingDays / total) * 100
      : 0;

  return (
    <View style={styles.card}>

      {/* Header */}

      <View style={styles.header}>

        <View>

          <Text style={styles.title}>
            {employeeName || "Comp-off Balance"}
          </Text>

          <Text style={styles.subtitle}>
            {department || "Available Leave Credits"}
          </Text>

        </View>

        <View style={styles.iconBox}>
          <Ionicons
            name="calendar-clear"
            size={24}
            color={colors.successText}
          />
        </View>

      </View>

      {/* Balance */}

      <View style={styles.balanceContainer}>

        <Text style={styles.balanceValue}>
          {remainingDays}
        </Text>

        <Text style={styles.balanceLabel}>
          Days Available
        </Text>

      </View>

      {/* Progress */}

      <View style={styles.progressSection}>

        <View style={styles.progressBackground}>

          <View
            style={[
              styles.progressFill,
              {
                width: `${percentage}%`,
              },
            ]}
          />

        </View>

        <View style={styles.progressRow}>

          <Text style={styles.progressText}>
            {percentage.toFixed(0)}% Remaining
          </Text>

          <Text style={styles.progressText}>
            {availableDays} Days Earned
          </Text>

        </View>

      </View>

      {/* Statistics */}

      <View style={styles.statsContainer}>

        <View style={styles.statCard}>

          <Text style={styles.statValue}>
            {availableDays}
          </Text>

          <Text style={styles.statLabel}>
            Earned
          </Text>

        </View>

        <View style={styles.divider} />

        <View style={styles.statCard}>

          <Text
            style={[
              styles.statValue,
              {
                color:
                  colors.warningText,
              },
            ]}
          >
            {usedDays}
          </Text>

          <Text style={styles.statLabel}>
            Used
          </Text>

        </View>

        <View style={styles.divider} />

        <View style={styles.statCard}>

          <Text
            style={[
              styles.statValue,
              {
                color:
                  colors.successText,
              },
            ]}
          >
            {remainingDays}
          </Text>

          <Text style={styles.statLabel}>
            Remaining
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

    marginBottom: 20,

    borderWidth: 1,

    borderColor:
      colors.border,
  },

  header: {
    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",
  },

  title: {
    fontSize: 20,

    fontWeight: "800",

    color:
      colors.text,
  },

  subtitle: {
    marginTop: 4,

    fontSize: 13,

    color:
      colors.textSecondary,
  },

  iconBox: {
    width: 56,

    height: 56,

    borderRadius: 18,

    backgroundColor:
      colors.greenBg,

    justifyContent: "center",

    alignItems: "center",
  },

  balanceContainer: {
    alignItems: "center",

    marginTop: 28,
  },

  balanceValue: {
    fontSize: 32,

    fontWeight: "800",

    color:
      colors.successText,

    letterSpacing: -0.6,
  },

  balanceLabel: {
    marginTop: 6,

    fontSize: 15,

    fontWeight: "600",

    color:
      colors.textSecondary,
  },

  progressSection: {
    marginTop: 26,
  },

  progressBackground: {
    height: 10,

    borderRadius: 12,

    backgroundColor:
      colors.divider,

    overflow: "hidden",
  },

  progressFill: {
    height: "100%",

    backgroundColor:
      colors.success,

    borderRadius: 12,
  },

  progressRow: {
    marginTop: 10,

    flexDirection: "row",

    justifyContent: "space-between",
  },

  progressText: {
    fontSize: 12,

    fontWeight: "700",

    color:
      colors.textSecondary,
  },

  statsContainer: {
    flexDirection: "row",

    alignItems: "center",

    marginTop: 24,
  },

  statCard: {
    flex: 1,

    alignItems: "center",
  },

  divider: {
    width: 1,

    height: 42,

    backgroundColor:
      colors.divider,
  },

  statValue: {
    fontSize: 18,

    fontWeight: "800",

    color:
      colors.text,

    letterSpacing: -0.3,
  },

  statLabel: {
    marginTop: 4,

    fontSize: 12,

    fontWeight: "700",

    color:
      colors.textSecondary,
  },

  footer: {
    flexDirection: "row",

    alignItems: "center",

    marginTop: 22,

    paddingTop: 18,

    borderTopWidth: 1,

    borderTopColor:
      colors.divider,
  },

  footerText: {
    marginLeft: 8,

    fontSize: 13,

    fontWeight: "600",

    color:
      colors.textSecondary,
  },

});