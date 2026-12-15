import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
  Image,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

// The Digital ID Card button is a fixed dark-navy pill with a light-blue
// label in both modes (the ID card's own look; 6.9:1).
const ID_BUTTON_BG = "#101828";
const ID_BUTTON_INK = "#60A5FA";

export default function ProfileImageCard({
  image = null,
  employeeName = "Staff Member",
  employeeId = "EMP-1001",
  designation = "Staff Member",
  department = "General",
  onChangePhoto = () => {},
  onEditProfile = () => {},
  onViewIdCard,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.card}>
      {/* Avatar */}

      <View style={styles.avatarWrapper}>
        {image ? (
          <Image
            source={{ uri: image }}
            style={styles.avatar}
          />
        ) : (
          <View style={styles.avatar}>
            <Ionicons
              name="person"
              size={38}
              color={colors.primaryText}
            />
          </View>
        )}

        <TouchableOpacity accessibilityRole="button" accessibilityLabel="Take photo"
          activeOpacity={0.85}
          style={styles.cameraButton}
          onPress={onChangePhoto}
        >
          <Ionicons
            name="camera"
            size={14}
            color={colors.onPrimary}
          />
        </TouchableOpacity>
      </View>

      {/* Details */}

      <Text style={styles.name}>
        {employeeName}
      </Text>

      <Text style={styles.designation}>
        {designation}
      </Text>

      <View style={styles.badge}>
        <Ionicons
          name="business-outline"
          size={13}
          color={colors.primaryText}
        />

        <Text style={styles.badgeText}>
          {department}
        </Text>
      </View>

      <Text style={styles.employeeId}>
        Employee ID • {employeeId}
      </Text>

      {/* Actions */}
      <View style={{ flexDirection: "row", gap: 10, marginTop: 16 }}>
        <TouchableOpacity accessibilityRole="button"
          activeOpacity={0.85}
          style={[styles.editButton, { flex: 1 }]}
          onPress={onEditProfile}
        >
          <Ionicons name="create-outline" size={16} color={colors.onPrimary} />
          <Text style={styles.editText}>Edit Profile</Text>
        </TouchableOpacity>

        {onViewIdCard && (
          <TouchableOpacity accessibilityRole="button"
            activeOpacity={0.85}
            style={[styles.editButton, { flex: 1, backgroundColor: ID_BUTTON_BG }]}
            onPress={onViewIdCard}
          >
            <Ionicons name="qr-code-outline" size={16} color={ID_BUTTON_INK} />
            <Text style={[styles.editText, { color: ID_BUTTON_INK }]}>Digital ID Card</Text>
          </TouchableOpacity>
        )}
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  // Card
card: {
  backgroundColor: colors.card,
  borderRadius: 20,
  paddingHorizontal: 18,
  paddingVertical: 18,
  marginBottom: 16,

  borderWidth: 1,
  borderColor: colors.border,

  shadowColor: colors.shadow,
  shadowOpacity: 0.04,
  shadowRadius: 8,
  shadowOffset: {
    width: 0,
    height: 3,
  },
  elevation: 2,
},

  avatarWrapper: {
    position: "relative",
  },

  // Avatar
avatar: {
  width: 78,
  height: 78,
  borderRadius: 39,
  backgroundColor: colors.primaryLight,

  justifyContent: "center",
  alignItems: "center",
},

  cameraButton: {
  position: "absolute",
  bottom: 0,
  right: 0,

  width: 28,
  height: 28,
  borderRadius: 14,

  backgroundColor: colors.primary,

  justifyContent: "center",
  alignItems: "center",

  borderWidth: 2,
  borderColor: colors.card,
},

  name: {
  marginTop: 12,
  fontSize: 21,
  fontWeight: "700",
  color: colors.text,
},

  designation: {
  marginTop: 3,
  fontSize: 13,
  fontWeight: "500",
  color: colors.textSecondary,
},

  badge: {
  marginTop: 10,

  flexDirection: "row",
  alignItems: "center",

  backgroundColor: colors.surfaceAlt,

  paddingHorizontal: 10,
  paddingVertical: 5,

  borderRadius: 20,
},

  badgeText: {
    marginLeft: 6,

    color: colors.primaryText,

    fontWeight: "700",

    fontSize: 13,
  },

  employeeId: {
  marginTop: 10,
  fontSize: 12,
  fontWeight: "500",
  color: colors.textLight,
},

  editButton: {
  marginTop: 16,

  width: 170,
  height: 42,

  borderRadius: 12,

  backgroundColor: colors.primary,

  flexDirection: "row",
  justifyContent: "center",
  alignItems: "center",
},

  editText: {
  marginLeft: 6,
  fontSize: 14,
  fontWeight: "600",
  color: colors.onPrimary,
},
});