import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

// color / bg name theme tokens (store/ThemeContext.js).
const CARDS = [

  {
    key: "hours",
    title: "Hours",
    subtitle: "Worked Today",
    icon: "time-outline",
    color: "primaryText",
    bg: "primaryLight",
    screen: "Attendance",
  },

  {
    key: "attendance",
    title: "Attendance",
    subtitle: "This Month",
    icon: "calendar-outline",
    color: "successText",
    bg: "greenBg",
    screen: "Attendance",
  },

  {
    key: "leave",
    title: "Leave",
    subtitle: "Remaining",
    icon: "leaf-outline",
    color: "analytics",
    bg: "yellowBg",
    screen: "Leave",
  },

  {
    key: "attendanceGrade",
    title: "Attendance Grade",
    subtitle: "This Month",
    icon: "trending-up-outline",
    color: "purple",
    bg: "purpleBg",
    screen: "Attendance",
  },

];

export default function EmployeeSummaryCards({
  hours = "0h 00m",
  attendance = "0%",
  leaveBalance = "0",
  attendanceGrade = "N/A",
  navigation,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);

  const values = {

    hours,

    attendance,

    leave: leaveBalance,

    attendanceGrade,

  };

  return (

    <View style={styles.container}>

      <Text style={styles.heading}>
        Today's Summary
      </Text>

      <View style={styles.grid}>

        {

          CARDS.map((item) => (

            <TouchableOpacity accessibilityRole="button"
              key={item.key}
              activeOpacity={0.8}
              style={styles.card}
              onPress={() => {
                if (navigation && item.screen) {
                  navigation.navigate(item.screen);
                }
              }}
            >

              <View style={styles.topRow}>

                <View
                  style={[
                    styles.iconBox,
                    {
                      backgroundColor: colors[item.bg],
                    },
                  ]}
                >

                  <Ionicons
                    name={item.icon}
                    size={18}
                    color={colors[item.color]}
                  />

                </View>

                <Ionicons
                  name="chevron-forward"
                  size={16}
                  color={colors.borderStrong}
                />

              </View>

              <Text style={styles.value}>
                {values[item.key]}
              </Text>

              <Text style={styles.title}>
                {item.title}
              </Text>

              <Text style={styles.subtitle}>
                {item.subtitle}
              </Text>

            </TouchableOpacity>

          ))

        }

      </View>

    </View>

  );

}

const makeStyles = (colors) => StyleSheet.create({

  container: {

    marginBottom: 24,

  },

  heading: {

    fontSize: 18,

    fontWeight: "700",

    color: colors.text,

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

    borderRadius: 20,

    padding: 16,

    marginBottom: 14,

    borderWidth: 1,

    borderColor: colors.border,

    shadowColor: colors.shadow,

    shadowOpacity: 0.05,

    shadowRadius: 10,

    shadowOffset: {
      width: 0,
      height: 4,
    },

    elevation: 3,

  },

  topRow: {

    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",

    marginBottom: 14,

  },

  iconBox: {

    width: 42,

    height: 42,

    borderRadius: 12,

    justifyContent: "center",

    alignItems: "center",

  },

  value: {

    fontSize: 24,

    fontWeight: "800",

    color: colors.text,

    letterSpacing: -0.5,

  },

  title: {

    marginTop: 6,

    fontSize: 14,

    fontWeight: "700",

    color: colors.textSecondary,

  },

  subtitle: {

    marginTop: 4,

    fontSize: 12,

    color: colors.textLight,

  },

});