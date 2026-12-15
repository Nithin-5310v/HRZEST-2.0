import React, { useMemo } from "react";

import {
  View,
  Text,
 TouchableOpacity,
  StyleSheet,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";
import CompOffStatusChip from "./CompOffStatusChip";

export default function OvertimeHistoryCard({
  item,
  onPress,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <TouchableOpacity accessibilityRole="button"
      activeOpacity={0.9}
      style={styles.card}
      onPress={() => onPress?.(item)}
    >
      {/* Header */}

      <View style={styles.header}>

        <View style={styles.employeeSection}>

          <View style={styles.avatar}>

            <Ionicons
              name="person"
              size={22}
              color={colors.primaryText}
            />

          </View>

          <View style={styles.employeeInfo}>

            <Text style={styles.name}>
              {item.name}
            </Text>

            <Text style={styles.department}>
              {item.department}
            </Text>

          </View>

        </View>

        <CompOffStatusChip
          status={item.status}
        />

      </View>

      {/* Information */}

      <View style={styles.infoContainer}>

        <View style={styles.infoItem}>

          <Ionicons
            name="calendar-outline"
            size={18}
            color={colors.textLight}
          />

          <Text style={styles.infoText}>
            {item.date}
          </Text>

        </View>

        <View style={styles.infoItem}>

          <Ionicons
            name="time-outline"
            size={18}
            color={colors.textLight}
          />

          <Text style={styles.infoText}>
            {item.shift_end || "--"} - {item.actual_logout || "--"}
          </Text>

        </View>

      </View>

      {/* The employee's own request: window and reason, as on the website. */}
      {item.self_requested || item.reason ? (
        <View style={styles.reasonCard}>

          <Text style={styles.reasonTitle}>
            {item.start && item.end ? `Requested ${item.start} - ${item.end}` : "Employee's request"}
          </Text>

          {!!item.reason && (
            <Text style={styles.reason} numberOfLines={2}>
              {item.reason}
            </Text>
          )}

        </View>
      ) : null}

      {/* Notes -- only present once approved/rejected with a note attached */}

      {!!item.notes && (
        <View style={styles.reasonCard}>

          <Text style={styles.reasonTitle}>
            Notes
          </Text>

          <Text style={styles.reason}>
            {item.notes}
          </Text>

        </View>
      )}

      {/* Bottom Stats */}

      <View style={styles.footer}>

        <View style={styles.stat}>

          <Text style={styles.statValue}>
            {item.hours}h
          </Text>

          <Text style={styles.statLabel}>
            OT Hours
          </Text>

        </View>

        <View style={styles.divider} />

        <View style={styles.stat}>

          <Text
            style={[
              styles.statValue,
              {
                color:
                  colors.successText,
              },
            ]}
          >
            ₹{item.ot_pay}
          </Text>

          <Text style={styles.statLabel}>
            OT Pay
          </Text>

        </View>

      </View>

    </TouchableOpacity>
  );
}

const makeStyles = (colors) => StyleSheet.create({

  card: {
    backgroundColor: colors.card,

    borderRadius: 24,

    padding: 18,

    marginBottom: 18,

    borderWidth: 1,

    borderColor:
      colors.border,
  },

  header: {
    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",
  },

  employeeSection: {
    flexDirection: "row",

    alignItems: "center",

    flex: 1,
  },

  avatar: {
    width: 56,

    height: 56,

    borderRadius: 18,

    backgroundColor:
      colors.primaryLight,

    justifyContent: "center",

    alignItems: "center",
  },

  employeeInfo: {
    marginLeft: 14,

    flex: 1,
  },

  name: {
    fontSize: 17,

    fontWeight: "800",

    color:
      colors.text,
  },

  department: {
    marginTop: 4,

    fontSize: 13,

    color:
      colors.textSecondary,
  },

  infoContainer: {
    marginTop: 18,
  },

  infoItem: {
    flexDirection: "row",

    alignItems: "center",

    marginBottom: 10,
  },

  infoText: {
    marginLeft: 8,

    fontSize: 13,

    color:
      colors.textSecondary,
  },

  reasonCard: {
    marginTop: 8,

    backgroundColor: colors.surfaceAlt,

    borderRadius: 16,

    padding: 14,
  },

  reasonTitle: {
    fontSize: 12,

    fontWeight: "700",

    color:
      colors.textSecondary,
  },

  reason: {
    marginTop: 6,

    fontSize: 14,

    lineHeight: 22,

    color:
      colors.text,
  },

  footer: {
    flexDirection: "row",

    alignItems: "center",

    justifyContent: "space-between",

    marginTop: 18,

    paddingTop: 18,

    borderTopWidth: 1,

    borderTopColor:
      colors.divider,
  },

  stat: {
    flex: 1,

    alignItems: "center",
  },

  divider: {
    width: 1,

    height: 42,

    backgroundColor:
      colors.divider,
  },

  statValue: {
    fontSize: 18,

    fontWeight: "800",

    color:
      colors.primaryText,
    letterSpacing: -0.3,
  },

  statLabel: {
    marginTop: 5,

    fontSize: 12,

    fontWeight: "600",

    color:
      colors.textSecondary,
  },

});