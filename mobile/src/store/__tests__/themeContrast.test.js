// The app's light and dark colours (store/ThemeContext.js) stay readable:
// WCAG 2 contrast, 4.5:1 for text and 3:1 for icons and fills that carry
// meaning, on every surface each token is meant for.
import { THEMES, navigationTheme } from "../ThemeContext";

function channel(c) {
  const v = c / 255;
  return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
}

function luminance(hex) {
  const h = hex.replace("#", "");
  const n = h.length === 3 ? h.split("").map((x) => x + x).join("") : h;
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(n.slice(i, i + 2), 16));
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}

function contrast(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const TEXT = 4.5;
const ICON = 3;

describe.each(["light", "dark"])("%s theme", (mode) => {
  const c = THEMES[mode];
  const surfaces = ["background", "surface", "card", "surfaceAlt", "inputBg"];

  it.each(["text", "textPrimary", "textSecondary", "textLight", "textMuted", "placeholder"])(
    "%s reads on every surface",
    (token) => {
      for (const s of surfaces) {
        expect(contrast(c[token], c[s])).toBeGreaterThanOrEqual(TEXT);
      }
    },
  );

  it.each([
    ["primaryText", "primaryLight"],
    ["primaryText", "blueBg"],
    ["successText", "greenBg"],
    ["successText", "successLight"],
    ["dangerText", "redBg"],
    ["dangerText", "dangerLight"],
    ["warningText", "yellowBg"],
    ["warningText", "warningLight"],
    ["infoText", "surface"],
  ])("%s reads on surfaces and on %s", (token, tint) => {
    for (const s of [...surfaces, tint]) {
      expect(contrast(c[token], c[s])).toBeGreaterThanOrEqual(TEXT);
    }
  });

  it.each(["primaryLight", "blueBg", "greenBg", "redBg", "yellowBg", "purpleBg"])(
    "main and secondary text read on the %s tint",
    (tint) => {
      expect(contrast(c.text, c[tint])).toBeGreaterThanOrEqual(TEXT);
      expect(contrast(c.textSecondary, c[tint])).toBeGreaterThanOrEqual(TEXT);
    },
  );

  it.each(["primary", "primaryDark", "success", "danger", "warning", "info"])(
    "white labels read on a %s fill",
    (fill) => {
      expect(contrast(c.onPrimary, c[fill])).toBeGreaterThanOrEqual(TEXT);
    },
  );

  it.each(["employee", "attendance", "absent", "payroll", "analytics", "purple"])(
    "the %s accent shows as an icon on cards",
    (accent) => {
      for (const s of ["surface", "background"]) {
        expect(contrast(c[accent], c[s])).toBeGreaterThanOrEqual(ICON);
      }
    },
  );

  it("white text reads on every stop of the brand gradient", () => {
    for (const stop of c.brandGradient) {
      expect(contrast(c.onBrand, stop)).toBeGreaterThanOrEqual(TEXT);
    }
  });

  it("has every key the screens use, in both themes", () => {
    expect(Object.keys(THEMES.light).sort()).toEqual(Object.keys(THEMES.dark).sort());
  });

  it("gives the navigator the same colours", () => {
    const base = { dark: false, colors: { primary: "", background: "", card: "", text: "", border: "", notification: "" }, fonts: {} };
    const nav = navigationTheme(c, base);
    expect(nav.dark).toBe(mode === "dark");
    expect(nav.colors.background).toBe(c.background);
    expect(nav.colors.card).toBe(c.surface);
    expect(nav.colors.text).toBe(c.text);
    expect(nav.fonts).toBe(base.fonts);
  });
});
