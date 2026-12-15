import React, { useMemo } from 'react';
import {
  Pressable,
  Text,
  StyleSheet,
  ActivityIndicator,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';

import { useTheme } from '../../store/ThemeContext';

// Filled variants carry a white label; the others a blue one that reads on
// their light (or, in dark mode, dark) fill.
const FILLED = new Set(['primary', 'danger']);

export default function AppButton({
  title,
  onPress,
  loading = false,
  disabled = false,
  icon,
  iconPosition = 'left',
  variant = 'primary',
  fullWidth = true,
  style,
  textStyle,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const ink = FILLED.has(variant) ? colors.onPrimary : colors.primaryText;

  const buttonStyles = [
    styles.button,
    styles[variant],
    fullWidth && styles.fullWidth,
    disabled && styles.disabled,
    style,
  ];

  const textStyles = [styles.text, { color: ink }, textStyle];

  return (
    <Pressable
      accessibilityRole="button"
      onPress={onPress}
      disabled={disabled || loading}
      android_ripple={{ color: FILLED.has(variant) ? 'rgba(255, 255, 255, 0.2)' : colors.primaryLight }}
      style={({ pressed }) => [buttonStyles, pressed && styles.pressed]}
    >
      {loading ? (
        <ActivityIndicator color={ink} />
      ) : (
        <>
          {icon && iconPosition === 'left' && (
            <Ionicons name={icon} size={18} color={ink} style={styles.leftIcon} />
          )}
          <Text style={textStyles}>{title}</Text>
          {icon && iconPosition === 'right' && (
            <Ionicons name={icon} size={18} color={ink} style={styles.rightIcon} />
          )}
        </>
      )}
    </Pressable>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  button: {
    height: 54,
    borderRadius: 18,
    flexDirection: 'row',
    justifyContent: 'center',
    alignItems: 'center',
    paddingHorizontal: 24,
    borderWidth: 1,
  },
  fullWidth: { width: '100%' },
  primary: { backgroundColor: colors.primary, borderColor: colors.primary },
  secondary: { backgroundColor: colors.primaryLight, borderColor: colors.border },
  outline: { backgroundColor: colors.card, borderColor: colors.borderStrong },
  danger: { backgroundColor: colors.danger, borderColor: colors.danger },
  disabled: { opacity: 0.55 },
  pressed: { transform: [{ scale: 0.985 }], opacity: 0.95 },
  text: { fontSize: 15, fontWeight: '700' },
  leftIcon: { marginRight: 10 },
  rightIcon: { marginLeft: 10 },
});
