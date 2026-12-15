import React from "react";
import { createDrawerNavigator } from "@react-navigation/drawer";
import EmployeeNavigator from "./EmployeeNavigator";
import useOfflineSync from "../utils/useOfflineSync";
import EmployeeDrawerContent from "../screens/employee/EmployeeDrawerContent";
import { useTheme } from "../store/ThemeContext";

const Drawer = createDrawerNavigator();

export default function EmployeeDrawerNavigator() {
  // Punches saved offline go out from anywhere in the app, not just the Dashboard.
  useOfflineSync();
  const { colors } = useTheme();
  return (
    <Drawer.Navigator
      initialRouteName="EmployeeTabs"
      drawerContent={(props) => <EmployeeDrawerContent {...props} />}
      screenOptions={{
        headerShown: false,
        drawerType: "slide",
        drawerPosition: "left",
        swipeEnabled: true,
        overlayColor: colors.overlay,
        drawerStyle: {
          width: 310,
          backgroundColor: colors.surface,
          borderTopRightRadius: 24,
          borderBottomRightRadius: 24,
        },
        sceneContainerStyle: {
          backgroundColor: colors.background,
        },
      }}
    >
      <Drawer.Screen name="EmployeeTabs" component={EmployeeNavigator} />
    </Drawer.Navigator>
  );
}