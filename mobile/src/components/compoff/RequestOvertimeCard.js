import React from "react";
import {
  View,
  Text,
  TextInput,
  TouchableOpacity,
  ScrollView,
  StyleSheet,
  Alert,
  ActivityIndicator,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";
import { requestOvertime } from "../../api/client";
import { errorMessage } from "../../api/errors";
import { addDaysISO, parseISODate } from "../../utils/dates";

// Same window the server accepts (utils/overtime_requests.py): a week back
// and a month ahead. The chips show the nearer part of it.
const DAYS_BACK = 7;
const DAYS_AHEAD = 14;
const MIN_HOURS = 0.5;
const MAX_HOURS = 12;

export const dateOptions = (from = new Date()) => {
  const out = [];
  for (let n = -DAYS_BACK; n <= DAYS_AHEAD; n += 1) {
    const iso = addDaysISO(n, from);
    const d = parseISODate(iso);
    out.push({
      iso,
      day: n === 0 ? "Today" : d.toLocaleDateString("en-IN", { weekday: "short" }),
      num: d.getDate(),
      mon: d.toLocaleDateString("en-IN", { month: "short" }),
    });
  }
  return out;
};

const fmtHours = (h) => {
  if (h < 1) return "30 m";
  return h % 1 === 0 ? `${h} h` : `${Math.floor(h)} h 30 m`;
};

export default function RequestOvertimeCard({ onSubmitted }) {
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const options = React.useMemo(() => dateOptions(), []);
  const [date, setDate] = React.useState(options[DAYS_BACK].iso);
  const [hours, setHours] = React.useState(2);
  const [reason, setReason] = React.useState("");
  const [sending, setSending] = React.useState(false);
  const listRef = React.useRef(null);

  const step = (delta) =>
    setHours((h) => Math.min(MAX_HOURS, Math.max(MIN_HOURS, Math.round((h + delta) * 2) / 2)));

  const submit = async () => {
    const text = reason.trim();
    if (!text) {
      Alert.alert("Missing reason", "Missing reason: say what the overtime is for.");
      return;
    }
    setSending(true);
    try {
      const res = await requestOvertime(date, hours, text);
      if (res?.data?.ok) {
        setReason("");
        Alert.alert("Request sent", res.data.msg || "Overtime request sent.");
        onSubmitted?.();
      } else {
        Alert.alert("Not sent", res?.data?.msg || "Request failed: try again.");
      }
    } catch (e) {
      Alert.alert("Not sent", errorMessage(e, "Connection error: could not reach the server."));
    } finally {
      setSending(false);
    }
  };

  return (
    <View style={styles.card} testID="request-overtime-card">
      <View style={styles.titleRow}>
        <View style={styles.iconWrap}>
          <Ionicons name="time" size={18} color={colors.primary} />
        </View>
        <View style={{ flex: 1 }}>
          <Text style={styles.title}>Request overtime</Text>
          <Text style={styles.sub}>
            Admin or HR approves it. Only approved overtime is paid, up to the hours you ask for.
          </Text>
        </View>
      </View>

      <Text style={styles.label}>Date</Text>
      <ScrollView
        ref={listRef}
        horizontal
        showsHorizontalScrollIndicator={false}
        contentContainerStyle={styles.chips}
        onLayout={() => listRef.current?.scrollTo?.({ x: DAYS_BACK * 64 - 8, animated: false })}
      >
        {options.map((o) => {
          const on = o.iso === date;
          return (
            <TouchableOpacity
              key={o.iso}
              style={[styles.chip, on && styles.chipOn]}
              onPress={() => setDate(o.iso)}
              accessibilityRole="button"
              accessibilityState={{ selected: on }}
              accessibilityLabel={`${o.day} ${o.num} ${o.mon}`}
            >
              <Text style={[styles.chipDay, on && styles.chipTextOn]}>{o.day}</Text>
              <Text style={[styles.chipNum, on && styles.chipTextOn]}>{o.num}</Text>
              <Text style={[styles.chipMon, on && styles.chipTextOn]}>{o.mon}</Text>
            </TouchableOpacity>
          );
        })}
      </ScrollView>

      <Text style={styles.label}>Extra hours</Text>
      <View style={styles.stepper}>
        <TouchableOpacity style={styles.stepBtn} onPress={() => step(-0.5)} accessibilityLabel="Fewer hours"
          disabled={hours <= MIN_HOURS}>
          <Ionicons name="remove" size={20} color={hours <= MIN_HOURS ? colors.textLight : colors.primary} />
        </TouchableOpacity>
        <Text style={styles.hours} testID="ot-hours">{fmtHours(hours)}</Text>
        <TouchableOpacity style={styles.stepBtn} onPress={() => step(0.5)} accessibilityLabel="More hours"
          disabled={hours >= MAX_HOURS}>
          <Ionicons name="add" size={20} color={hours >= MAX_HOURS ? colors.textLight : colors.primary} />
        </TouchableOpacity>
      </View>

      <Text style={styles.label}>Reason</Text>
      <TextInput
        style={styles.input}
        value={reason}
        onChangeText={setReason}
        placeholder="What the overtime is for"
        placeholderTextColor={colors.textLight}
        maxLength={500}
        multiline
        testID="ot-reason"
      />

      <TouchableOpacity
        style={[styles.submit, sending && { opacity: 0.7 }]}
        onPress={submit}
        disabled={sending}
        accessibilityRole="button"
        testID="ot-submit"
      >
        {sending ? <ActivityIndicator color="#fff" /> : (
          <>
            <Ionicons name="send" size={16} color="#fff" />
            <Text style={styles.submitText}>Send request</Text>
          </>
        )}
      </TouchableOpacity>
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  card: {
    backgroundColor: colors.card,
    borderRadius: 22,
    padding: 18,
    borderWidth: 1,
    borderColor: colors.border,
    marginBottom: 20,
  },
  titleRow: { flexDirection: "row", alignItems: "flex-start", gap: 12, marginBottom: 6 },
  iconWrap: {
    width: 36, height: 36, borderRadius: 12, alignItems: "center", justifyContent: "center",
    backgroundColor: colors.primaryLight,
  },
  title: { fontSize: 16, fontWeight: "800", color: colors.text },
  sub: { fontSize: 12.5, color: colors.textSecondary, marginTop: 2, lineHeight: 17 },
  label: { fontSize: 12, fontWeight: "700", color: colors.textSecondary, marginTop: 14, marginBottom: 8 },
  chips: { gap: 8, paddingRight: 8 },
  chip: {
    width: 56, paddingVertical: 8, borderRadius: 14, alignItems: "center",
    borderWidth: 1, borderColor: colors.border, backgroundColor: colors.background,
  },
  chipOn: { backgroundColor: colors.primary, borderColor: colors.primary },
  chipDay: { fontSize: 10.5, fontWeight: "700", color: colors.textSecondary },
  chipNum: { fontSize: 17, fontWeight: "800", color: colors.text, marginVertical: 1 },
  chipMon: { fontSize: 10.5, fontWeight: "600", color: colors.textLight },
  chipTextOn: { color: "#fff" },
  stepper: {
    flexDirection: "row", alignItems: "center", justifyContent: "space-between",
    borderWidth: 1, borderColor: colors.border, borderRadius: 14, padding: 6, backgroundColor: colors.background,
  },
  stepBtn: {
    width: 40, height: 40, borderRadius: 12, alignItems: "center", justifyContent: "center",
    backgroundColor: colors.card,
  },
  hours: { fontSize: 17, fontWeight: "800", color: colors.text },
  input: {
    minHeight: 70, borderWidth: 1, borderColor: colors.border, borderRadius: 14, padding: 12,
    fontSize: 14, color: colors.text, backgroundColor: colors.background, textAlignVertical: "top",
  },
  submit: {
    marginTop: 16, height: 48, borderRadius: 14, backgroundColor: colors.primary,
    flexDirection: "row", alignItems: "center", justifyContent: "center", gap: 8,
  },
  submitText: { color: "#fff", fontSize: 15, fontWeight: "800" },
});
