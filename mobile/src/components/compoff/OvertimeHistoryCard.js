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
  Approved: colors.successText,
  Pending: colors.warningText,
  Rejected: colors.dangerText,
});

export default function OvertimeHistoryCard({
  records = [],
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const STATUS_COLORS = statusColors(colors);
  const renderItem = ({ item }) => {
    const color =
      STATUS_COLORS[item.status] || colors.textSecondary;

    return (
      <View style={styles.card}>
        {/* Top */}

        <View style={styles.header}>
          <View>
            <Text style={styles.date}>
              {item.date}
            </Text>

            <Text style={styles.day}>
              {item.day}
            </Text>
          </View>

          <View
            style={[
              styles.badge,
              {
                backgroundColor: color + "18",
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
              {item.status}
            </Text>
          </View>
        </View>

        <View style={styles.divider} />

        {/* Details */}

        <View style={styles.row}>
          <View style={styles.info}>
            <Ionicons
              name="time-outline"
              size={18}
              color={colors.primaryText}
            />

            <Text style={styles.label}>
              OT Hours
            </Text>
          </View>

          <Text style={styles.value}>
            {item.hours}
          </Text>
        </View>

        <View style={styles.row}>
          <View style={styles.info}>
            <Ionicons
              name="calendar-outline"
              size={18}
              color={colors.primaryText}
            />

            <Text style={styles.label}>
              Asked For
            </Text>
          </View>

          <Text style={styles.value}>
            {item.asked || "--"}
          </Text>
        </View>

        {item.reason ? (
          <View style={styles.row}>
            <View style={styles.info}>
              <Ionicons
                name="chatbox-ellipses-outline"
                size={18}
                color={colors.primaryText}
              />

              <Text style={styles.label}>
                Reason
              </Text>
            </View>

            <Text style={[styles.value, { flexShrink: 1, textAlign: "right", marginLeft: 12 }]} numberOfLines={3}>
              {item.reason}
            </Text>
          </View>
        ) : null}

        {item.status === "Rejected" && item.notes ? (
          <Text style={{ color: colors.dangerText, fontSize: 12.5, fontWeight: "600" }}>{item.notes}</Text>
        ) : null}
      </View>
    );
  };

  return (
    <View style={styles.container}>
      <Text style={styles.title}>
        Overtime Records
      </Text>

      <Text style={styles.subtitle}>
        Your requests and the overtime found at check-out
      </Text>

      <FlatList
        data={records}
        scrollEnabled={false}
        keyExtractor={(_, index) =>
          index.toString()
        }
        renderItem={renderItem}
        ItemSeparatorComponent={() => (
          <View style={{ height: 16 }} />
        )}
        ListEmptyComponent={() => (
          <View style={{ backgroundColor: colors.card, borderRadius: 18, padding: 22, alignItems: "center", justifyContent: "center", borderWidth: 1, borderColor: colors.border }}>
            <View style={{ width: 44, height: 44, borderRadius: 22, backgroundColor: colors.surfaceAlt, justifyContent: "center", alignItems: "center", marginBottom: 8 }}>
              <Ionicons name="time-outline" size={24} color={colors.primaryText} />
            </View>
            <Text style={{ fontSize: 15, fontWeight: "700", color: colors.text }}>
              No Overtime Records Found
            </Text>
            <Text style={{ fontSize: 13, fontWeight: "500", color: colors.textSecondary, marginTop: 4, textAlign: "center" }}>
              Requests you send and overtime found at check-out are listed here.
            </Text>
          </View>
        )}
      />
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    marginBottom: 24,
  },

  title: {
    fontSize: 16,
    fontWeight: "800",
    color: colors.text,
  },

  subtitle: {
    marginTop: 2,
    marginBottom: 12,
    color: colors.textSecondary,
    fontSize: 13,
    fontWeight: "600",
  },

  card: {
    backgroundColor: colors.card,

    borderRadius: 22,

    padding: 20,

    borderWidth: 1,

    borderColor: colors.border,

    shadowColor: "#000",

    shadowOpacity: 0.05,

    shadowRadius: 14,

    shadowOffset: {
      width: 0,
      height: 6,
    },

    elevation: 4,
  },

  header: {
    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",
  },

  date: {
    fontSize: 18,

    fontWeight: "800",

    color: colors.text,
  },

  day: {
    marginTop: 4,

    color: colors.textSecondary,

    fontSize: 13,
  },

  badge: {
    paddingHorizontal: 12,

    paddingVertical: 6,

    borderRadius: 20,
  },

  badgeText: {
    fontWeight: "700",

    fontSize: 12,
  },

  divider: {
    height: 1,

    backgroundColor: colors.divider,

    marginVertical: 18,
  },

  row: {
    flexDirection: "row",

    justifyContent: "space-between",

    alignItems: "center",

    marginBottom: 16,
  },

  info: {
    flexDirection: "row",

    alignItems: "center",
  },

  label: {
    marginLeft: 10,

    color: colors.textSecondary,

    fontSize: 14,

    fontWeight: "600",
  },

  value: {
    fontSize: 15,

    fontWeight: "800",

    color: colors.text,
  },
});