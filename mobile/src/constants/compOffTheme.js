import { THEMES } from "../store/ThemeContext";

// The OT & Comp-off palette, by role, from the theme's tokens
// (store/ThemeContext.js). Components read useTheme().colors directly;
// compOffTheme(colors) keeps these names for code that still uses them:
//   const palette = useMemo(() => compOffTheme(colors), [colors]);
// primary / success / warning / danger are FILLS behind white text; the
// *Text colours are for text and icons on a surface or a *Light tint.
export function compOffTheme(colors) {
  return {
    colors: {
      // Primary
      primary: colors.primary,
      primaryText: colors.primaryText,
      primaryLight: colors.primaryLight,

      // Secondary
      secondary: colors.primaryText,

      // Backgrounds
      background: colors.background,
      surface: colors.card,

      // Text
      textPrimary: colors.text,
      textSecondary: colors.textSecondary,
      textMuted: colors.textSecondary,

      // Borders & Dividers
      border: colors.border,
      divider: colors.divider,

      // Status
      success: colors.success,
      successText: colors.successText,
      successLight: colors.greenBg,
      warning: colors.warning,
      warningText: colors.warningText,
      warningLight: colors.yellowBg,
      danger: colors.danger,
      dangerText: colors.dangerText,
      dangerLight: colors.redBg,
    },
  };
}

// The light theme's palette, for code that still imports the object (it
// does not follow dark mode: call compOffTheme(colors) instead).
const COMPOFF_THEME = compOffTheme(THEMES.light);

export default COMPOFF_THEME;
