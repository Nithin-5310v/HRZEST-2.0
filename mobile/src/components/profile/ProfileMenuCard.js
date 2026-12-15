import React, { useMemo } from "react";
import {
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

export default function ProfileMenuCard({
  icon = "person-outline",
  iconColor,
  iconBackground,
  title = "Personal Information",
  subtitle = "Manage your personal details",
  badge = "",
  onPress,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <TouchableOpacity accessibilityRole="button"
      activeOpacity={0.85}
      style={styles.card}
      onPress={onPress}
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
            size={22}
            color={iconColor || colors.primaryText}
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

      {/* Right */}

      <View style={styles.right}>
        {badge ? (
          <View style={styles.badge}>
            <Text style={styles.badgeText}>
              {badge}
            </Text>
          </View>
        ) : null}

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

    borderRadius: 18,

    paddingHorizontal: 18,
    paddingVertical: 16,

    marginBottom: 14,

    borderWidth: 1,
    borderColor: colors.border,

    flexDirection: "row",

    alignItems: "center",

    justifyContent: "space-between",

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
    width: 52,
    height: 52,

    borderRadius: 16,

    justifyContent: "center",
    alignItems: "center",
  },

  info: {
    flex: 1,
    marginLeft: 16,
  },

  title: {
    fontSize: 16,
    fontWeight: "700",
    color: colors.text,
  },

  subtitle: {
    marginTop: 4,
    fontSize: 13,
    color: colors.textSecondary,
    lineHeight: 18,
  },

  right: {
    flexDirection: "row",
    alignItems: "center",
  },

  badge: {
    backgroundColor: colors.greenBg,

    paddingHorizontal: 10,
    paddingVertical: 5,

    borderRadius: 20,

    marginRight: 10,
  },

  badgeText: {
    color: colors.successText,
    fontSize: 11,
    fontWeight: "700",
  },
});