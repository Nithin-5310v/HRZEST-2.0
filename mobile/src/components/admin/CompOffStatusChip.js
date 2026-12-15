import React from "react";

import {
  View,
  Text,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function CompOffStatusChip({
  status = "Pending",
}) {
  const { colors } = useTheme();

  const getStatus = () => {
    switch (status) {

      case "Approved":
        return {
          color: colors.successText,
          background:
            colors.greenBg,
          icon: "checkmark-circle",
        };

      case "Rejected":
        return {
          color: colors.dangerText,
          background:
            colors.redBg,
          icon: "close-circle",
        };

      case "Paid":
        return {
          color: colors.primaryText,
          background:
            colors.primaryLight,
          icon: "wallet",
        };

      case "Processing":
        return {
          color: colors.primaryText,
          background: colors.blueBg,
          icon: "sync",
        };

      case "Pending":
      default:
        return {
          color: colors.warningText,
          background:
            colors.yellowBg,
          icon: "time",
        };
    }
  };

  const config = getStatus();

  return (
    <View
      style={[
        styles.container,
        {
          backgroundColor:
            config.background,
        },
      ]}
    >
      <Ionicons
        name={config.icon}
        size={14}
        color={config.color}
      />

      <Text
        style={[
          styles.text,
          {
            color: config.color,
          },
        ]}
      >
        {status}
      </Text>

    </View>
  );
}

const styles = StyleSheet.create({

  container: {

    flexDirection: "row",

    alignItems: "center",

    alignSelf: "flex-start",

    paddingHorizontal: 12,

    paddingVertical: 7,

    borderRadius: 50,
  },

  text: {

    marginLeft: 6,

    fontSize: 12,

    fontWeight: "800",

    letterSpacing: 0.2,
  },

});