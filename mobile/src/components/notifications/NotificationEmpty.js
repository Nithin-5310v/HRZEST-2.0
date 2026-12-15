import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function NotificationEmpty() {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View style={styles.iconContainer}>
        <Ionicons
          name="notifications-off-outline"
          size={70}
          color={colors.textLight}
        />
      </View>

      <Text style={styles.title}>
        No Notifications
      </Text>

      <Text style={styles.description}>
        You're all caught up.
        {"\n"}
        There are no notifications available
        for the selected category.
      </Text>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    backgroundColor: colors.card,

    borderRadius: 24,

    paddingVertical: 55,
    paddingHorizontal: 28,

    alignItems: "center",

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

    marginTop: 20,
  },

  iconContainer: {
    width: 120,
    height: 120,

    borderRadius: 60,

    backgroundColor: colors.surfaceAlt,

    justifyContent: "center",
    alignItems: "center",

    marginBottom: 24,
  },

  title: {
    fontSize: 22,

    fontWeight: "800",

    color: colors.text,
  },

  description: {
    marginTop: 14,

    fontSize: 15,

    lineHeight: 24,

    textAlign: "center",

    color: colors.textSecondary,

    paddingHorizontal: 12,
  },
});