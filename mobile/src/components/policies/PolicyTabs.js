import React, { useMemo } from "react";
import {
  ScrollView,
  TouchableOpacity,
  Text,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

const TAB_ICONS = {
  Terms: "document-text-outline",
  Rules: "list-outline",
  Limitations: "warning-outline",
  Instructions: "reader-outline",
  POSH: "shield-checkmark-outline",
  Resignation: "exit-outline",
};

export default function PolicyTabs({
  tabs = [],
  selectedTab,
  onSelectTab,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <ScrollView
      horizontal
      showsHorizontalScrollIndicator={false}
      contentContainerStyle={styles.container}
    >
      {tabs.map((tab) => {
        const active = selectedTab === tab;

        return (
          <TouchableOpacity accessibilityRole="button"
            key={tab}
            activeOpacity={0.85}
            style={[
              styles.tab,
              active && styles.activeTab,
            ]}
            onPress={() => onSelectTab(tab)}
          >
            <Ionicons
              name={TAB_ICONS[tab] || "document-outline"}
              size={18}
              color={active ? colors.onPrimary : colors.primaryText}
            />

            <Text
              style={[
                styles.text,
                active && styles.activeText,
              ]}
            >
              {tab}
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
    paddingRight: 20,
  },

  tab: {
    flexDirection: "row",

    alignItems: "center",

    backgroundColor: colors.card,

    borderWidth: 1,

    borderColor: colors.border,

    paddingHorizontal: 18,

    paddingVertical: 12,

    borderRadius: 30,

    marginRight: 12,

    shadowColor: colors.shadow,

    shadowOpacity: 0.04,

    shadowRadius: 8,

    shadowOffset: {
      width: 0,
      height: 3,
    },

    elevation: 2,
  },

  activeTab: {
    backgroundColor: colors.primary,

    borderColor: colors.primary,
  },

  text: {
    marginLeft: 8,

    fontSize: 14,

    fontWeight: "700",

    color: colors.primaryText,
  },

  activeText: {
    color: colors.onPrimary,
  },
});