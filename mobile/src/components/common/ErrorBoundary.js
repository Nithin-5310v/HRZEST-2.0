import React, { useMemo } from "react";
import { View, Text, TouchableOpacity, StyleSheet } from "react-native";
import * as Updates from "expo-updates";

import { reportError } from "../../utils/crashReporting";
import { useTheme } from "../../store/ThemeContext";

// A crash while drawing a screen used to close the app (or leave it blank)
// with nothing recorded. This shows a way back instead and reports the
// error (utils/crashReporting.js; sent once a Sentry key is configured).
export default class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    reportError(error, { componentStack: info?.componentStack });
  }

  retry = () => this.setState({ error: null });

  restart = () => {
    if (Updates.isEnabled) Updates.reloadAsync().catch(() => this.retry());
    else this.retry();
  };

  render() {
    if (!this.state.error) return this.props.children;
    return <ErrorFallback onRetry={this.retry} onRestart={this.restart} />;
  }
}

// A function component so the fallback can take the theme (a class can't
// call useTheme).
function ErrorFallback({ onRetry, onRestart }) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.wrap} testID="errorBoundary">
      <Text style={styles.title}>Something went wrong</Text>
      <Text style={styles.body}>
        This screen hit a problem. Your data is safe. Try again, or restart the app.
      </Text>
      <TouchableOpacity style={styles.primary} onPress={onRetry} accessibilityRole="button">
        <Text style={styles.primaryText}>Try again</Text>
      </TouchableOpacity>
      <TouchableOpacity style={styles.secondary} onPress={onRestart} accessibilityRole="button">
        <Text style={styles.secondaryText}>Restart app</Text>
      </TouchableOpacity>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  wrap: { flex: 1, alignItems: "center", justifyContent: "center", padding: 28, backgroundColor: colors.background },
  title: { fontSize: 20, fontWeight: "800", color: colors.text, marginBottom: 8 },
  body: { fontSize: 15, color: colors.textSecondary, textAlign: "center", lineHeight: 22, marginBottom: 24 },
  primary: { backgroundColor: colors.primary, borderRadius: 12, paddingVertical: 12, paddingHorizontal: 28, marginBottom: 12 },
  primaryText: { color: colors.onPrimary, fontSize: 15, fontWeight: "700" },
  secondary: { paddingVertical: 10, paddingHorizontal: 20 },
  secondaryText: { color: colors.primaryText, fontSize: 15, fontWeight: "600" },
});
