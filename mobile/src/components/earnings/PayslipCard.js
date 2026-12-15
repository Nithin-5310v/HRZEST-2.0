import React, { useState, useMemo } from "react";
import {
  View,
 Text,
  StyleSheet,
  TouchableOpacity,
} from "react-native";
import { Picker } from "@react-native-picker/picker";
import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function PayslipCard({
  onViewPayslip = () => {},
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const [month, setMonth] = useState("June");
  const [year, setYear] = useState("2026");

  const months = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
  ];

  const years = [
    "2024",
    "2025",
    "2026",
    "2027",
  ];

  return (
    <View style={styles.container}>
      <View style={styles.header}>
        <Ionicons
          name="document-text-outline"
          size={22}
          color={colors.primaryText}
        />

        <Text style={styles.headerTitle}>
          Payslips
        </Text>
      </View>

      <Text style={styles.subtitle}>
        Select a month and year to view your salary
        breakdown.
      </Text>

      <Text style={styles.label}>
        Month
      </Text>

      <View style={styles.pickerContainer}>
        <Picker
          selectedValue={month}
          onValueChange={(value) =>
            setMonth(value)
          }
          style={styles.picker}
          dropdownIconColor={colors.textLight}
        >
          {months.map((item) => (
            <Picker.Item
              key={item}
              label={item}
              value={item}
            />
          ))}
        </Picker>
      </View>

      <Text style={styles.label}>
        Year
      </Text>

      <View style={styles.pickerContainer}>
        <Picker
          selectedValue={year}
          onValueChange={(value) =>
            setYear(value)
          }
          style={styles.picker}
          dropdownIconColor={colors.textLight}
        >
          {years.map((item) => (
            <Picker.Item
              key={item}
              label={item}
              value={item}
            />
          ))}
        </Picker>
      </View>

      <TouchableOpacity accessibilityRole="button"
        activeOpacity={0.9}
        style={styles.button}
        onPress={() =>
          onViewPayslip(month, year)
        }
      >
        <Ionicons
          name="eye-outline"
          size={20}
          color={colors.onPrimary}
        />

        <Text style={styles.buttonText}>
          View Payslip
        </Text>
      </TouchableOpacity>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginTop: 22,

    backgroundColor: colors.card,

    borderRadius: 22,

    padding: 18,

    borderWidth: 1,

    borderColor: colors.border,

    shadowColor: colors.shadow,
    shadowOpacity: 0.04,
    shadowRadius: 10,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 2,
  },

  header: {
    flexDirection: "row",
    alignItems: "center",
    marginBottom: 6,
  },

  headerTitle: {
    marginLeft: 10,

    fontSize: 20,

    fontWeight: "800",

    color: colors.text,
  },

  subtitle: {
    marginTop: 6,
    marginBottom: 20,

    color: colors.textSecondary,

    fontSize: 14,

    lineHeight: 20,
  },

  label: {
    marginBottom: 8,

    fontSize: 14,

    fontWeight: "700",

    color: colors.textSecondary,
  },

  pickerContainer: {
    borderWidth: 1,

    borderColor: colors.borderStrong,

    borderRadius: 14,

    marginBottom: 18,

    overflow: "hidden",

    backgroundColor: colors.inputBg,
  },

  picker: {
    color: colors.text,
  },

  button: {
    height: 56,

    borderRadius: 16,

    backgroundColor: colors.primary,

    flexDirection: "row",

    justifyContent: "center",

    alignItems: "center",

    marginTop: 8,

    shadowColor: colors.primary,
    shadowOpacity: 0.25,
    shadowRadius: 10,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 4,
  },

  buttonText: {
    marginLeft: 10,

    color: colors.onPrimary,

    fontWeight: "700",

    fontSize: 16,
  },
});
