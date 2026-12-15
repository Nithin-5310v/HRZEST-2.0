import React, { useState, useCallback } from "react";
import {
  ScrollView,
  StyleSheet,
  RefreshControl,
  Alert,
  View,
  Text,
  TouchableOpacity,
} from "react-native";

import { LinearGradient } from "expo-linear-gradient";
import { useFocusEffect } from "@react-navigation/native";
import {
  fetchEmployeePortal,
  getPhotoUrl,
  fetchEmployeePortalSummary,
} from "../../api/client";
import { getPendingPunches } from "../../utils/offlineQueue";
import { sendPendingPunches, describeSync } from "../../utils/useOfflineSync";

import { useAuth } from "../../store/AuthContext";
import { useTheme } from "../../store/ThemeContext";

import { Ionicons } from "@expo/vector-icons";
import LoadingSkeleton from "../../components/ui/LoadingSkeleton";
import EmptyState from "../../components/ui/EmptyState";
import AttendanceScannerModal from "../AttendanceScannerModal";

import AppTopBar from "../../components/AppTopBar";
import EmployeeHeroCard from "../../components/employee/EmployeeHeroCard";
import EmployeeAttendanceCard from "../../components/employee/EmployeeAttendanceCard";
import EmployeeSummaryCards from "../../components/employee/EmployeeSummaryCards";
import EmployeeQuickActions from "../../components/employee/EmployeeQuickActions";
import EmployeeRecentAttendance from "../../components/employee/EmployeeRecentAttendance";
import EmployeeAnnouncementCard from "../../components/employee/EmployeeAnnouncementCard";
import EmployeeUpcomingEvents from "../../components/employee/EmployeeUpcomingEvents";
import AiHelpdeskModal from "../../components/common/AiHelpdeskModal";

// The website's "Upcoming holidays" widget, as event cards.
export function holidayEvents(holidays) {
  return (holidays || []).map((h) => {
    const d = new Date(`${h.date}T00:00:00`);
    const valid = !Number.isNaN(d.getTime());
    return {
      title: h.name,
      subtitle: valid ? d.toLocaleDateString("en-IN", { weekday: "long" }) : "Holiday",
      date: valid ? d.toLocaleDateString("en-IN", { day: "2-digit", month: "short" }) : h.date,
      icon: "sunny-outline",
    };
  });
}

