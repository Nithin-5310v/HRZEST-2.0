import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

export default function PolicyBullet({
  text,
  type = "normal",
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const getTheme = () => {
    switch (type) {
      case "success":
        return {
          icon: "checkmark-circle",
          color: colors.successText,
          background: colors.greenBg,
        };

      case "warning":
        return {
          icon: "warning",
          color: colors.analytics,
          background: colors.yellowBg,
        };

      case "danger":
        return {
          icon: "close-circle",
          color: colors.dangerText,
          background: colors.redBg,
        };

      case "info":
        return {
          icon: "information-circle",
          color: colors.primaryText,
          background: colors.primaryLight,
        };

      default:
        return {
          icon: "ellipse",
          color: colors.primaryText,
          background: colors.primaryLight,
        };
    }
  };

  const theme = getTheme();

  return (
    <View style={styles.container}>
      <View
        style={[
          styles.iconContainer,
          {
            backgroundColor: theme.background,
          },
        ]}
      >
        <Ionicons
          name={theme.icon}
          size={14}
          color={theme.color}
        />
      </View>

      <Text style={styles.text}>
        {text}
      </Text>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    flexDirection: "row",

    alignItems: "flex-start",

    marginBottom: 14,
  },

  iconContainer: {
    width: 28,
    height: 28,

    borderRadius: 14,

    justifyContent: "center",
    alignItems: "center",

    marginTop: 2,

    marginRight: 12,
  },

  text: {
    flex: 1,

    fontSize: 15,

    lineHeight: 24,

    color: colors.textSecondary,

    fontWeight: "500",
  },
});