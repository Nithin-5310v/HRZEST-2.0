import React, { useState, useCallback } from "react";
import {
  ScrollView,
  StyleSheet,
  View,
  Text,
  TouchableOpacity,
  TextInput,
  Alert,
  RefreshControl,
  ActivityIndicator,
} from "react-native";
import SafeAreaView from "../../components/SafeAreaView";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";
import { useFocusEffect } from "@react-navigation/native";

import AdminHeader from "../../components/admin/AdminHeader";
import AdminSearchBar from "../../components/admin/AdminSearchBar";
import { fetchAllTickets, ticketAction } from "../../api/client";
import { useTheme } from "../../store/ThemeContext";
import { useAuth } from "../../store/AuthContext";
import { canAccess } from "../../utils/access";

import { errorMessage } from "../../api/errors";
const STATUSES = ["Open", "In Progress", "Resolved", "Closed"];

const getStatusBadge = (status, colors) => {
  switch (status) {
    case "Open":
      return { bg: colors.blueBg, color: colors.primaryText, icon: "help-circle-outline" };
    case "In Progress":
      return { bg: colors.yellowBg, color: colors.analytics, icon: "time-outline" };
    case "Resolved":
      return { bg: colors.greenBg, color: colors.successText, icon: "checkmark-circle-outline" };
    case "Closed":
      return { bg: colors.surfaceAlt, color: colors.textSecondary, icon: "archive-outline" };
    default:
      return { bg: colors.surfaceAlt, color: colors.textSecondary, icon: "ellipse-outline" };
  }
};

const getPriorityBadge = (priority, colors) => {
  switch (priority) {
    case "High":
      return { bg: colors.redBg, color: colors.dangerText, label: "High Priority" };
    case "Low":
      return { bg: colors.surfaceAlt, color: colors.textSecondary, label: "Low" };
    default:
      return { bg: colors.yellowBg, color: colors.warningText, label: "Medium" };
  }
};

