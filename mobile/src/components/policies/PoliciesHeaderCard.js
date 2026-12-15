import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

export default function PoliciesHeaderCard() {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View style={styles.left}>
        <View style={styles.iconContainer}>
          <Ionicons
            name="document-text-outline"
            size={34}
            color={colors.primaryText}
          />
        </View>

        <View style={styles.content}>
          <Text style={styles.title}>
            Policies & Guidelines
          </Text>

          <Text style={styles.subtitle}>
            Company policies, HR guidelines, compliance
            documents and employee responsibilities in one
            place.
          </Text>
        </View>
      </View>

      <View style={styles.badge}>
        <Ionicons
          name="shield-checkmark"
          size={18}
          color={colors.successText}
        />

        <Text style={styles.badgeText}>
          Verified
        </Text>
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    backgroundColor: colors.card,

    borderRadius: 24,

    padding: 22,

    marginBottom: 18,

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: colors.shadow,
    shadowOpacity: 0.05,
    shadowRadius: 12,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 3,
  },

  left: {
    flexDirection: "row",
  },

  iconContainer: {
    width: 68,
    height: 68,

    borderRadius: 18,

    backgroundColor: colors.primaryLight,

    justifyContent: "center",
    alignItems: "center",
  },

  content: {
    flex: 1,

    marginLeft: 18,

    justifyContent: "center",
  },

  title: {
    fontSize: 23,

    fontWeight: "800",

    color: colors.text,
  },

  subtitle: {
    marginTop: 8,

    fontSize: 14,

    lineHeight: 22,

    color: colors.textSecondary,
  },

  badge: {
    marginTop: 20,

    alignSelf: "flex-start",

    flexDirection: "row",

    alignItems: "center",

    backgroundColor: colors.greenBg,

    paddingHorizontal: 14,

    paddingVertical: 8,

    borderRadius: 30,
  },

  badgeText: {
    marginLeft: 6,

    color: colors.successText,

    fontWeight: "700",

    fontSize: 13,
  },
});