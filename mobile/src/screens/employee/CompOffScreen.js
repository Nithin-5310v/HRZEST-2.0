import React from "react";
import {
  ScrollView,
  StyleSheet,
  RefreshControl,
} from "react-native";
import { LinearGradient } from "expo-linear-gradient";
import { fetchMyOvertime, fetchEmployeeProfile, fetchEmployeeCompOff } from "../../api/client";
import { useAuth } from "../../store/AuthContext";
import { useTheme } from "../../store/ThemeContext";

import CompOffHeaderCard from "../../components/compoff/CompOffHeaderCard";
import CompOffStatsGrid from "../../components/compoff/CompOffStatsGrid";
import CompOffInfoCard from "../../components/compoff/CompOffInfoCard";
import OvertimeHistoryCard from "../../components/compoff/OvertimeHistoryCard";
import RequestOvertimeCard from "../../components/compoff/RequestOvertimeCard";
import ApplyCompOffCard from "../../components/compoff/ApplyCompOffCard";
import ProfileHeader from "../../components/profile/ProfileHeader";
import { reportError } from "../../utils/crashReporting";

export default function CompOffScreen() {
  const { user } = useAuth();
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(), []);
  const [refreshing, setRefreshing] = React.useState(false);
  const [overtimeRecords, setOvertimeRecords] = React.useState([]);
  // Whom a request goes to and the From-To the form starts at (my_overtime).
  const [requestInfo, setRequestInfo] = React.useState({});
  const [profile, setProfile] = React.useState(null);
  // Balance, rules and comp-off leave as the website's comp-off page shows them.
  const [compoff, setCompoff] = React.useState(null);

  const load = async () => {
    try {
      const [otRes, profRes, coRes] = await Promise.all([
        fetchMyOvertime(),
        fetchEmployeeProfile().catch(() => null),
        fetchEmployeeCompOff().catch(() => null),
      ]);
      if (coRes?.data?.ok) setCompoff(coRes.data);
      if (otRes?.data?.ok && Array.isArray(otRes.data.records)) {
        setOvertimeRecords(otRes.data.records);
        setRequestInfo({
          approver: otRes.data.approver,
          defaultStart: otRes.data.default_start,
          defaultEnd: otRes.data.default_end,
        });
      }
      if (profRes?.data?.ok && profRes?.data?.profile) {
        setProfile(profRes.data.profile);
      }
    } catch (e) { reportError(e, { where: "CompOffScreen" }); }
  };

  React.useEffect(() => {
    load();
  }, []);

  const onRefresh = async () => {
    setRefreshing(true);
    await load();
    setRefreshing(false);
  };

  // "--" only until /api/employee/compoff answers (or on an older server).
  const days = (v) => (compoff && v != null ? Number(v).toFixed(1) : "--");
  const totalOtHours = (
    overtimeRecords.reduce((sum, r) => sum + (r.ot_minutes || 0), 0) / 60
  ).toFixed(1);

  // Map the real /api/employee/my_overtime shape onto what
  // OvertimeHistoryCard renders. It also displays "Comp-off Earned" and
  // "Approved By" -- neither exists in this API response, so those cells
  // are left blank rather than filled with invented values.
  const historyItems = overtimeRecords.map((r) => ({
    ...r,
    day: r.date ? new Date(r.date).toLocaleDateString("en-US", { weekday: "short" }) : "",
    hours: r.ot_minutes ? (r.ot_minutes / 60).toFixed(1)
      : (r.self_requested ? "Not worked yet" : "0.0"),
    asked: r.start && r.end ? `${r.start}-${r.end}`
      : (r.requested_minutes ? `${(r.requested_minutes / 60).toFixed(1)} h` : ""),
  }));

  return (
  <LinearGradient
    colors={colors.screenGradient}
    style={styles.container}
  >

    <ProfileHeader title="Comp-Off Requests" subtitle="EMPLOYEE PORTAL" />

    <ScrollView
      showsVerticalScrollIndicator={false}
      contentContainerStyle={styles.content}
      refreshControl={
        <RefreshControl refreshing={refreshing} onRefresh={onRefresh} />
      }
    >

      <CompOffHeaderCard
        employeeName={profile?.name || user?.name}
        designation={profile?.role}
        department={profile?.department}
        availableDays={days(compoff?.available_days)}
      />

      <CompOffStatsGrid
        otHours={totalOtHours}
        availableDays={days(compoff?.available_days)}
        usedDays={days(compoff?.used_days)}
        earnedDays={days(compoff?.earned_days)}
      />

      <CompOffInfoCard
        minOtMinutes={compoff?.min_ot_minutes ?? 120}
        minutesPerDay={compoff?.minutes_per_day ?? 480}
      />

      <ApplyCompOffCard
        availableDays={compoff?.available_days ?? 0}
        leaveTypeId={compoff?.compoff_leave_type_id}
        leaves={compoff?.leaves || []}
        onSubmitted={onRefresh}
      />

      <RequestOvertimeCard
        approver={requestInfo.approver}
        defaultStart={requestInfo.defaultStart}
        defaultEnd={requestInfo.defaultEnd}
        onSubmitted={onRefresh}
      />

      <OvertimeHistoryCard
        records={historyItems}
      />

    </ScrollView>

  </LinearGradient>
);
}

const makeStyles = () => StyleSheet.create({
  container: {
    flex: 1,
  },

  content: {
  paddingHorizontal: 18,
  paddingTop: 0,
  paddingBottom: 120,
},
});
