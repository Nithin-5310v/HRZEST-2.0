import React, { useMemo } from "react";
import { View, Text, StyleSheet, TouchableOpacity } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

// color / bg name theme tokens (store/ThemeContext.js).
const ACTIONS = [
  {
    title: "Attendance",
    subtitle: "View History",
    icon: "calendar-outline",
    color: "primaryText",
    bg: "primaryLight",
    screen: "Attendance",
  },
  {
    title: "Earnings",
    subtitle: "Salary & Pay",
    icon: "wallet-outline",
    color: "purple",
    bg: "purpleBg",
    screen: "Earnings",
  },
  {
    title: "Leave",
    subtitle: "Apply / History",
    icon: "document-text-outline",
    color: "successText",
    bg: "greenBg",
    screen: "Leave",
  },
  {
    title: "Holidays",
    subtitle: "Calendar",
    icon: "gift-outline",
    color: "dangerText",
    bg: "redBg",
    screen: "Holidays",
  },
  {
    title: "Support",
    subtitle: "Help Desk",
    icon: "headset-outline",
    color: "analytics",
    bg: "yellowBg",
    screen: "Tickets",
  },
  {
    title: "Profile",
    subtitle: "My Info",
    icon: "person-circle-outline",
    color: "infoText",
    bg: "blueBg",
    screen: "Profile",
  },
];

export default function EmployeeQuickActions({ navigation }) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View style={styles.header}>
        <Text style={styles.title}>Quick Actions</Text>
        <Text style={styles.subtitle}>Frequently used features</Text>
      </View>
      <View style={styles.grid}>
        {ACTIONS.map(item => (
          <TouchableOpacity accessibilityRole="button"
            key={item.title}
            activeOpacity={0.88}
            style={styles.card}
            onPress={() => {
              if (navigation && item.screen) {
                navigation.navigate(item.screen);
              }
            }}
          >
            <View style={[styles.iconBox, { backgroundColor: colors[item.bg] }]}>
              <Ionicons name={item.icon} size={24} color={colors[item.color]} />
            </View>
            <Text style={styles.cardTitle}>{item.title}</Text>
            <Text style={styles.cardSubtitle}>{item.subtitle}</Text>
          </TouchableOpacity>
        ))}
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container:   { marginBottom: 24 },
  header:      { marginBottom: 16 },
  title:       { fontSize: 18, fontWeight: "700", color: colors.text },
  subtitle:    { marginTop: 3, fontSize: 13, color: colors.textSecondary },
  grid:        { flexDirection: "row", flexWrap: "wrap", justifyContent: "space-between" },
  card: {
    width: "48%", backgroundColor: colors.card, borderRadius: 18,
    paddingVertical: 18, paddingHorizontal: 16, marginBottom: 14,
    borderWidth: 1, borderColor: colors.border,
    shadowColor: colors.shadow, shadowOpacity: 0.05, shadowRadius: 12,
    shadowOffset: { width: 0, height: 4 }, elevation: 3,
  },
  iconBox:     { width: 48, height: 48, borderRadius: 14, justifyContent: "center", alignItems: "center", marginBottom: 14 },
  cardTitle:   { fontSize: 15, fontWeight: "700", color: colors.text },
  cardSubtitle:{ marginTop: 4, fontSize: 12, color: colors.textSecondary, lineHeight: 18 },
});
