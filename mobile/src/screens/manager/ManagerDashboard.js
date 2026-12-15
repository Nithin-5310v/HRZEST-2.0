import React, { useCallback, useState } from "react";
import {
  ScrollView,
  StyleSheet,
  View,
  Text,
  RefreshControl,
  ActivityIndicator,
} from "react-native";
import SafeAreaView from "../../components/SafeAreaView";

import AdminHeader from "../../components/admin/AdminHeader";
import PendingApprovalCard from "../../components/admin/PendingApprovalCard";
import { fetchLeaveRequests, fetchResignations, fetchOvertime } from "../../api/client";
import { summarizePendingCounts } from "../../utils/managerStats";
import { useTheme } from "../../store/ThemeContext";
import useLiveRefresh, { formatUpdated } from "../../utils/useLiveRefresh";

// Manager's home screen -- a summary of the three things a manager account
// can actually act on server-side (blueprints/leave.py's
// _LEAVE_APPROVER_ROLES = ("admin", "hr", "manager") gates leave/
// resignation/overtime approval, and nothing else is manager-scoped today).
// Deliberately does not include Employees/Payroll/Settings/Seats & Billing
// -- those are admin/HR-only server-side and a manager token would just
// get 403s from them, so there's nothing to show here.
export default function ManagerDashboard({ navigation }) {
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [counts, setCounts] = useState({ leaves: 0, resignations: 0, overtime: 0, total: 0 });

  const loadCounts = useCallback(async () => {
    try {
      const [leavesRes, resignationsRes, overtimeRes] = await Promise.all([
        fetchLeaveRequests().catch(() => null),
        fetchResignations().catch(() => null),
        fetchOvertime().catch(() => null),
      ]);
      if (!leavesRes && !resignationsRes && !overtimeRes) return false;
      setCounts(
        summarizePendingCounts({
          leaves: leavesRes?.data?.leaves,
          resignations: resignationsRes?.data?.resignations,
          overtime: overtimeRes?.data?.overtime,
        })
      );
      return true;
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  // Reloads on opening the screen and every 30 s while it's open.
  const { lastUpdated, refresh } = useLiveRefresh(loadCounts);

  const onRefresh = () => {
    setRefreshing(true);
    refresh();
  };

  return (
    <SafeAreaView style={styles.container}>
      <AdminHeader title="Manager Dashboard" subtitle="TEAM LEAD" />
      <ScrollView
        contentContainerStyle={styles.content}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={onRefresh} />}
      >
        {loading ? (
          <ActivityIndicator size="large" color={colors.primaryText} style={{ marginTop: 40 }} />
        ) : (
          <>
            {lastUpdated && (
              <Text testID="managerUpdated" style={styles.updatedText}>
                {formatUpdated(lastUpdated)}
              </Text>
            )}
            <Text style={styles.sectionTitle}>Pending Your Approval</Text>
            <PendingApprovalCard
              title="Leave Requests"
              pending={counts.leaves}
              subtitle="Requires your approval"
              icon="document-text-outline"
              color={colors.warningText}
              background={colors.yellowBg}
              onPress={() => navigation.navigate("LeaveRequests")}
            />
            <PendingApprovalCard
              title="Resignations"
              pending={counts.resignations}
              subtitle="Requires your review"
              icon="exit-outline"
              color={colors.dangerText}
              background={colors.redBg}
              onPress={() => navigation.navigate("Resignations")}
            />
            <PendingApprovalCard
              title="Overtime & Comp-Off"
              pending={counts.overtime}
              subtitle="Requires your approval"
              icon="time-outline"
              color={colors.primaryText}
              background={colors.blueBg}
              onPress={() => navigation.navigate("CompOff")}
            />
            {counts.total === 0 && (
              <View style={styles.emptyState}>
                <Text style={styles.emptyStateText}>You're all caught up -- nothing pending approval.</Text>
              </View>
            )}
          </>
        )}
      </ScrollView>
    </SafeAreaView>
  );
}

const makeStyles = (colors) =>
  StyleSheet.create({
    updatedText: { fontSize: 11, color: colors.textLight, textAlign: "right", marginTop: 4, marginBottom: 2 },
    container: { flex: 1, backgroundColor: colors.background },
    content: { padding: 16, paddingBottom: 32 },
    sectionTitle: {
      fontSize: 13,
      fontWeight: "800",
      color: colors.textLight,
      letterSpacing: 0.8,
      textTransform: "uppercase",
      marginBottom: 12,
    },
    emptyState: {
      alignItems: "center",
      paddingVertical: 24,
    },
    emptyStateText: {
      color: colors.textLight,
      fontSize: 13,
      fontWeight: "600",
      textAlign: "center",
    },
  });
