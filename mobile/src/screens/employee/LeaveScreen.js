import React, { useState, useCallback } from "react";
import {
  View,
  Text,
  ScrollView,
  StyleSheet,
  TouchableOpacity,
  Alert,
  ActivityIndicator,
  TextInput,
  RefreshControl,
} from "react-native";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";
import ProfileHeader from "../../components/profile/ProfileHeader";
import { useFocusEffect } from "@react-navigation/native";
import { useAuth } from "../../store/AuthContext";
import { useTheme } from "../../store/ThemeContext";
import { submitLeaveRequest, fetchEmployeeLeaves, cancelLeaveRequest, fetchEmployeePortalSummary } from "../../api/client";
import {
  LEAVE_SLOTS, MAX_LEAVE_DAYS, balanceText, buildLeavePayload, leaveDateOptions, leaveKindLabel, rangeDays,
} from "../../utils/leaveForm";
import { localISODate, parseISODate } from "../../utils/dates";
import { reportError } from "../../utils/crashReporting";

import { errorMessage } from "../../api/errors";
const REASONS = [
  { label: "Health / Medical", value: "Health / Medical", icon: "medical-outline" },
  { label: "Personal Work", value: "Personal Work", icon: "person-outline" },
  { label: "Family Function", value: "Family Function", icon: "people-outline" },
  { label: "Travel / Vacation", value: "Travel / Vacation", icon: "airplane-outline" },
  { label: "Other Reason", value: null, icon: "ellipsis-horizontal-outline" },
];

// bg / text name theme tokens (store/ThemeContext.js).
const STATUS_STYLE = {
  Approved: { bg: "greenBg", text: "successText" },
  Pending: { bg: "yellowBg", text: "warningText" },
  Rejected: { bg: "redBg", text: "dangerText" },
};

function addDays(n) {
  const d = new Date();
  d.setDate(d.getDate() + n);
  return d;
}

function toISO(d) {
  return localISODate(new Date(d));
}

function fmtDate(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" });
}

