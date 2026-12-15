import React, { useMemo } from "react";

import {
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import SALARY_THEME from "../../../constants/salaryTheme";
import { useTheme } from "../../../store/ThemeContext";

const ActionButton = ({
  icon,
  title,
  color,
  background,
  onPress,
}) => {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
  <TouchableOpacity accessibilityRole="button"
    activeOpacity={0.85}
    style={[
      styles.actionButton,
      {
        backgroundColor: background,
      },
    ]}
    onPress={onPress}
  >
    <View
      style={[
        styles.iconContainer,
        {
          backgroundColor: colors.card,
        },
      ]}
    >
      <Ionicons
        name={icon}
        size={20}
        color={color}
      />
    </View>

    <Text style={styles.actionText}>
      {title}
    </Text>
  </TouchableOpacity>
  );
};

export default function PayrollActionButtons({
  onGenerate,
  onExport,
  onEmail,
  onMore,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <Text style={styles.sectionTitle}>
        Quick Actions
      </Text>

      <View style={styles.grid}>

        <ActionButton
          title="Generate"
          icon="flash-outline"
          color={colors.primaryText}
          background={colors.blueBg}
          onPress={onGenerate}
        />

        <ActionButton
          title="Export"
          icon="download-outline"
          color={colors.successText}
          background={colors.greenBg}
          onPress={onExport}
        />

        <ActionButton
          title="Email"
          icon="mail-outline"
          color={colors.warningText}
          background={colors.yellowBg}
          onPress={onEmail}
        />

        <ActionButton
          title="More"
          icon="ellipsis-horizontal"
          color={colors.purple}
          background={colors.purpleBg}
          onPress={onMore}
        />

      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginBottom: 20,
  },

  sectionTitle: {
    fontSize: 18,
    fontWeight: "700",
    color:
      colors.text,
    marginBottom: 16,
  },

  grid: {
    flexDirection: "row",
    justifyContent: "space-between",
  },

  actionButton: {
    width: "23%",

    paddingVertical: 16,

    borderRadius:
      SALARY_THEME.radius.lg,

    alignItems: "center",

    borderWidth: 1,

    borderColor:
      colors.border,
  },

  iconContainer: {
    width: 46,

    height: 46,

    borderRadius: 14,

    justifyContent: "center",

    alignItems: "center",

    marginBottom: 12,
  },

  actionText: {
    fontSize: 12,

    fontWeight: "700",

    color:
      colors.text,

    textAlign: "center",
  },
});