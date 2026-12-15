import React, { useMemo } from "react";
import {
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

import TicketStatusBadge from "./TicketStatusBadge";

export default function TicketCard({
  ticketId,
  category,
  subject,
  priority,
  createdAt,
  status,
  onPress = () => {},
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);

  const priorityColor = () => {
    switch (priority) {
      case "Critical":
        return colors.dangerText;

      case "High":
        return colors.analytics;

      case "Medium":
        return colors.warningText;

      default:
        return colors.successText;
    }
  };

  return (
    <TouchableOpacity accessibilityRole="button"
      activeOpacity={0.9}
      style={styles.container}
      onPress={onPress}
    >
      {/* Header */}

      <View style={styles.header}>
        <View>
          <Text style={styles.ticketId}>
            #{ticketId}
          </Text>

          <Text style={styles.date}>
            {createdAt}
          </Text>
        </View>

        <TicketStatusBadge
          status={status}
        />
      </View>

      {/* Subject */}

      <Text style={styles.subject}>
        {subject}
      </Text>

      {/* Category */}

      <View style={styles.infoRow}>
        <Ionicons
          name="folder-open-outline"
          size={18}
          color={colors.primaryText}
        />

        <Text style={styles.infoText}>
          {category}
        </Text>
      </View>

      {/* Priority */}

      <View style={styles.infoRow}>
        <Ionicons
          name="flag-outline"
          size={18}
          color={priorityColor()}
        />

        <Text
          style={[
            styles.priority,
            {
              color: priorityColor(),
            },
          ]}
        >
          {priority} Priority
        </Text>
      </View>

      {/* Footer */}

      <View style={styles.footer}>
        <View style={styles.footerLeft}>
          <Ionicons
            name="time-outline"
            size={16}
            color={colors.textLight}
          />

          <Text style={styles.footerText}>
            View Details
          </Text>
        </View>

        <Ionicons
          name="chevron-forward"
          size={20}
          color={colors.textLight}
        />
      </View>
    </TouchableOpacity>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    backgroundColor: colors.card,

    borderRadius: 22,

    padding: 18,

    marginBottom: 18,

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: "#000",
    shadowOpacity: 0.05,
    shadowRadius: 10,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 2,
  },

  header: {
    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",

    marginBottom: 14,
  },

  ticketId: {
    fontSize: 17,

    fontWeight: "800",

    color: colors.primaryText,
  },

  date: {
    marginTop: 4,

    fontSize: 13,

    color: colors.textLight,
  },

  subject: {
    fontSize: 18,

    fontWeight: "800",

    color: colors.text,

    marginBottom: 18,

    lineHeight: 26,
  },

  infoRow: {
    flexDirection: "row",

    alignItems: "center",

    marginBottom: 10,
  },

  infoText: {
    marginLeft: 10,

    fontSize: 15,

    fontWeight: "600",

    color: colors.textSecondary,
  },

  priority: {
    marginLeft: 10,

    fontSize: 15,

    fontWeight: "700",
  },

  footer: {
    marginTop: 16,

    paddingTop: 16,

    borderTopWidth: 1,

    borderTopColor: colors.divider,

    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",
  },

  footerLeft: {
    flexDirection: "row",
    alignItems: "center",
  },

  footerText: {
    marginLeft: 6,

    color: colors.textSecondary,

    fontWeight: "600",

    fontSize: 14,
  },
});