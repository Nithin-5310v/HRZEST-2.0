// "Apply comp-off leave", as on the website's comp-off page: one date, full
// or half day, with the Comp-off leave type -- approval then takes the days
// off the comp-off balance. Off while nothing is available, like the
// website's Apply button.
import React, { useMemo, useState } from "react";
import {
  View, Text, TextInput, TouchableOpacity, ScrollView, ActivityIndicator, StyleSheet,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";
import { submitLeaveRequest } from "../../api/client";
import { errorMessage } from "../../api/errors";
import { buildLeavePayload, leaveDateOptions } from "../../utils/leaveForm";

const STATUS_TOKENS = {
  Approved: ["greenBg", "successText"], Pending: ["yellowBg", "warningText"],
  Rejected: ["redBg", "dangerText"], Cancelled: ["surfaceAlt", "textSecondary"],
};

export default function ApplyCompOffCard({ availableDays = 0, leaveTypeId, leaves = [], onSubmitted }) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const options = useMemo(() => leaveDateOptions(), []);
  const [day, setDay] = useState(options[1]?.iso || options[0].iso);
  const [half, setHalf] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(null);

  const available = Number(availableDays) || 0;
  const canApply = available > 0 && !!leaveTypeId;

  const submit = async () => {
    if (!reason.trim()) {
      setMessage({ error: true, text: "Validation error: give a reason for the comp-off leave." });
      return;
    }
    setBusy(true);
    setMessage(null);
    try {
      const res = await submitLeaveRequest(buildLeavePayload({
        startISO: day, slot: half ? "Morning" : "full", typeId: leaveTypeId, reason: reason.trim(),
      }));
      if (res?.data?.ok) {
        setReason("");
        setMessage({ error: false, text: "Comp-off leave requested. It comes off your balance once approved." });
        if (onSubmitted) onSubmitted();
      } else {
        setMessage({ error: true, text: res?.data?.msg || "Request failed: the comp-off leave wasn't sent." });
      }
    } catch (e) {
      setMessage({ error: true, text: errorMessage(e, "Request failed: the comp-off leave wasn't sent.") });
    }
    setBusy(false);
  };

  return (
    <View style={styles.card} testID="apply-compoff">
      <Text style={styles.title}>Apply comp-off leave</Text>
      {canApply ? (
        <Text style={styles.okNote}>Available balance: {available.toFixed(1)} days</Text>
      ) : (
        <Text style={styles.noBalance}>
          You don't have any comp-off balance available. Get overtime approved first.
        </Text>
      )}

      <Text style={styles.label}>LEAVE DATE</Text>
      <ScrollView horizontal showsHorizontalScrollIndicator={false}>
        {options.map((o) => (
          <TouchableOpacity accessibilityRole="button" key={o.iso} testID={`compoff-day-${o.iso}`}
            style={[styles.dateChip, day === o.iso && styles.dateChipActive]} onPress={() => setDay(o.iso)}>
            <Text style={[styles.dateDay, day === o.iso && styles.dateTextActive]}>{o.day}</Text>
            <Text style={[styles.dateNum, day === o.iso && styles.dateTextActive]}>{o.num}</Text>
            <Text style={[styles.dateDay, day === o.iso && styles.dateTextActive]}>{o.mon}</Text>
          </TouchableOpacity>
        ))}
      </ScrollView>

      <View style={styles.row}>
        {[["Full day", false], ["Half day", true]].map(([label, value]) => (
          <TouchableOpacity accessibilityRole="button" key={label}
            style={[styles.toggle, half === value && styles.toggleActive]} onPress={() => setHalf(value)}>
            <Text style={[styles.toggleText, half === value && styles.dateTextActive]}>{label}</Text>
          </TouchableOpacity>
        ))}
      </View>

      <TextInput
        style={styles.input}
        placeholder="Reason for comp-off leave..."
        placeholderTextColor={colors.placeholder}
        value={reason}
        onChangeText={setReason}
        multiline
        accessibilityLabel="Comp-off reason"
      />
      {message ? <Text style={message.error ? styles.error : styles.success}>{message.text}</Text> : null}

      <TouchableOpacity accessibilityRole="button" style={[styles.button, (!canApply || busy) && styles.buttonOff]}
        onPress={submit} disabled={!canApply || busy}>
        {busy ? <ActivityIndicator color={colors.onPrimary} />
          : (
            <>
              <Ionicons name="send" size={16} color={colors.onPrimary} />
              <Text style={styles.buttonText}>Apply</Text>
            </>
          )}
      </TouchableOpacity>

      {leaves.length > 0 && (
        <>
          <Text style={[styles.label, { marginTop: 16 }]}>MY COMP-OFF LEAVE</Text>
          {leaves.map((l) => {
            const [bg, fg] = STATUS_TOKENS[l.status] || STATUS_TOKENS.Pending;
            return (
              <View key={`${l.leave_date}-${l.created_at}`} style={styles.leaveRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.leaveDate}>{l.leave_date}</Text>
                  {l.reason ? <Text style={styles.leaveReason} numberOfLines={2}>{l.reason}</Text> : null}
                </View>
                <View style={[styles.badge, { backgroundColor: colors[bg] }]}>
                  <Text style={[styles.badgeText, { color: colors[fg] }]}>{l.status}</Text>
                </View>
              </View>
            );
          })}
        </>
      )}
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  card: {
    backgroundColor: colors.card, borderRadius: 24, padding: 20, marginBottom: 22,
    borderWidth: 1, borderColor: colors.border,
  },
  title: { fontSize: 18, fontWeight: "800", color: colors.text },
  okNote: { marginTop: 8, fontSize: 13, fontWeight: "700", color: colors.successText },
  noBalance: { marginTop: 8, fontSize: 13, fontWeight: "600", color: colors.dangerText },
  label: { marginTop: 14, marginBottom: 8, fontSize: 12, fontWeight: "800", color: colors.textSecondary },
  dateChip: {
    width: 56, paddingVertical: 8, marginRight: 8, borderRadius: 14, alignItems: "center",
    borderWidth: 1, borderColor: colors.border, backgroundColor: colors.surfaceAlt,
  },
  dateChipActive: { backgroundColor: colors.primary, borderColor: colors.primary },
  dateDay: { fontSize: 11, color: colors.textSecondary, fontWeight: "600" },
  dateNum: { fontSize: 17, color: colors.text, fontWeight: "800" },
  dateTextActive: { color: colors.onPrimary },
  row: { flexDirection: "row", marginTop: 14 },
  toggle: {
    flex: 1, paddingVertical: 10, marginRight: 8, borderRadius: 12, alignItems: "center",
    borderWidth: 1, borderColor: colors.border, backgroundColor: colors.surfaceAlt,
  },
  toggleActive: { backgroundColor: colors.primary, borderColor: colors.primary },
  toggleText: { fontSize: 13, fontWeight: "700", color: colors.text },
  input: {
    marginTop: 14, minHeight: 70, borderRadius: 12, borderWidth: 1, borderColor: colors.border,
    padding: 12, color: colors.text, backgroundColor: colors.surfaceAlt, textAlignVertical: "top",
  },
  error: { marginTop: 10, fontSize: 13, color: colors.dangerText, fontWeight: "600" },
  success: { marginTop: 10, fontSize: 13, color: colors.successText, fontWeight: "600" },
  button: {
    marginTop: 14, borderRadius: 14, paddingVertical: 13, backgroundColor: colors.primary,
    flexDirection: "row", justifyContent: "center", alignItems: "center",
  },
  buttonOff: { opacity: 0.5 },
  buttonText: { marginLeft: 8, color: colors.onPrimary, fontWeight: "800", fontSize: 15 },
  leaveRow: {
    flexDirection: "row", alignItems: "center", paddingVertical: 10,
    borderTopWidth: 1, borderTopColor: colors.border,
  },
  leaveDate: { fontSize: 14, fontWeight: "700", color: colors.text },
  leaveReason: { fontSize: 12, color: colors.textSecondary, marginTop: 2 },
  badge: { borderRadius: 10, paddingHorizontal: 10, paddingVertical: 4 },
  badgeText: { fontSize: 12, fontWeight: "800" },
});
