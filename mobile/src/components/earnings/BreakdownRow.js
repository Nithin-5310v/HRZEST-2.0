import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function BreakdownRow({
  icon,
  label,
  value,
  color,
  background,
  valueColor,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View
        style={[
          styles.iconContainer,
          { backgroundColor: background || colors.primaryLight },
        ]}
      >
        <Ionicons
          name={icon}
          size={20}
          color={color || colors.primaryText}
        />
      </View>

      <Text style={styles.label}>
        {label}
      </Text>

      <Text
        style={[
          styles.value,
          { color: valueColor || colors.text },
        ]}
      >
        {value}
      </Text>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    flexDirection: "row",
    alignItems: "center",

    paddingVertical: 14,

    borderBottomWidth: 1,
    borderBottomColor: colors.divider,
  },

  iconContainer: {
    width: 40,
    height: 40,

    borderRadius: 12,

    justifyContent: "center",
    alignItems: "center",
  },

  label: {
    flex: 1,

    marginLeft: 14,

    fontSize: 15,

    fontWeight: "600",

    color: colors.textSecondary,
  },

  value: {
    fontSize: 16,
    fontWeight: "800",
  },
});
