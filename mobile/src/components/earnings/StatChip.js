import React from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { useTheme } from "../../store/ThemeContext";

// `color` is the dot and the label (a TEXT colour, e.g. colors.successText);
// `background` the tint behind them (e.g. colors.greenBg).
export default function StatChip({
  label,
  color,
  background,
}) {
  const { colors } = useTheme();
  const ink = color || colors.primaryText;
  return (
    <View
      style={[
        styles.container,
        {
          backgroundColor: background || colors.primaryLight,
        },
      ]}
    >
      <View
        style={[
          styles.dot,
          {
            backgroundColor: ink,
          },
        ]}
      />

      <Text
        style={[
          styles.text,
          {
            color: ink,
          },
        ]}
      >
        {label}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flexDirection: "row",

    alignItems: "center",

    alignSelf: "flex-start",

    paddingHorizontal: 12,

    paddingVertical: 7,

    borderRadius: 30,

    marginRight: 10,

    marginBottom: 10,
  },

  dot: {
    width: 8,

    height: 8,

    borderRadius: 4,

    marginRight: 8,
  },

  text: {
    fontSize: 13,

    fontWeight: "700",
  },
});
