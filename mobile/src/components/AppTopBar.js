import React from "react";
import { View, Text, Image, TouchableOpacity, StyleSheet, StatusBar, Platform } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { LinearGradient } from "expo-linear-gradient";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import { useAuth } from "../store/AuthContext";
import * as ThemeModule from "../store/ThemeContext";

// The one top bar every screen wears: room for the phone's status bar, a
// back arrow on inner pages, the HRzest logo, the page title, optional round
// actions, and -- once signed in -- the company's logo on the right.
//
// Signed in it is the website's blue brand banner (templates/admin_base.html
// .app-topbar--brand, static/employee_sidebar.css .emp-topbar): a blue
// gradient in light mode, a navy one in dark mode, white text either way.
// Signed out (showCompany={false}) it stays the plain white bar of the
// website's public pages, which have no dark mode.
export const BAR = {
  bg: "#FFFFFF",
  line: "#E6E9EF",
  text: "#101828",
  muted: "#475467",
  tile: "#EEF4FF",
  navy: "#1D4ED8",
  badge: "#D93025",
};

const BRAND = {
  light: { colors: ["#0B3A9E", "#1D4ED8", "#2563EB", "#4338CA"], locations: [0, 0.42, 0.68, 1] },
  dark: { colors: ["#0B1F4D", "#142A66", "#1E1B4B"], locations: [0, 0.55, 1] },
  text: "#FFFFFF",
  muted: "rgba(255, 255, 255, 0.82)",
  tile: "rgba(255, 255, 255, 0.16)",
  tileLine: "rgba(255, 255, 255, 0.28)",
  badge: "#D92D20",
};

// The theme when there is one; light otherwise (screens rendered on their
// own in tests, or before the provider mounts).
function useIsDark() {
  const hook = ThemeModule.useTheme;
  if (typeof hook !== "function") return false;
  try {
    return hook()?.isDark === true;
  } catch {
    return false;
  }
}

/** Height the phone's status bar takes: Android draws the app under it
 *  (edge to edge), so the bar starts below it. */
export function useStatusBarHeight() {
  const insets = useSafeAreaInsets();
  if (insets.top) return insets.top;
  return Platform.OS === "android" ? StatusBar.currentHeight || 24 : 0;
}

