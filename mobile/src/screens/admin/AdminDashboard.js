import React, { useEffect, useState } from "react";
import {
  View,
  Text,
  StyleSheet,
  ScrollView,
  TouchableOpacity,
  Modal,
  FlatList,
  RefreshControl,
} from "react-native";
import SafeAreaView from "../../components/SafeAreaView";

import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";

import AdminHeader from "../../components/admin/AdminHeader";
import AdminSearchBar from "../../components/admin/AdminSearchBar";
import DashboardHeroCard from "../../components/admin/DashboardHeroCard";
import AttendanceOverviewCard from "../../components/admin/AttendanceOverviewCard";
import QuickActionGrid from "../../components/admin/QuickActionGrid";
import PendingApprovalCard from "../../components/admin/PendingApprovalCard";
import AnalyticsOverviewCard from "../../components/admin/AnalyticsOverviewCard";
import AnnouncementCard from "../../components/admin/AnnouncementCard";
import RecentActivityList from "../../components/admin/RecentActivityList";
import RegistrationChecklistCard from "../../components/admin/RegistrationChecklistCard";
import AiChatModal from "../../components/AiChatModal";

import { fetchDashboard, searchAdmin } from "../../api/client";
import { matchPages, searchTarget } from "../../navigation/adminMenu";
import { useAuth } from "../../store/AuthContext";
import { useTheme } from "../../store/ThemeContext";
import useLiveRefresh, { formatUpdated } from "../../utils/useLiveRefresh";
import { reportError } from "../../utils/crashReporting";

const SEARCH_ICONS = { page: "open-outline", employee: "person-outline", ticket: "help-buoy-outline",
  leave: "calendar-outline" };

