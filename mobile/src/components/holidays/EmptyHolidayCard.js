import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function EmptyHolidayCard({
  title = "No Holidays Found",
  subtitle = "There are no holidays available for the selected month.",
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View style={styles.iconContainer}>
        <Ionicons
          name="calendar-clear-outline"
          size={58}
          color={colors.primaryText}
        />
      </View>

      <Text style={styles.title}>
        {title}
      </Text>

      <Text style={styles.subtitle}>
        {subtitle}
      </Text>

      <View style={styles.tipCard}>
        <Ionicons
          name="information-circle-outline"
          size={18}
          color={colors.primaryText}
        />

        <Text style={styles.tipText}>
          Holidays will automatically appear here once
          they are available for the selected year.
        </Text>
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginTop: 28,

    backgroundColor: colors.card,

    borderRadius: 22,

    paddingVertical: 36,
    paddingHorizontal: 22,

    alignItems: "center",

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: "#101828",
    shadowOpacity: 0.05,
    shadowRadius: 10,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 3,
  },

  iconContainer: {
    width: 92,
    height: 92,

    borderRadius: 46,

    backgroundColor: colors.primaryLight,

    justifyContent: "center",
    alignItems: "center",
  },

  title: {
    marginTop: 22,

    fontSize: 22,

    fontWeight: "800",

    color: colors.text,
  },

  subtitle: {
    marginTop: 10,

    textAlign: "center",

    color: colors.textSecondary,

    fontSize: 15,

    lineHeight: 23,

    paddingHorizontal: 10,
  },

  tipCard: {
    marginTop: 28,

    width: "100%",

    backgroundColor: colors.primaryLight,

    borderRadius: 16,

    padding: 16,

    flexDirection: "row",

    alignItems: "flex-start",
  },

  tipText: {
    flex: 1,

    marginLeft: 10,

    color: colors.textSecondary,

    fontSize: 14,

    lineHeight: 22,

    fontWeight: "500",
  },
});