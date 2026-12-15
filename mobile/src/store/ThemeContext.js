import React, { createContext, useContext, useState, useEffect, useMemo } from "react";
import { getDarkModeEnabled, setDarkModeEnabled } from "../utils/preferences";

const ThemeContext = createContext(null);

// The website's two looks, as tokens (static/admin-theme.css: the light
// "--ui-*" variables; templates/admin_base.html + admin-theme.css: the dark
// mode's GitHub-style neutrals). Every pairing below is checked for contrast
// by src/store/__tests__/themeContrast.test.js: text 4.5:1 or more on the
// surfaces it sits on, icons and borders that carry meaning 3:1 or more.
//
// How to use them:
//   background / surface / card / surfaceAlt  page, cards, inputs and rows
//   text / textSecondary / textLight          main, secondary, faint text
//   primary, success, danger, warning         FILLS behind an onPrimary
//                                             (white) label: buttons, badges
//   primaryText, successText, dangerText,     the same colours as TEXT or an
//   warningText, infoText                     icon on a surface or a tint
//   primaryLight, blueBg, greenBg, redBg,     soft tints behind *Text
//   yellowBg, purpleBg
//
// One colour can't be both in dark mode: a blue that white text reads on is
// too dim as text on a dark card, and a blue that reads as text is too pale
// behind white text. In light mode the pairs are the same or close.
const LIGHT_COLORS = {
  mode: "light",
  primary: "#2563EB",
  primaryDark: "#1D4ED8",
  primaryLight: "#EEF4FF",
  primaryText: "#2563EB",
  onPrimary: "#FFFFFF",

  background: "#F4F6F9",
  surface: "#FFFFFF",
  card: "#FFFFFF",
  surfaceAlt: "#F9FAFB",
  inputBg: "#FFFFFF",

  text: "#101828",
  textPrimary: "#101828",
  textSecondary: "#475467",
  textLight: "#667085",
  textMuted: "#667085",
  placeholder: "#667085",

  border: "#E6E9EF",
  borderStrong: "#D0D5DD",
  divider: "#EEF0F3",

  success: "#15803D",
  successText: "#067647",
  danger: "#D92D20",
  dangerText: "#B42318",
  warning: "#B54708",
  warningText: "#B54708",
  info: "#0E7490",
  infoText: "#0E7490",
  purple: "#7C3AED",
  secondary: "#475467",

  // Dashboard accents (icons and small fills)
  employee: "#2563EB",
  attendance: "#15803D",
  absent: "#D92D20",
  payroll: "#7C3AED",
  analytics: "#C2410C",

  // Soft tints
  blueBg: "#EFF6FF",
  greenBg: "#ECFDF5",
  redBg: "#FEF2F2",
  yellowBg: "#FFFBEB",
  purpleBg: "#F5F3FF",
  successLight: "#ECFDF5",
  warningLight: "#FFFBEB",
  dangerLight: "#FEF2F2",

  white: "#FFFFFF",
  black: "#000000",
  overlay: "rgba(16, 24, 40, 0.45)",
  shadow: "#101828",

  // Most screens wrap their body in <LinearGradient colors={screenGradient}>;
  // the website's canvas is one flat colour, so both stops match.
  screenGradient: ["#F4F6F9", "#F4F6F9"],
  // The website's blue brand banner (top bar, hero cards), white text on it.
  brandGradient: ["#0B3A9E", "#1D4ED8", "#2563EB", "#4338CA"],
  onBrand: "#FFFFFF",
  onBrandMuted: "rgba(255, 255, 255, 0.82)",
};

const DARK_COLORS = {
  mode: "dark",
  primary: "#1F6FEB",
  primaryDark: "#1158C7",
  primaryLight: "#14284D",
  primaryText: "#58A6FF",
  onPrimary: "#FFFFFF",

  background: "#0D1117",
  surface: "#161B22",
  card: "#161B22",
  surfaceAlt: "#1C2128",
  inputBg: "#0D1117",

  text: "#E6EDF3",
  textPrimary: "#E6EDF3",
  textSecondary: "#B1BAC4",
  textLight: "#8B949E",
  textMuted: "#8B949E",
  placeholder: "#8B949E",

  border: "#30363D",
  borderStrong: "#3D444D",
  divider: "#21262D",

  success: "#238636",
  successText: "#3FB950",
  danger: "#DA3633",
  dangerText: "#F85149",
  warning: "#9E6A03",
  warningText: "#D29922",
  info: "#1B7C83",
  infoText: "#39C5CF",
  purple: "#A371F7",
  secondary: "#B1BAC4",

  employee: "#58A6FF",
  attendance: "#3FB950",
  absent: "#F85149",
  payroll: "#A371F7",
  analytics: "#F0883E",

  blueBg: "#14284D",
  greenBg: "#12261A",
  redBg: "#3B1212",
  yellowBg: "#3B2F0B",
  purpleBg: "#231B3D",
  successLight: "#12261A",
  warningLight: "#3B2F0B",
  dangerLight: "#3B1212",

  white: "#FFFFFF",
  black: "#000000",
  overlay: "rgba(1, 4, 9, 0.7)",
  shadow: "#000000",

  screenGradient: ["#0D1117", "#0D1117"],
  brandGradient: ["#0B1F4D", "#142A66", "#1E1B4B"],
  onBrand: "#FFFFFF",
  onBrandMuted: "rgba(255, 255, 255, 0.82)",
};

export const THEMES = { light: LIGHT_COLORS, dark: DARK_COLORS };

/** React Navigation's theme for these colours, so stack cards, tab bars and
 *  drawers behind the screens switch with them (no white flash in dark). */
export function navigationTheme(colors, base) {
  return {
    ...base,
    dark: colors.mode === "dark",
    colors: {
      ...base.colors,
      primary: colors.primaryText,
      background: colors.background,
      card: colors.surface,
      text: colors.text,
      border: colors.border,
      notification: colors.danger,
    },
  };
}

export function ThemeProvider({ children }) {
  const [isDark, setIsDark] = useState(false);
  const [loaded, setLoaded] = useState(false);

  useEffect(() => {
    (async () => {
      setIsDark(await getDarkModeEnabled());
      setLoaded(true);
    })();
  }, []);

  const toggleTheme = async (value) => {
    setIsDark(value);
    await setDarkModeEnabled(value);
  };

  const value = useMemo(
    () => ({ colors: isDark ? DARK_COLORS : LIGHT_COLORS, isDark, toggleTheme }),
    [isDark],
  );

  // Gate rendering until the persisted preference loads -- otherwise every
  // screen flashes light-mode colors for one frame on a cold start in dark
  // mode.
  if (!loaded) return null;

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

// Outside a provider (a component rendered on its own in a test, or before
// the provider mounts) a screen gets the light theme rather than a crash.
const FALLBACK = { colors: LIGHT_COLORS, isDark: false, toggleTheme: async () => {} };

/** { colors, isDark, toggleTheme }. In a component:
 *    const { colors } = useTheme();
 *    const styles = useMemo(() => makeStyles(colors), [colors]);
 *  with `const makeStyles = (colors) => StyleSheet.create({...})`. */
export function useTheme() {
  return useContext(ThemeContext) || FALLBACK;
}
