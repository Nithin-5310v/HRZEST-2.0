import React, { useMemo } from "react";
import {
  TouchableOpacity,
  Text,
  ActivityIndicator,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function RaiseTicketButton({
  loading = false,
  onPress = () => {},
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <TouchableOpacity accessibilityRole="button"
      activeOpacity={0.9}
      style={[
        styles.button,
        loading && styles.disabled,
      ]}
      disabled={loading}
      onPress={onPress}
    >
      {loading ? (
        <>
          <ActivityIndicator
            color={colors.onPrimary}
            size="small"
          />

          <Text style={styles.text}>
            Raising Ticket...
          </Text>
        </>
      ) : (
        <>
          <Ionicons
            name="paper-plane"
            size={22}
            color={colors.onPrimary}
          />

          <Text style={styles.text}>
            Raise Ticket
          </Text>
        </>
      )}
    </TouchableOpacity>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  button: {
    height: 60,

    borderRadius: 18,

    backgroundColor: colors.primary,

    flexDirection: "row",

    justifyContent: "center",

    alignItems: "center",

    marginBottom: 24,

    shadowColor: "#2563EB",
    shadowOpacity: 0.30,
    shadowRadius: 14,
    shadowOffset: {
      width: 0,
      height: 8,
    },

    elevation: 6,
  },

  disabled: {
    opacity: 0.7,
  },

  text: {
    marginLeft: 10,

    color: colors.onPrimary,

    fontSize: 17,

    fontWeight: "800",

    letterSpacing: 0.3,
  },
});