// The website's Leave Balance page (/leave_balance) in the app: every active
// leave type and each employee's total / used / left for a year, your team
// only. With Leaves edit access a tap on a balance sets that year's total
// (nobody below the owner can set their own -- the server refuses it).
import React, { useCallback, useEffect, useState } from "react";
import {
  ScrollView,
  StyleSheet,
  View,
  Text,
  TouchableOpacity,
  RefreshControl,
  ActivityIndicator,
  Alert,
  Modal,
  TextInput,
} from "react-native";
import SafeAreaView from "../../components/SafeAreaView";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";

import AdminHeader from "../../components/admin/AdminHeader";
import AdminSearchBar from "../../components/admin/AdminSearchBar";
import { fetchLeaveBalances, setLeaveBalance } from "../../api/client";
import { errorMessage } from "../../api/errors";
import { useTheme } from "../../store/ThemeContext";
import { useAuth } from "../../store/AuthContext";
import { canAccess } from "../../utils/access";
import { balanceCellText, filterBalanceRows, parseTotalDays } from "../../utils/leaveAdmin";

export default function LeaveBalancesScreen() {
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const { user } = useAuth();
  const canEdit = canAccess(user, "leaves", "edit", true);

  const [year, setYear] = useState(new Date().getFullYear());
  const [data, setData] = useState({ types: [], employees: [] });
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [search, setSearch] = useState("");
  const [editing, setEditing] = useState(null); // { employee, cell }
  const [totalText, setTotalText] = useState("");
  const [saving, setSaving] = useState(false);

  const load = useCallback(async (y) => {
    setError("");
    try {
      const res = await fetchLeaveBalances(y);
      if (res?.data?.ok) {
        setData({ types: res.data.types || [], employees: res.data.employees || [] });
      } else {
        setError(res?.data?.msg || "Server error: leave balances could not be loaded.");
      }
    } catch (e) {
      setError(errorMessage(e, "Network error: leave balances could not be loaded."));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    setLoading(true);
    load(year);
  }, [year, load]);

  const openEdit = (employee, cell) => {
    if (!canEdit) return;
    setEditing({ employee, cell });
    setTotalText(String(cell.total ?? 0));
  };

  const save = async () => {
    const total = parseTotalDays(totalText);
    if (total === null) {
      Alert.alert("Check the number", "Validation error: total days must be a whole number from 0 to 366.");
      return;
    }
    setSaving(true);
    try {
      const res = await setLeaveBalance(editing.employee.employee_id, editing.cell.leave_type_id, total, year);
      if (res?.data?.ok) {
        setEditing(null);
        load(year);
      } else {
        Alert.alert("Not saved", res?.data?.msg || "Server error: the balance was not saved.");
      }
    } catch (e) {
      Alert.alert("Not saved", errorMessage(e, "Network error: the balance was not saved."));
    } finally {
      setSaving(false);
    }
  };

  const rows = filterBalanceRows(data.employees, search);

  return (
    <LinearGradient colors={colors.screenGradient} style={styles.container}>
      <SafeAreaView style={{ flex: 1 }}>
        <AdminHeader title="Leave Balances" subtitle="LEAVES" />

        <ScrollView
          showsVerticalScrollIndicator={false}
          contentContainerStyle={styles.content}
          refreshControl={
            <RefreshControl refreshing={refreshing} colors={[colors.primary]} tintColor={colors.primaryText}
              onRefresh={() => { setRefreshing(true); load(year); }} />
          }
        >
          <View style={styles.yearRow}>
            <TouchableOpacity accessibilityRole="button" accessibilityLabel="Previous year"
              style={styles.yearBtn} onPress={() => setYear((y) => y - 1)}>
              <Ionicons name="chevron-back" size={18} color={colors.primaryText} />
            </TouchableOpacity>
            <Text style={styles.yearText}>{year}</Text>
            <TouchableOpacity accessibilityRole="button" accessibilityLabel="Next year"
              style={styles.yearBtn} onPress={() => setYear((y) => y + 1)}>
              <Ionicons name="chevron-forward" size={18} color={colors.primaryText} />
            </TouchableOpacity>
          </View>

          <AdminSearchBar
            value={search}
            onChangeText={setSearch}
            placeholder="Search name, ID or department..."
            onClear={() => setSearch("")}
          />

          {canEdit && rows.length > 0 && (
            <Text style={styles.hint}>Tap a balance to change that year's total.</Text>
          )}

          {loading ? (
            <ActivityIndicator size="large" color={colors.primaryText} style={{ marginTop: 30 }} />
          ) : error ? (
            <View style={styles.emptyCard}>
              <Ionicons name="alert-circle-outline" size={40} color={colors.dangerText} />
              <Text style={styles.emptyTitle}>{error}</Text>
            </View>
          ) : rows.length === 0 ? (
            <View style={styles.emptyCard}>
              <Ionicons name="people-outline" size={40} color={colors.textSecondary} />
              <Text style={styles.emptyTitle}>
                {data.types.length === 0 ? "No active leave types yet." : "No employees match."}
              </Text>
            </View>
          ) : (
            rows.map((emp) => (
              <View key={emp.employee_id} style={styles.card}>
                <Text style={styles.empName}>{emp.name}</Text>
                <Text style={styles.empMeta}>{emp.employee_id} · {emp.department || "--"}</Text>
                {(emp.leaves || []).map((cell) => (
                  <TouchableOpacity
                    key={cell.leave_type_id}
                    accessibilityRole={canEdit ? "button" : undefined}
                    accessibilityLabel={`${emp.name} ${cell.name}: ${balanceCellText(cell)}`}
                    disabled={!canEdit}
                    onPress={() => openEdit(emp, cell)}
                    style={styles.cell}
                  >
                    <Text style={styles.cellName}>{cell.name}</Text>
                    <Text style={styles.cellValue}>{balanceCellText(cell)}</Text>
                    {canEdit && <Ionicons name="create-outline" size={14} color={colors.textSecondary} />}
                  </TouchableOpacity>
                ))}
              </View>
            ))
          )}
          <View style={{ height: 110 }} />
        </ScrollView>

        <Modal visible={!!editing} transparent animationType="fade" onRequestClose={() => setEditing(null)}>
          <View style={styles.modalBg}>
            <View style={styles.modalCard}>
              <Text style={styles.modalTitle}>{editing?.cell?.name} · {year}</Text>
              <Text style={styles.modalSub}>{editing?.employee?.name} ({editing?.employee?.employee_id})</Text>
              <Text style={styles.modalSub}>Used so far: {editing?.cell?.used ?? 0} days</Text>
              <Text style={styles.inputLabel}>TOTAL DAYS FOR THE YEAR</Text>
              <TextInput
                accessibilityLabel="Total days"
                style={styles.textInput}
                keyboardType="number-pad"
                maxLength={3}
                value={totalText}
                onChangeText={setTotalText}
              />
              <View style={styles.modalBtnRow}>
                <TouchableOpacity accessibilityRole="button" style={styles.cancelBtn} onPress={() => setEditing(null)}>
                  <Text style={styles.cancelText}>Cancel</Text>
                </TouchableOpacity>
                <TouchableOpacity accessibilityRole="button" style={styles.saveBtn} onPress={save} disabled={saving}>
                  {saving ? <ActivityIndicator color={colors.onPrimary} size="small" />
                    : <Text style={styles.saveText}>Save</Text>}
                </TouchableOpacity>
              </View>
            </View>
          </View>
        </Modal>
      </SafeAreaView>
    </LinearGradient>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: { flex: 1 },
  content: { paddingHorizontal: 20, paddingTop: 10 },
  yearRow: { flexDirection: "row", alignItems: "center", justifyContent: "center", marginBottom: 10 },
  yearBtn: { padding: 8, borderRadius: 12, backgroundColor: colors.card, borderWidth: 1, borderColor: colors.border },
  yearText: { fontSize: 16, fontWeight: "800", color: colors.text, marginHorizontal: 18 },
  hint: { fontSize: 12, color: colors.textSecondary, marginTop: 10 },
  card: { backgroundColor: colors.card, borderRadius: 18, padding: 14, marginTop: 12, borderWidth: 1, borderColor: colors.border },
  empName: { fontSize: 14, fontWeight: "700", color: colors.text },
  empMeta: { fontSize: 11, color: colors.textSecondary, marginTop: 2, marginBottom: 6 },
  cell: { flexDirection: "row", alignItems: "center", paddingVertical: 8, borderTopWidth: 1, borderTopColor: colors.border },
  cellName: { flex: 1, fontSize: 13, color: colors.text, fontWeight: "600" },
  cellValue: { fontSize: 12, color: colors.textSecondary, marginRight: 6 },
  emptyCard: { backgroundColor: colors.card, padding: 28, borderRadius: 20, alignItems: "center", marginTop: 20 },
  emptyTitle: { fontSize: 13, fontWeight: "600", color: colors.text, marginTop: 10, textAlign: "center" },
  modalBg: { flex: 1, backgroundColor: colors.overlay, justifyContent: "center", padding: 20 },
  modalCard: { backgroundColor: colors.card, borderRadius: 20, padding: 20 },
  modalTitle: { fontSize: 15, fontWeight: "700", color: colors.text },
  modalSub: { fontSize: 12, color: colors.textSecondary, marginTop: 4 },
  inputLabel: { fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 14, marginBottom: 4 },
  textInput: { backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 12, fontSize: 14, color: colors.text },
  modalBtnRow: { flexDirection: "row", justifyContent: "flex-end", marginTop: 18, gap: 10 },
  cancelBtn: { paddingHorizontal: 16, paddingVertical: 10, borderRadius: 10, backgroundColor: colors.surfaceAlt },
  cancelText: { color: colors.textSecondary, fontWeight: "600" },
  saveBtn: { paddingHorizontal: 18, paddingVertical: 10, borderRadius: 10, backgroundColor: colors.primary },
  saveText: { color: colors.onPrimary, fontWeight: "700" },
});
