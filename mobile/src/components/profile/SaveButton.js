import React, { useMemo } from "react";
import {
  TouchableOpacity,
  Text,
  StyleSheet,
  ActivityIndicator,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

export default function SaveButton({
  title = "Save Changes",
  icon = "checkmark-circle-outline",
  loading = false,
  disabled = false,
  onPress = () => {},
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const isDisabled = disabled || loading;

  return (
    <TouchableOpacity accessibilityRole="button"
      activeOpacity={0.85}
      disabled={isDisabled}
      onPress={onPress}
      style={[
        styles.button,
        isDisabled && styles.disabledButton,
      ]}
    >
      {loading ? (
        <ActivityIndicator
          color={colors.onPrimary}
          size="small"
        />
      ) : (
        <>
          <Ionicons
            name={icon}
            size={20}
            color={colors.onPrimary}
          />

          <Text style={styles.text}>
            {title}
          </Text>
        </>
      )}
    </TouchableOpacity>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  button: {
    height: 56,

    borderRadius: 18,

    backgroundColor: colors.primary,

    flexDirection: "row",

    justifyContent: "center",

    alignItems: "center",

    marginTop: 24,

    shadowColor: colors.primary,

    shadowOpacity: 0.25,

    shadowRadius: 14,

    shadowOffset: {
      width: 0,
      height: 8,
    },

    elevation: 5,
  },

  disabledButton: {
    // A fixed grey behind the white label in both modes (4.97:1).
    backgroundColor: "#667085",

    shadowOpacity: 0,

    elevation: 0,
  },

  text: {
    marginLeft: 10,

    color: colors.onPrimary,

    fontSize: 16,

    fontWeight: "700",

    letterSpacing: 0.2,
  },
});