import React, { createContext, useContext, useMemo } from "react";
import { View, StyleSheet } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { NavigationContext, NavigationRouteContext } from "@react-navigation/native";

import { useTheme } from "../store/ThemeContext";

// The bottom bar shared by the admin, employee and manager tab navigators:
// the surface colour with a hairline on top (like the top bar,
// components/AppTopBar.js), a soft blue pill behind the active icon, blue
// active labels -- all theme tokens, so it follows light and dark mode.

/** Screen options for a Tab.Navigator; spread them in, then add tabBarIcon.
 *  Pass `colors` from useTheme(). Without it the bar's background, hairline
 *  and active tint come from the navigation theme App.js sets (the same
 *  surface / border / primaryText tokens). */
export function materialTabOptions(bottomInset, colors) {
  return {
    headerShown: false,
    tabBarHideOnKeyboard: true,
    tabBarStyle: {
      position: "absolute",
      left: 0,
      right: 0,
      bottom: 0,
      height: 68 + bottomInset,
      ...(colors ? { backgroundColor: colors.surface, borderTopColor: colors.border } : null),
      borderTopWidth: 1,
      elevation: 0,
      shadowOpacity: 0,
      paddingTop: 8,
      paddingBottom: bottomInset,
    },
    tabBarItemStyle: { justifyContent: "center", alignItems: "center", height: 60 },
    ...(colors ? { tabBarActiveTintColor: colors.primaryText, tabBarInactiveTintColor: colors.textLight } : null),
    tabBarLabelStyle: { fontSize: 12, fontWeight: "600", marginTop: 4 },
  };
}

/** A tab icon in its pill: filled and on the pill when focused, outlined
 *  otherwise. `name` is the Ionicons base name ("home", not "home-outline"). */
export function MaterialTabIcon({ name, focused, color }) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={[styles.pill, focused && styles.pillOn]}>
      <Ionicons name={focused ? name : `${name}-outline`} size={22} color={color} />
    </View>
  );
}

// Each tab navigator names its bottom-bar tabs here; every other screen in
// it is an inner page, which gets the top bar's back arrow. Route names
// alone can't tell -- "Resignations" is a manager tab but an admin page.
export const TabRoots = createContext(null);

/** The top bar's back handler for the current screen: undefined on a
 *  bottom-bar tab (or outside a tab navigator), otherwise goes back to the
 *  screen it was opened from. */
export function useInnerPageBack() {
  const roots = useContext(TabRoots);
  // The contexts, not useNavigation/useRoute: those throw outside a screen.
  const navigation = useContext(NavigationContext);
  const route = useContext(NavigationRouteContext);
  if (!roots || !navigation || !route || roots.has(route.name)) return undefined;
  return () => {
    if (navigation.canGoBack()) navigation.goBack();
    else navigation.navigate([...roots][0]);
  };
}

/** The raised centre action (the employee bar's Scan button). */
export function MaterialCenterAction({ icon }) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.center}>
      <Ionicons name={icon} size={28} color={colors.onPrimary} />
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  pill: { width: 60, height: 32, borderRadius: 16, alignItems: "center", justifyContent: "center" },
  pillOn: { backgroundColor: colors.primaryLight },
  center: {
    width: 58,
    height: 58,
    borderRadius: 18,
    borderWidth: 3,
    borderColor: colors.surface,
    backgroundColor: colors.primary,
    alignItems: "center",
    justifyContent: "center",
    top: -12,
    elevation: 6,
    shadowColor: colors.primary,
    shadowOpacity: 0.35,
    shadowRadius: 10,
    shadowOffset: { width: 0, height: 4 },
  },
});
