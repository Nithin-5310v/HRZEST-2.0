import React from "react";
import { createDrawerNavigator } from "@react-navigation/drawer";
import AdminBottomNavigator from "./AdminBottomNavigator";
import AdminDrawerContent from "../screens/admin/AdminDrawerContent";
import useOfflineSync from "../utils/useOfflineSync";
import { useTheme } from "../store/ThemeContext";

const Drawer = createDrawerNavigator();

export default function AdminDrawerNavigator() {
  // The admin's own check-ins (Me tab) saved offline; nothing to send for
  // an admin without an employee profile.
  useOfflineSync();
  const { colors } = useTheme();
  return (
    <Drawer.Navigator
      initialRouteName="AdminTabs"
      drawerContent={(props) => <AdminDrawerContent {...props} />}
      screenOptions={{
        headerShown: false,
        drawerType: "slide",
        drawerPosition: "left",
        swipeEnabled: true,
        overlayColor: colors.overlay,
        drawerStyle: {
          width: 320,
          backgroundColor: colors.surface,
          borderTopRightRadius: 24,
          borderBottomRightRadius: 24,
        },
        sceneContainerStyle: {
          backgroundColor: colors.background,
        },
      }}
    >
      <Drawer.Screen name="AdminTabs" component={AdminBottomNavigator} />
    </Drawer.Navigator>
  );
}
