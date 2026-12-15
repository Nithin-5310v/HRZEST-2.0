import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function EmployeePerformanceCard({
  name,
  designation,
  department,
  employeeId,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View style={styles.avatar}>
        <Ionicons
          name="person"
          size={42}
          color={colors.primaryText}
        />
      </View>

      <View style={styles.info}>
        <Text style={styles.name}>
          {name}
        </Text>

        <Text style={styles.designation}>
          {designation}
        </Text>

        <Text style={styles.department}>
          {department}
        </Text>

        <View style={styles.badge}>
          <Ionicons
            name="card-outline"
            size={14}
            color={colors.primaryText}
          />

          <Text style={styles.badgeText}>
            {employeeId}
          </Text>
        </View>
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    backgroundColor: colors.card,

    borderRadius: 24,

    padding: 22,

    flexDirection: "row",
    alignItems: "center",

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: "#000",
    shadowOpacity: 0.05,
    shadowRadius: 12,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 3,

    marginBottom: 22,
  },

  avatar: {
    width: 82,
    height: 82,

    borderRadius: 41,

    backgroundColor: colors.primaryLight,

    justifyContent: "center",
    alignItems: "center",

    borderWidth: 2,
    borderColor: colors.border,
  },

  info: {
    flex: 1,
    marginLeft: 18,
  },

  name: {
    fontSize: 22,
    fontWeight: "800",
    color: colors.text,
  },

  designation: {
    marginTop: 6,
    fontSize: 16,
    fontWeight: "700",
    color: colors.primaryText,
  },

  department: {
    marginTop: 4,
    fontSize: 14,
    color: colors.textSecondary,
    fontWeight: "600",
  },

  badge: {
    marginTop: 14,

    alignSelf: "flex-start",

    flexDirection: "row",
    alignItems: "center",

    backgroundColor: colors.primaryLight,

    paddingHorizontal: 12,
    paddingVertical: 7,

    borderRadius: 30,
  },

  badgeText: {
    marginLeft: 6,

    color: colors.primaryText,

    fontWeight: "700",

    fontSize: 13,
  },
});