function TicketCard({ ticket, onUpdate, canEdit = true }) {
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const [expanded, setExpanded] = useState(false);
  const [status, setStatus] = useState(ticket.status || "Open");
  const [response, setResponse] = useState(ticket.admin_response || "");
  const [saving, setSaving] = useState(false);

  const save = async () => {
    // Like the website: a status change alone is fine; a reply is also emailed.
    if (!response.trim() && status === (ticket.status || "Open")) {
      Alert.alert("Nothing to save", "Change the status or write a reply for the employee.");
      return;
    }
    setSaving(true);
    try {
      const res = await ticketAction(ticket.id, status, response);
      if (res && res.data && res.data.ok) {
        Alert.alert("Updated", res.data.msg || `Ticket #${ticket.id} has been updated.`);
        onUpdate();
      } else {
        Alert.alert("Error", res?.data?.msg || "Failed to update ticket.");
      }
    } catch (e) {
      Alert.alert("Error", errorMessage(e, "Failed to update ticket. Check your connection."));
    } finally {
      setSaving(false);
    }
  };

  const statusBadge = getStatusBadge(ticket.status, colors);
  const priorityBadge = getPriorityBadge(ticket.priority, colors);

  return (
    <View style={styles.card}>
      {/* Card Header Tap Area */}
      <TouchableOpacity accessibilityRole="button"
        activeOpacity={0.7}
        onPress={() => setExpanded((e) => !e)}
        style={styles.cardHeader}
      >
        <View style={styles.topMetaRow}>
          <View style={styles.ticketIdBadge}>
            <Text style={styles.ticketIdText}>#{ticket.id}</Text>
          </View>
          <View style={[styles.priorityBadge, { backgroundColor: priorityBadge.bg }]}>
            <Text style={[styles.priorityText, { color: priorityBadge.color }]}>
              {priorityBadge.label}
            </Text>
          </View>
          <View style={[styles.statusBadge, { backgroundColor: statusBadge.bg }]}>
            <Ionicons name={statusBadge.icon} size={12} color={statusBadge.color} style={{ marginRight: 4 }} />
            <Text style={[styles.statusText, { color: statusBadge.color }]}>
              {ticket.status}
            </Text>
          </View>
        </View>

        <Text style={styles.subjectText}>{ticket.subject}</Text>

        <View style={styles.metaRow}>
          <Ionicons name="person-outline" size={13} color={colors.textSecondary} />
          <Text style={styles.metaText}>
            {ticket.name || "Employee"} ({ticket.employee_id || "EMP"})
          </Text>
          {!!ticket.category && (
            <>
              <Text style={styles.dot}>•</Text>
              <Text style={styles.categoryText}>{ticket.category}</Text>
            </>
          )}
        </View>

        <View style={styles.bottomMetaRow}>
          <Text style={styles.dateText}>
            Submitted {ticket.created_at?.slice(0, 16) || "Recently"}
          </Text>
          <View style={styles.expandToggle}>
            <Text style={styles.expandToggleText}>{expanded ? "Hide Details" : "View & Respond"}</Text>
            <Ionicons
              name={expanded ? "chevron-up" : "chevron-down"}
              size={14}
              color={colors.primaryText}
              style={{ marginLeft: 2 }}
            />
          </View>
        </View>
      </TouchableOpacity>

      {/* Expanded Accordion Body */}
      {expanded && (
        <View style={styles.expandedBody}>
          {/* Description */}
          <Text style={styles.sectionLabel}>DESCRIPTION</Text>
          <View style={styles.descBox}>
            <Text style={styles.descText}>{ticket.description || "No description provided."}</Text>
          </View>

          {/* Existing Response */}
          {!!ticket.admin_response && (
            <View style={styles.existingResponseBox}>
              <Text style={styles.responseLabel}>PREVIOUS RESPONSE</Text>
              <Text style={styles.responseText}>{ticket.admin_response}</Text>
            </View>
          )}

          {/* Tickets edit access (Roles & Access) can reply; view can only read. */}
          {canEdit && (<>
          {/* Status Chips */}
          <Text style={styles.sectionLabel}>UPDATE STATUS</Text>
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.statusChipsRow}
          >
            {STATUSES.map((s) => {
              const active = status === s;
              return (
                <TouchableOpacity accessibilityRole="button"
                  key={s}
                  activeOpacity={0.7}
                  style={[styles.chip, active && styles.chipActive]}
                  onPress={() => setStatus(s)}
                >
                  <Text style={[styles.chipText, active && styles.chipTextActive]}>
                    {s}
                  </Text>
                </TouchableOpacity>
              );
            })}
          </ScrollView>

          {/* Admin Response Input */}
          <Text style={styles.sectionLabel}>ADMIN RESPONSE</Text>
          <TextInput
            style={styles.responseInput}
            value={response}
            onChangeText={setResponse}
            placeholder="Write a clear resolution or update for the employee..."
            placeholderTextColor={colors.placeholder}
            multiline
            numberOfLines={3}
          />

          {/* Save Button */}
          <TouchableOpacity accessibilityRole="button"
            activeOpacity={0.8}
            style={styles.btnSave}
            onPress={save}
            disabled={saving}
          >
            {saving ? (
              <ActivityIndicator size="small" color={colors.onPrimary} />
            ) : (
              <>
                <Ionicons name="checkmark-circle" size={18} color={colors.onPrimary} style={{ marginRight: 6 }} />
                <Text style={styles.btnSaveText}>Save & Send Response</Text>
              </>
            )}
          </TouchableOpacity>
          </>)}
        </View>
      )}
    </View>
  );
}

