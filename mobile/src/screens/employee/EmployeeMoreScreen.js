import React from "react";

import MoreGrid from "../../components/MoreGrid";
import { useAuth } from "../../store/AuthContext";

// The employee's More tab: the screens that used to sit in the side menu.
// Routes are EmployeeNavigator's hidden tabs.
const GROUPS = [
  {
    title: "Time",
    items: [
      { label: "Attendance log", icon: "time", route: "Attendance" },
      { label: "Overtime", icon: "timer", route: "CompOff" },
      { label: "Holidays", icon: "sunny", route: "Holidays" },
      { label: "Help desk", icon: "help-buoy", route: "Tickets" },
    ],
  },
  {
    title: "Money",
    items: [
      { label: "Payslips", icon: "wallet", route: "Payslips" },
      { label: "Earnings", icon: "bar-chart", route: "Earnings" },
      { label: "Bank details", icon: "business", route: "BankDetails" },
      { label: "Documents", icon: "document-text", route: "Documents" },
    ],
  },
  {
    title: "Me",
    items: [
      { label: "Profile", icon: "person", route: "Profile" },
      { label: "ID card", icon: "id-card", route: "IdCard" },
      { label: "Performance", icon: "star", route: "Performance" },
      { label: "Onboarding", icon: "flag", route: "Onboarding" },
    ],
  },
  {
    title: "Company",
    items: [
      { label: "Policies", icon: "book", route: "Policies" },
      { label: "Resignation", icon: "exit", route: "Resignation" },
    ],
  },
];

const FOOTER = [{ label: "Settings", detail: "Notifications, security", route: "Settings" }];

export default function EmployeeMoreScreen({ navigation }) {
  const { user, signOut, switchBackToHr } = useAuth();
  // signOut() ends the app sign-in itself, with this device's push token
  // (a call here first would end it without, leaving the device registered).
  const handleSignOut = () => signOut();
  // An HR or owner-admin account viewing its own employee side
  // (AdminMoreScreen's switch). Older saved switches have no returnPanel: HR.
  const toAdmin = user?.returnPanel === "admin";
  const footer = user?.hrReturn
    ? [{
      label: toAdmin ? "Back to admin panel" : "Back to HR panel",
      detail: toAdmin ? "Return to the admin screens" : "Return to the HR screens",
      onPress: switchBackToHr,
    }, ...FOOTER]
    : FOOTER;
  return <MoreGrid navigation={navigation} groups={GROUPS} footer={footer} onSignOut={handleSignOut} />;
}
