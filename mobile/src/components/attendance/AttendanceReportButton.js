// "Download report": the month's attendance report as a PDF -- the website's
// printable attendance report, same figures -- handed to the phone's share
// sheet (save to Files or Drive, open, send), like the payslip download.
import React, { useMemo, useState } from "react";
import { Alert, ActivityIndicator, Text, TouchableOpacity, StyleSheet } from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";
import { fetchMyAttendancePdf } from "../../api/client";
import { errorMessage } from "../../api/errors";
import { shareBase64File } from "../../utils/fileShare";

export default function AttendanceReportButton({ year, month }) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const [busy, setBusy] = useState(false);

  const download = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const res = await fetchMyAttendancePdf(year, month);
      if (res?.data?.ok && res.data.pdf_base64) {
        await shareBase64File(res.data.filename, res.data.pdf_base64, "application/pdf");
      } else {
        Alert.alert("Download failed", res?.data?.msg || "Download failed: the report couldn't be made.");
      }
    } catch (e) {
      Alert.alert("Download failed", errorMessage(e, "Download failed: the report couldn't be saved. Please try again."));
    } finally {
      setBusy(false);
    }
  };

  return (
    <TouchableOpacity accessibilityRole="button" testID="attendance-report-pdf" style={styles.button}
      onPress={download} disabled={busy}>
      {busy ? <ActivityIndicator size="small" color={colors.primaryText} />
        : <Ionicons name="download-outline" size={16} color={colors.primaryText} />}
      <Text style={styles.text}>Download report (PDF)</Text>
    </TouchableOpacity>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  button: {
    flexDirection: "row", alignItems: "center", justifyContent: "center", alignSelf: "flex-end",
    paddingVertical: 8, paddingHorizontal: 14, borderRadius: 12, marginBottom: 12,
    borderWidth: 1, borderColor: colors.border, backgroundColor: colors.card,
  },
  text: { marginLeft: 6, fontSize: 13, fontWeight: "700", color: colors.primaryText },
});
