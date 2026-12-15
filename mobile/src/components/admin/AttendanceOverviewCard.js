import React, { useState, useEffect, useMemo } from "react";
import { View, Text, StyleSheet, TouchableOpacity } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { LinearGradient } from "expo-linear-gradient";

import { useTheme } from "../../store/ThemeContext";

export default function AttendanceOverviewCard({
  present = 0,
  absent = 0,
  late = 0,
  onLeave = 0,
  navigation,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const [timeStr, setTimeStr] = useState("");
  const [dateStr, setDateStr] = useState("");
  const [countdown, setCountdown] = useState(30);

  useEffect(() => {
    const updateTime = () => {
      const now = new Date();
      setTimeStr(
        now.toLocaleTimeString("en-US", {
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
          hour12: true,
        })
      );
      setDateStr(
        now
          .toLocaleDateString("en-US", {
            weekday: "long",
            day: "numeric",
            month: "short",
            year: "numeric",
          })
          .toUpperCase()
      );
    };

    updateTime();
    const interval = setInterval(updateTime, 1000);
    return () => clearInterval(interval);
  }, []);

  useEffect(() => {
    const timer = setInterval(() => {
      setCountdown((prev) => (prev <= 1 ? 30 : prev - 1));
    }, 1000);
    return () => clearInterval(timer);
  }, []);

  const total = present + absent + late + onLeave;
  const percentage = total > 0 ? Math.round((present / total) * 100) : 0;

  const data = [
    {
      label: "Present",
      value: present,
      icon: "checkmark-circle",
      color: colors.successText,
      bg: colors.greenBg,
    },
    {
      label: "Absent",
      value: absent,
      icon: "close-circle",
      color: colors.dangerText,
      bg: colors.redBg,
    },
    {
      label: "Late",
      value: late,
      icon: "time",
      color: colors.warningText,
      bg: colors.yellowBg,
    },
    {
      label: "On Leave",
      value: onLeave,
      icon: "airplane",
      color: colors.primaryText,
      bg: colors.blueBg,
    },
  ];

  return (
    <TouchableOpacity accessibilityRole="button"
      activeOpacity={0.92}
      style={styles.card}
      onPress={() => {
        if (navigation) navigation.navigate("Attendance");
      }}
    >
      {/* Real-time Clock Banner */}
      <LinearGradient
        colors={colors.brandGradient}
        start={{ x: 0, y: 0 }}
        end={{ x: 1, y: 1 }}
        style={styles.clockBanner}
      >
        <View style={styles.clockTopRow}>
          <View style={styles.clockBadge}>
            <View style={styles.livePulseDot} />
            <Text style={styles.clockBadgeText}>REAL-TIME ATTENDANCE CLOCK</Text>
          </View>
          <View style={styles.syncRing}>
            <Ionicons name="refresh-circle-outline" size={14} color={colors.onBrandMuted} />
            <Text style={styles.syncText}>Sync {countdown}s</Text>
          </View>
        </View>

        <Text style={styles.liveTimeText}>{timeStr || "12:00:00 AM"}</Text>
        <Text style={styles.liveDateText}>{dateStr}</Text>
      </LinearGradient>

      {/* Overview Stats Header */}
      <View style={styles.header}>
        <View>
          <Text style={styles.title}>Today's Attendance</Text>
          <Text style={styles.subtitle}>Live workforce status overview</Text>
        </View>

        <View style={styles.scoreBox}>
          <Text style={styles.score}>{percentage}%</Text>
          <Text style={styles.scoreLabel}>Rate</Text>
        </View>
      </View>

      <View style={styles.progressTrack}>
        <View style={[styles.progressFill, { width: `${percentage}%` }]} />
      </View>

      <View style={styles.list}>
        {data.map((item) => (
          <View key={item.label} style={styles.row}>
            <View style={styles.left}>
              <View style={[styles.iconBox, { backgroundColor: item.bg }]}>
                <Ionicons name={item.icon} size={18} color={item.color} />
              </View>
              <Text style={styles.label}>{item.label}</Text>
            </View>
            <Text style={styles.value}>{item.value}</Text>
          </View>
        ))}
      </View>
    </TouchableOpacity>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  card: {
    backgroundColor: colors.card,
    borderRadius: 22,
    padding: 18,
    marginBottom: 20,
    borderWidth: 1,
    borderColor: colors.border,
    shadowColor: "#101828",
    shadowOpacity: 0.04,
    shadowRadius: 12,
    shadowOffset: { width: 0, height: 4 },
    elevation: 3,
  },

  // Clock Banner
  clockBanner: {
    borderRadius: 16,
    padding: 16,
    marginBottom: 18,
    alignItems: "center",
    shadowColor: "#1D4ED8",
    shadowOpacity: 0.2,
    shadowRadius: 8,
    shadowOffset: { width: 0, height: 4 },
    elevation: 4,
  },
  clockTopRow: {
    width: "100%",
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 10,
  },
  clockBadge: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: "rgba(255,255,255,0.15)",
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 20,
  },
  livePulseDot: {
    width: 6,
    height: 6,
    borderRadius: 3,
    backgroundColor: "#22C55E",
    marginRight: 6,
  },
  clockBadgeText: {
    fontSize: 10,
    fontWeight: "800",
    color: colors.onBrand,
    letterSpacing: 0.6,
  },
  syncRing: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: "rgba(255,255,255,0.15)",
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 20,
  },
  syncText: {
    fontSize: 10,
    fontWeight: "700",
    color: colors.onBrandMuted,
    marginLeft: 4,
  },
  liveTimeText: {
    fontSize: 28,
    fontWeight: "800",
    color: colors.onBrand,
    letterSpacing: 1.5,
  },
  liveDateText: {
    fontSize: 11,
    fontWeight: "600",
    color: colors.onBrandMuted,
    marginTop: 4,
    letterSpacing: 0.5,
  },

  // Overview Stats Header
  header: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 14,
  },
  title: {
    fontSize: 17,
    fontWeight: "800",
    color: colors.text,
  },
  subtitle: {
    marginTop: 2,
    fontSize: 12,
    color: colors.textSecondary,
  },
  scoreBox: {
    alignItems: "flex-end",
  },
  score: {
    fontSize: 22,
    fontWeight: "800",
    color: colors.primaryText,
    letterSpacing: -0.4,
  },
  scoreLabel: {
    fontSize: 10,
    fontWeight: "700",
    color: colors.textSecondary,
    marginTop: 1,
  },
  progressTrack: {
    height: 8,
    borderRadius: 4,
    backgroundColor: colors.divider,
    overflow: "hidden",
    marginBottom: 16,
  },
  progressFill: {
    height: "100%",
    backgroundColor: colors.primary,
    borderRadius: 4,
  },
  list: {
    gap: 10,
  },
  row: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
  },
  left: {
    flexDirection: "row",
    alignItems: "center",
  },
  iconBox: {
    width: 36,
    height: 36,
    borderRadius: 10,
    justifyContent: "center",
    alignItems: "center",
    marginRight: 12,
  },
  label: {
    fontSize: 14,
    fontWeight: "600",
    color: colors.textSecondary,
  },
  value: {
    fontSize: 16,
    fontWeight: "800",
    color: colors.text,
  },
});