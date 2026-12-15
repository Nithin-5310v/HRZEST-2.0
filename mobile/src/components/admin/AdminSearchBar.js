import React, { useMemo } from "react";
import {
  View,
  TextInput,
  TouchableOpacity,
  StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import THEME from "../../constants/theme";
import { useTheme } from "../../store/ThemeContext";

export default function AdminSearchBar({
  value,
  onChangeText,
  placeholder = "Search...",
  onFilterPress,
  hasActiveFilter = false,
  onClear,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      {/* Search Box */}
      <View style={styles.searchBox}>
        <Ionicons
          name="search"
          size={20}
          color={colors.textLight}
        />
        <TextInput
          value={value}
          onChangeText={onChangeText}
          placeholder={placeholder}
          placeholderTextColor={colors.placeholder}
          style={styles.input}
        />
        {value ? (
          <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close" onPress={onClear || (() => onChangeText && onChangeText(""))}>
            <Ionicons name="close-circle" size={18} color={colors.textLight} />
          </TouchableOpacity>
        ) : null}
      </View>

      {/* Filter Button */}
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
    marginBottom: THEME.spacing.sectionGap,
  },
  searchBox: {
    flex: 1,
    height: 54,
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.inputBg,
    borderRadius: THEME.radius.input,
    borderWidth: 1,
    borderColor: colors.borderStrong,
    paddingHorizontal: 16,
    ...THEME.shadows.sm,
  },
  input: {
    flex: 1,
    marginLeft: 12,
    color: colors.text,
    ...THEME.typography.body,
  },
  filterButton: {
    width: 54,
    height: 54,
    marginLeft: 12,
    borderRadius: THEME.radius.input,
    backgroundColor: colors.card,
    borderWidth: 1,
    borderColor: colors.border,
    justifyContent: "center",
    alignItems: "center",
    position: "relative",
    ...THEME.shadows.sm,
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