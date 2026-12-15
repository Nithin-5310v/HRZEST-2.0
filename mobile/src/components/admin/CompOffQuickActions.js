import React, { useMemo } from "react";

import {
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function CompOffQuickActions({
  onApplyOT,
  onRequestCompOff,
  onHistory,
  onExport,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const actions = [
    {
      title: "Apply OT",
      subtitle: "New OT Entry",
      icon: "time-outline",
      color: colors.primaryText,
      background: colors.primaryLight,
      onPress: onApplyOT,
    },
    {
      title: "Comp-off",
      subtitle: "Raise Request",
      icon: "calendar-clear-outline",
      color: colors.successText,
      background: colors.greenBg,
      onPress: onRequestCompOff,
    },
    {
      title: "History",
      subtitle: "Past Records",
      icon: "document-text-outline",
      color: colors.purple,
      background: colors.purpleBg,
      onPress: onHistory,
    },
    {
      title: "Export",
      subtitle: "Download",
      icon: "download-outline",
      color: colors.warningText,
      background: colors.yellowBg,
      onPress: onExport,
    },
  ];

  return (
    <View style={styles.container}>

      <Text style={styles.heading}>
        Quick Actions
      </Text>

      <View style={styles.grid}>

        {actions.map((item) => (

          <TouchableOpacity accessibilityRole="button"
            key={item.title}
            activeOpacity={0.85}
            style={styles.card}
            onPress={item.onPress}
          >

            <View
              style={[
                styles.iconContainer,
                {
                  backgroundColor:
                    item.background,
                },
              ]}
            >

              <Ionicons
                name={item.icon}
                size={24}
                color={item.color}
              />

            </View>

            <Text style={styles.title}>
              {item.title}
            </Text>

            <Text style={styles.subtitle}>
              {item.subtitle}
            </Text>

          </TouchableOpacity>

        ))}

      </View>

    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({

  container: {
    marginBottom: 24,
  },

  heading: {
    fontSize: 20,

    fontWeight: "800",

    color:
      colors.text,

    marginBottom: 16,
  },

  grid: {
    flexDirection: "row",

    flexWrap: "wrap",

    justifyContent: "space-between",
  },

  card: {
    width: "48%",

    backgroundColor: colors.card,

    borderRadius: 22,

    paddingVertical: 22,

    paddingHorizontal: 18,

    marginBottom: 16,

    borderWidth: 1,

    borderColor:
      colors.border,
  },

  iconContainer: {
    width: 58,

    height: 58,

    borderRadius: 18,

    justifyContent: "center",

    alignItems: "center",

    marginBottom: 18,
  },

  title: {
    fontSize: 16,

    fontWeight: "800",

    color:
      colors.text,
  },

  subtitle: {
    marginTop: 6,

    fontSize: 13,

    lineHeight: 18,

    color:
      colors.textSecondary,

    fontWeight: "600",
  },

});