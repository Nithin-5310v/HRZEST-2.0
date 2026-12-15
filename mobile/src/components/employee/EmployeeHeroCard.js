import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
  Image,
} from "react-native";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";
import { useAuth } from "../../store/AuthContext";
import { useTheme } from "../../store/ThemeContext";

// Status dots on the brand banner, which is dark blue in both modes: fixed,
// bright indicator colours (not text).
const DOT_IN = "#4ADE80";
const DOT_OUT = "#FBBF24";
const DOT_DONE = "#667085";

export default function EmployeeHeroCard({
  employeeName,
  designation,
  employeeId,
  attendance,
  onCheckIn,
  checking,
  photoUrl,
}) {
  const { user } = useAuth();
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);

  const loginTime = attendance?.login_time || attendance?.check_in || (attendance?.status === "Checked In" ? "Present" : null);
  const logoutTime = attendance?.logout_time || attendance?.check_out;
  const checkedIn = Boolean((loginTime || attendance?.status === "Checked In") && !logoutTime);
  const completed = Boolean(loginTime && logoutTime);

  const greeting = () => {
    const hour = new Date().getHours();
    if (hour < 12) return "Good Morning";
    if (hour < 17) return "Good Afternoon";
    return "Good Evening";
  };

  const displayName = employeeName || user?.name || "Staff Member";
  const displayRole = designation || user?.role || "Verified Employee";
  const displayEmpId = employeeId || user?.employeeId || "EMP-1001";

  const todayStr = new Date().toLocaleDateString("en-US", {
    weekday: "long",
    day: "numeric",
    month: "short",
    year: "numeric",
  });

  return (
    <LinearGradient
      colors={colors.brandGradient}
      start={{ x: 0, y: 0 }}
      end={{ x: 1, y: 1 }}
      style={styles.card}
    >
      {/* User Welcome Row */}
      <View style={styles.userRow}>
        <View style={styles.avatarWrapper}>
          {photoUrl ? (
            <Image source={{ uri: photoUrl }} style={styles.avatarImg} />
          ) : (
            <View style={styles.initialBadge}>
              <Text style={styles.initialText}>
                {displayName.charAt(0).toUpperCase()}
              </Text>
            </View>
          )}
          <View style={styles.onlineDot} />
        </View>

        <View style={styles.userInfo}>
          <Text style={styles.greetingText}>{greeting()}, 👋</Text>
          <Text style={styles.nameText} numberOfLines={1}>
            {displayName}
          </Text>

          <View style={styles.metaRow}>
            <View style={styles.roleTag}>
              <Ionicons name="shield-checkmark" size={12} color={colors.onBrand} style={{ marginRight: 4 }} />
              <Text style={styles.roleText} numberOfLines={1}>
                {displayRole}
              </Text>
            </View>
            <View style={styles.idTag}>
              <Text style={styles.idText}>ID: {displayEmpId}</Text>
            </View>
          </View>
        </View>
      </View>

      {/* Live Status Bar */}
      <View style={styles.statusBar}>
        <TouchableOpacity accessibilityRole="button"
          activeOpacity={0.8}
          disabled={checking || completed}
          onPress={onCheckIn}
          style={styles.statusLeft}
        >
          <View
            style={[
              styles.statusDot,
              { backgroundColor: completed ? DOT_DONE : checkedIn ? DOT_IN : DOT_OUT },
            ]}
          />
          <Text style={styles.statusTitle}>
            {checking
              ? "Processing..."
              : completed
              ? "Shift Completed"
              : checkedIn
              ? "Check Out"
              : "Check In"}
          </Text>
        </TouchableOpacity>
        <Text style={styles.dateText}>{todayStr}</Text>
      </View>
    </LinearGradient>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  card: {
    borderRadius: 24,
    padding: 20,
    marginBottom: 18,
    elevation: 6,
    shadowColor: colors.primary,
    shadowOpacity: 0.35,
    shadowRadius: 12,
    shadowOffset: { width: 0, height: 6 },
  },
  userRow: {
    flexDirection: "row",
    alignItems: "center",
    marginBottom: 18,
  },
  avatarWrapper: {
    position: "relative",
    marginRight: 14,
  },
  avatarImg: {
    width: 52,
    height: 52,
    borderRadius: 26,
    borderWidth: 2,
    borderColor: colors.onBrand,
  },
  initialBadge: {
    width: 52,
    height: 52,
    borderRadius: 26,
    backgroundColor: colors.card,
    justifyContent: "center",
    alignItems: "center",
  },
  initialText: {
    fontSize: 22,
    fontWeight: "900",
    color: colors.primaryText,
  },
  onlineDot: {
    position: "absolute",
    right: 0,
    bottom: 2,
    width: 12,
    height: 12,
    borderRadius: 6,
    backgroundColor: DOT_IN,
    borderWidth: 2,
    // The banner's colour at this corner, so the dot looks cut out.
    borderColor: colors.brandGradient[0],
  },
  userInfo: {
    flex: 1,
  },
  greetingText: {
    fontSize: 13,
    color: colors.onBrandMuted,
    fontWeight: "600",
  },
  nameText: {
    fontSize: 20,
    fontWeight: "800",
    color: colors.onBrand,
    marginVertical: 2,
  },
  metaRow: {
    flexDirection: "row",
    alignItems: "center",
    marginTop: 4,
    gap: 8,
    flexWrap: "wrap",
  },
  roleTag: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: "rgba(255, 255, 255, 0.12)",
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 10,
  },
  roleText: {
    color: colors.onBrandMuted,
    fontSize: 11,
    fontWeight: "700",
  },
  idTag: {
    backgroundColor: "rgba(56, 189, 248, 0.2)",
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 10,
  },
  idText: {
    color: colors.onBrand,
    fontSize: 11,
    fontWeight: "800",
  },
  statusBar: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    backgroundColor: "rgba(0, 0, 0, 0.2)",
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderRadius: 14,
  },
  statusLeft: {
    flexDirection: "row",
    alignItems: "center",
  },
  statusDot: {
    width: 8,
    height: 8,
    borderRadius: 4,
    marginRight: 8,
  },
  statusTitle: {
    color: colors.onBrand,
    fontSize: 12,
    fontWeight: "700",
  },
  dateText: {
    color: colors.onBrandMuted,
    fontSize: 11,
    fontWeight: "600",
  },
});