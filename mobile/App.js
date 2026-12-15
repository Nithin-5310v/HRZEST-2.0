import React, { useMemo } from "react";
import { View, Image, Text, ActivityIndicator } from "react-native";
import { NavigationContainer, DefaultTheme, DarkTheme } from "@react-navigation/native";
import { createStackNavigator } from "@react-navigation/stack";
import { StatusBar } from "expo-status-bar";
import { GestureHandlerRootView } from "react-native-gesture-handler";
import { SafeAreaProvider } from "react-native-safe-area-context";

import { AuthProvider, useAuth } from "./src/store/AuthContext";
import { ThemeProvider, useTheme, navigationTheme, THEMES } from "./src/store/ThemeContext";
import LaunchCountdownScreen from "./src/screens/LaunchCountdownScreen";
import LoginScreen from "./src/screens/LoginScreen";
import CompanySignupScreen from "./src/screens/CompanySignupScreen";
import AppLockScreen from "./src/screens/AppLockScreen";
import AdminDrawerNavigator from "./src/navigation/AdminDrawerNavigator";
import EmployeeDrawerNavigator from "./src/navigation/EmployeeDrawerNavigator";
import ManagerDrawerNavigator from "./src/navigation/ManagerDrawerNavigator";
import { getNavigatorKey } from "./src/navigation/roleRouting";
import { initCrashReporting } from "./src/utils/crashReporting";
import ErrorBoundary from "./src/components/common/ErrorBoundary";
import useAppUpdates from "./src/utils/useAppUpdates";

initCrashReporting();

// Only the logged-out flow needs real stack navigation (landing page ->
// Login <-> company signup, with back-navigation) -- the post-login
// AdminDrawerNavigator/EmployeeDrawerNavigator trees are untouched below.
// Signup is one screen: its code step signs the new admin in, which swaps
// this whole tree for the admin one, where the registration checklist
// carries on.
const AuthStack = createStackNavigator();

function AuthNavigator() {
  return (
    <AuthStack.Navigator initialRouteName="Landing" screenOptions={{ headerShown: false }}>
      <AuthStack.Screen name="Landing" component={LaunchCountdownScreen} />
      <AuthStack.Screen name="Login" component={LoginScreen} />
      <AuthStack.Screen name="CompanySignup" component={CompanySignupScreen} />
    </AuthStack.Navigator>
  );
}

function RootNavigator() {
  const { user, loading, locked } = useAuth();

  if (loading) {
    // Carries on from the phone's own opening screen (app.json's white
    // expo-splash-screen with the logo) while the saved session loads.
    return (
      <View style={{ flex: 1, backgroundColor: "#FFFFFF", justifyContent: "center", alignItems: "center", gap: 16 }}>
        <Image source={require("./assets/favicon.png")} style={{ width: 112, height: 112 }} accessibilityLabel="HRzest" />
        <Text style={{ fontSize: 34, fontWeight: "700", letterSpacing: -0.4, color: "#0F2557" }}>HRZest</Text>
        <Text style={{ fontSize: 15, color: "#475467" }}>HR, attendance and payroll</Text>
        <ActivityIndicator color="#2563EB" style={{ marginTop: 24 }} />
      </View>
    );
  }

  if (!user) {
    return <AuthNavigator />;
  }

  if (locked) {
    return <AppLockScreen />;
  }

  const navigatorKey = getNavigatorKey(user);

  if (navigatorKey === "manager") {
    return <ManagerDrawerNavigator />;
  }

  if (navigatorKey === "admin") {
    return <AdminDrawerNavigator />;
  }

  if (navigatorKey === "employee") {
    return <EmployeeDrawerNavigator />;
  }

  return <AuthNavigator />;
}

// The navigator's own colours (stack cards, tab bars, drawers) and the
// phone's status bar follow the light/dark setting once signed in. The
// signed-out screens and the app lock keep the website's light public look.
function ThemedNavigation({ children }) {
  const { isDark } = useTheme();
  const { user, loading, locked } = useAuth();
  const dark = isDark && !!user && !loading && !locked;
  const theme = useMemo(
    () => navigationTheme(dark ? THEMES.dark : THEMES.light, dark ? DarkTheme : DefaultTheme),
    [dark],
  );
  return (
    <NavigationContainer theme={theme}>
      <StatusBar style={dark ? "light" : "dark"} />
      {children}
    </NavigationContainer>
  );
}

// SafeAreaProvider at the root, not just the one each navigator adds: the
// launch and app-lock screens render outside any navigator, and on web the
// safe-area SafeAreaView throws without a provider above it.
export default function App() {
  // Offers "Restart now" as soon as an over-the-air update has downloaded.
  useAppUpdates();
  return (
    <SafeAreaProvider>
      <GestureHandlerRootView style={{ flex: 1 }}>
        <ThemeProvider>
          <AuthProvider>
            <ThemedNavigation>
              <ErrorBoundary>
                <RootNavigator />
              </ErrorBoundary>
            </ThemedNavigation>
          </AuthProvider>
        </ThemeProvider>
      </GestureHandlerRootView>
    </SafeAreaProvider>
  );
}
