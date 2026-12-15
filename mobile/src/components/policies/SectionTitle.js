import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

export default function SectionTitle({
  icon = "document-text-outline",
  title,
  subtitle = "",
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View style={styles.left}>
        <View style={styles.iconContainer}>
          <Ionicons
            name={icon}
            size={22}
            color={colors.primaryText}
          />
        </View>

        <View style={styles.textContainer}>
          <Text style={styles.title}>
            {title}
          </Text>

          {subtitle !== "" && (
            <Text style={styles.subtitle}>
              {subtitle}
            </Text>
          )}
        </View>
      </View>

      <View style={styles.line} />
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginTop: 10,
    marginBottom: 18,
  },

  left: {
    flexDirection: "row",
    alignItems: "center",
  },

  iconContainer: {
    width: 46,
    height: 46,

    borderRadius: 14,

    backgroundColor: colors.primaryLight,

    justifyContent: "center",
    alignItems: "center",

    marginRight: 14,

    borderWidth: 1,
    borderColor: colors.border,
  },

  textContainer: {
    flex: 1,
  },

  title: {
    fontSize: 20,

    fontWeight: "800",

    color: colors.text,

    letterSpacing: -0.3,
  },

  subtitle: {
    marginTop: 4,

    fontSize: 13,

    color: colors.textSecondary,

    lineHeight: 20,
  },

  line: {
    marginTop: 16,

    height: 1,

    backgroundColor: colors.border,
  },
});