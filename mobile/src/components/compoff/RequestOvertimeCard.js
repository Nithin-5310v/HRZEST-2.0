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
// The From-To time: 30-minute steps, half an hour to twelve hours long; an
// end before the start runs past midnight (utils/overtime_requests.py).
const STEP_MIN = 30;
const MIN_LEN = 30;
const MAX_LEN = 12 * 60;

export const toMinutes = (hhmm) => {
  const m = /^(\d{1,2}):(\d{2})/.exec(String(hhmm || ""));
  return m ? (Number(m[1]) * 60 + Number(m[2])) % 1440 : null;
};
export const fromMinutes = (mins) => {
  const m = ((mins % 1440) + 1440) % 1440;
  return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
};
export const lengthMinutes = (start, end) => ((toMinutes(end) - toMinutes(start)) % 1440 + 1440) % 1440;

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

export const fmtLength = (mins) => {
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  if (!h) return `${m} m`;
  return m ? `${h} h ${m} m` : `${h} h`;
};

export default function RequestOvertimeCard({ approver, defaultStart, defaultEnd, onSubmitted }) {
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const options = React.useMemo(() => dateOptions(), []);
  const [date, setDate] = React.useState(options[DAYS_BACK].iso);
  const [start, setStart] = React.useState(defaultStart || "18:00");
  const [end, setEnd] = React.useState(defaultEnd || "20:00");
  const touched = React.useRef(false);
  const [reason, setReason] = React.useState("");
  const [sending, setSending] = React.useState(false);
  const listRef = React.useRef(null);

  // The shift's end arrives with the screen's data: start there until the
  // employee changes the time.
  React.useEffect(() => {
    if (!touched.current && defaultStart && defaultEnd) {
      setStart(defaultStart);
      setEnd(defaultEnd);
    }
  }, [defaultStart, defaultEnd]);

  const length = lengthMinutes(start, end);
  const step = (setter, value, delta) => {
    touched.current = true;
    setter(fromMinutes(toMinutes(value) + delta));
  };

  const submit = async () => {
    const text = reason.trim();
    if (!text) {
      Alert.alert("Missing reason", "Missing reason: say what the overtime is for.");
      return;
    }
    if (length < MIN_LEN || length > MAX_LEN) {
      Alert.alert("Invalid time", "Invalid time: overtime must be between 0.5 and 12 hours long.");
      return;
    }
    setSending(true);
    try {
      const res = await requestOvertime(date, start, end, text);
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
          <Ionicons name="time" size={18} color={colors.primaryText} />
        </View>
        <View style={{ flex: 1 }}>
          <Text style={styles.title}>Request overtime</Text>
          <Text style={styles.sub}>
            Pick the time you will work after your shift. Once it is approved you can check in again
            from 15 minutes before the start, and the time you work in it is paid.
          </Text>
        </View>
      </View>
      <Text style={styles.goesTo} testID="ot-approver">
        Goes to: <Text style={styles.goesToName}>{approver || "your HR"}</Text>
      </Text>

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

      <View style={styles.timeRow}>
        {[["From", start, setStart, "ot-start"], ["To", end, setEnd, "ot-end"]].map(([label, value, setter, id]) => (
          <View key={id} style={{ flex: 1 }}>
            <Text style={styles.label}>{label}</Text>
            <View style={styles.stepper}>
              <TouchableOpacity style={styles.stepBtn} onPress={() => step(setter, value, -STEP_MIN)}
                accessibilityLabel={`${label} earlier`}>
                <Ionicons name="remove" size={20} color={colors.primaryText} />
              </TouchableOpacity>
              <Text style={styles.hours} testID={id}>{value}</Text>
              <TouchableOpacity style={styles.stepBtn} onPress={() => step(setter, value, STEP_MIN)}
                accessibilityLabel={`${label} later`}>
                <Ionicons name="add" size={20} color={colors.primaryText} />
              </TouchableOpacity>
            </View>
          </View>
        ))}
      </View>
      <Text style={[styles.lengthNote, (length < MIN_LEN || length > MAX_LEN) && { color: colors.dangerText }]}
        testID="ot-length">
        {fmtLength(length)} of overtime{toMinutes(end) < toMinutes(start) ? ", ending after midnight" : ""}
      </Text>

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
        {sending ? <ActivityIndicator color={colors.onPrimary} /> : (
          <>
            <Ionicons name="send" size={16} color={colors.onPrimary} />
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
  goesTo: { fontSize: 13, color: colors.textSecondary, marginTop: 6 },
  goesToName: { fontWeight: "800", color: colors.text },
  timeRow: { flexDirection: "row", gap: 10 },
  lengthNote: { fontSize: 12, fontWeight: "600", color: colors.textSecondary, marginTop: 8 },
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
  chipTextOn: { color: colors.onPrimary },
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
  submitText: { color: colors.onPrimary, fontSize: 15, fontWeight: "800" },
});
