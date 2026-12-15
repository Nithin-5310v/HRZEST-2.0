import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

export default function DetailCard({
  icon = "person-outline",
  iconColor,
  iconBackground,
  label = "Full Name",
  value = "John Doe",
  editable = false,
  onPress,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <TouchableOpacity accessibilityRole="button"
      activeOpacity={editable ? 0.85 : 1}
      onPress={onPress}
      style={styles.card}
    >
      {/* Left */}

      <View style={styles.left}>
        <View
          style={[
            styles.iconContainer,
            {
              backgroundColor: iconBackground || colors.primaryLight,
            },
          ]}
        >
          <Ionicons
            name={icon}
            size={20}
            color={iconColor || colors.primaryText}
          />
        </View>

        <View style={styles.textContainer}>
          <Text style={styles.label}>
            {label}
          </Text>

          <Text
            numberOfLines={2}
            style={styles.value}
          >
            {value || "--"}
          </Text>
        </View>
      </View>

      {/* Right */}

      {editable && (
        <View style={styles.editButton}>
          <Ionicons
            name="create-outline"
            size={18}
            color={colors.primaryText}
          />
        </View>
      )}
    </TouchableOpacity>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  card: {
    backgroundColor: colors.card,

    borderRadius: 18,

    paddingHorizontal: 18,
    paddingVertical: 16,

    marginBottom: 14,

    flexDirection: "row",

    alignItems: "center",

    justifyContent: "space-between",

    borderWidth: 1,

    borderColor: colors.border,

    shadowColor: colors.shadow,

    shadowOpacity: 0.04,

    shadowRadius: 10,

    shadowOffset: {
      width: 0,
      height: 4,
    },

    elevation: 2,
  },

  left: {
    flexDirection: "row",

    alignItems: "center",

    flex: 1,
  },

  iconContainer: {
    width: 48,
    height: 48,

    borderRadius: 14,

    justifyContent: "center",

    alignItems: "center",
  },

  textContainer: {
    flex: 1,

    marginLeft: 16,
  },

  label: {
    fontSize: 12,

    fontWeight: "600",

    color: colors.textLight,

    textTransform: "uppercase",

    letterSpacing: 0.5,
  },

  value: {
    marginTop: 5,

    fontSize: 16,

    fontWeight: "700",

    color: colors.text,

    lineHeight: 22,
  },

  editButton: {
    width: 42,
    height: 42,

    borderRadius: 12,

    backgroundColor: colors.surfaceAlt,

    borderWidth: 1,

    borderColor: colors.border,

    justifyContent: "center",

    alignItems: "center",

    marginLeft: 14,
  },
});