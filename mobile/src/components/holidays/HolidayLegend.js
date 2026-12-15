import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { useTheme } from "../../store/ThemeContext";

export default function HolidayLegend() {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);

  const items = [
    {
      title: "Public Holiday",
      color: colors.dangerText,
      background: colors.redBg,
    },
    {
      title: "Company Holiday",
      color: colors.primaryText,
      background: colors.primaryLight,
    },
    {
      title: "Optional Holiday",
      color: colors.purple,
      background: colors.purpleBg,
    },
    {
      title: "Today",
      color: colors.successText,
      background: colors.greenBg,
    },
    {
      title: "Working Day",
      color: colors.textLight,
      background: colors.surfaceAlt,
    },
  ];

  return (
    <View style={styles.container}>
      <Text style={styles.title}>
        Calendar Legend
      </Text>

      <View style={styles.wrapper}>
        {items.map((item) => (
          <View
            key={item.title}
            style={[
              styles.legendItem,
              {
                backgroundColor: item.background,
              },
            ]}
          >
            <View
              style={[
                styles.dot,
                {
                  backgroundColor: item.color,
                },
              ]}
            />

            <Text style={styles.label}>
              {item.title}
            </Text>
          </View>
        ))}
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginTop: 22,

    backgroundColor: colors.card,

    borderRadius: 22,

    padding: 18,

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: "#101828",
    shadowOpacity: 0.04,
    shadowRadius: 10,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 2,
  },

  title: {
    fontSize: 16,
    fontWeight: "800",
    color: colors.text,
    marginBottom: 14,
  },

  wrapper: {
    flexDirection: "row",

    flexWrap: "wrap",

    justifyContent: "space-between",
  },

  legendItem: {
    width: "48%",

    flexDirection: "row",

    alignItems: "center",

    paddingVertical: 12,

    paddingHorizontal: 14,

    borderRadius: 14,

    marginBottom: 12,
  },

  dot: {
    width: 14,

    height: 14,

    borderRadius: 7,

    marginRight: 10,
  },

  label: {
    flex: 1,

    fontSize: 14,

    fontWeight: "700",

    color: colors.textSecondary,
  },
});