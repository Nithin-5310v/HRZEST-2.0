import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function TicketStatusBadge({
  status = "Open",
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);

  const getStatus = () => {
    switch (status) {
      case "Open":
        return {
          color: colors.warningText,
          background: colors.yellowBg,
          icon: "alert-circle",
        };

      case "In Progress":
        return {
          color: colors.primaryText,
          background: colors.primaryLight,
          icon: "sync",
        };

      case "Resolved":
        return {
          color: colors.successText,
          background: colors.greenBg,
          icon: "checkmark-circle",
        };

      case "Closed":
        return {
          color: colors.textSecondary,
          background: colors.surfaceAlt,
          icon: "archive",
        };

      case "Rejected":
        return {
          color: colors.dangerText,
          background: colors.redBg,
          icon: "close-circle",
        };

      default:
        return {
          color: colors.textSecondary,
          background: colors.surfaceAlt,
          icon: "ellipse",
        };
    }
  };

  const badge = getStatus();

  return (
    <View
      style={[
        styles.container,
        {
          backgroundColor:
            badge.background,
        },
      ]}
    >
      <Ionicons
        name={badge.icon}
        size={14}
        color={badge.color}
      />

      <Text
        style={[
          styles.text,
          {
            color: badge.color,
          },
        ]}
      >
        {status}
      </Text>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    flexDirection: "row",

    alignItems: "center",

    alignSelf: "flex-start",

    paddingHorizontal: 12,

    paddingVertical: 6,

    borderRadius: 20,
  },

  text: {
    marginLeft: 6,

    fontSize: 12,

    fontWeight: "800",

    letterSpacing: 0.3,
  },
});