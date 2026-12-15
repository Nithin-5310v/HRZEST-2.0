import React, { useMemo } from "react";
import { View, Text, ScrollView, TouchableOpacity, StyleSheet } from "react-native";
import { Ionicons } from "@expo/vector-icons";

import AppTopBar from "./AppTopBar";
import { useAuth } from "../store/AuthContext";
import { useTheme } from "../store/ThemeContext";

// The "More" tab (admin and employee): every screen that isn't a bottom
// tab, as a grouped grid of tiles -- the Tabs + More layout that replaces
// the long side menu. `groups` is [{ title, items: [{ label, icon, route }] }];
// each tile opens its route in the same tab navigator.
export default function MoreGrid({ navigation, title = "More", subtitle, groups, footer = [], onSignOut }) {
  const { user } = useAuth();
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);

  return (
    <View style={styles.page}>
      <AppTopBar title={title} subtitle={subtitle || user?.company || "HRzest"} />
      <ScrollView contentContainerStyle={styles.content} showsVerticalScrollIndicator={false}>
        {groups.map((group) => (
          <View key={group.title} style={styles.group}>
            <Text style={styles.groupTitle}>{group.title}</Text>
            <View style={styles.grid}>
              {group.items.map((item) => (
                <TouchableOpacity
                  key={item.route}
                  style={styles.tile}
                  activeOpacity={0.8}
                  accessibilityRole="button"
                  accessibilityLabel={item.label}
                  onPress={() => navigation.navigate(item.route)}
                >
                  <View style={styles.tileIcon}>
                    <Ionicons name={item.icon} size={20} color={colors.primaryText} />
                  </View>
                  <Text style={styles.tileLabel} numberOfLines={2}>{item.label}</Text>
                </TouchableOpacity>
              ))}
            </View>
          </View>
        ))}

        <View style={styles.list}>
          {footer.map((row) => (
            <TouchableOpacity
              key={row.route || row.label}
              style={styles.row}
              onPress={row.onPress || (() => navigation.navigate(row.route))}
              accessibilityRole="button"
            >
              <Text style={styles.rowLabel}>{row.label}</Text>
              {row.detail ? <Text style={styles.rowDetail}>{row.detail}</Text> : null}
              <Ionicons name="chevron-forward" size={18} color={colors.textLight} />
            </TouchableOpacity>
          ))}
          <TouchableOpacity style={styles.row} onPress={onSignOut} accessibilityRole="button">
            <Text style={[styles.rowLabel, styles.signOut]}>Sign out</Text>
          </TouchableOpacity>
        </View>
      </ScrollView>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  page: { flex: 1, backgroundColor: colors.background },
  content: { paddingHorizontal: 20, paddingTop: 16, paddingBottom: 120, gap: 18 },
  group: { gap: 10 },
  groupTitle: { fontSize: 12, fontWeight: "700", letterSpacing: 0.6, textTransform: "uppercase", color: colors.textSecondary },
  grid: { flexDirection: "row", flexWrap: "wrap", gap: 10 },
  tile: {
    width: "22.8%",
    minHeight: 84,
    borderRadius: 18,
    backgroundColor: colors.card,
    borderWidth: 1,
    borderColor: colors.border,
    alignItems: "center",
    paddingVertical: 12,
    paddingHorizontal: 4,
    gap: 6,
  },
  tileIcon: { width: 40, height: 40, borderRadius: 12, backgroundColor: colors.primaryLight, alignItems: "center", justifyContent: "center" },
  tileLabel: { fontSize: 11.5, fontWeight: "600", color: colors.text, textAlign: "center", lineHeight: 15 },
  list: { backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border, borderRadius: 20, overflow: "hidden" },
  row: { flexDirection: "row", alignItems: "center", minHeight: 52, paddingHorizontal: 16, gap: 8 },
  rowLabel: { flex: 1, fontSize: 15, fontWeight: "600", color: colors.text },
  rowDetail: { fontSize: 13, color: colors.textSecondary },
  signOut: { color: colors.dangerText },
});
