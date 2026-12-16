// One employee's month as the website's salary report shows it (days,
// earnings, deductions, PF/PT/TDS, net), with their daily rate editable
// (/api/salary_config, as the website's Settings -> Salary).
import React, { useEffect, useMemo, useState } from "react";
import {
  Modal, View, Text, TextInput, TouchableOpacity, ScrollView, ActivityIndicator, StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../../store/ThemeContext";

const inr = (v) => `₹${Number(v || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;

export default function EmployeeSalaryDetailSheet({ employee, visible, onClose, onSaveRate, canEditRate = true }) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const [rate, setRate] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setRate(employee?.spd != null ? String(employee.spd) : "");
    setError("");
  }, [employee]);

  if (!employee) return null;
  const raw = employee.raw || {};
  const rows = [
    ["Working days", raw.billable],
    ["Full days", raw.full_days],
    ["Late days", raw.late_days],
    ["Half days", raw.half_days],
    ["Absent", raw.absent],
    ["Approved leave", raw.leave_days],
  ];
  const money = [
    ["Gross", raw.gross],
    ["Late deduction", raw.late_ded],
    ["Early logout deduction", raw.early_ded],
    ["Incentive", raw.incentive],
    ["PF", raw.pf],
    ["PT", raw.pt],
    ["TDS", raw.tds],
    ["Net pay", raw.net],
  ];

  const save = async () => {
    const value = parseFloat(rate);
    if (!Number.isFinite(value) || value < 0) {
      setError("Validation error: enter the daily rate as a number.");
      return;
    }
    setSaving(true);
    setError("");
    const msg = await onSaveRate(employee, value);
    setSaving(false);
    if (msg) setError(msg);
  };

  return (
    <Modal visible={visible} transparent animationType="slide" onRequestClose={onClose}>
      <View style={styles.overlay}>
        <View style={styles.sheet}>
          <View style={styles.header}>
            <View style={{ flex: 1 }}>
              <Text style={styles.title}>{employee.name}</Text>
              <Text style={styles.sub}>{employee.employeeId}{employee.role ? ` · ${employee.role}` : ""}</Text>
            </View>
            <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close" onPress={onClose}>
              <Ionicons name="close" size={22} color={colors.textSecondary} />
            </TouchableOpacity>
          </View>
          <ScrollView>
            {rows.map(([label, v]) => (
              <View key={label} style={styles.row}>
                <Text style={styles.label}>{label}</Text>
                <Text style={styles.value}>{v ?? "--"}</Text>
              </View>
            ))}
            <View style={styles.divider} />
            {money.map(([label, v]) => (
              <View key={label} style={styles.row}>
                <Text style={[styles.label, label === "Net pay" && styles.strong]}>{label}</Text>
                <Text style={[styles.value, label === "Net pay" && styles.strong]}>{inr(v)}</Text>
              </View>
            ))}
            {canEditRate ? (
              <>
                <View style={styles.divider} />
                <Text style={styles.fieldLabel}>DAILY RATE (₹)</Text>
                <TextInput
                  style={styles.input}
                  value={rate}
                  onChangeText={setRate}
                  keyboardType="numeric"
                  accessibilityLabel="Daily rate"
                  placeholderTextColor={colors.placeholder}
                />
                {error ? <Text style={styles.error}>{error}</Text> : null}
                <TouchableOpacity accessibilityRole="button" style={styles.button} onPress={save} disabled={saving}>
                  {saving ? <ActivityIndicator color={colors.onPrimary} />
                    : <Text style={styles.buttonText}>Save daily rate</Text>}
                </TouchableOpacity>
              </>
            ) : null}
          </ScrollView>
        </View>
      </View>
    </Modal>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  overlay: { flex: 1, backgroundColor: "rgba(0,0,0,0.45)", justifyContent: "flex-end" },
  sheet: { backgroundColor: colors.card, borderTopLeftRadius: 22, borderTopRightRadius: 22, padding: 18, maxHeight: "85%" },
  header: { flexDirection: "row", alignItems: "center", marginBottom: 12 },
  title: { fontSize: 17, fontWeight: "800", color: colors.text },
  sub: { fontSize: 12, color: colors.textSecondary, marginTop: 2 },
  row: { flexDirection: "row", justifyContent: "space-between", paddingVertical: 7 },
  label: { fontSize: 13, color: colors.textSecondary, fontWeight: "600" },
  value: { fontSize: 14, color: colors.text, fontWeight: "700" },
  strong: { color: colors.text, fontWeight: "800", fontSize: 15 },
  divider: { height: 1, backgroundColor: colors.border, marginVertical: 10 },
  fieldLabel: { fontSize: 11, fontWeight: "800", color: colors.textSecondary, marginBottom: 6 },
  input: { borderWidth: 1, borderColor: colors.borderStrong, backgroundColor: colors.inputBg, borderRadius: 12, padding: 12, color: colors.text, fontSize: 15 },
  error: { color: colors.dangerText, fontSize: 12, marginTop: 6, fontWeight: "600" },
  button: { backgroundColor: colors.primary, borderRadius: 12, paddingVertical: 13, alignItems: "center", marginTop: 12, marginBottom: 8 },
  buttonText: { color: colors.onPrimary, fontWeight: "800", fontSize: 14 },
});
