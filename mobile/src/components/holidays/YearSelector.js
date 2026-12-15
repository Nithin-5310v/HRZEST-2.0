import React, { useMemo } from "react";
import {
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function YearSelector({
  year = 2026,
  onPrevious = () => {},
  onNext = () => {},
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <TouchableOpacity accessibilityRole="button"
        activeOpacity={0.85}
        style={styles.button}
        onPress={onPrevious}
      >
        <Ionicons
          name="chevron-back"
          size={18}
          color={colors.primaryText}
        />

        <Text style={styles.buttonText}>
          {year - 1}
        </Text>
      </TouchableOpacity>

      <View style={styles.activeYear}>
        <Ionicons
          name="calendar-outline"
          size={20}
          color={colors.onPrimary}
        />

        <Text style={styles.activeYearText}>
          {year}
        </Text>
      </View>

      <TouchableOpacity accessibilityRole="button"
        activeOpacity={0.85}
        style={styles.button}
        onPress={onNext}
      >
        <Text style={styles.buttonText}>
          {year + 1}
        </Text>

        <Ionicons
          name="chevron-forward"
          size={18}
          color={colors.primaryText}
        />
      </TouchableOpacity>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginTop: 22,

    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
  },

  button: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",

    width: "30%",
    height: 52,

    backgroundColor: colors.card,

    borderRadius: 16,

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: "#000",
    shadowOpacity: 0.04,
    shadowRadius: 8,
    shadowOffset: {
      width: 0,
      height: 3,
    },

    elevation: 2,
  },

  buttonText: {
    fontSize: 16,
    fontWeight: "700",
    color: colors.primaryText,
  },

  activeYear: {
    width: "32%",
    height: 58,

    backgroundColor: colors.primary,

    borderRadius: 18,

    justifyContent: "center",
    alignItems: "center",

    shadowColor: "#2563EB",
    shadowOpacity: 0.25,
    shadowRadius: 10,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 4,
  },

  activeYearText: {
    marginTop: 2,

    color: colors.onPrimary,

    fontSize: 22,

    fontWeight: "800",
  },
});