export default function LeaveScreen() {
  const { signOut } = useAuth();
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const [tab, setTab] = useState("request");
  // The company's own leave types and this year's balances, as the
  // website's Apply Leave form shows them (portal_summary's leave section).
  const [leaveTypes, setLeaveTypes] = useState([]);
  const [balances, setBalances] = useState([]);
  const [leaveTypeId, setLeaveTypeId] = useState(null);
  const [leaveSlot, setLeaveSlot] = useState("full");
  const [leaveDate, setDate] = useState(toISO(addDays(1)));
  const [endDate, setEndDate] = useState(toISO(addDays(1)));
  const [reason, setReason] = useState("Health / Medical");
  const [custom, setCustom] = useState("");
  const [loading, setLoading] = useState(false);
  const [success, setSuccess] = useState(false);

  const [history, setHistory] = useState(null);
  const [histLoading, setHistLoading] = useState(false);
  const [cancelling, setCancelling] = useState(null);
  const [statusFilter, setStatusFilter] = useState("All");

  const loadHistory = async () => {
    setHistLoading(true);
    try {
      const [res, summary] = await Promise.all([
        fetchEmployeeLeaves(),
        fetchEmployeePortalSummary().catch(() => null),
      ]);
      if (res?.data?.ok) setHistory(res.data);
      const leave = summary?.data?.leave;
      if (leave) {
        const types = Array.isArray(leave.types) ? leave.types : [];
        setLeaveTypes(types);
        setBalances(Array.isArray(leave.by_type) ? leave.by_type : []);
        setLeaveTypeId((cur) => (types.some((t) => t.id === cur) ? cur : (types[0]?.id ?? null)));
      }
    } catch (e) { reportError(e, { where: "LeaveScreen" }); }
    setHistLoading(false);
  };

  useFocusEffect(
    useCallback(() => {
      loadHistory();
    }, [])
  );

  const handleCancel = (lid, leaveDate) => {
    Alert.alert(
      "Cancel Leave Request",
      `Are you sure you want to cancel your leave request for ${fmtDate(leaveDate)}?`,
      [
        { text: "No", style: "cancel" },
        {
          text: "Yes, Cancel",
          style: "destructive",
          onPress: async () => {
            setCancelling(lid);
            try {
              const res = await cancelLeaveRequest(lid);
              if (res?.data?.ok) {
                loadHistory();
              } else {
                Alert.alert("Error", res?.data?.msg || "Could not cancel.");
              }
            } catch (e) {
              Alert.alert("Error", errorMessage(e, "Failed to connect."));
            }
            setCancelling(null);
          },
        },
      ]
    );
  };

  const handleSubmit = async () => {
    const reasonText = reason === null ? custom.trim() : reason;
    if (!reasonText) {
      Alert.alert("Reason Required", "Please select or enter a reason for leave.");
      return;
    }

    const payload = buildLeavePayload({
      startISO: leaveDate, endISO: endDate, slot: leaveSlot, typeId: leaveTypeId, reason: reasonText,
    });
    if (rangeDays(payload.leave_date_start, payload.leave_date_end) > MAX_LEAVE_DAYS) {
      Alert.alert("Too many days", `Validation error: a leave request can cover at most ${MAX_LEAVE_DAYS} days.`);
      return;
    }
    const typeName = leaveTypes.find((t) => t.id === leaveTypeId)?.name;
    const slotLabel = LEAVE_SLOTS.find((x) => x.value === leaveSlot)?.label || "Full day";
    const dates = payload.leave_date_end !== payload.leave_date_start
      ? `${fmtDate(payload.leave_date_start)} to ${fmtDate(payload.leave_date_end)}`
      : fmtDate(payload.leave_date_start);

    Alert.alert(
      "Confirm Leave Request",
      `${typeName ? `Type: ${typeName}\n` : ""}Duration: ${slotLabel}\nDate: ${dates}\nReason: ${reasonText}\n\nSubmit this leave application?`,
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Submit",
          onPress: async () => {
            setLoading(true);
            try {
              const res = await submitLeaveRequest(payload);
              if (res?.data?.ok) {
                setSuccess(true);
                setCustom("");
                setTimeout(() => setSuccess(false), 3500);
                loadHistory();
              } else {
                Alert.alert("Submission Notice", res?.data?.msg || "Could not submit leave request.");
              }
            } catch (e) {
              const serverMsg = e?.response?.data?.msg || e?.response?.data?.message;
              if (e?.response?.status === 401 || (serverMsg && serverMsg.toLowerCase().includes("token"))) {
                Alert.alert(
                  "Session Expired / Re-login Needed 🔒",
                  "Your active login token has expired. Tap 'Sign Out' to sign in with your Employee ID.",
                  [
                    { text: "Cancel", style: "cancel" },
                    { text: "Sign Out & Re-Login", style: "destructive", onPress: () => signOut() },
                  ]
                );
              } else {
                Alert.alert("Submission Notice", errorMessage(e, "Failed to connect to server."));
              }
            }
            setLoading(false);
          },
        },
      ]
    );
  };

  const dateOptions = leaveDateOptions();
  const isFullDay = leaveSlot === "full";
  const endOptions = dateOptions.filter((o) => o.iso >= leaveDate);
  const pickStart = (iso) => {
    setDate(iso);
    if (endDate < iso) setEndDate(iso);
  };

  const filteredLeaves = (history?.leaves || []).filter((l) => {
    if (statusFilter === "All") return true;
    return l.status === statusFilter;
  });

  return (
    <LinearGradient colors={colors.screenGradient} style={styles.bg}>
      <ProfileHeader title="Leave Portal" showBack={false} />

      {/* Tab Switcher */}
      <View style={styles.tabBar}>
        <TouchableOpacity accessibilityRole="button"
          style={[styles.tabBtn, tab === "request" && styles.tabBtnActive]}
          onPress={() => setTab("request")}
        >
          <Text style={[styles.tabTxt, tab === "request" && styles.tabTxtActive]}>Apply Leave</Text>
        </TouchableOpacity>

        <TouchableOpacity accessibilityRole="button"
          style={[styles.tabBtn, tab === "history" && styles.tabBtnActive]}
          onPress={() => setTab("history")}
        >
          <Text style={[styles.tabTxt, tab === "history" && styles.tabTxtActive]}>Leave History</Text>
          {history?.summary?.pending > 0 && (
            <View style={styles.badge}>
              <Text style={styles.badgeTxt}>{history.summary.pending}</Text>
            </View>
          )}
        </TouchableOpacity>
      </View>

      {tab === "request" ? (
        <ScrollView
          contentContainerStyle={styles.scroll}
          showsVerticalScrollIndicator={false}
          keyboardShouldPersistTaps="handled"
          refreshControl={
            <RefreshControl refreshing={histLoading} onRefresh={loadHistory} />
          }
        >
          {success && (
            <View style={styles.successBanner}>
              <Ionicons name="checkmark-circle" size={20} color={colors.successText} />
              <Text style={styles.successTxt}>Leave request submitted successfully for approval!</Text>
            </View>
          )}

          {balances.length > 0 && (
            <>
              <Text style={styles.sectionLabel}>LEAVE BALANCE</Text>
              <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ marginBottom: 14 }}>
                {balances.map((b) => (
                  <View key={b.id} style={styles.typeBalCard} testID={`leave-balance-${b.id}`}>
                    <Text style={styles.typeBalName} numberOfLines={1}>{b.name}</Text>
                    <Text style={styles.typeBalNum}>{balanceText(b)}</Text>
                    {b.is_paid === 0 ? <Text style={styles.typeBalSub}>Unpaid</Text> : null}
                  </View>
                ))}
              </ScrollView>
            </>
          )}

          {/* This year's requests by status. */}
          <Text style={styles.sectionLabel}>THIS YEAR</Text>
          <View style={styles.balanceRow}>
            <View style={[styles.balCard, { backgroundColor: colors.greenBg, borderColor: colors.greenBg }]}>
              <Ionicons name="checkmark-circle" size={18} color={colors.successText} />
              <Text style={[styles.balNum, { color: colors.successText }]}>{history?.summary?.approved ?? "—"}</Text>
              <Text style={[styles.balLabel, { color: colors.successText }]}>Approved</Text>
            </View>

            <View style={[styles.balCard, { backgroundColor: colors.yellowBg, borderColor: colors.yellowBg }]}>
              <Ionicons name="time" size={18} color={colors.warningText} />
              <Text style={[styles.balNum, { color: colors.warningText }]}>{history?.summary?.pending ?? "—"}</Text>
              <Text style={[styles.balLabel, { color: colors.warningText }]}>Pending</Text>
            </View>

            <View style={[styles.balCard, { backgroundColor: colors.redBg, borderColor: colors.redBg }]}>
              <Ionicons name="close-circle" size={18} color={colors.dangerText} />
              <Text style={[styles.balNum, { color: colors.dangerText }]}>{history?.summary?.rejected ?? "—"}</Text>
              <Text style={[styles.balLabel, { color: colors.dangerText }]}>Rejected</Text>
            </View>
          </View>

          {/* Select Leave Type: the company's own types (Settings on the website) */}
          {leaveTypes.length > 0 && (
            <View style={styles.card}>
              <Text style={styles.cardTitle}>LEAVE TYPE</Text>
              <View style={styles.typeGrid}>
                {leaveTypes.map((t) => {
                  const active = leaveTypeId === t.id;
                  const bal = balances.find((b) => b.id === t.id);
                  return (
                    <TouchableOpacity accessibilityRole="button"
                      key={t.id}
                      style={[styles.typeChip, active && styles.typeChipActive]}
                      onPress={() => setLeaveTypeId(t.id)}
                    >
                      <Ionicons name="briefcase-outline" size={16} color={active ? colors.onPrimary : colors.primaryText} />
                      <Text style={[styles.typeChipText, active && styles.typeChipTextActive]}>
                        {t.name}{bal ? ` (${balanceText(bal)})` : ""}
                      </Text>
                    </TouchableOpacity>
                  );
                })}
              </View>
            </View>
          )}

          {/* Full day, or a half day (one date) in the morning or afternoon */}
          <View style={styles.card}>
            <Text style={styles.cardTitle}>DURATION</Text>
            <View style={styles.typeGrid}>
              {LEAVE_SLOTS.map((x) => (
                <TouchableOpacity accessibilityRole="button"
                  key={x.value}
                  style={[styles.slotChip, leaveSlot === x.value && styles.slotChipActive]}
                  onPress={() => setLeaveSlot(x.value)}
                >
                  <Ionicons name={x.icon} size={15} color={leaveSlot === x.value ? colors.onPrimary : colors.textSecondary} />
                  <Text style={[styles.slotChipText, leaveSlot === x.value && styles.slotChipTextActive]}>
                    {x.label}
                  </Text>
                </TouchableOpacity>
              ))}
            </View>
          </View>

          {/* From (and To, for full days) */}
          <View style={styles.card}>
            <Text style={styles.cardTitle}>{isFullDay ? "FROM" : "DATE"}</Text>
            <ScrollView horizontal showsHorizontalScrollIndicator={false}>
              {dateOptions.map((opt) => (
                <TouchableOpacity accessibilityRole="button"
                  key={opt.iso}
                  testID={`leave-from-${opt.iso}`}
                  style={[styles.dateChip, leaveDate === opt.iso && styles.dateChipActive]}
                  onPress={() => pickStart(opt.iso)}
                >
                  <Text style={[styles.dateDay, leaveDate === opt.iso && styles.dateDayActive]}>{opt.day}</Text>
                  <Text style={[styles.dateNum, leaveDate === opt.iso && styles.dateNumActive]}>{opt.num}</Text>
                  <Text style={[styles.dateMon, leaveDate === opt.iso && styles.dateMonActive]}>{opt.mon}</Text>
                </TouchableOpacity>
              ))}
            </ScrollView>

            {isFullDay && (
              <>
                <Text style={[styles.cardTitle, { marginTop: 14 }]}>TO</Text>
                <ScrollView horizontal showsHorizontalScrollIndicator={false}>
                  {endOptions.map((opt) => (
                    <TouchableOpacity accessibilityRole="button"
                      key={opt.iso}
                      testID={`leave-to-${opt.iso}`}
                      style={[styles.dateChip, endDate === opt.iso && styles.dateChipActive]}
                      onPress={() => setEndDate(opt.iso)}
                    >
                      <Text style={[styles.dateDay, endDate === opt.iso && styles.dateDayActive]}>{opt.day}</Text>
                      <Text style={[styles.dateNum, endDate === opt.iso && styles.dateNumActive]}>{opt.num}</Text>
                      <Text style={[styles.dateMon, endDate === opt.iso && styles.dateMonActive]}>{opt.mon}</Text>
                    </TouchableOpacity>
                  ))}
                </ScrollView>
              </>
            )}

            <View style={styles.selectedDateBadge}>
              <Ionicons name="calendar-sharp" size={14} color={colors.primaryText} />
              <Text style={styles.selectedDateText}>
                {isFullDay && endDate > leaveDate
                  ? `${fmtDate(leaveDate)} to ${fmtDate(endDate)} (${rangeDays(leaveDate, endDate)} days; holidays and days off are left out)`
                  : `Selected: ${fmtDate(leaveDate)}`}
              </Text>
            </View>
          </View>

          {/* Reason Selection */}
          <View style={styles.card}>
            <Text style={styles.cardTitle}>REASON FOR LEAVE</Text>
            <View style={styles.chips}>
              {REASONS.map((r) => (
                <TouchableOpacity accessibilityRole="button"
                  key={r.label}
                  style={[styles.chip, reason === r.value && styles.chipActive]}
                  onPress={() => {
                    setReason(r.value);
                    setCustom("");
                  }}
                >
                  <Ionicons name={r.icon} size={14} color={reason === r.value ? colors.onPrimary : colors.textSecondary} />
                  <Text style={[styles.chipTxt, reason === r.value && styles.chipTxtActive]}>{r.label}</Text>
                </TouchableOpacity>
              ))}
            </View>

            {reason === null && (
              <TextInput
                style={styles.textarea}
                placeholder="Describe your leave reason..."
                placeholderTextColor={colors.placeholder}
                multiline
                numberOfLines={3}
                value={custom}
                onChangeText={setCustom}
              />
            )}
          </View>

          <TouchableOpacity accessibilityRole="button"
            style={[styles.submitBtn, loading && { opacity: 0.6 }]}
            onPress={handleSubmit}
            disabled={loading}
          >
            {loading ? (
              <ActivityIndicator color={colors.onPrimary} />
            ) : (
              <>
                <Ionicons name="paper-plane-sharp" size={18} color={colors.onPrimary} />
                <Text style={styles.submitTxt}>Submit Leave Application</Text>
              </>
            )}
          </TouchableOpacity>

          <View style={{ height: 40 }} />
        </ScrollView>
      ) : (
        <ScrollView
          contentContainerStyle={styles.scroll}
          showsVerticalScrollIndicator={false}
          refreshControl={
            <RefreshControl refreshing={histLoading} onRefresh={loadHistory} />
          }
        >
          {/* Status Filter Chips */}
          <View style={styles.filterRow}>
            {["All", "Pending", "Approved", "Rejected"].map((st) => (
              <TouchableOpacity accessibilityRole="button"
                key={st}
                style={[styles.filterChip, statusFilter === st && styles.filterChipActive]}
                onPress={() => setStatusFilter(st)}
              >
                <Text style={[styles.filterChipText, statusFilter === st && styles.filterChipTextActive]}>
                  {st}
                </Text>
              </TouchableOpacity>
            ))}
          </View>

          {histLoading ? (
            <View style={styles.center}>
              <ActivityIndicator size="large" color={colors.primaryText} />
            </View>
          ) : filteredLeaves.length === 0 ? (
            <View style={styles.empty}>
              <Ionicons name="document-text-outline" size={48} color={colors.border} />
              <Text style={styles.emptyTxt}>No leave requests found ({statusFilter})</Text>
            </View>
          ) : (
            filteredLeaves.map((l) => {
              const st = STATUS_STYLE[l.status] || STATUS_STYLE.Pending;
              const isFuture = parseISODate(l.leave_date) > new Date();
              return (
                <View key={l.id} style={styles.leaveRow}>
                  <View style={styles.leaveDateBox}>
                    <Text style={styles.leaveDateNum}>{parseISODate(l.leave_date).getDate()}</Text>
                    <Text style={styles.leaveDateMon}>
                      {parseISODate(l.leave_date).toLocaleString("default", { month: "short" })}
                    </Text>
                  </View>

                  <View style={styles.leaveInfo}>
                    <Text style={styles.leaveReason}>{l.reason}</Text>
                    {leaveKindLabel(l) ? <Text style={styles.leaveKind}>{leaveKindLabel(l)}</Text> : null}
                    <Text style={styles.leaveSubmitted}>Applied on {fmtDate(l.created_at)}</Text>
                  </View>

                  <View style={{ alignItems: "flex-end", gap: 6 }}>
                    <View style={[styles.statusBadge, { backgroundColor: colors[st.bg] }]}>
                      <Text style={[styles.statusTxt, { color: colors[st.text] }]}>{l.status}</Text>
                    </View>

                    {l.status === "Pending" && isFuture && (
                      <TouchableOpacity accessibilityRole="button"
                        onPress={() => handleCancel(l.id, l.leave_date)}
                        disabled={cancelling === l.id}
                        style={styles.cancelBtn}
                      >
                        <Text style={styles.cancelBtnTxt}>
                          {cancelling === l.id ? "..." : "Cancel"}
                        </Text>
                      </TouchableOpacity>
                    )}
                  </View>
                </View>
              );
            })
          )}

          <View style={{ height: 120 }} />
        </ScrollView>
      )}
    </LinearGradient>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  typeBalCard: {
    backgroundColor: colors.card, borderRadius: 14, borderWidth: 1, borderColor: colors.border,
    paddingVertical: 10, paddingHorizontal: 14, marginRight: 10, minWidth: 130,
  },
  typeBalName: { fontSize: 12, fontWeight: "700", color: colors.textSecondary },
  typeBalNum: { fontSize: 15, fontWeight: "800", color: colors.text, marginTop: 4 },
  typeBalSub: { fontSize: 11, color: colors.textLight, marginTop: 2 },
  leaveKind: { fontSize: 12, fontWeight: "600", color: colors.primaryText, marginTop: 2 },
  bg: { flex: 1 },
  tabBar: {
    flexDirection: "row",
    backgroundColor: colors.card,
    paddingHorizontal: 20,
    borderBottomWidth: 1,
    borderColor: colors.border,
  },
  tabBtn: {
    flex: 1,
    paddingVertical: 14,
    alignItems: "center",
    flexDirection: "row",
    justifyContent: "center",
  },
  tabBtnActive: { borderBottomWidth: 2, borderColor: colors.primary },
  tabTxt: { fontSize: 13, fontWeight: "600", color: colors.textLight },
  tabTxtActive: { color: colors.primaryText },
  badge: {
    backgroundColor: colors.danger,
    borderRadius: 10,
    minWidth: 18,
    height: 18,
    justifyContent: "center",
    alignItems: "center",
    marginLeft: 6,
    paddingHorizontal: 4,
  },
  badgeTxt: { color: colors.onPrimary, fontSize: 10, fontWeight: "700" },
  scroll: { padding: 18, paddingBottom: 130 },
  center: { alignItems: "center", paddingVertical: 60 },
  successBanner: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.greenBg,
    borderRadius: 14,
    padding: 14,
    marginBottom: 16,
    borderWidth: 1,
    borderColor: colors.greenBg,
  },
  successTxt: { color: colors.successText, fontWeight: "700", marginLeft: 8, fontSize: 13 },
  sectionLabel: { fontSize: 11, fontWeight: "800", color: colors.textSecondary, marginBottom: 8, letterSpacing: 0.5 },
  balanceRow: { flexDirection: "row", justifyContent: "space-between", marginBottom: 16 },
  balCard: {
    flex: 1,
    marginHorizontal: 3,
    borderRadius: 14,
    padding: 12,
    alignItems: "center",
    borderWidth: 1,
  },
  balNum: { fontSize: 15, fontWeight: "800", marginTop: 4 },
  balLabel: { fontSize: 10, fontWeight: "700", marginTop: 2 },
  card: {
    backgroundColor: colors.card,
    borderRadius: 18,
    padding: 16,
    marginBottom: 14,
    borderWidth: 1,
    borderColor: colors.border,
    shadowColor: colors.shadow,
    shadowOpacity: 0.03,
    shadowRadius: 8,
    shadowOffset: { width: 0, height: 2 },
    elevation: 2,
  },
  cardTitle: { fontSize: 11, fontWeight: "800", color: colors.textSecondary, marginBottom: 12, letterSpacing: 0.5 },
  typeGrid: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  typeChip: {
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 12,
    backgroundColor: colors.primaryLight,
    borderWidth: 1,
    borderColor: colors.border,
    gap: 6,
  },
  typeChipActive: { backgroundColor: colors.primary, borderColor: colors.primary },
  typeChipText: { fontSize: 12, fontWeight: "700", color: colors.primaryText },
  typeChipTextActive: { color: colors.onPrimary },
  slotChip: {
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 12,
    backgroundColor: colors.surfaceAlt,
    borderWidth: 1,
    borderColor: colors.border,
    gap: 6,
  },
  slotChipActive: { backgroundColor: colors.primary, borderColor: colors.primary },
  slotChipText: { fontSize: 12, fontWeight: "600", color: colors.textSecondary },
  slotChipTextActive: { color: colors.onPrimary },
  dateChip: {
    width: 58,
    alignItems: "center",
    padding: 10,
    borderRadius: 14,
    marginRight: 8,
    backgroundColor: colors.surfaceAlt,
    borderWidth: 1.5,
    borderColor: colors.border,
  },
  dateChipActive: { backgroundColor: colors.primary, borderColor: colors.primary },
  dateDay: { fontSize: 10, color: colors.textSecondary, fontWeight: "600", marginBottom: 2 },
  dateDayActive: { color: colors.onPrimary },
  dateNum: { fontSize: 15, fontWeight: "800", color: colors.text },
  dateNumActive: { color: colors.onPrimary },
  dateMon: { fontSize: 10, color: colors.textSecondary, marginTop: 2 },
  dateMonActive: { color: colors.onPrimary },
  selectedDateBadge: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.primaryLight,
    borderRadius: 10,
    paddingHorizontal: 10,
    paddingVertical: 6,
    marginTop: 10,
    alignSelf: "flex-start",
  },
  selectedDateText: { fontSize: 12, fontWeight: "700", color: colors.primaryText, marginLeft: 6 },
  chips: { flexDirection: "row", flexWrap: "wrap", gap: 8 },
  chip: {
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 20,
    backgroundColor: colors.surfaceAlt,
    borderWidth: 1.5,
    borderColor: colors.border,
    gap: 6,
  },
  chipActive: { backgroundColor: colors.primary, borderColor: colors.primary },
  chipTxt: { color: colors.textSecondary, fontSize: 12, fontWeight: "600" },
  chipTxtActive: { color: colors.onPrimary },
  textarea: {
    marginTop: 12,
    borderWidth: 1,
    borderColor: colors.borderStrong,
    borderRadius: 12,
    padding: 12,
    fontSize: 13,
    color: colors.text,
    minHeight: 80,
    textAlignVertical: "top",
    backgroundColor: colors.inputBg,
  },
  submitBtn: {
    backgroundColor: colors.primary,
    paddingVertical: 14,
    borderRadius: 16,
    alignItems: "center",
    flexDirection: "row",
    justifyContent: "center",
    gap: 8,
    marginTop: 4,
  },
  submitTxt: { color: colors.onPrimary, fontWeight: "800", fontSize: 14 },
  filterRow: { flexDirection: "row", marginBottom: 14, gap: 8 },
  filterChip: {
    paddingHorizontal: 14,
    paddingVertical: 6,
    borderRadius: 20,
    backgroundColor: colors.card,
    borderWidth: 1,
    borderColor: colors.border,
  },
  filterChipActive: { backgroundColor: colors.primary, borderColor: colors.primary },
  filterChipText: { fontSize: 12, fontWeight: "700", color: colors.textSecondary },
  filterChipTextActive: { color: colors.onPrimary },
  empty: { alignItems: "center", paddingVertical: 50 },
  emptyTxt: { color: colors.textLight, fontSize: 13, marginTop: 12 },
  leaveRow: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.card,
    borderRadius: 16,
    padding: 14,
    marginBottom: 10,
    borderWidth: 1,
    borderColor: colors.border,
    elevation: 1,
  },
  leaveDateBox: {
    width: 48,
    height: 52,
    borderRadius: 14,
    backgroundColor: colors.primaryLight,
    alignItems: "center",
    justifyContent: "center",
    marginRight: 14,
  },
  leaveDateNum: { fontSize: 15, fontWeight: "800", color: colors.primaryText },
  leaveDateMon: { fontSize: 10, fontWeight: "600", color: colors.primaryText },
  leaveInfo: { flex: 1 },
  leaveReason: { fontSize: 13, fontWeight: "700", color: colors.text },
  leaveSubmitted: { fontSize: 12, color: colors.textLight, marginTop: 2 },
  statusBadge: { paddingHorizontal: 10, paddingVertical: 5, borderRadius: 20 },
  statusTxt: { fontSize: 11, fontWeight: "700" },
  cancelBtn: {
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 20,
    backgroundColor: colors.redBg,
    borderWidth: 1,
    borderColor: colors.redBg,
  },
  cancelBtnTxt: { fontSize: 11, fontWeight: "700", color: colors.dangerText },
});

