import React, { useMemo } from "react";

import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function CompOffAnalyticsCard({
  weeklyHours,
  monthlyHours,
  averageHours,
  approvalRate,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);

  const analytics = [
    {
      title: "Weekly OT",
      value: `${weeklyHours}h`,
      icon: "calendar-outline",
      color: colors.primaryText,
      background: colors.primaryLight,
    },

    {
      title: "Monthly OT",
      value: `${monthlyHours}h`,
      icon: "time-outline",
      color: colors.purple,
      background: colors.purpleBg,
    },

    {
      title: "Average",
      value: `${averageHours}h`,
      icon: "analytics-outline",
      color: colors.successText,
      background: colors.greenBg,
    },

    {
      title: "Approval",
      value: `${approvalRate}%`,
      icon: "checkmark-done-outline",
      color: colors.warningText,
      background: colors.yellowBg,
    },
  ];

  return (

    <View style={styles.card}>

      {/* Header */}

      <View style={styles.header}>

        <View>

          <Text style={styles.title}>
            OT Analytics
          </Text>

          <Text style={styles.subtitle}>
            Current Performance Overview
          </Text>

        </View>

        <View style={styles.iconContainer}>

          <Ionicons
            name="bar-chart"
            size={24}
            color={colors.primaryText}
          />

        </View>

      </View>

      {/* Analytics Grid */}

      <View style={styles.grid}>

        {analytics.map((item) => (

          <View
            key={item.title}
            style={styles.statCard}
          >

            <View
              style={[
                styles.statIcon,
                {
                  backgroundColor:
                    item.background,
                },
              ]}
            >

              <Ionicons
                name={item.icon}
                size={22}
                color={item.color}
              />

            </View>

            <Text style={styles.value}>
              {item.value}
            </Text>

            <Text style={styles.label}>
              {item.title}
            </Text>

          </View>

        ))}

      </View>

      {/* Progress */}

      <View style={styles.progressSection}>

        <View style={styles.progressHeader}>

          <Text style={styles.progressTitle}>
            Monthly Target
          </Text>

          <Text style={styles.progressPercent}>
            {approvalRate}%
          </Text>

        </View>

        <View style={styles.progressBackground}>

          <View
            style={[
              styles.progressFill,
              {
                width: `${approvalRate}%`,
              },
            ]}
          />

        </View>

      </View>

    </View>

  );

}

const makeStyles = (colors) => StyleSheet.create({

  card: {

    backgroundColor: colors.card,

    borderRadius: 24,

    padding: 22,

    marginBottom: 24,

    borderWidth: 1,

    borderColor:
      colors.border,
  },

  header: {

    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",

    marginBottom: 24,
  },

  title: {

    fontSize: 20,

    fontWeight: "800",

    color:
      colors.text,
  },

  subtitle: {

    marginTop: 5,

    fontSize: 13,

    color:
      colors.textSecondary,
  },

  iconContainer: {

    width: 56,

    height: 56,

    borderRadius: 18,

    backgroundColor:
      colors.primaryLight,

    justifyContent: "center",

    alignItems: "center",
  },

  grid: {

    flexDirection: "row",

    flexWrap: "wrap",

    justifyContent: "space-between",
  },

  statCard: {

    width: "48%",

    backgroundColor: colors.surfaceAlt,

    borderRadius: 20,

    paddingVertical: 20,

    alignItems: "center",

    marginBottom: 16,
  },

  statIcon: {

    width: 52,

    height: 52,

    borderRadius: 16,

    justifyContent: "center",

    alignItems: "center",

    marginBottom: 14,
  },

  value: {

    fontSize: 28,

    fontWeight: "900",

    color:
      colors.text,
  },

  label: {

    marginTop: 6,

    fontSize: 13,

    fontWeight: "700",

    color:
      colors.textSecondary,
  },

  progressSection: {

    marginTop: 8,
  },

  progressHeader: {

    flexDirection: "row",

    justifyContent: "space-between",

    marginBottom: 10,
  },

  progressTitle: {

    fontSize: 14,

    fontWeight: "700",

    color:
      colors.textSecondary,
  },

  progressPercent: {

    fontSize: 14,

    fontWeight: "800",

    color:
      colors.primaryText,
  },

  progressBackground: {

    height: 10,

    borderRadius: 20,

    backgroundColor:
      colors.divider,

    overflow: "hidden",
  },

  progressFill: {

    height: "100%",

    borderRadius: 20,

    backgroundColor:
      colors.primary,
  },

});