import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

export default function ProfileCompletionCard({
  percentage = 82,
  completed = 18,
  total = 22,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.card}>
      {/* Header */}

      <View style={styles.header}>
        <View>
          <Text style={styles.title}>
            Profile Completion
          </Text>

          <Text style={styles.subtitle}>
            Complete your profile for a better experience
          </Text>
        </View>

        <View style={styles.percentBox}>
          <Text style={styles.percent}>
            {percentage}%
          </Text>
        </View>
      </View>

      {/* Progress */}

      <View style={styles.progressTrack}>
        <View
          style={[
            styles.progressFill,
            {
              width: `${percentage}%`,
            },
          ]}
        />
      </View>

      {/* Footer */}

      <View style={styles.footer}>
        <View style={styles.footerLeft}>
          <View style={styles.checkIcon}>
            <Ionicons
              name="checkmark-circle"
              size={18}
              color={colors.successText}
            />
          </View>

          <View>
            <Text style={styles.completed}>
              {completed} of {total} sections completed
            </Text>

            <Text style={styles.remaining}>
              {total - completed} sections remaining
            </Text>
          </View>
        </View>

        <Ionicons
          name="chevron-forward"
          size={18}
          color={colors.textLight}
        />
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  card: {
    backgroundColor: colors.card,

    borderRadius: 22,

    padding: 20,

    marginBottom: 20,

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: colors.shadow,
    shadowOpacity: 0.05,
    shadowRadius: 12,
    shadowOffset: {
      width: 0,
      height: 6,
    },

    elevation: 3,
  },

  header: {
    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",
  },

  title: {
    fontSize: 18,

    fontWeight: "700",

    color: colors.text,
  },

  subtitle: {
    marginTop: 4,

    fontSize: 13,

    color: colors.textSecondary,

    lineHeight: 18,
  },

  percentBox: {
    width: 64,
    height: 64,

    borderRadius: 18,

    backgroundColor: colors.primaryLight,

    justifyContent: "center",

    alignItems: "center",
  },

  percent: {
    fontSize: 20,

    fontWeight: "800",

    color: colors.primaryText,
  },

  progressTrack: {
    marginTop: 22,

    height: 8,

    borderRadius: 20,

    backgroundColor: colors.border,

    overflow: "hidden",
  },

  progressFill: {
    height: "100%",

    backgroundColor: colors.primary,

    borderRadius: 20,
  },

  footer: {
    marginTop: 22,

    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",
  },

  footerLeft: {
    flexDirection: "row",

    alignItems: "center",

    flex: 1,
  },

  checkIcon: {
    width: 42,
    height: 42,

    borderRadius: 14,

    backgroundColor: colors.greenBg,

    justifyContent: "center",

    alignItems: "center",

    marginRight: 12,
  },

  completed: {
    fontSize: 14,

    fontWeight: "700",

    color: colors.text,
  },

  remaining: {
    marginTop: 3,

    fontSize: 12,

    color: colors.textSecondary,
  },
});