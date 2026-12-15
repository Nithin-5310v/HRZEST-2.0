import React from "react";
import { createDrawerNavigator } from "@react-navigation/drawer";
import ManagerBottomNavigator from "./ManagerBottomNavigator";
import ManagerDrawerContent from "../screens/manager/ManagerDrawerContent";
import { useTheme } from "../store/ThemeContext";

const Drawer = createDrawerNavigator();

export default function ManagerDrawerNavigator() {
  const { colors } = useTheme();
  return (
    <Drawer.Navigator
      initialRouteName="ManagerTabs"
      drawerContent={(props) => <ManagerDrawerContent {...props} />}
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
      <Drawer.Screen name="ManagerTabs" component={ManagerBottomNavigator} />
    </Drawer.Navigator>
  );
}
