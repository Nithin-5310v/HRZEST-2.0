import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function AnalyticsOverviewCard({
  navigation,
  productivity = "0%",
  performance = "N/A",
  attrition = "0%",
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const cards = [
    {
      title: "Productivity",
      value: productivity,
      icon: "trending-up",
      color: colors.successText,
      background: colors.greenBg,
      screen: "Analytics",
    },
    {
      title: "Performance",
      value: performance,
      icon: "ribbon",
      color: colors.primaryText,
      background: colors.blueBg,
      screen: "Performance",
    },
    {
      title: "Attrition",
      value: attrition,
      icon: "people",
      color: colors.warningText,
      background: colors.yellowBg,
      screen: "Analytics",
    },
  ];
  return (
    <View style={styles.container}>
      <Text style={styles.heading}>Analytics Overview</Text>

      <View style={styles.row}>
        {cards.map((item) => (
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
              <Ionicons name={item.icon} size={24} color={item.color} />
            </View>

            <Text style={styles.value}>{item.value}</Text>
            <Text style={styles.label}>{item.title}</Text>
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
  row: {
    flexDirection: "row",
    justifyContent: "space-between",
  },
  card: {
    width: "31.5%",
    backgroundColor: colors.card,
    borderRadius: 20,
    paddingVertical: 16,
    alignItems: "center",
    borderWidth: 1,
    borderColor: colors.border,
    shadowColor: "#101828",
    shadowOpacity: 0.04,
    shadowRadius: 10,
    shadowOffset: { width: 0, height: 4 },
    elevation: 3,
  },
  iconContainer: {
    width: 48,
    height: 48,
    borderRadius: 16,
    justifyContent: "center",
    alignItems: "center",
    marginBottom: 10,
  },
  value: {
    fontSize: 22,
    fontWeight: "800",
    color: colors.text,
  },
  label: {
    marginTop: 4,
    fontSize: 12,
    color: colors.textSecondary,
    fontWeight: "600",
  },
});