import React, { useMemo } from "react";
import {
  View,
  Text,
  StyleSheet,
  FlatList,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";

// Status text colours; the badge behind each is the same colour, faint.
const statusColors = (colors) => ({
  Present: colors.successText,
  Absent: colors.dangerText,
  Late: colors.warningText,
  "Half Day": colors.analytics,
  Holiday: colors.purple,
});

export default function AttendanceHistoryCard({
  records = [],
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const STATUS_COLORS = statusColors(colors);
  const renderItem = ({ item }) => {
    const checkIn = item.check_in || item.login_time || "--:--";
    const checkOut = item.check_out || item.logout_time || "--:--";
    const rawStatus = item.status || item.attendance_type || item.login_status || "Present";
    const displayStatus = rawStatus.includes("Late")
      ? "Late"
      : rawStatus.includes("Half")
      ? "Half Day"
      : rawStatus.includes("Absent")
      ? "Absent"
      : rawStatus.includes("Holiday")
      ? "Holiday"
      : rawStatus.includes("Leave")
      ? "Leave"
      : "Present";
    const color = STATUS_COLORS[displayStatus] || colors.successText;

    let hoursDisplay = item.hours || "--";
    if (item.worked_minutes) {
      const hrs = Math.floor(item.worked_minutes / 60);
      const mins = item.worked_minutes % 60;
      hoursDisplay = `${hrs}h ${mins}m`;
    }

    return (
      <View style={styles.card}>
        {/* Left Date */}

        <View style={styles.dateContainer}>
          <Text style={styles.day}>
            {new Date(item.date).getDate()}
          </Text>

          <Text style={styles.month}>
            {new Date(item.date).toLocaleString(
              "default",
              {
                month: "short",
              }
            )}
          </Text>
        </View>

        {/* Details */}

        <View style={styles.details}>
          <View style={styles.row}>
            <Ionicons
              name="log-in-outline"
              size={16}
              color={colors.primaryText}
            />

            <Text style={styles.time}>
              {checkIn}
            </Text>

            <Ionicons
              name="log-out-outline"
              size={16}
              color={colors.primaryText}
              style={{ marginLeft: 18 }}
            />

            <Text style={styles.time}>
              {checkOut}
            </Text>
          </View>

          <View style={styles.bottomRow}>
            <Text style={styles.hours}>
              {hoursDisplay}
            </Text>

            <View
              style={[
                styles.badge,
                {
                  backgroundColor:
                    color + "20",
                },
              ]}
            >
              <Text
                style={[
                  styles.badgeText,
                  {
                    color,
                  },
                ]}
              >
                {displayStatus}
              </Text>
            </View>
          </View>
        </View>
      </View>
    );
  };

  return (
    <View style={styles.container}>
      <Text style={styles.heading}>
        Attendance History
      </Text>

      <FlatList
        scrollEnabled={false}
        data={records}
        keyExtractor={(item, index) =>
          item.date + index
        }
        renderItem={renderItem}
        ItemSeparatorComponent={() => (
          <View style={{ height: 14 }} />
        )}
      />
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginTop: 24,
    marginBottom: 20,
  },

  heading: {
    fontSize: 20,
    fontWeight: "800",
    color: colors.text,
    marginBottom: 18,
  },

  card: {
    backgroundColor: colors.card,

    borderRadius: 20,

    padding: 18,

    flexDirection: "row",

    alignItems: "center",

    shadowColor: "#000",
    shadowOpacity: 0.05,
    shadowRadius: 10,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 4,
  },

  dateContainer: {
    width: 65,
    height: 65,

    borderRadius: 18,

    backgroundColor: colors.primaryLight,

    justifyContent: "center",
    alignItems: "center",
  },

  day: {
    fontSize: 22,
    fontWeight: "800",
    color: colors.primaryText,
  },

  month: {
    fontSize: 12,
    fontWeight: "700",
    color: colors.textSecondary,
    marginTop: 2,
  },

  details: {
    flex: 1,
    marginLeft: 18,
  },

  row: {
    flexDirection: "row",
    alignItems: "center",
  },

  time: {
    marginLeft: 6,
    color: colors.text,
    fontWeight: "700",
    fontSize: 14,
  },

  bottomRow: {
    marginTop: 14,

    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
  },

  hours: {
    color: colors.textSecondary,
    fontWeight: "600",
    fontSize: 14,
  },

  badge: {
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 20,
  },

  badgeText: {
    fontSize: 12,
    fontWeight: "700",
  },
});