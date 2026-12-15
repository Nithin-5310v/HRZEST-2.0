import React, { useMemo } from "react";
import {
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

const categories = (colors) => [
  {
    id: "hr",
    title: "HR",
    icon: "people-outline",
    color: colors.primaryText,
    background: colors.primaryLight,
  },
  {
    id: "it",
    title: "IT",
    icon: "desktop-outline",
    color: colors.purple,
    background: colors.purpleBg,
  },
  {
    id: "admin",
    title: "Admin",
    icon: "business-outline",
    color: colors.analytics,
    background: colors.yellowBg,
  },
  {
    id: "payroll",
    title: "Payroll",
    icon: "wallet-outline",
    color: colors.successText,
    background: colors.greenBg,
  },
];

export default function TicketCategoryPicker({
  selectedCategory,
  onSelectCategory,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <Text style={styles.label}>
        Category
      </Text>

      <View style={styles.grid}>
        {categories(colors).map((item) => {
          const active =
            selectedCategory === item.id;

          return (
            <TouchableOpacity accessibilityRole="button"
              key={item.id}
              activeOpacity={0.9}
              style={[
                styles.card,
                {
                  backgroundColor: active
                    ? item.background
                    : colors.card,
                  borderColor: active
                    ? item.color
                    : colors.border,
                },
              ]}
              onPress={() =>
                onSelectCategory(item.id)
              }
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
                  size={22}
                  color={item.color}
                />
              </View>

              <Text
                style={[
                  styles.title,
                  active && {
                    color: item.color,
                  },
                ]}
              >
                {item.title}
              </Text>

              {active && (
                <Ionicons
                  name="checkmark-circle"
                  size={18}
                  color={item.color}
                  style={styles.check}
                />
              )}
            </TouchableOpacity>
          );
        })}
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginBottom: 22,
  },

  label: {
    fontSize: 16,
    fontWeight: "800",
    color: colors.text,
    marginBottom: 14,
  },

  grid: {
    flexDirection: "row",
    flexWrap: "wrap",
    justifyContent: "space-between",
  },

  card: {
    width: "48%",

    borderWidth: 1.5,

    borderRadius: 18,

    paddingVertical: 18,

    paddingHorizontal: 14,

    marginBottom: 14,

    alignItems: "center",

    backgroundColor: colors.card,

    shadowColor: "#000",
    shadowOpacity: 0.03,
    shadowRadius: 6,
    shadowOffset: {
      width: 0,
      height: 3,
    },

    elevation: 2,
  },

  iconContainer: {
    width: 52,
    height: 52,

    borderRadius: 26,

    justifyContent: "center",
    alignItems: "center",

    marginBottom: 12,
  },

  title: {
    fontSize: 15,
    fontWeight: "700",
    color: colors.textSecondary,
  },

  check: {
    position: "absolute",
    top: 10,
    right: 10,
  },
});