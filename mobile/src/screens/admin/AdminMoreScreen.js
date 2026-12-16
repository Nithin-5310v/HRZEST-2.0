import React from "react";
import { Alert } from "react-native";

import MoreGrid from "../../components/MoreGrid";
import { showsMeTab } from "../../navigation/roleRouting";
import { visibleFooter, visibleMenu } from "../../navigation/adminMenu";
import { useAuth } from "../../store/AuthContext";
import { isOwnerAdmin } from "../../utils/access";

import { errorMessage } from "../../api/errors";
// The admin's More tab: the screens that used to sit in the side menu.
// Routes are AdminBottomNavigator's hidden tabs; each shows only for a role
// the website's page lets in (navigation/adminMenu.js).

export default function AdminMoreScreen({ navigation }) {
  const { user, signOut, switchToEmployeeView } = useAuth();
  // HR and custom-role staff are employees too, and so is an owner admin
  // who made their own employee profile: their own leave, payslips and
  // attendance, like the website's "My Profile" button.
  const switchRow = {
    label: "My employee view",
    detail: "Your own leave, payslips, attendance",
    onPress: async () => {
      try {
        await switchToEmployeeView();
      } catch (err) {
        Alert.alert("Can't Switch", errorMessage(err, "Please try again."));
      }
    },
  };
  const footer = visibleFooter(user);
  const withSwitch = !isOwnerAdmin(user) || showsMeTab(user) ? [switchRow, ...footer] : footer;
  return <MoreGrid navigation={navigation} groups={visibleMenu(user)} footer={withSwitch} onSignOut={signOut} />;
}
