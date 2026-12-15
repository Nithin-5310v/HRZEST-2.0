import React, { useMemo } from "react";
import {
  View,
  TextInput,
  TouchableOpacity,
  StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import SALARY_THEME from "../../../constants/salaryTheme";
import { useTheme } from "../../../store/ThemeContext";

export default function SalarySearchBar({
  value,
  onChangeText,
  onClear,
  placeholder = "Search employee...",
  onFilterPress,
  hasActiveFilter = false,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <View style={styles.searchContainer}>
        <Ionicons
          name="search-outline"
          size={20}
          color={colors.textLight}
        />

        <TextInput
          value={value}
          onChangeText={onChangeText}
          placeholder={placeholder}
          placeholderTextColor={colors.placeholder}
          style={styles.input}
          autoCapitalize="none"
          autoCorrect={false}
          returnKeyType="search"
        />

        {value?.length > 0 && (
          <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close"
            activeOpacity={0.7}
            onPress={onClear}
            style={styles.clearButton}
          >
            <Ionicons
              name="close-circle"
              size={20}
              color={colors.textLight}
            />
          </TouchableOpacity>
        )}
      </View>

      {onFilterPress && (
        <TouchableOpacity accessibilityRole="button" accessibilityLabel="Filter"
          activeOpacity={0.8}
          style={[styles.filterButton, hasActiveFilter && styles.filterButtonActive]}
          onPress={onFilterPress}
        >
          <Ionicons
            name="options-outline"
            size={22}
            color={hasActiveFilter ? colors.onPrimary : colors.primaryText}
          />
          {hasActiveFilter && <View style={styles.activeDot} />}
        </TouchableOpacity>
      )}
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    flexDirection: "row",
    alignItems: "center",
    marginBottom: 18,
  },

  searchContainer: {
    flex: 1,
    height: 54,
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.inputBg,
    borderRadius: SALARY_THEME.radius.lg,
    paddingHorizontal: 16,
    borderWidth: 1,
    borderColor: colors.borderStrong,
    ...SALARY_THEME.shadow,
  },

  input: {
    flex: 1,
    marginLeft: 10,
    fontSize: 15,
    color: colors.text,
  },

  clearButton: {
    marginLeft: 8,
    padding: 2,
  },

  filterButton: {
    width: 54,
    height: 54,
    marginLeft: 12,
    borderRadius: SALARY_THEME.radius.lg,
    backgroundColor: colors.card,
    borderWidth: 1,
    borderColor: colors.border,
    justifyContent: "center",
    alignItems: "center",
    position: "relative",
    ...SALARY_THEME.shadow,
  },

  filterButtonActive: {
    backgroundColor: colors.primary,
    borderColor: colors.primary,
  },

  activeDot: {
    position: "absolute",
    top: 10,
    right: 10,
    width: 8,
    height: 8,
    borderRadius: 4,
    backgroundColor: colors.success,
    borderWidth: 1.5,
    borderColor: colors.onPrimary,
  },
});