export default function EmployeeDashboard({ navigation }) {

  const { user, updateUser } = useAuth();
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);

  const [loading, setLoading]         = useState(true);
  const [refreshing, setRefreshing]   = useState(false);
  const [data, setData]               = useState(null);
  const [summary, setSummary]         = useState(null);
  const [metrics, setMetrics]         = useState({ hours: "0h 00m", attendance: "0%", leaveBalance: "0", attendanceGrade: "N/A" });
  const [showScanner, setShowScanner] = useState(false);
  const [pendingCount, setPendingCount] = useState(0);
  const [syncing, setSyncing]         = useState(false);
  const [showAiModal, setShowAiModal] = useState(false);

  const loadDashboard = async () => {
    try {
      const portalRes = await fetchEmployeePortal();
      if (portalRes.data?.ok) {
        setData(portalRes.data);
        if (updateUser) {
          updateUser({
            name: portalRes.data.name || user?.name,
            employeeId: portalRes.data.employee_id || user?.employeeId,
            company: portalRes.data.company_name || user?.company,
          });
        }
      }

      // The website's own month figures and leave balance (same function
      // the web portal renders from), instead of guessing a 26-day month
      // and a 20-day leave quota here.
      let calculatedAttendance = "--";
      let attendanceGrade = "N/A";
      let calculatedLeave = "--";
      try {
        const sumRes = await fetchEmployeePortalSummary();
        if (sumRes?.data?.ok) {
          setSummary(sumRes.data);
          const pct = Number(sumRes.data.month?.attendance_pct);
          if (Number.isFinite(pct)) {
            calculatedAttendance = `${pct}%`;
            // A label for the attendance percentage, not a review score.
            if (pct >= 95) attendanceGrade = "A+";
            else if (pct >= 85) attendanceGrade = "A";
            else if (pct >= 75) attendanceGrade = "B";
            else attendanceGrade = "C";
          }
          const bal = Number(sumRes.data.leave?.balance);
          if (Number.isFinite(bal)) calculatedLeave = String(bal % 1 ? bal.toFixed(1) : bal).padStart(2, "0");
        }
      } catch (_) {
        // Older server without /api/employee/portal_summary: show "--".
      }

      let calculatedHours = "0h 00m";
      if (portalRes?.data?.today_attendance?.login_time) {
        const loginStr = portalRes.data.today_attendance.login_time; // "HH:MM:SS"
        const logoutStr = portalRes.data.today_attendance.logout_time;
        
        const loginParts = loginStr.split(':');
        const loginDt = new Date();
        loginDt.setHours(parseInt(loginParts[0] || 0, 10), parseInt(loginParts[1] || 0, 10), parseInt(loginParts[2] || 0, 10));

        let logoutDt = new Date(); // current time if not logged out
        if (logoutStr) {
          const outParts = logoutStr.split(':');
          logoutDt = new Date();
          logoutDt.setHours(parseInt(outParts[0] || 0, 10), parseInt(outParts[1] || 0, 10), parseInt(outParts[2] || 0, 10));
        }
        
        const diffMs = Math.max(0, logoutDt - loginDt);
        const hrs = Math.floor(diffMs / (1000 * 60 * 60));
        const mins = Math.floor((diffMs % (1000 * 60 * 60)) / (1000 * 60));
        calculatedHours = `${hrs.toString().padStart(2, '0')}h ${mins.toString().padStart(2, '0')}m`;
      }

      setMetrics({
        hours: calculatedHours,
        attendance: calculatedAttendance,
        leaveBalance: calculatedLeave,
        attendanceGrade: attendanceGrade
      });

      const pendingPunches = await getPendingPunches();
      if (pendingPunches.length > 0) {
        const latestPunch = pendingPunches[pendingPunches.length - 1];
        const punchTime = latestPunch?.punched_at
          ? new Date(latestPunch.punched_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
          : new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
        
        setData((prev) => ({
          ...prev,
          today_attendance: prev?.today_attendance?.login_time ? prev.today_attendance : {
            status: "Checked In",
            login_time: punchTime,
            check_in: punchTime,
          },
        }));
      }

    } catch (_) {
      // Silent fallback
    }
    setLoading(false);
    setRefreshing(false);
  };

  // The shared sync (utils/useOfflineSync.js): sends only the punches it
  // read, so one saved while it runs isn't lost, and never runs twice at once.
  const syncPending = async () => {
    setSyncing(true);
    const result = await sendPendingPunches();
    setSyncing(false);
    setPendingCount((await getPendingPunches()).length);
    if (result) {
      Alert.alert("Sync Complete", describeSync(result));
      await loadDashboard();
    }
  };

  useFocusEffect(
    useCallback(() => {
      getPendingPunches().then(q => setPendingCount(q.length));
      syncPending().then(() => loadDashboard());
    }, [])
  );

  const attendance = data?.today_attendance;
  const photoUrl   = data?.employee_id ? getPhotoUrl(data.employee_id) : null;

  if (loading) {
    return (
      <LinearGradient
        colors={colors.screenGradient}
        style={styles.loadingContainer}
      >
        <LoadingSkeleton />
      </LinearGradient>
    );
  }

  return (
    <LinearGradient
      colors={colors.screenGradient}
      start={{ x: 0, y: 0 }}
      end={{ x: 1, y: 1 }}
      style={styles.container}
    >
      <AppTopBar
        title="Home"
        subtitle={data?.company_name || user?.company || "HRzest"}
        actions={[{
          icon: "notifications-outline",
          label: "Notifications",
          badge: data?.unread_notifications || 0,
          onPress: () => navigation.navigate("Notifications"),
        }]}
        onCompanyPress={() => navigation.navigate("Profile")}
      />
      <AttendanceScannerModal
        visible={showScanner}
        onClose={() => setShowScanner(false)}
        onSuccess={(resData) => {
          const timeNow = resData?.time || new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
          const isLogin = resData?.action !== 'logout';
          setData((prev) => ({
            ...prev,
            today_attendance: {
              status: isLogin ? "Checked In" : "Checked Out",
              login_time: isLogin ? (prev?.today_attendance?.login_time || timeNow) : prev?.today_attendance?.login_time,
              logout_time: !isLogin ? timeNow : prev?.today_attendance?.logout_time,
              check_in: timeNow,
            },
          }));
          loadDashboard();
        }}
      />

      {pendingCount > 0 && (
        <View style={styles.syncBanner}>
          <Text style={styles.syncBannerText}>
            {syncing
              ? "⏳ Syncing offline punches…"
              : `📶 ${pendingCount} offline punch${pendingCount > 1 ? "es" : ""} pending sync`}
          </Text>
          {!syncing && (
            <Text style={styles.syncBannerLink} onPress={syncPending}>
              Sync now
            </Text>
          )}
        </View>
      )}

      <ScrollView
        showsVerticalScrollIndicator={false}
        contentContainerStyle={styles.content}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={() => {
              setRefreshing(true);
              loadDashboard();
            }}
            colors={[colors.primary]}
            tintColor={colors.primaryText}
          />
        }
      >
        <EmployeeHeroCard
          employeeName={data?.name || user?.name}
          designation={data?.role || data?.designation || user?.role}
          employeeId={data?.employee_id || user?.employeeId}
          attendance={attendance}
          onCheckIn={() => setShowScanner(true)}
          photoUrl={photoUrl}
        />

        <EmployeeAttendanceCard
          attendance={attendance}
          onCheckIn={() => setShowScanner(true)}
        />

        <EmployeeSummaryCards
          hours={metrics.hours}
          attendance={metrics.attendance}
          leaveBalance={metrics.leaveBalance}
          attendanceGrade={metrics.attendanceGrade}
          navigation={navigation}
        />

        <EmployeeQuickActions navigation={navigation} />

        {data?.recent_attendance?.length > 0 ? (
          <EmployeeRecentAttendance records={data.recent_attendance} navigation={navigation} />
        ) : (
          <EmptyState
            icon="calendar-outline"
            title="No Recent Attendance"
            subtitle="Your attendance history will appear here."
          />
        )}

        <EmployeeAnnouncementCard announcements={summary?.announcements || data?.announcements || []} />

        <EmployeeUpcomingEvents events={holidayEvents(summary?.upcoming_holidays)} navigation={navigation} />

        <View style={styles.bottomSpacing} />

      </ScrollView>

      {/* Floating Action Button for AI HRMS Helpdesk */}
      <TouchableOpacity accessibilityRole="button"
        activeOpacity={0.88}
        style={{
          position: "absolute",
          right: 20,
          bottom: 75,
          backgroundColor: colors.primary,
          width: 56,
          height: 56,
          borderRadius: 28,
          justifyContent: "center",
          alignItems: "center",
          elevation: 8,
          shadowColor: colors.primary,
          shadowOpacity: 0.4,
          shadowRadius: 10,
          shadowOffset: { width: 0, height: 4 },
        }}
        onPress={() => setShowAiModal(true)}
      >
        <Ionicons name="sparkles" size={24} color={colors.onPrimary} />
      </TouchableOpacity>

      <AiHelpdeskModal visible={showAiModal} onClose={() => setShowAiModal(false)} />
    </LinearGradient>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    flex: 1,
  },
  loadingContainer: {
    flex: 1,
    justifyContent: "center",
    alignItems: "center",
    backgroundColor: colors.background,
  },
  content: {
    paddingHorizontal: 20,
    paddingTop: 16,
    paddingBottom: 120,
  },
  bottomSpacing: {
    height: 30,
  },
  syncBanner: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    backgroundColor: colors.yellowBg,
    borderBottomWidth: 1,
    borderBottomColor: colors.border,
    paddingHorizontal: 16,
    paddingVertical: 8,
  },
  syncBannerText: {
    fontSize: 13,
    color: colors.warningText,
    fontWeight: "500",
    flex: 1,
  },
  syncBannerLink: {
    fontSize: 13,
    color: colors.primaryText,
    fontWeight: "700",
    marginLeft: 12,
  },
});
