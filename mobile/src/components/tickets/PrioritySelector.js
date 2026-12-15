import React, { useMemo } from "react";
import {
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

// Each priority as a tint with the matching text colour. High keeps the
// orange accent so it stays apart from Medium (amber) and Critical (red).
const priorities = (colors) => [
  {
    id: "Low",
    icon: "flag-outline",
    color: colors.successText,
    background: colors.greenBg,
  },
  {
    id: "Medium",
    icon: "flag-outline",
    color: colors.warningText,
    background: colors.yellowBg,
  },
  {
    id: "High",
    icon: "warning-outline",
    color: colors.analytics,
    background: colors.yellowBg,
  },
  {
    id: "Critical",
    icon: "alert-circle-outline",
    color: colors.dangerText,
    background: colors.redBg,
  },
];

export default function PrioritySelector({
  selectedPriority,
  onSelectPriority,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <Text style={styles.label}>
        Priority
      </Text>

      <View style={styles.row}>
        {priorities(colors).map((item) => {
          const active =
            selectedPriority === item.id;

          return (
            <TouchableOpacity accessibilityRole="button"
              key={item.id}
              activeOpacity={0.9}
              style={[
                styles.priorityButton,
                {
                  backgroundColor: active
                    ? item.background
                    : colors.card,

                  borderColor: active
                    ? item.color
                    : colors.border,
                },
              ]}
              onPress={() =>
                onSelectPriority(item.id)
              }
            >
              <Ionicons
                name={item.icon}
                size={18}
                color={
                  active
                    ? item.color
                    : colors.textLight
                }
              />

              <Text
                style={[
                  styles.priorityText,
                  active && {
                    color: item.color,
                  },
                ]}
              >
                {item.id}
              </Text>
            </TouchableOpacity>
          );
        })}
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginBottom: 22,
  },

  label: {
    fontSize: 16,
    fontWeight: "800",
    color: colors.text,
    marginBottom: 14,
  },

  row: {
    flexDirection: "row",
    flexWrap: "wrap",
    justifyContent: "space-between",
  },

  priorityButton: {
    width: "48%",

    height: 54,

    borderRadius: 16,

    borderWidth: 1.5,

    flexDirection: "row",

    justifyContent: "center",

    alignItems: "center",

    marginBottom: 12,

    backgroundColor: colors.card,

    shadowColor: "#000",
    shadowOpacity: 0.03,
    shadowRadius: 5,
    shadowOffset: {
      width: 0,
      height: 2,
    },

    elevation: 1,
  },

  priorityText: {
    marginLeft: 8,

    fontSize: 14,

    fontWeight: "700",

    color: colors.textSecondary,
  },
});