import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

const data = (colors) => [
  {
    key: "otHours",
    title: "Overtime",
    subtitle: "Hours Worked",
    icon: "time-outline",
    color: colors.primaryText,
    bg: colors.primaryLight,
  },
  {
    key: "availableDays",
    title: "Available",
    subtitle: "Comp-off Balance",
    icon: "calendar-clear-outline",
    color: colors.successText,
    bg: colors.greenBg,
  },
  {
    key: "usedDays",
    title: "Used",
    subtitle: "Days Consumed",
    icon: "trending-down-outline",
    color: colors.analytics,
    bg: colors.yellowBg,
  },
  {
    key: "earnedDays",
    title: "Earned",
    subtitle: "Lifetime Total",
    icon: "sparkles-outline",
    color: colors.purple,
    bg: colors.purpleBg,
  },
];

export default function CompOffStatsGrid({
  otHours = "0.0",
  availableDays = "0.0",
  usedDays = "0.0",
  earnedDays = "0.0",
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const DATA = data(colors);
  const values = {
    otHours,
    availableDays,
    usedDays,
    earnedDays,
  };

  return (
    <View style={styles.container}>
      {DATA.map((item) => (
        <View
          key={item.key}
          style={styles.card}
        >
          {/* Top */}

          <View style={styles.topRow}>
            <View
              style={[
                styles.iconWrapper,
                {
                  backgroundColor: item.bg,
                },
              ]}
            >
              <Ionicons
                name={item.icon}
                size={18}
                color={item.color}
              />
            </View>

            <View style={styles.moreButton}>
              <Ionicons
                name="ellipsis-horizontal"
                size={15}
                color={colors.textLight}
              />
            </View>
          </View>

          {/* Center */}

          <View style={styles.content}>
            <Text style={styles.value}>
              {values[item.key]}
            </Text>

            <Text style={styles.title}>
              {item.title}
            </Text>

            <Text style={styles.subtitle}>
              {item.subtitle}
            </Text>
          </View>

          {/* Bottom */}

          <View style={styles.footer}>
            <View style={styles.footerLeft}>
              <View style={styles.dot} />

              <Text style={styles.footerText}>
                Live Data
              </Text>
            </View>

            <Ionicons
              name="arrow-forward"
              size={14}
              color={colors.borderStrong}
            />
          </View>
        </View>
      ))}
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    flexDirection: "row",
    flexWrap: "wrap",
    justifyContent: "space-between",

    marginBottom: 18,
  },

  card: {
    width: "48.2%",

    backgroundColor: colors.card,

    borderRadius: 18,

    padding: 15,

    marginBottom: 12,

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: "#101828",
    shadowOpacity: 0.04,
    shadowRadius: 10,
    shadowOffset: {
      width: 0,
      height: 4,
    },

    elevation: 2,
  },

  topRow: {
    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",
  },

  iconWrapper: {
    width: 40,
    height: 40,

    borderRadius: 12,

    justifyContent: "center",

    alignItems: "center",
  },

  moreButton: {
    width: 28,
    height: 28,

    borderRadius: 8,

    backgroundColor: colors.surfaceAlt,

    justifyContent: "center",

    alignItems: "center",
  },

  content: {
    marginTop: 18,
  },

  value: {
    fontSize: 22,

    fontWeight: "800",

    color: colors.text,

    letterSpacing: -0.4,
  },

  title: {
    marginTop: 5,

    fontSize: 14,

    fontWeight: "700",

    color: colors.textSecondary,
  },

  subtitle: {
    marginTop: 3,

    fontSize: 11,

    color: colors.textLight,

    fontWeight: "600",
  },

  footer: {
    marginTop: 18,

    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",

    paddingTop: 12,

    borderTopWidth: 1,

    borderTopColor: colors.divider,
  },
    footerLeft: {
    flexDirection: "row",
    alignItems: "center",
  },

  dot: {
    width: 7,
    height: 7,
    borderRadius: 4,

    backgroundColor: colors.successText,

    marginRight: 6,
  },

  footerText: {
    fontSize: 11,

    color: colors.textLight,

    fontWeight: "600",
  },

  trendBadge: {
    position: "absolute",

    top: 14,
    right: 14,

    backgroundColor: colors.surfaceAlt,

    borderRadius: 20,

    paddingHorizontal: 8,
    paddingVertical: 4,
  },

  trendText: {
    fontSize: 10,

    fontWeight: "700",

    color: colors.textSecondary,
  },

  divider: {
    height: 1,

    backgroundColor: colors.divider,

    marginVertical: 12,
  },

  metricRow: {
    flexDirection: "row",

    alignItems: "center",

    justifyContent: "space-between",
  },

  metricLeft: {
    flexDirection: "row",

    alignItems: "center",
  },

  metricIcon: {
    width: 28,
    height: 28,

    borderRadius: 8,

    justifyContent: "center",
    alignItems: "center",

    marginRight: 8,
  },

  metricLabel: {
    fontSize: 12,

    color: colors.textSecondary,

    fontWeight: "600",
  },

  metricNumber: {
    fontSize: 18,

    color: colors.text,

    fontWeight: "800",
  },

  cardPressed: {
    transform: [
      {
        scale: 0.98,
      },
    ],
  },
});