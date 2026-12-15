import React, { useMemo } from "react";
import {
  View,
  Text,
  TextInput,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function SubjectInput({
  value,
  onChangeText,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.container}>
      <Text style={styles.label}>
        Subject
      </Text>

      <View style={styles.inputContainer}>
        <Ionicons
          name="document-text-outline"
          size={20}
          color={colors.textSecondary}
        />

        <TextInput
          value={value}
          onChangeText={onChangeText}
          placeholder="Enter ticket subject"
          placeholderTextColor={colors.placeholder}
          style={styles.input}
          maxLength={100}
        />
      </View>

      <Text style={styles.helper}>
        Keep the subject short and descriptive.
      </Text>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginBottom: 22,
  },

  label: {
    fontSize: 16,
    fontWeight: "800",
    color: colors.text,
    marginBottom: 12,
  },

  inputContainer: {
    flexDirection: "row",
    alignItems: "center",

    backgroundColor: colors.inputBg,

    borderWidth: 1,
    borderColor: colors.borderStrong,

    borderRadius: 18,

    paddingHorizontal: 16,

    height: 58,

    shadowColor: "#000",
    shadowOpacity: 0.03,
    shadowRadius: 6,
    shadowOffset: {
      width: 0,
      height: 2,
    },

    elevation: 1,
  },

  input: {
    flex: 1,

    marginLeft: 12,

    fontSize: 15,

    color: colors.text,

    fontWeight: "600",
  },

  helper: {
    marginTop: 8,

    marginLeft: 2,

    fontSize: 12,

    color: colors.textLight,

    fontWeight: "500",
  },
});