export default function AdminDashboard({ navigation }) {
  const { user, updateUser } = useAuth();
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const [search, setSearch] = useState("");
  const [dashboardData, setDashboardData] = useState(null);
  const [totalEmpsCount, setTotalEmpsCount] = useState(0);
  const [announcementModalVisible, setAnnouncementModalVisible] = useState(false);
  const [activityModalVisible, setActivityModalVisible] = useState(false);
  const [showAiModal, setShowAiModal] = useState(false);
  const [verification, setVerification] = useState(null);

  const [refreshing, setRefreshing] = useState(false);
  const [searchResults, setSearchResults] = useState([]);

  // The search box, as on the website: matching pages straight away, then
  // employees, tickets and leave requests from the server (what this role
  // may see), a moment after typing stops.
  useEffect(() => {
    const q = search.trim();
    if (q.length < 2) {
      setSearchResults([]);
      return undefined;
    }
    let cancelled = false;
    const timer = setTimeout(async () => {
      try {
        const res = await searchAdmin(q);
        if (!cancelled) setSearchResults(Array.isArray(res?.data?.results) ? res.data.results : []);
      } catch (_) {
        if (!cancelled) setSearchResults([]);
      }
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [search]);
  const pageMatches = matchPages(search, user);
  const shownResults = [...pageMatches, ...searchResults];
  const openResult = (result) => {
    const target = searchTarget(result);
    if (!target) return;
    setSearch("");
    navigation.navigate(target.route, target.params);
  };

  const loadDashboard = async () => {
    let ok = false;
    try {
      const res = await fetchDashboard().catch(() => null);
      if (res?.data) {
        ok = true;
        setDashboardData(res.data);
        // Only on a change: updateUser writes secure storage, and this
        // runs every 30 seconds.
        if (res.data.company_name && updateUser && res.data.company_name !== user?.company) {
          updateUser({ company: res.data.company_name });
        }
        setTotalEmpsCount(res.data.total_employees || 0);
      }
    } catch (e) { reportError(e, { where: "AdminDashboard" }); }
    return ok;
  };

  // Today's check-ins (present / late / absent) stay current: reloads on
  // opening the screen, every 30 s while it's open, and on pull-down.
  const { lastUpdated, refresh } = useLiveRefresh(loadDashboard);
  const onRefresh = async () => {
    setRefreshing(true);
    await refresh();
    setRefreshing(false);
  };

  const totalEmps = (totalEmpsCount || dashboardData?.total_employees) ?? dashboardData?.total ?? dashboardData?.employees_count ?? 0;
  const presentEmps = dashboardData?.present ?? dashboardData?.present_count ?? 0;
  const absentEmps = dashboardData?.absent ?? dashboardData?.absent_count ?? 0;
  const lateEmps = dashboardData?.late ?? dashboardData?.late_count ?? 0;
  const leaveEmps = dashboardData?.on_leave ?? 0;
  const pendingLeaves = dashboardData?.pending_leaves ?? 0;
  // null = this role has no Overtime access (the card stays hidden).
  const pendingOt = dashboardData?.pending_ot;
  const pendingResignations = dashboardData?.pending_resignations ?? 0;
  const pendingTickets = dashboardData?.pending_tickets ?? 0;
  const activities = (dashboardData?.recent_activities || []).map((a) => ({
    ...a, icon: "time-outline", color: colors.primaryText, bg: colors.blueBg,
  }));

  const attendancePct = totalEmps > 0 ? Math.round((presentEmps / totalEmps) * 100) + "%" : "0%";

  return (
    <LinearGradient colors={[colors.screenGradient[0], colors.screenGradient[1]]} style={styles.container}>
      <SafeAreaView style={styles.container}>
        <AdminHeader title="Admin Dashboard" navigation={navigation} />

        <ScrollView
          style={styles.container}
          contentContainerStyle={styles.content}
          showsVerticalScrollIndicator={false}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={onRefresh} />}
        >
          {lastUpdated && (
            <Text testID="dashboardUpdated" style={styles.updatedText}>
              {formatUpdated(lastUpdated)}
            </Text>
          )}
          <DashboardHeroCard
            adminName={user?.name || dashboardData?.admin_name || "Administrator"}
            company={user?.company || dashboardData?.company_name || "Workforce Portal"}
            present={presentEmps}
            totalEmployees={totalEmps}
            attendance={attendancePct}
            extraValue={String(lateEmps)}
            extraLabel="Late"
            profileImage={user?.logo || dashboardData?.company_logo}
            verification={verification}
          />

          <RegistrationChecklistCard navigation={navigation} onVerification={setVerification} />

          <AdminSearchBar
            value={search}
            onChangeText={setSearch}
            placeholder="Search employees or features..."
            onFilterPress={() => navigation.navigate("Employees")}
            onClear={() => setSearch("")}
          />
          {search.trim().length >= 2 ? (
            <View style={styles.searchResults} testID="dashboard-search-results">
              {shownResults.length === 0 ? (
                <Text style={styles.searchEmpty}>No matches for "{search.trim()}"</Text>
              ) : shownResults.map((r) => (
                <TouchableOpacity key={`${r.type}-${r.id}`} accessibilityRole="button" style={styles.searchRow}
                  onPress={() => openResult(r)}>
                  <Ionicons name={SEARCH_ICONS[r.type] || "search"} size={18} color={colors.primaryText} />
                  <View style={{ flex: 1, marginLeft: 10 }}>
                    <Text style={styles.searchLabel} numberOfLines={1}>{r.label}</Text>
                    {r.sub ? <Text style={styles.searchSub} numberOfLines={1}>{r.sub}</Text> : null}
                  </View>
                  <Ionicons name="chevron-forward" size={16} color={colors.textLight} />
                </TouchableOpacity>
              ))}
            </View>
          ) : null}

          <View style={styles.sectionSpacing} />

          <AttendanceOverviewCard
            present={presentEmps}
            absent={absentEmps}
            late={lateEmps}
            onLeave={leaveEmps}
            navigation={navigation}
          />

          <QuickActionGrid navigation={navigation} />

          {/* Pending Leave Approval Card */}
          <PendingApprovalCard
            title="Leave Requests"
            pending={pendingLeaves}
            subtitle={pendingLeaves > 0 ? "Requires your approval" : "No pending approvals"}
            icon="document-text-outline"
            color={colors.warningText}
            background={colors.yellowBg}
            onPress={() => navigation.navigate("LeaveRequests")}
          />

          {/* The website dashboard's other pending figures */}
          {pendingOt != null ? (
            <PendingApprovalCard
              title="Overtime Requests"
              pending={pendingOt}
              subtitle={pendingOt > 0 ? "Waiting for a decision" : "No pending overtime"}
              icon="timer-outline"
              color={colors.purple}
              background={colors.purpleBg}
              onPress={() => navigation.navigate("CompOff")}
            />
          ) : null}
          {pendingResignations > 0 ? (
            <PendingApprovalCard
              title="Resignations"
              pending={pendingResignations}
              subtitle="Waiting for a decision"
              icon="exit-outline"
              color={colors.dangerText}
              background={colors.redBg}
              onPress={() => navigation.navigate("Resignations")}
            />
          ) : null}
          {pendingTickets > 0 ? (
            <PendingApprovalCard
              title="Open Tickets"
              pending={pendingTickets}
              subtitle="Open or in progress"
              icon="help-buoy-outline"
              color={colors.infoText}
              background={colors.blueBg}
              onPress={() => navigation.navigate("Tickets")}
            />
          ) : null}

          <AnalyticsOverviewCard navigation={navigation} />

          {/* Announcements Card with Working View All */}
          <AnnouncementCard
            announcements={dashboardData?.announcements || []}
            onViewAll={() => setAnnouncementModalVisible(true)}
          />

          <RecentActivityList
            activities={activities.slice(0, 3)}
            onViewAll={() => setActivityModalVisible(true)}
          />

          <View style={styles.bottomSpacing} />
        </ScrollView>

        {/* Announcements Modal */}
        <Modal
          visible={announcementModalVisible}
          animationType="slide"
          transparent={true}
          onRequestClose={() => setAnnouncementModalVisible(false)}
        >
          <View style={styles.modalOverlay}>
            <View style={styles.modalContent}>
              <View style={styles.modalHeader}>
                <View style={{ flexDirection: "row", alignItems: "center" }}>
                  <Ionicons name="megaphone" size={22} color={colors.primaryText} />
                  <Text style={styles.modalTitle}>Company Announcements</Text>
                </View>
                <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close"
                  style={styles.closeBtn}
                  onPress={() => setAnnouncementModalVisible(false)}
                >
                  <Ionicons name="close" size={20} color={colors.text} />
                </TouchableOpacity>
              </View>

              <FlatList
                data={dashboardData?.announcements || []}
                keyExtractor={(item, index) => item.id || String(index)}
                showsVerticalScrollIndicator={false}
                ListEmptyComponent={
                  <View style={{ padding: 24, alignItems: "center" }}>
                    <Ionicons name="notifications-off-outline" size={36} color={colors.textLight} />
                    <Text style={{ fontSize: 14, fontWeight: "600", color: colors.textSecondary, marginTop: 8 }}>
                      No Company Announcements Yet
                    </Text>
                  </View>
                }
                renderItem={({ item }) => (
                  <View style={styles.announcementItem}>
                    <View style={[styles.itemIconBox, { backgroundColor: item.bg || colors.blueBg }]}>
                      <Ionicons name={item.icon || "megaphone-outline"} size={22} color={item.color || colors.primaryText} />
                    </View>
                    <View style={{ flex: 1, marginLeft: 14 }}>
                      <View style={styles.itemMetaRow}>
                        <Text style={styles.itemTitle}>{item.title}</Text>
                        {item.category ? (
                          <View style={[styles.categoryBadge, { backgroundColor: item.bg || colors.blueBg }]}>
                            <Text style={[styles.categoryText, { color: item.color || colors.primaryText }]}>
                              {item.category}
                            </Text>
                          </View>
                        ) : null}
                      </View>
                      <Text style={styles.itemMsg}>{item.message}</Text>
                      {item.date ? <Text style={styles.itemDate}>📅 {item.date}</Text> : null}
                    </View>
                  </View>
                )}
              />
            </View>
          </View>
        </Modal>

        {/* System Recent Activity & Audit Logs Modal */}
        <Modal
          visible={activityModalVisible}
          animationType="slide"
          transparent={true}
          onRequestClose={() => setActivityModalVisible(false)}
        >
          <View style={styles.modalOverlay}>
            <View style={styles.modalContent}>
              <View style={styles.modalHeader}>
                <View style={{ flexDirection: "row", alignItems: "center" }}>
                  <Ionicons name="time" size={22} color={colors.primaryText} />
                  <Text style={styles.modalTitle}>System Activity & Audit Logs</Text>
                </View>
                <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close"
                  style={styles.closeBtn}
                  onPress={() => setActivityModalVisible(false)}
                >
                  <Ionicons name="close" size={20} color={colors.text} />
                </TouchableOpacity>
              </View>

              <FlatList
                data={dashboardData?.recent_activities || []}
                keyExtractor={(item, index) => item.id || String(index)}
                showsVerticalScrollIndicator={false}
                ListEmptyComponent={
                  <View style={{ padding: 24, alignItems: "center" }}>
                    <Ionicons name="time-outline" size={36} color={colors.textLight} />
                    <Text style={{ fontSize: 14, fontWeight: "600", color: colors.textSecondary, marginTop: 8 }}>
                      No System Activities Logged Yet
                    </Text>
                  </View>
                }
                renderItem={({ item }) => (
                  <View style={styles.announcementItem}>
                    <View style={[styles.itemIconBox, { backgroundColor: colors.surfaceAlt }]}>
                      <Ionicons name={item.icon || "list"} size={20} color={item.color || colors.primaryText} />
                    </View>
                    <View style={{ flex: 1, marginLeft: 14 }}>
                      <Text style={styles.itemTitle}>{item.title}</Text>
                      <Text style={styles.itemMsg}>{item.description || item.subtitle || "System activity event"}</Text>
                      {item.time ? <Text style={styles.itemDate}>⏱ {item.time}</Text> : null}
                    </View>
                  </View>
                )}
              />
            </View>
          </View>
        </Modal>

        {/* Floating AI HR Assistant Button */}
        <TouchableOpacity accessibilityRole="button"
          activeOpacity={0.9}
          style={{
            position: "absolute",
            bottom: 24,
            right: 20,
            width: 54,
            height: 54,
            borderRadius: 27,
            backgroundColor: colors.primary,
            justifyContent: "center",
            alignItems: "center",
            elevation: 8,
            shadowColor: "#1D4ED8",
            shadowOpacity: 0.4,
            shadowRadius: 10,
            shadowOffset: { width: 0, height: 4 },
          }}
          onPress={() => setShowAiModal(true)}
        >
          <Ionicons name="sparkles" size={24} color={colors.onPrimary} />
        </TouchableOpacity>

        <AiChatModal visible={showAiModal} onClose={() => setShowAiModal(false)} />
      </SafeAreaView>
    </LinearGradient>
  );
}


const makeStyles = (colors) => StyleSheet.create({
  searchResults: {
    backgroundColor: colors.card, borderRadius: 14, borderWidth: 1, borderColor: colors.border,
    marginTop: 8, paddingVertical: 4,
  },
  searchRow: { flexDirection: "row", alignItems: "center", paddingHorizontal: 14, paddingVertical: 10 },
  searchLabel: { fontSize: 14, fontWeight: "700", color: colors.text },
  searchSub: { fontSize: 12, color: colors.textSecondary, marginTop: 1 },
  searchEmpty: { fontSize: 13, color: colors.textSecondary, padding: 14 },
  updatedText: { fontSize: 11, color: colors.textLight, textAlign: "right", marginTop: 4, marginBottom: 2 },
  container: {
    flex: 1,
  },
  content: {
    paddingHorizontal: 20,
    paddingBottom: 120,
  },
  sectionSpacing: {
    height: 16,
  },
  bottomSpacing: {
    height: 40,
  },
  modalOverlay: {
    flex: 1,
    backgroundColor: colors.overlay,
    justifyContent: "flex-end",
  },
  modalContent: {
    backgroundColor: colors.card,
    borderTopLeftRadius: 26,
    borderTopRightRadius: 26,
    maxHeight: "82%",
    padding: 20,
  },
  modalHeader: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 18,
    paddingBottom: 12,
    borderBottomWidth: 1,
    borderBottomColor: colors.border,
  },
  modalTitle: {
    fontSize: 15,
    fontWeight: "800",
    color: colors.text,
    marginLeft: 10,
  },
  closeBtn: {
    width: 34,
    height: 34,
    borderRadius: 17,
    backgroundColor: colors.surfaceAlt,
    justifyContent: "center",
    alignItems: "center",
  },
  announcementItem: {
    flexDirection: "row",
    backgroundColor: colors.background,
    borderRadius: 18,
    padding: 16,
    marginBottom: 12,
    borderWidth: 1,
    borderColor: colors.border,
  },
  itemIconBox: {
    width: 44,
    height: 44,
    borderRadius: 14,
    justifyContent: "center",
    alignItems: "center",
  },
  itemMetaRow: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "flex-start",
  },
  itemTitle: {
    flex: 1,
    fontSize: 13,
    fontWeight: "700",
    color: colors.text,
    marginRight: 6,
  },
  categoryBadge: {
    paddingHorizontal: 8,
    paddingVertical: 2,
    borderRadius: 8,
  },
  categoryText: {
    fontSize: 10,
    fontWeight: "800",
  },
  itemMsg: {
    marginTop: 6,
    fontSize: 12,
    color: colors.textSecondary,
    lineHeight: 17,
  },
  itemDate: {
    marginTop: 8,
    fontSize: 11,
    color: colors.textLight,
    fontWeight: "600",
  },
});