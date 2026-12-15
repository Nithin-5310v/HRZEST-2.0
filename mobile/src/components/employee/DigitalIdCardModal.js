import React, { useMemo } from "react";
import { Modal, View, Text, StyleSheet, TouchableOpacity, Image, ActivityIndicator } from "react-native";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";

import { fetchMyQrCode } from "../../api/client";
import { useAuth } from "../../store/AuthContext";
import { useTheme } from "../../store/ThemeContext";

// The card face is a fixed printed design, the same in light and dark mode
// (a white card under a dark teal header, like a physical ID card). Only the
// backdrop and the Close bar follow the theme. Every text pair here reads at
// 4.5:1 or more.
const CARD = {
  headerGradient: ["#0F2027", "#203A43", "#2C5364"],
  onHeader: "#FFFFFF",
  onHeaderMuted: "#D0D5DD",
  accent: "#60A5FA",
  face: "#FFFFFF",
  avatarFill: "#2563EB",
  onAvatar: "#FFFFFF",
  text: "#101828",
  textSecondary: "#475467",
  textLight: "#667085",
  line: "#EEF1F5",
  fill: "#F4F6F9",
  deptBg: "#E0F2FE",
  deptText: "#0369A1",
  active: "#067647",
};

export default function DigitalIdCardModal({ visible, employee, onClose }) {
  const { user } = useAuth();
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  // Hooks must run unconditionally on every render -- the early
  // `if (!employee) return null` used to sit above this useState call,
  // which throws a "Rendered fewer hooks than expected" error the moment
  // `employee` is ever null on one render and non-null on another (e.g.
  // while ProfileScreen's data is still loading).
  const empId = employee?.employeeId || employee?.employee_id || "EMP-1001";
  const [qrBase64, setQrBase64] = React.useState(null);
  const [qrFailed, setQrFailed] = React.useState(false);

  // The attendance QR encodes a signed, permanently-replayable check-in
  // credential for this employee (see qr_generator.py's _qr_signature) --
  // it used to be fetched from a public, predictable static/ path, with a
  // fallback to a third-party QR-generator service that would have encoded
  // the bare, unsigned employee ID (forgeable by anyone). Both were real
  // vulnerabilities. Now fetched the same authenticated, base64-JSON way
  // every other binary asset in this app is (see IdCardScreen.js) -- if it
  // can't be fetched, this shows a plain "unavailable" state instead of
  // ever falling back to an insecure alternative.
  React.useEffect(() => {
    if (!visible) return;
    let cancelled = false;
    setQrBase64(null);
    setQrFailed(false);
    fetchMyQrCode()
      .then((res) => {
        if (!cancelled && res?.data?.ok) setQrBase64(res.data.image_base64);
        else if (!cancelled) setQrFailed(true);
      })
      .catch(() => {
        if (!cancelled) setQrFailed(true);
      });
    return () => { cancelled = true; };
  }, [visible]);

  if (!employee) return null;

  const companyName = (employee.company || user?.company || "Enterprise Workforce Platform").toUpperCase();

  return (
    <Modal visible={visible} transparent animationType="fade" onRequestClose={onClose}>
      <View style={styles.overlay}>
        <View style={styles.cardContainer}>
          <LinearGradient colors={CARD.headerGradient} style={styles.cardHeader}>
            <View style={styles.headerRow}>
              <Ionicons name="business" size={22} color={CARD.accent} />
              <Text style={styles.companyName}>{companyName}</Text>
            </View>
            <Text style={styles.cardSubtitle}>OFFICIAL IDENTIFICATION CARD</Text>
          </LinearGradient>

          <View style={styles.cardBody}>
            <View style={styles.avatarBorder}>
              {employee.photo ? (
                <Image source={{ uri: employee.photo }} style={styles.avatarImage} />
              ) : (
                <View style={styles.avatarFallback}>
                  <Text style={styles.avatarText}>{employee.name ? employee.name.charAt(0) : "E"}</Text>
                </View>
              )}
            </View>

            <Text style={styles.empName}>{employee.name || "Employee Name"}</Text>
            <Text style={styles.empRole}>{employee.role || "Software Engineer"}</Text>
            <View style={styles.badgeRow}>
              <View style={styles.deptBadge}>
                <Text style={styles.deptBadgeText}>{employee.department || "Engineering"}</Text>
              </View>
            </View>

            <View style={styles.detailsTable}>
              <View style={styles.detailRow}>
                <Text style={styles.detailLabel}>EMP ID:</Text>
                <Text style={styles.detailValue}>{empId}</Text>
              </View>
              <View style={styles.detailRow}>
                <Text style={styles.detailLabel}>STATUS:</Text>
                <Text style={[styles.detailValue, { color: CARD.active }]}>Active Staff</Text>
              </View>
            </View>

            <View style={styles.qrContainer}>
              {qrBase64 ? (
                <Image
                  source={{ uri: `data:image/png;base64,${qrBase64}` }}
                  style={{ width: 120, height: 120, borderRadius: 12 }}
                />
              ) : qrFailed ? (
                <View style={styles.qrUnavailable}>
                  <Ionicons name="qr-code-outline" size={32} color={CARD.textLight} />
                  <Text style={styles.qrUnavailableText}>QR unavailable</Text>
                </View>
              ) : (
                <View style={styles.qrUnavailable}>
                  <ActivityIndicator size="small" color={CARD.textLight} />
                </View>
              )}
              <Text style={styles.qrText}>Scan for Digital Verification</Text>
            </View>
          </View>

          <TouchableOpacity accessibilityRole="button" style={styles.closeBtn} onPress={onClose}>
            <Text style={styles.closeBtnText}>Close ID Card</Text>
          </TouchableOpacity>
        </View>
      </View>
    </Modal>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  overlay: { flex: 1, backgroundColor: colors.overlay, justifyContent: "center", alignItems: "center", padding: 20 },
  cardContainer: { width: "90%", backgroundColor: CARD.face, borderRadius: 24, overflow: "hidden", elevation: 12 },
  cardHeader: { paddingVertical: 18, paddingHorizontal: 20, alignItems: "center" },
  headerRow: { flexDirection: "row", alignItems: "center" },
  companyName: { fontSize: 15, fontWeight: "800", color: CARD.onHeader, marginLeft: 8, letterSpacing: 0.5 },
  cardSubtitle: { fontSize: 10, fontWeight: "700", color: CARD.onHeaderMuted, letterSpacing: 1.2, marginTop: 4 },
  cardBody: { alignItems: "center", padding: 20 },
  avatarBorder: { width: 90, height: 90, borderRadius: 45, borderWidth: 3, borderColor: CARD.accent, justifyContent: "center", alignItems: "center", marginTop: -40, backgroundColor: CARD.face, elevation: 4 },
  avatarImage: { width: 84, height: 84, borderRadius: 42 },
  avatarFallback: { width: 84, height: 84, borderRadius: 42, backgroundColor: CARD.avatarFill, justifyContent: "center", alignItems: "center" },
  avatarText: { fontSize: 24, fontWeight: "800", color: CARD.onAvatar },
  empName: { fontSize: 16, fontWeight: "800", color: CARD.text, marginTop: 10 },
  empRole: { fontSize: 12, fontWeight: "600", color: CARD.textSecondary, marginTop: 2 },
  badgeRow: { marginTop: 8 },
  deptBadge: { backgroundColor: CARD.deptBg, paddingHorizontal: 12, paddingVertical: 4, borderRadius: 12 },
  deptBadgeText: { fontSize: 11, fontWeight: "700", color: CARD.deptText },
  detailsTable: { width: "100%", marginTop: 16, borderTopWidth: 1, borderTopColor: CARD.line, paddingTop: 12 },
  detailRow: { flexDirection: "row", justifyContent: "space-between", marginBottom: 6 },
  detailLabel: { fontSize: 12, fontWeight: "700", color: CARD.textSecondary },
  detailValue: { fontSize: 12, fontWeight: "700", color: CARD.text },
  qrContainer: { alignItems: "center", marginTop: 14, paddingTop: 12, borderTopWidth: 1, borderTopColor: CARD.line, width: "100%" },
  qrText: { fontSize: 11, color: CARD.textLight, marginTop: 4 },
  qrUnavailable: { width: 120, height: 120, borderRadius: 12, backgroundColor: CARD.fill, justifyContent: "center", alignItems: "center", gap: 6 },
  qrUnavailableText: { fontSize: 10, color: CARD.textLight, fontWeight: "600" },
  closeBtn: { backgroundColor: colors.surfaceAlt, paddingVertical: 14, alignItems: "center" },
  closeBtnText: { color: colors.textSecondary, fontWeight: "700", fontSize: 13 },
});
