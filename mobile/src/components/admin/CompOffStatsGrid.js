import React, { useMemo } from "react";

import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function CompOffStatsGrid({
  approvedRequests,
  pendingRequests,
  rejectedRequests,
  averageHours,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);

  const stats = [

    {
      id: 1,

      title: "Approved",

      subtitle: "Completed",

      value: approvedRequests,

      icon: "checkmark-circle",

      color: colors.successText,

      background: colors.greenBg,

      badge: "Live",

      badgeColor: colors.greenBg,

      badgeText: colors.successText,
    },

    {
      id: 2,

      title: "Pending",

      subtitle: "Waiting",

      value: pendingRequests,

      icon: "time",

      color: colors.warningText,

      background: colors.yellowBg,

      badge: "Review",

      badgeColor: colors.yellowBg,

      badgeText: colors.warningText,
    },

    {
      id: 3,

      title: "Rejected",

      subtitle: "Declined",

      value: rejectedRequests,

      icon: "close-circle",

      color: colors.dangerText,

      background: colors.redBg,

      badge: "Closed",

      badgeColor: colors.redBg,

      badgeText: colors.dangerText,
    },

    {
      id: 4,

      title: "Average OT",

      subtitle: "Per Employee",

      value: `${averageHours}h`,

      icon: "analytics",

      color: colors.primaryText,

      background: colors.primaryLight,

      badge: "Monthly",

      badgeColor: colors.primaryLight,

      badgeText: colors.primaryText,
    },

  ];

  return (

    <View style={styles.container}>

      {stats.map((item) => (

        <View
          key={item.id}
          style={styles.card}
        >

          {/* Top Accent */}

          <View
            style={[
              styles.accent,
              {
                backgroundColor:
                  item.color,
              },
            ]}
          />

          {/* Header */}

          <View style={styles.header}>

            <View
              style={[
                styles.iconContainer,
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

            <View
              style={[
                styles.badge,
                {
                  backgroundColor:
                    item.badgeColor,
                },
              ]}
            >

              <Text
                style={[
                  styles.badgeText,
                  {
                    color:
                      item.badgeText,
                  },
                ]}
              >
                {item.badge}
              </Text>

            </View>

          </View>
                    {/* KPI Value */}

          <Text style={styles.value}>
            {item.value}
          </Text>

          {/* Title */}

          <Text style={styles.title}>
            {item.title}
          </Text>

          {/* Subtitle */}

          <Text style={styles.subtitle}>
            {item.subtitle}
          </Text>

          {/* Divider */}

          <View style={styles.divider} />

          {/* Footer */}

          <View style={styles.footer}>

            <View style={styles.footerLeft}>

              <Ionicons
                name="pulse-outline"
                size={15}
                color={item.color}
              />

              <Text style={styles.footerText}>
                Updated Today
              </Text>

            </View>

            <View
              style={[
                styles.dot,
                {
                  backgroundColor: item.color,
                },
              ]}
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

    marginBottom: 24,
  },

  card: {
    width: "48.8%",

    backgroundColor: colors.card,

    borderRadius: 24,

    paddingHorizontal: 18,

    paddingTop: 18,

    paddingBottom: 16,

    marginBottom: 16,

    overflow: "hidden",

    borderWidth: 1,

    borderColor: colors.border,

    shadowColor: "#101828",

    shadowOpacity: 0.06,

    shadowRadius: 18,

    shadowOffset: {
      width: 0,
      height: 8,
    },

    elevation: 6,
  },

  accent: {
    position: "absolute",

    top: 0,

    left: 0,

    right: 0,

    height: 5,

    borderTopLeftRadius: 24,

    borderTopRightRadius: 24,
  },

  header: {
    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",

    marginTop: 4,

    marginBottom: 18,
  },

  iconContainer: {
    width: 56,

    height: 56,

    borderRadius: 18,

    justifyContent: "center",

    alignItems: "center",
  },

  badge: {
    paddingHorizontal: 10,

    paddingVertical: 5,

    borderRadius: 20,

    justifyContent: "center",

    alignItems: "center",
  },

  badgeText: {
    fontSize: 11,

    fontWeight: "800",

    letterSpacing: 0.3,
  },

  value: {
    fontSize: 22,

    fontWeight: "800",

    color: colors.text,

    letterSpacing: -0.4,
  },

  title: {
    marginTop: 8,

    fontSize: 16,

    fontWeight: "800",

    color: colors.text,
  },

  subtitle: {
    marginTop: 4,

    fontSize: 13,

    fontWeight: "600",

    color: colors.textSecondary,
  },
    divider: {
    height: 1,

    backgroundColor: colors.divider,

    marginTop: 18,

    marginBottom: 14,
  },

  footer: {
    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",
  },

  footerLeft: {
    flexDirection: "row",

    alignItems: "center",

    flex: 1,
  },

  footerText: {
    marginLeft: 6,

    fontSize: 12,

    fontWeight: "700",

    color: colors.textSecondary,
  },

  dot: {
    width: 10,

    height: 10,

    borderRadius: 5,
  },

});