/** The company's logo, or its initials on navy when it has none. */
export function CompanyLogo({ size = 36, onPress }) {
  const { user } = useAuth();
  // Employee sign-ins don't carry the company's name; its address does.
  const name = user?.company || user?.companySlug || "HRzest";
  const initials = name
    .split(/[\s_-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join("") || "H";
  const ring = { width: size, height: size, borderRadius: size / 2 };
  const logo = user?.logo ? (
    <Image source={{ uri: user.logo }} style={[styles.companyImage, ring]} resizeMode="cover" />
  ) : (
    <View style={[styles.companyFallback, ring]}>
      <Text style={[styles.companyInitials, { fontSize: Math.round(size * 0.36) }]}>{initials}</Text>
    </View>
  );
  if (!onPress) return <View accessibilityLabel={`${name || "Company"} logo`}>{logo}</View>;
  return (
    <TouchableOpacity onPress={onPress} activeOpacity={0.8} accessibilityRole="button" accessibilityLabel={`${name || "Company"} logo`}>
      {logo}
    </TouchableOpacity>
  );
}

/**
 * title / subtitle: the page's name and a short line under it.
 * onBack: shows the back arrow (inner pages).
 * actions: [{ icon, label, onPress, badge }] round buttons before the logo.
 * right: replaces the company logo (e.g. a "Help" link before sign-in).
 * showCompany: false on the signed-out screens.
 */
export default function AppTopBar({
  title,
  subtitle,
  onBack,
  actions = [],
  right,
  showCompany = true,
  onCompanyPress,
  titleNode,
}) {
  const top = useStatusBarHeight();
  const isDark = useIsDark();
  const brand = showCompany !== false;
  const ink = brand ? BRAND.text : BAR.text;
  const row = (
    <View style={styles.row}>
      {onBack ? (
        <TouchableOpacity onPress={onBack} style={styles.back} accessibilityRole="button" accessibilityLabel="Back">
          <Ionicons name="arrow-back" size={24} color={ink} />
        </TouchableOpacity>
      ) : null}
      <View style={brand ? styles.markTile : null}>
        <Image source={require("../../assets/favicon.png")} style={brand ? styles.markInTile : styles.mark} accessibilityLabel="HRzest" />
      </View>
      <View style={styles.titles}>
        {titleNode || (
          <Text style={[styles.title, { color: ink }]} numberOfLines={1} accessibilityRole="header">
            {title}
          </Text>
        )}
        {subtitle ? (
          <Text style={[styles.subtitle, { color: brand ? BRAND.muted : BAR.muted }]} numberOfLines={1}>
            {subtitle}
          </Text>
        ) : null}
      </View>
      {actions.map((a) => (
        <TouchableOpacity
          key={a.label}
          onPress={a.onPress}
          style={[styles.action, brand ? styles.actionOnBrand : null]}
          accessibilityRole="button"
          accessibilityLabel={a.label}
        >
          <Ionicons name={a.icon} size={20} color={brand ? BRAND.text : BAR.navy} />
          {a.badge ? (
            <View style={[styles.badge, brand ? styles.badgeOnBrand : null]}>
              <Text style={styles.badgeText}>{a.badge > 9 ? "9+" : a.badge}</Text>
            </View>
          ) : null}
        </TouchableOpacity>
      ))}
      {right !== undefined ? right : brand ? <CompanyLogo onPress={onCompanyPress} /> : null}
    </View>
  );
  if (!brand) {
    return (
      <View style={[styles.bar, { paddingTop: top }]}>
        <StatusBar translucent backgroundColor="transparent" barStyle="dark-content" />
        {row}
      </View>
    );
  }
  const g = isDark ? BRAND.dark : BRAND.light;
  return (
    <LinearGradient
      colors={g.colors}
      locations={g.locations}
      start={{ x: 0, y: 0 }}
      end={{ x: 1, y: 1 }}
      style={[styles.brandBar, { paddingTop: top }]}
    >
      <StatusBar translucent backgroundColor="transparent" barStyle="light-content" />
      {row}
    </LinearGradient>
  );
}

const styles = StyleSheet.create({
  bar: { backgroundColor: BAR.bg, borderBottomWidth: 1, borderBottomColor: BAR.line },
  brandBar: {
    shadowColor: "#1D4ED8", shadowOpacity: 0.35, shadowRadius: 14, shadowOffset: { width: 0, height: 6 },
    elevation: 6,
  },
  row: { height: 60, flexDirection: "row", alignItems: "center", paddingHorizontal: 16, gap: 10 },
  back: { width: 40, height: 40, marginLeft: -6, borderRadius: 20, alignItems: "center", justifyContent: "center" },
  mark: { width: 32, height: 32, resizeMode: "contain" },
  // The website's white logo tile on the blue banner (.app-brand-logo).
  markTile: {
    width: 36, height: 36, borderRadius: 10, backgroundColor: "#FFFFFF",
    alignItems: "center", justifyContent: "center", overflow: "hidden",
  },
  markInTile: { width: 28, height: 28, resizeMode: "contain" },
  titles: { flex: 1, minWidth: 0 },
  title: { fontSize: 18, fontWeight: "700", color: BAR.text },
  subtitle: { fontSize: 12, color: BAR.muted, marginTop: 1 },
  action: {
    width: 40, height: 40, borderRadius: 20, backgroundColor: BAR.tile,
    alignItems: "center", justifyContent: "center",
  },
  actionOnBrand: { backgroundColor: BRAND.tile, borderWidth: 1, borderColor: BRAND.tileLine },
  badge: {
    position: "absolute", top: 2, right: 2, minWidth: 16, height: 16, borderRadius: 8, paddingHorizontal: 3,
    backgroundColor: BAR.badge, alignItems: "center", justifyContent: "center",
  },
  badgeOnBrand: { backgroundColor: BRAND.badge, borderWidth: 1.5, borderColor: "#FFFFFF", top: 0, right: 0 },
  badgeText: { color: "#FFFFFF", fontSize: 10, fontWeight: "700" },
  companyImage: { backgroundColor: "#FFFFFF", borderWidth: 1, borderColor: BAR.line },
  companyFallback: { backgroundColor: BAR.navy, alignItems: "center", justifyContent: "center", borderWidth: 2, borderColor: "#FFFFFF" },
  companyInitials: { color: "#FFFFFF", fontWeight: "900", letterSpacing: 0.3 },
});
