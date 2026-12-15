import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

export default function AttendanceStatusCard({
  checkIn = "--:--",
  checkOut = "--:--",
  workingHours = "--",
  status = "Not Marked",
  onCheckIn,
  checking = false,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const checkedIn = checkIn !== "--:--" && checkOut === "--:--";
  const completed = checkIn !== "--:--" && checkOut !== "--:--";

  const statusColor =
    status === "Present" || checkedIn
      ? colors.successText
      : status === "Late"
      ? colors.warningText
      : status === "Absent"
      ? colors.dangerText
      : colors.textLight;

  const statusBg =
    status === "Present" || checkedIn
      ? colors.greenBg
      : status === "Late"
      ? colors.yellowBg
      : status === "Absent"
      ? colors.redBg
      : colors.surfaceAlt;

  return (
    <View style={styles.card}>
      {/* Header */}

      <View style={styles.header}>
        <View>
          <Text style={styles.title}>
            Today's Attendance
          </Text>

          <Text style={styles.subtitle}>
            Live attendance information
          </Text>
        </View>

        <View style={styles.liveBadge}>
          <View style={styles.liveDot} />

          <Text style={styles.liveText}>
            LIVE
          </Text>
        </View>
      </View>

      {/* Check In / Out */}

      <View style={styles.timeContainer}>
        <View style={styles.timeBox}>
          <View
            style={[
              styles.iconCircle,
              { backgroundColor: colors.greenBg },
            ]}
          >
            <Ionicons
              name="log-in-outline"
              size={22}
              color={colors.successText}
            />
          </View>

          <Text style={styles.timeLabel}>
            Check In
          </Text>

          <Text style={styles.timeValue}>
            {checkIn}
          </Text>
        </View>

        <View style={styles.divider} />

        <View style={styles.timeBox}>
          <View
            style={[
              styles.iconCircle,
              { backgroundColor: colors.redBg },
            ]}
          >
            <Ionicons
              name="log-out-outline"
              size={22}
              color={colors.dangerText}
            />
          </View>

          <Text style={styles.timeLabel}>
            Check Out
          </Text>

          <Text style={styles.timeValue}>
            {checkOut}
          </Text>
        </View>
      </View>

      {/* Working Hours */}

      <View style={styles.workCard}>
        <Ionicons
          name="time-outline"
          size={18}
          color={colors.primaryText}
        />

        <View style={{ marginLeft: 10 }}>
          <Text style={styles.workLabel}>
            Working Hours
          </Text>

          <Text style={styles.workHours}>
            {workingHours}
          </Text>
        </View>
      </View>

      {/* Action Button */}
      {onCheckIn && (
        <TouchableOpacity accessibilityRole="button"
          activeOpacity={0.88}
          disabled={checking}
          onPress={onCheckIn}
          style={[
            styles.actionBtn,
            checkedIn
              ? styles.checkoutBtn
              : completed
              ? styles.reloginBtn
              : styles.checkinBtn,
          ]}
        >
          <Ionicons
            name={
              checkedIn
                ? "log-out-outline"
                : "log-in-outline"
            }
            size={20}
            color={colors.onPrimary}
            style={{ marginRight: 8 }}
          />
          <Text style={styles.actionBtnText}>
            {checking
              ? "Processing..."
              : checkedIn
              ? "Check Out"
              : "Check In"}
          </Text>
        </TouchableOpacity>
      )}

      {/* Status */}

      <View style={styles.statusRow}>
        <Text style={styles.statusTitle}>
          Current Status
        </Text>

        <View
          style={[
            styles.statusBadge,
            { backgroundColor: statusBg },
          ]}
        >
          <View
            style={[
              styles.statusDot,
              { backgroundColor: statusColor },
            ]}
          />

          <Text
            style={[
              styles.statusText,
              { color: statusColor },
            ]}
          >
            {checkedIn ? "Working" : status}
          </Text>
        </View>
      </View>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  card: {
    backgroundColor: colors.card,
    borderRadius: 24,
    padding: 20,

    marginBottom: 18,

    shadowColor: "#000",
    shadowOpacity: 0.08,
    shadowRadius: 14,
    shadowOffset: {
      width: 0,
      height: 6,
    },

    elevation: 5,
  },

  header: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",

    marginBottom: 18,
  },

  title: {
    fontSize: 15,
    fontWeight: "800",
    color: colors.text,
  },

  subtitle: {
    marginTop: 4,
    fontSize: 12,
    color: colors.textSecondary,
  },

  liveBadge: {
    flexDirection: "row",
    alignItems: "center",

    backgroundColor: colors.greenBg,

    paddingHorizontal: 10,
    paddingVertical: 5,

    borderRadius: 20,
  },

  liveDot: {
    width: 7,
    height: 7,
    borderRadius: 4,
    backgroundColor: colors.successText,

    marginRight: 6,
  },

  liveText: {
    color: colors.successText,
    fontWeight: "700",
    fontSize: 11,
  },

  timeContainer: {
    flexDirection: "row",

    backgroundColor: colors.surfaceAlt,

    borderRadius: 18,

    overflow: "hidden",

    borderWidth: 1,
    borderColor: colors.border,
  },

  divider: {
    width: 1,
    backgroundColor: colors.border,
  },

  timeBox: {
    flex: 1,

    alignItems: "center",

    paddingVertical: 18,
  },

  iconCircle: {
    width: 42,
    height: 42,
    borderRadius: 21,

    justifyContent: "center",
    alignItems: "center",
  },

  timeLabel: {
    marginTop: 10,
    color: colors.textSecondary,
    fontSize: 11,
  },

  timeValue: {
    marginTop: 4,
    fontSize: 18,
    fontWeight: "800",
    color: colors.text,
  },

  workCard: {
    marginTop: 18,

    backgroundColor: colors.primaryLight,

    borderRadius: 16,

    padding: 14,

    flexDirection: "row",
    alignItems: "center",
  },

  workLabel: {
    color: colors.textSecondary,
    fontSize: 11,
  },

  workHours: {
    marginTop: 2,
    fontSize: 16,
    fontWeight: "800",
    color: colors.primaryText,
  },

  statusRow: {
    marginTop: 18,

    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
  },

  statusTitle: {
    fontWeight: "700",
    fontSize: 13,
    color: colors.text,
  },

  statusBadge: {
    flexDirection: "row",
    alignItems: "center",

    paddingHorizontal: 12,
    paddingVertical: 7,

    borderRadius: 20,
  },

  statusDot: {
    width: 8,
    height: 8,
    borderRadius: 4,

    marginRight: 7,
  },

  statusText: {
    fontWeight: "700",
    fontSize: 13,
  },

  actionBtn: {
    marginTop: 16,
    height: 48,
    borderRadius: 16,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    paddingHorizontal: 16,
  },

  checkinBtn: {
    backgroundColor: colors.primary,
  },

  checkoutBtn: {
    backgroundColor: colors.danger,
  },

  reloginBtn: {
    backgroundColor: colors.primary,
  },

  actionBtnText: {
    color: colors.onPrimary,
    fontSize: 15,
    fontWeight: "800",
  },

  completedBadge: {
    marginTop: 16,
    height: 44,
    borderRadius: 16,
    backgroundColor: colors.greenBg,
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    paddingHorizontal: 16,
  },

  completedText: {
    color: colors.successText,
    fontSize: 14,
    fontWeight: "800",
  },
});