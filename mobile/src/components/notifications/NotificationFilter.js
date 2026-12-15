import React, { useMemo } from "react";
import {
  ScrollView,
  TouchableOpacity,
  Text,
  StyleSheet,
} from "react-native";

import { useTheme } from "../../store/ThemeContext";

export default function NotificationFilter({
  filters = [],
  selectedFilter,
  onSelectFilter,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <ScrollView
      horizontal
      showsHorizontalScrollIndicator={false}
      contentContainerStyle={styles.container}
    >
      {filters.map((filter) => {
        const active =
          selectedFilter === filter;

        return (
          <TouchableOpacity accessibilityRole="button"
            key={filter}
            activeOpacity={0.85}
            onPress={() =>
              onSelectFilter(filter)
            }
            style={[
              styles.chip,
              active && styles.activeChip,
            ]}
          >
            <Text
              style={[
                styles.chipText,
                active &&
                  styles.activeChipText,
              ]}
            >
              {filter}
            </Text>
          </TouchableOpacity>
        );
      })}
    </ScrollView>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    paddingBottom: 18,
    paddingRight: 18,
  },

  chip: {
    paddingHorizontal: 18,
    paddingVertical: 10,

    borderRadius: 24,

    backgroundColor: colors.card,

    marginRight: 12,

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: "#000",
    shadowOpacity: 0.03,
    shadowRadius: 6,
    shadowOffset: {
      width: 0,
      height: 3,
    },

    elevation: 1,
  },

  activeChip: {
    backgroundColor: colors.primary,
    borderColor: colors.primary,
  },

  chipText: {
    fontSize: 14,
    fontWeight: "700",
    color: colors.textSecondary,
  },

  activeChipText: {
    color: colors.onPrimary,
  },
});