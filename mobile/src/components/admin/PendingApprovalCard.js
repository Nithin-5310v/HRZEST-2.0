import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

export default function PendingApprovalCard({
  title = "Leave Requests",
  pending = 8,
  subtitle = "Requires your approval",
  icon = "document-text-outline",
  color,
  background,
  onPress = () => {},
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  // Amber on its tint unless the caller picks a pair (an icon colour and
  // the tint behind it, both from the theme).
  const iconColor = color ?? colors.warningText;
  const iconBackground = background ?? colors.yellowBg;
  return (
    <TouchableOpacity accessibilityRole="button"
      activeOpacity={0.9}
      style={styles.card}
      onPress={onPress}
    >
      <View style={styles.leftSection}>
        <View
          style={[
            styles.iconContainer,
            {
              backgroundColor: iconBackground,
            },
          ]}
        >
          <Ionicons
            name={icon}
            size={26}
            color={iconColor}
          />
        </View>

        <View style={styles.info}>
          <Text style={styles.title}>
            {title}
          </Text>

          <Text style={styles.subtitle}>
            {subtitle}
          </Text>
        </View>
      </View>

      <View style={styles.rightSection}>
        <View style={styles.badge}>
          <Text style={styles.badgeText}>
            {pending}
          </Text>
        </View>

        <Ionicons
          name="chevron-forward"
          size={20}
          color={colors.textLight}
        />
      </View>
    </TouchableOpacity>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  card: {
    backgroundColor: colors.card,

    borderRadius: 24,

    padding: 18,

    marginBottom: 18,

    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",

    borderWidth: 1,

    borderColor: colors.border,

    shadowColor: "#000",

    shadowOpacity: 0.05,

    shadowRadius: 12,

    shadowOffset: {
      width: 0,
      height: 6,
    },

    elevation: 5,
  },

  leftSection: {
    flexDirection: "row",

    alignItems: "center",

    flex: 1,
  },

  iconContainer: {
    width: 58,

    height: 58,

    borderRadius: 18,

    justifyContent: "center",

    alignItems: "center",
  },

  info: {
    marginLeft: 16,

    flex: 1,
  },

  title: {
    fontSize: 17,

    fontWeight: "700",

    color: colors.text,
  },

  subtitle: {
    marginTop: 5,

    color: colors.textSecondary,

    fontSize: 13,

    fontWeight: "500",
  },

  rightSection: {
    alignItems: "center",
  },

  badge: {
    minWidth: 34,

    height: 34,

    borderRadius: 17,

    backgroundColor: colors.primary,

    justifyContent: "center",

    alignItems: "center",

    marginBottom: 6,
  },

  badgeText: {
    color: colors.onPrimary,

    fontWeight: "700",

    fontSize: 14,
  },
});