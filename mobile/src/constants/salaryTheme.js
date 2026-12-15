import { THEMES } from "../store/ThemeContext";

// Sizes, type and the card shadow for the salary screens. Colours come from
// the theme's tokens (store/ThemeContext.js): components read
// useTheme().colors directly; salaryTheme(colors) keeps this file's names for
// code that still uses them:
//   const theme = useMemo(() => salaryTheme(colors), [colors]);
// primary / success / warning / danger are FILLS behind white text; the
// *Text colours are for text and icons on a surface or a *Light tint.
export function salaryColors(colors) {
  return {
    background: colors.background,

    surface: colors.card,

    border: colors.border,

    divider: colors.divider,

    primary: colors.primary,

    primaryText: colors.primaryText,

    primaryLight: colors.primaryLight,

    success: colors.success,

    successText: colors.successText,

    successLight: colors.greenBg,

    warning: colors.warning,

    warningText: colors.warningText,

    warningLight: colors.yellowBg,

    danger: colors.danger,

    dangerText: colors.dangerText,

    dangerLight: colors.redBg,

    purple: colors.purple,

    purpleLight: colors.purpleBg,

    textPrimary: colors.text,

    textSecondary: colors.textSecondary,

    textMuted: colors.textSecondary,

    textLight: colors.textLight,

    white: colors.onPrimary,

    black: colors.black,

    chipBackground: colors.surfaceAlt,

    iconBackground: colors.surfaceAlt,
  };
}

const LAYOUT = {
  typography: {
    screenTitle: {
      fontSize: 28,
      fontWeight: "800",
    },

    sectionTitle: {
      fontSize: 20,
      fontWeight: "700",
    },

    cardTitle: {
      fontSize: 16,
      fontWeight: "700",
    },

    largeValue: {
      fontSize: 30,
      fontWeight: "800",
    },

    mediumValue: {
      fontSize: 22,
      fontWeight: "700",
    },

    body: {
      fontSize: 15,
      fontWeight: "500",
    },

    caption: {
      fontSize: 13,
      fontWeight: "500",
    },

    small: {
      fontSize: 12,
      fontWeight: "500",
    },
  },

  spacing: {
    xs: 4,

    sm: 8,

    md: 12,

    lg: 16,

    xl: 20,

    xxl: 24,

    xxxl: 30,
  },

  radius: {
    sm: 10,

    md: 14,

    lg: 18,

    xl: 22,

    round: 999,
  },

  shadow: {
    shadowColor: "#101828",

    shadowOffset: {
      width: 0,
      height: 4,
    },

    shadowOpacity: 0.05,

    shadowRadius: 10,

    elevation: 3,
  },

  avatar: {
    size: 54,

    radius: 27,
  },

  icon: {
    small: 18,

    medium: 22,

    large: 28,
  },

  button: {
    height: 48,

    radius: 14,
  },

  input: {
    height: 50,

    radius: 14,
  },

  card: {
    radius: 18,

    padding: 18,
  },
};

export function salaryTheme(colors) {
  return {
    ...LAYOUT,

    colors: salaryColors(colors),

    shadow: { ...LAYOUT.shadow, shadowColor: colors.shadow },
  };
}

// The light theme's values, for code that still imports the object (its
// colours do not follow dark mode: call salaryTheme(colors) instead).
const SALARY_THEME = salaryTheme(THEMES.light);

export default SALARY_THEME;