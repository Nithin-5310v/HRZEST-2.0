import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

function StatCard({
  icon,
  title,
  value,
  color,
  background,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.statCard}>
      <View
        style={[
          styles.iconContainer,
          {
            backgroundColor: background,
          },
        ]}
      >
        <Ionicons
          name={icon}
          size={22}
          color={color}
        />
      </View>

      <Text style={styles.value}>
        {value}
      </Text>

      <Text style={styles.label}>
        {title}
      </Text>
    </View>
  );
}

export default function TicketStatsCard({
  open = 3,
  inProgress = 2,
  resolved = 8,
  closed = 12,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View style={styles.header}>
        <Ionicons
          name="stats-chart-outline"
          size={22}
          color={colors.primaryText}
        />

        <Text style={styles.title}>
          Ticket Overview
        </Text>
      </View>

      <View style={styles.grid}>
        <StatCard
          icon="alert-circle"
          title="Open"
          value={open}
          color={colors.warningText}
          background={colors.yellowBg}
        />

        <StatCard
          icon="sync"
          title="In Progress"
          value={inProgress}
          color={colors.primaryText}
          background={colors.primaryLight}
        />

        <StatCard
          icon="checkmark-circle"
          title="Resolved"
          value={resolved}
          color={colors.successText}
          background={colors.greenBg}
        />

        <StatCard
          icon="archive"
          title="Closed"
          value={closed}
          color={colors.textSecondary}
          background={colors.border}
        />
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    backgroundColor: colors.card,

    borderRadius: 24,

    padding: 20,

    marginBottom: 24,

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: "#101828",
    shadowOpacity: 0.05,
    shadowRadius: 12,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 3,
  },

  header: {
    flexDirection: "row",

    alignItems: "center",

    marginBottom: 20,
  },

  title: {
    marginLeft: 10,

    fontSize: 20,

    fontWeight: "800",

    color: colors.text,
  },

  grid: {
    flexDirection: "row",

    flexWrap: "wrap",

    justifyContent: "space-between",
  },

  statCard: {
    width: "48%",

    backgroundColor: colors.surfaceAlt,

    borderRadius: 18,

    paddingVertical: 20,

    alignItems: "center",

    marginBottom: 14,

    borderWidth: 1,
    borderColor: colors.border,
  },

  iconContainer: {
    width: 52,
    height: 52,

    borderRadius: 26,

    justifyContent: "center",

    alignItems: "center",

    marginBottom: 12,
  },

  value: {
    fontSize: 26,

    fontWeight: "800",

    color: colors.text,
  },

  label: {
    marginTop: 6,

    fontSize: 13,

    fontWeight: "700",

    color: colors.textSecondary,

    textAlign: "center",
  },
});