export default function AdminTicketsScreen() {
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const { user } = useAuth();
  const canEdit = canAccess(user, "tickets", "edit", true);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState("All");
  const [tickets, setTickets] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);

  const loadData = useCallback(async () => {
    try {
      const res = await fetchAllTickets();
      if (res && res.data && Array.isArray(res.data.tickets)) {
        setTickets(res.data.tickets);
      } else {
        setTickets([]);
      }
    } catch (_) {
      setTickets([]);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useFocusEffect(
    useCallback(() => {
      loadData();
    }, [loadData])
  );

  const filtered = tickets.filter((t) => {
    const subj = (t.subject || "").toLowerCase();
    const name = (t.name || "").toLowerCase();
    const empId = (t.employee_id || "").toLowerCase();
    const desc = (t.description || "").toLowerCase();
    const q = search.toLowerCase();

    const matchesSearch = subj.includes(q) || name.includes(q) || empId.includes(q) || desc.includes(q);
    const matchesFilter = filter === "All" || t.status === filter;

    return matchesSearch && matchesFilter;
  });

  const openCount = tickets.filter((t) => t.status === "Open").length;
  const inProgCount = tickets.filter((t) => t.status === "In Progress").length;
  const resolvedCount = tickets.filter((t) => t.status === "Resolved" || t.status === "Closed").length;

  return (
    <LinearGradient colors={colors.screenGradient} style={styles.container}>
      <SafeAreaView style={{ flex: 1 }}>
        <AdminHeader title="Support Tickets" subtitle="HELP DESK" />

        <ScrollView
          showsVerticalScrollIndicator={false}
          contentContainerStyle={styles.content}
          refreshControl={
            <RefreshControl
              refreshing={refreshing}
              onRefresh={() => {
                setRefreshing(true);
                loadData();
              }}
              tintColor={colors.primaryText}
            />
          }
        >
          {/* Stats Metric Row */}
          <View style={styles.statsRow}>
            <View style={[styles.statCard, { borderLeftColor: colors.primaryText }]}>
              <Text style={styles.statNumber}>{openCount}</Text>
              <Text style={styles.statLabel}>Open</Text>
            </View>

            <View style={[styles.statCard, { borderLeftColor: colors.analytics }]}>
              <Text style={styles.statNumber}>{inProgCount}</Text>
              <Text style={styles.statLabel}>In Progress</Text>
            </View>

            <View style={[styles.statCard, { borderLeftColor: colors.successText }]}>
              <Text style={styles.statNumber}>{resolvedCount}</Text>
              <Text style={styles.statLabel}>Resolved</Text>
            </View>
          </View>

          {/* Search Bar */}
          <AdminSearchBar
            value={search}
            onChangeText={setSearch}
            placeholder="Search by ticket #, employee, subject..."
          />

          {/* Segment Filter Tabs */}
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.filterScroll}
          >
            {["All", "Open", "In Progress", "Resolved", "Closed"].map((f) => {
              const active = filter === f;
              return (
                <TouchableOpacity accessibilityRole="button"
                  key={f}
                  activeOpacity={0.7}
                  style={[styles.filterChip, active && styles.filterChipActive]}
                  onPress={() => setFilter(f)}
                >
                  <Text style={[styles.filterChipText, active && styles.filterChipTextActive]}>
                    {f}
                  </Text>
                </TouchableOpacity>
              );
            })}
          </ScrollView>

          {/* Tickets List */}
          {loading ? (
            <View style={styles.loadingBox}>
              <ActivityIndicator size="large" color={colors.primaryText} />
              <Text style={styles.loadingText}>Loading support tickets...</Text>
            </View>
          ) : filtered.length === 0 ? (
            <View style={styles.emptyCard}>
              <Ionicons name="ticket-outline" size={48} color={colors.textLight} />
              <Text style={styles.emptyTitle}>No Support Tickets</Text>
              <Text style={styles.emptySubtitle}>
                {search ? "No tickets match your search parameters." : "There are currently no tickets in this view."}
              </Text>
            </View>
          ) : (
            filtered.map((ticket) => (
              <TicketCard key={ticket.id} ticket={ticket} onUpdate={loadData} canEdit={canEdit} />
            ))
          )}
        </ScrollView>
      </SafeAreaView>
    </LinearGradient>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    flex: 1,
  },
  content: {
    padding: 16,
    paddingBottom: 90,
  },
  statsRow: {
    flexDirection: "row",
    gap: 10,
    marginBottom: 16,
  },
  statCard: {
    flex: 1,
    backgroundColor: colors.card,
    borderRadius: 14,
    padding: 12,
    borderLeftWidth: 4,
    shadowColor: colors.shadow,
    shadowOpacity: 0.04,
    shadowRadius: 6,
    shadowOffset: { width: 0, height: 2 },
    elevation: 2,
  },
  statNumber: {
    fontSize: 20,
    fontWeight: "800",
    color: colors.text,
  },
  statLabel: {
    fontSize: 11,
    fontWeight: "600",
    color: colors.textSecondary,
    marginTop: 2,
  },
  filterScroll: {
    flexDirection: "row",
    gap: 8,
    marginBottom: 16,
  },
  filterChip: {
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 10,
    backgroundColor: colors.border,
  },
  filterChipActive: {
    backgroundColor: colors.primary,
  },
  filterChipText: {
    fontSize: 12,
    fontWeight: "600",
    color: colors.textSecondary,
  },
  filterChipTextActive: {
    color: colors.onPrimary,
    fontWeight: "700",
  },
  loadingBox: {
    padding: 40,
    alignItems: "center",
  },
  loadingText: {
    marginTop: 10,
    fontSize: 13,
    color: colors.textSecondary,
  },
  emptyCard: {
    backgroundColor: colors.card,
    borderRadius: 16,
    padding: 36,
    alignItems: "center",
    borderWidth: 1,
    borderColor: colors.border,
    marginTop: 10,
  },
  emptyTitle: {
    fontSize: 16,
    fontWeight: "700",
    color: colors.text,
    marginTop: 12,
  },
  emptySubtitle: {
    fontSize: 13,
    color: colors.textSecondary,
    textAlign: "center",
    marginTop: 4,
  },
  card: {
    backgroundColor: colors.card,
    borderRadius: 16,
    padding: 16,
    marginBottom: 14,
    borderWidth: 1,
    borderColor: colors.border,
    shadowColor: colors.shadow,
    shadowOpacity: 0.04,
    shadowRadius: 8,
    shadowOffset: { width: 0, height: 3 },
    elevation: 2,
  },
  cardHeader: {
    width: "100%",
  },
  topMetaRow: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    marginBottom: 8,
  },
  ticketIdBadge: {
    backgroundColor: colors.surfaceAlt,
    paddingHorizontal: 6,
    paddingVertical: 2,
    borderRadius: 6,
  },
  ticketIdText: {
    fontSize: 11,
    fontWeight: "800",
    color: colors.textSecondary,
  },
  priorityBadge: {
    paddingHorizontal: 6,
    paddingVertical: 2,
    borderRadius: 6,
  },
  priorityText: {
    fontSize: 10,
    fontWeight: "700",
  },
  statusBadge: {
    marginLeft: "auto",
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 8,
  },
  statusText: {
    fontSize: 11,
    fontWeight: "700",
  },
  subjectText: {
    fontSize: 16,
    fontWeight: "700",
    color: colors.text,
    lineHeight: 22,
    marginBottom: 6,
  },
  metaRow: {
    flexDirection: "row",
    alignItems: "center",
    marginBottom: 8,
  },
  metaText: {
    fontSize: 12,
    color: colors.textSecondary,
    fontWeight: "500",
    marginLeft: 4,
  },
  dot: {
    marginHorizontal: 6,
    color: colors.textLight,
  },
  categoryText: {
    fontSize: 12,
    fontWeight: "600",
    color: colors.primaryText,
  },
  bottomMetaRow: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginTop: 4,
  },
  dateText: {
    fontSize: 11,
    color: colors.textSecondary,
  },
  expandToggle: {
    flexDirection: "row",
    alignItems: "center",
  },
  expandToggleText: {
    fontSize: 12,
    fontWeight: "700",
    color: colors.primaryText,
  },
  expandedBody: {
    marginTop: 14,
    borderTopWidth: 1,
    borderTopColor: colors.divider,
    paddingTop: 14,
  },
  sectionLabel: {
    fontSize: 10,
    fontWeight: "800",
    color: colors.textSecondary,
    letterSpacing: 0.6,
    marginBottom: 6,
  },
  descBox: {
    backgroundColor: colors.background,
    borderRadius: 10,
    padding: 12,
    marginBottom: 14,
    borderWidth: 1,
    borderColor: colors.divider,
  },
  descText: {
    fontSize: 13,
    color: colors.textSecondary,
    lineHeight: 19,
  },
  existingResponseBox: {
    backgroundColor: colors.blueBg,
    borderRadius: 10,
    padding: 12,
    marginBottom: 14,
    borderWidth: 1,
    borderColor: colors.border,
  },
  responseLabel: {
    fontSize: 9,
    fontWeight: "800",
    color: colors.primaryText,
    letterSpacing: 0.6,
    marginBottom: 2,
  },
  responseText: {
    fontSize: 13,
    color: colors.primaryText,
    lineHeight: 18,
  },
  statusChipsRow: {
    flexDirection: "row",
    gap: 8,
    marginBottom: 14,
  },
  chip: {
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 8,
    backgroundColor: colors.surfaceAlt,
    borderWidth: 1,
    borderColor: colors.border,
  },
  chipActive: {
    backgroundColor: colors.blueBg,
    borderColor: colors.primaryText,
  },
  chipText: {
    fontSize: 12,
    fontWeight: "600",
    color: colors.textSecondary,
  },
  chipTextActive: {
    color: colors.primaryText,
    fontWeight: "700",
  },
  responseInput: {
    backgroundColor: colors.inputBg,
    borderRadius: 10,
    borderWidth: 1,
    borderColor: colors.borderStrong,
    padding: 12,
    fontSize: 13,
    color: colors.text,
    minHeight: 80,
    textAlignVertical: "top",
    marginBottom: 14,
  },
  btnSave: {
    backgroundColor: colors.primary,
    borderRadius: 10,
    height: 44,
    flexDirection: "row",
    justifyContent: "center",
    alignItems: "center",
  },
  btnSaveText: {
    color: colors.onPrimary,
    fontSize: 14,
    fontWeight: "700",
  },
});
