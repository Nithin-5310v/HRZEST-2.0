import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

const actions = (colors) => [
  {
    title: "Staff Directory",
    icon: "people",
    color: colors.primaryText,
    background: colors.blueBg,
    screen: "Employees",
  },
  {
    title: "Attendance Logs",
    icon: "calendar",
    color: colors.successText,
    background: colors.greenBg,
    screen: "Attendance",
  },
  {
    title: "Payroll & Payslips",
    icon: "wallet",
    color: colors.purple,
    background: colors.purpleBg,
    screen: "Payroll",
  },
  {
    title: "Leave Approvals",
    icon: "document-text",
    color: colors.warningText,
    background: colors.yellowBg,
    screen: "LeaveRequests",
  },
];

export default function QuickActionGrid({ navigation }) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const ACTIONS = useMemo(() => actions(colors), [colors]);
  return (
    <View style={styles.container}>
      <Text style={styles.heading}>Quick Actions</Text>

      <View style={styles.grid}>
        {ACTIONS.map((item) => (
          <TouchableOpacity accessibilityRole="button"
            key={item.title}
            activeOpacity={0.85}
            style={styles.card}
            onPress={() => {
              if (navigation) {
                navigation.navigate(item.screen);
              }
            }}
          >
            <View
              style={[
                styles.iconContainer,
                { backgroundColor: item.background },
              ]}
            >
              <Ionicons name={item.icon} size={28} color={item.color} />
            </View>

            <Text numberOfLines={2} style={styles.title}>
              {item.title}
            </Text>
          </TouchableOpacity>
        ))}
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginBottom: 26,
  },
  heading: {
    fontSize: 20,
    fontWeight: "800",
    color: colors.text,
    marginBottom: 16,
  },
  grid: {
    flexDirection: "row",
    flexWrap: "wrap",
    justifyContent: "space-between",
  },
  card: {
    width: "48.5%",
    backgroundColor: colors.card,
    borderRadius: 20,
    paddingVertical: 18,
    alignItems: "center",
    marginBottom: 14,
    borderWidth: 1,
    borderColor: colors.border,
    shadowColor: "#101828",
    shadowOpacity: 0.04,
    shadowRadius: 10,
    shadowOffset: { width: 0, height: 4 },
    elevation: 3,
  },
  iconContainer: {
    width: 56,
    height: 56,
    borderRadius: 18,
    justifyContent: "center",
    alignItems: "center",
    marginBottom: 12,
  },
  title: {
    fontSize: 14,
    fontWeight: "700",
    color: colors.text,
    textAlign: "center",
    paddingHorizontal: 6,
  },
});