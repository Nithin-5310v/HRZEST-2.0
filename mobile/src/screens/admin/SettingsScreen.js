import React, { useState, useEffect } from "react";
import {
  ScrollView,
  StyleSheet,
  View,
  Text,
  TouchableOpacity,
  TextInput,
  Switch,
  Alert,
  Modal,
  ActivityIndicator,
} from "react-native";
import SafeAreaView from "../../components/SafeAreaView";
import { DrawerActions } from "@react-navigation/native";
import { Ionicons } from "@expo/vector-icons";
import { LinearGradient } from "expo-linear-gradient";

import AdminHeader from "../../components/admin/AdminHeader";
import { useAuth } from "../../store/AuthContext";
import { useTheme } from "../../store/ThemeContext";
import {
  fetchShifts, createShift, deleteShift, assignShift, fetchSettings, saveCompanySettings, saveGeoRadius,
  toggleCompanyFeature, fetchAdminProfile, changeAdminPassword, saveSalaryRules,
} from "../../api/client";
import { reportError } from "../../utils/crashReporting";

import { errorMessage } from "../../api/errors";
import { shiftMidpoint } from "../../utils/shifts";
// company_settings.working_days is a free-form CSV of day abbreviations
// (e.g. "Mon,Tue,Wed,Thu,Fri"), but this screen's UI is a simpler 3-chip
// picker -- these two maps translate between them so the picker can stay
// simple while still round-tripping the real column faithfully.
const WORKING_DAYS_OPTIONS = {
  "Mon - Fri": "Mon,Tue,Wed,Thu,Fri",
  "Mon - Sat": "Mon,Tue,Wed,Thu,Fri,Sat",
  "All 7 Days": "Mon,Tue,Wed,Thu,Fri,Sat,Sun",
};
const workingDaysCsvToLabel = (csv) => {
  const set = new Set((csv || "").split(",").map((d) => d.trim()).filter(Boolean));
  if (set.size === 7) return "All 7 Days";
  if (set.size === 6 && set.has("Sat")) return "Mon - Sat";
  return "Mon - Fri";
};

export default function SettingsScreen({ navigation, route }) {
  const { signOut } = useAuth();
  const { colors, isDark, toggleTheme } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);

  // Tab State: 'company' | 'shifts' | 'attendance' | 'security' | 'notifications' | 'payroll' | 'profile'
  const initialTab = route?.params?.tab || "company";
  const [activeTab, setActiveTab] = useState(initialTab);

  useEffect(() => {
    if (route?.params?.tab) {
      setActiveTab(route.params.tab);
    }
  }, [route?.params?.tab]);

  // Form States - Company -- real values loaded from GET /api/settings
  // below (empty/neutral until then, not fabricated placeholder text).
  const [companyName, setCompanyName] = useState("");
  const [companyCode, setCompanyCode] = useState("");
  const [timezone, setTimezone] = useState("Asia/Kolkata");
  const [workingDays, setWorkingDays] = useState("Mon - Fri");
  const [savingCompany, setSavingCompany] = useState(false);
  const [savingAttendance, setSavingAttendance] = useState(false);
  const [changingPassword, setChangingPassword] = useState(false);

  // Admin Profile -- real values from GET /api/admin/profile.
  const [profileUsername, setProfileUsername] = useState("");
  const [profileEmail, setProfileEmail] = useState("");
  const [profileRole, setProfileRole] = useState("admin");
  const [profileCreatedAt, setProfileCreatedAt] = useState("");

  // Shifts -- real data from /api/shifts (Bearer-compatible), not the
  // hardcoded 3-shift list this used to show regardless of what actually
  // existed in the database.
  const [shifts, setShifts] = useState([]);
  // Who is on which shift (/api/shifts sends it), for the Assign list.
  const [shiftEmployees, setShiftEmployees] = useState([]);
  const [assignTarget, setAssignTarget] = useState(null);
  const [gracePeriod, setGracePeriod] = useState("15");
  const [savingShiftRules, setSavingShiftRules] = useState(false);

  // Form States - Attendance & Geofence -- geofenceEnabled/faceRecog map to
  // real company_settings.geo_enabled/face_auth_enabled columns (toggled
  // instantly via /api/settings/toggle_feature, same as web); radius/lat/lon
  // map to geo_radius/office_lat/office_lon, saved via /api/settings/geo_radius.
  // livenessCheck/autoCheckout were removed -- neither has any backing
  // column anywhere in this codebase (web doesn't have them either), so
  // there was nothing for a Save button to actually persist.
  const [geofenceEnabled, setGeofenceEnabled] = useState(false);
  const [geofenceRadius, setGeofenceRadius] = useState("200");
  const [latitude, setLatitude] = useState("");
  const [longitude, setLongitude] = useState("");
  const [faceRecog, setFaceRecog] = useState(false);
  // The website's other check-in methods (Settings -> Attendance).
  const [qrEnabled, setQrEnabled] = useState(false);
  const [fingerprintEnabled, setFingerprintEnabled] = useState(false);

  // Form States - Security
  // Read-only here: the website changes it behind the authenticator step-up.
  const [sessionTimeout, setSessionTimeout] = useState("");
  const [currentPass, setCurrentPass] = useState("");
  const [newPass, setNewPass] = useState("");
  const [confirmPass, setConfirmPass] = useState("");

  // Form States - Notifications -- match company_settings' real
  // notify_leave/notify_payslip/notify_resignation/notify_doc_expiry
  // columns exactly (same four events templates/settings.html's own
  // "Notification Triggers" section exposes), toggled instantly via
  // /api/settings/toggle_feature. The previous push/digest/late-alert
  // framing here had no corresponding column anywhere -- there was
  // nothing for those switches to actually turn on or off.
  const [notifyLeave, setNotifyLeave] = useState(false);
  const [notifyPayslip, setNotifyPayslip] = useState(false);
  const [notifyResignation, setNotifyResignation] = useState(false);
  const [notifyDocExpiry, setNotifyDocExpiry] = useState(false);

  // Form States - Payroll -- real company_settings.late_deduction_pct /
  // half_day_deduction_pct / holiday_pay / leave_pay columns (same fields
  // templates/settings.html's "salary" tab saves via save_salary_rules).
  // The previous payDay/overtimeRate/standardWorkingDays/autoTax/
  // autoEmailPayslip fields had no backing column anywhere -- Save was a
  // permanent no-op alert.
  const [lateDeductionPct, setLateDeductionPct] = useState("10");
  const [halfDayDeductionPct, setHalfDayDeductionPct] = useState("50");
  const [holidayPay, setHolidayPay] = useState("paid");
  const [leavePay, setLeavePay] = useState("exclude");
  // The website's half-day hours and early-logout rules (Payroll Rules).
  const [halfDayMinHours, setHalfDayMinHours] = useState("");
  const [earlyLogoutHourly, setEarlyLogoutHourly] = useState(false);
  const [savingPayrollRules, setSavingPayrollRules] = useState(false);

  // Modal State for Adding Shift
  const [addShiftModal, setAddShiftModal] = useState(false);
  const [newShiftName, setNewShiftName] = useState("");
  const [newShiftStart, setNewShiftStart] = useState("09:00 AM");
  const [newShiftEnd, setNewShiftEnd] = useState("06:00 PM");

  const tabs = [
    { id: "company", label: "Company", icon: "business" },
    { id: "shifts", label: "Shifts", icon: "time" },
    { id: "attendance", label: "Attendance", icon: "location" },
    { id: "security", label: "Security", icon: "shield-checkmark" },
    { id: "notifications", label: "Alerts", icon: "notifications" },
    { id: "payroll", label: "Payroll", icon: "wallet" },
    { id: "profile", label: "Admin Profile", icon: "person" },
  ];

  // Grace minutes (Shifts tab) and late/half-day deduction % + holiday/leave
  // pay (Payroll tab) all live on the same company_settings row and save
  // together via one call, same as web's single "salary" tab form.
  const handleSaveSalaryRules = async (setSavingFlag) => {
    setSavingFlag(true);
    let res;
    try {
      res = await saveSalaryRules(
        parseFloat(lateDeductionPct) || 0,
        parseFloat(halfDayDeductionPct) || 0,
        parseInt(gracePeriod, 10) || 0,
        holidayPay,
        leavePay,
        {
          ...(halfDayMinHours !== "" && Number.isFinite(parseFloat(halfDayMinHours))
            ? { half_day_min_hours: parseFloat(halfDayMinHours) } : {}),
          early_logout_hourly: earlyLogoutHourly,
        }
      );
    } catch (e) {
      res = e?.response;
    }
    setSavingFlag(false);
    if (!res?.data?.ok) {
      Alert.alert("Save Failed", res?.data?.msg || "Could not save salary rules.");
      return;
    }
    Alert.alert("Saved", "Salary rules updated.");
  };

  const loadSettingsAndProfile = async () => {
    try {
      const [settingsRes, profileRes] = await Promise.all([
        fetchSettings().catch(() => null),
        fetchAdminProfile().catch(() => null),
      ]);
      const s = settingsRes?.data?.ok ? settingsRes.data.settings : null;
      if (s) {
        setCompanyName(s.company_name || "");
        setCompanyCode(s.company_code || "");
        setTimezone(s.timezone || "Asia/Kolkata");
        setWorkingDays(workingDaysCsvToLabel(s.working_days));
        setGeofenceEnabled(!!s.geo_enabled);
        setGeofenceRadius(s.geo_radius != null ? String(s.geo_radius) : "200");
        setLatitude(s.office_lat != null ? String(s.office_lat) : "");
        setLongitude(s.office_lon != null ? String(s.office_lon) : "");
        setFaceRecog(!!s.face_auth_enabled);
        setQrEnabled(!!s.qr_enabled);
        setFingerprintEnabled(!!s.fingerprint_enabled);
        setSessionTimeout(s.session_timeout != null ? String(s.session_timeout) : "");
        setHalfDayMinHours(s.half_day_min_hours != null ? String(s.half_day_min_hours) : "");
        setEarlyLogoutHourly(Number(s.early_logout_hourly) === 1);
        setNotifyLeave(!!s.notify_leave);
        setNotifyPayslip(!!s.notify_payslip);
        setNotifyResignation(!!s.notify_resignation);
        setNotifyDocExpiry(!!s.notify_doc_expiry);
        setGracePeriod(s.grace_minutes != null ? String(s.grace_minutes) : "15");
        setLateDeductionPct(s.late_deduction_pct != null ? String(s.late_deduction_pct) : "10");
        setHalfDayDeductionPct(s.half_day_deduction_pct != null ? String(s.half_day_deduction_pct) : "50");
        setHolidayPay(s.holiday_pay === "unpaid" ? "unpaid" : "paid");
        setLeavePay(s.leave_pay === "absent" ? "absent" : "exclude");
      }
      const p = profileRes?.data?.ok ? profileRes.data : null;
      if (p) {
        setProfileUsername(p.username || "");
        setProfileEmail(p.email || "");
        setProfileRole(p.role || "admin");
        setProfileCreatedAt(p.created_at || "");
      }
    } catch (_) {
      // Fail quiet -- fields just stay at their neutral defaults.
    }
  };

  useEffect(() => {
    loadSettingsAndProfile();
  }, []);

  const handleSaveCompany = async () => {
    if (!companyName.trim()) {
      Alert.alert("Validation Error", "Company name is required.");
      return;
    }
    setSavingCompany(true);
    let res;
    try {
      res = await saveCompanySettings(
        companyName.trim(), companyCode.trim(), timezone, WORKING_DAYS_OPTIONS[workingDays]
      );
    } catch (e) {
      res = e?.response;
    }
    setSavingCompany(false);
    if (!res?.data?.ok) {
      Alert.alert("Save Failed", res?.data?.msg || "Could not save company info.");
      return;
    }
    Alert.alert("Saved", "Company info updated.");
  };

  // geo_enabled/face_auth_enabled/notify_* all save instantly on toggle,
  // same as web's toggle_feature -- optimistic update with rollback on
  // failure rather than a separate "Save" step for a single switch.
  const handleToggleFeature = async (feature, value, setter) => {
    setter(value);
    let res;
    try {
      res = await toggleCompanyFeature(feature, value);
    } catch (e) {
      res = e?.response;
    }
    if (!res?.data?.ok) {
      setter(!value);
      Alert.alert("Update Failed", res?.data?.msg || "Could not update this setting.");
    }
  };

  const handleSaveAttendance = async () => {
    const radiusNum = parseInt(geofenceRadius, 10);
    if (!radiusNum || radiusNum < 50 || radiusNum > 5000) {
      Alert.alert("Validation Error", "Geofence radius must be between 50 and 5000 metres.");
      return;
    }
    setSavingAttendance(true);
    let res;
    try {
      res = await saveGeoRadius(radiusNum, latitude.trim(), longitude.trim());
    } catch (e) {
      res = e?.response;
    }
    setSavingAttendance(false);
    if (!res?.data?.ok) {
      Alert.alert("Save Failed", res?.data?.msg || "Could not save attendance settings.");
      return;
    }
    Alert.alert("Saved", "Attendance settings updated.");
  };

  const handleChangePassword = async () => {
    if (!currentPass || !newPass || !confirmPass) {
      Alert.alert("Validation Error", "Please fill in all password fields.");
      return;
    }
    if (newPass !== confirmPass) {
      Alert.alert("Error", "New password and confirmation do not match.");
      return;
    }
    if (newPass.length < 12) {
      Alert.alert("Error", "New password must be at least 12 characters.");
      return;
    }
    setChangingPassword(true);
    let res;
    try {
      res = await changeAdminPassword(currentPass, newPass, confirmPass);
    } catch (e) {
      res = e?.response;
    }
    setChangingPassword(false);
    if (!res?.data?.ok) {
      Alert.alert("Change Failed", res?.data?.msg || "Could not change password.");
      return;
    }
    setCurrentPass("");
    setNewPass("");
    setConfirmPass("");
    Alert.alert("Success", "Your password was changed.");
  };

  // Converts a "09:00 AM" / "6:30 PM" style string (what this form collects)
  // into the 24-hour "HH:MM" the API expects (matches what /api/shifts GET
  // already returns, so the round-trip is consistent).
  const to24Hour = (t) => {
    const m = /^(\d{1,2}):(\d{2})\s*(AM|PM)$/i.exec(t.trim());
    if (!m) return t.trim();
    let [, h, min, period] = m;
    h = parseInt(h, 10);
    if (period.toUpperCase() === "PM" && h !== 12) h += 12;
    if (period.toUpperCase() === "AM" && h === 12) h = 0;
    return `${String(h).padStart(2, "0")}:${min}`;
  };

  const loadShifts = async () => {
    try {
      const res = await fetchShifts();
      if (res?.data?.ok && Array.isArray(res.data.shifts)) {
        setShifts(res.data.shifts);
        setShiftEmployees(Array.isArray(res.data.employees) ? res.data.employees : []);
      }
    } catch (e) { reportError(e, { where: "SettingsScreen" }); }
  };

  useEffect(() => {
    loadShifts();
  }, []);

  const handleAddShift = async () => {
    if (!newShiftName.trim()) {
      Alert.alert("Error", "Please enter shift name.");
      return;
    }
    try {
      const start24 = to24Hour(newShiftStart);
      const end24 = to24Hour(newShiftEnd);
      // Half-day cut-off: halfway through the shift (it used to be a fixed
      // 13:00, wrong for any shift that isn't 9 to 6).
      const res = await createShift(newShiftName.trim(), start24, shiftMidpoint(start24, end24), end24);
      if (res?.data?.ok) {
        Alert.alert("Success", `Shift "${newShiftName}" created successfully!`);
        setAddShiftModal(false);
        setNewShiftName("");
        await loadShifts();
      } else {
        Alert.alert("Failed", res?.data?.msg || "Could not create shift.");
      }
    } catch (e) {
      Alert.alert("Failed", errorMessage(e, "Could not create shift."));
    }
  };

  const handleDeleteShift = (shift) => {
    Alert.alert(
      "Delete shift",
      `Delete "${shift.name}"? Employees on it go back to the default shift.`,
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Delete", style: "destructive", onPress: async () => {
            try {
              const res = await deleteShift(shift.id);
              if (!res?.data?.ok) throw new Error(res?.data?.msg);
              await loadShifts();
            } catch (e) {
              Alert.alert("Delete failed", errorMessage(e, "Could not delete the shift."));
            }
          },
        },
      ],
    );
  };

  const handleAssignShift = async (shiftId) => {
    const target = assignTarget;
    setAssignTarget(null);
    if (!target) return;
    try {
      const res = await assignShift(target.emp_id, shiftId);
      if (!res?.data?.ok) throw new Error(res?.data?.msg);
      await loadShifts();
    } catch (e) {
      Alert.alert("Assign failed", errorMessage(e, "Could not assign the shift."));
    }
  };

  return (
    <LinearGradient colors={colors.screenGradient} style={styles.container}>
      <SafeAreaView style={{ flex: 1 }}>
        <AdminHeader
          title="System Settings"
          onMenu={() => navigation.dispatch(DrawerActions.openDrawer())}
        />

        {/* Dark mode: above the tabs, so it is there whichever tab is open */}
        <View style={styles.appearanceRow}>
          <Ionicons name={isDark ? "moon" : "sunny-outline"} size={18} color={colors.primaryText} />
          <Text style={styles.appearanceText}>Dark Mode</Text>
          <Switch
            accessibilityLabel="Dark mode"
            value={isDark}
            onValueChange={toggleTheme}
            trackColor={{ false: colors.borderStrong, true: colors.primary }}
          />
        </View>

        {/* Horizontal Navigation Tabs */}
        <View style={styles.tabBarContainer}>
          <ScrollView
            horizontal
            showsHorizontalScrollIndicator={false}
            contentContainerStyle={styles.tabBarContent}
          >
            {tabs.map((tab) => {
              const isActive = activeTab === tab.id;
              return (
                <TouchableOpacity accessibilityRole="button"
                  key={tab.id}
                  activeOpacity={0.8}
                  style={[styles.tabButton, isActive && styles.tabButtonActive]}
                  onPress={() => setActiveTab(tab.id)}
                >
                  <Ionicons
                    name={tab.icon}
                    size={16}
                    color={isActive ? colors.onPrimary : colors.textSecondary}
                  />
                  <Text style={[styles.tabText, isActive && styles.tabTextActive]}>
                    {tab.label}
                  </Text>
                </TouchableOpacity>
              );
            })}
          </ScrollView>
        </View>

        {/* Tab Content Container */}
        <ScrollView
          showsVerticalScrollIndicator={false}
          contentContainerStyle={styles.content}
        >
          {/* TAB 1: COMPANY INFO */}
          {activeTab === "company" && (
            <View style={styles.card}>
              <View style={styles.cardHeader}>
                <Ionicons name="business" size={22} color={colors.primaryText} />
                <Text style={styles.cardHeaderTitle}>Company & Organization Profile</Text>
              </View>

              <View style={styles.inputGroup}>
                <Text style={styles.label}>COMPANY NAME</Text>
                <TextInput
                  style={styles.input}
                  value={companyName}
                  onChangeText={setCompanyName}
                />
              </View>

              <View style={styles.inputGroup}>
                <Text style={styles.label}>COMPANY CODE</Text>
                <TextInput
                  style={styles.input}
                  value={companyCode}
                  onChangeText={setCompanyCode}
                />
              </View>

              <View style={styles.inputGroup}>
                <Text style={styles.label}>WORKING DAYS POLICY</Text>
                <View style={styles.daysToggleRow}>
                  {["Mon - Fri", "Mon - Sat", "All 7 Days"].map((option) => (
                    <TouchableOpacity accessibilityRole="button"
                      key={option}
                      style={[
                        styles.chipBtn,
                        workingDays === option && styles.chipBtnActive,
                      ]}
                      onPress={() => setWorkingDays(option)}
                    >
                      <Text
                        style={[
                          styles.chipText,
                          workingDays === option && styles.chipTextActive,
                        ]}
                      >
                        {option}
                      </Text>
                    </TouchableOpacity>
                  ))}
                </View>
              </View>

              <TouchableOpacity accessibilityRole="button"
                style={styles.saveButton}
                activeOpacity={0.8}
                onPress={handleSaveCompany}
                disabled={savingCompany}
              >
                {savingCompany ? (
                  <ActivityIndicator color={colors.onPrimary} />
                ) : (
                  <>
                    <Ionicons name="checkmark-circle-outline" size={18} color={colors.onPrimary} />
                    <Text style={styles.saveButtonText}>Save Profile Settings</Text>
                  </>
                )}
              </TouchableOpacity>
            </View>
          )}

          {/* TAB 2: SHIFTS & TIMINGS */}
          {activeTab === "shifts" && (
            <View style={styles.card}>
              <View style={styles.cardHeaderBetween}>
                <View style={{ flexDirection: "row", alignItems: "center" }}>
                  <Ionicons name="time" size={22} color={colors.primaryText} />
                  <Text style={[styles.cardHeaderTitle, { marginLeft: 8 }]}>Work Shifts & Grace Timings</Text>
                </View>
                <TouchableOpacity accessibilityRole="button"
                  style={styles.smallAddBtn}
                  onPress={() => setAddShiftModal(true)}
                >
                  <Ionicons name="add-circle" size={16} color={colors.primaryText} />
                  <Text style={styles.smallAddBtnText}>Add Shift</Text>
                </TouchableOpacity>
              </View>

              <View style={styles.inputGroup}>
                <Text style={styles.label}>GRACE MINUTES</Text>
                <TextInput
                  style={styles.input}
                  value={gracePeriod}
                  onChangeText={setGracePeriod}
                  keyboardType="numeric"
                />
              </View>

              <Text style={[styles.label, { marginTop: 12, marginBottom: 10 }]}>ACTIVE SHIFTS SCHEDULE</Text>

              {shifts.map((s) => (
                <View key={s.id} style={styles.shiftCardItem}>
                  <View style={styles.shiftIconBox}>
                    <Ionicons name="alarm-outline" size={20} color={colors.primaryText} />
                  </View>
                  <View style={{ flex: 1, marginLeft: 12 }}>
                    <Text style={styles.shiftName}>{s.name}</Text>
                    <Text style={styles.shiftTiming}>
                      {s.start} — {s.end} (Half: {s.half})
                    </Text>
                  </View>
                  <View style={styles.activeTag}>
                    <Text style={styles.activeTagText}>Active</Text>
                  </View>
                  <TouchableOpacity accessibilityRole="button" accessibilityLabel={`Delete ${s.name}`}
                    onPress={() => handleDeleteShift(s)} style={{ marginLeft: 10, padding: 4 }}>
                    <Ionicons name="trash-outline" size={18} color={colors.dangerText} />
                  </TouchableOpacity>
                </View>
              ))}

              {shiftEmployees.length > 0 ? (
                <>
                  <Text style={[styles.label, { marginTop: 16, marginBottom: 10 }]}>ASSIGN SHIFTS</Text>
                  {shiftEmployees.map((e) => (
                    <TouchableOpacity accessibilityRole="button" key={e.emp_id}
                      style={styles.settingRow} onPress={() => setAssignTarget(e)}>
                      <View style={{ flex: 1 }}>
                        <Text style={styles.settingRowTitle}>{e.name}</Text>
                        <Text style={styles.settingRowSub}>{e.emp_id}{e.role ? ` · ${e.role}` : ""}</Text>
                      </View>
                      <Text style={[styles.settingRowSub, { marginRight: 6 }]}>{e.shift_name || "Default"}</Text>
                      <Ionicons name="chevron-forward" size={16} color={colors.textSecondary} />
                    </TouchableOpacity>
                  ))}
                </>
              ) : null}

              <TouchableOpacity accessibilityRole="button"
                style={styles.saveButton}
                activeOpacity={0.8}
                onPress={() => handleSaveSalaryRules(setSavingShiftRules)}
                disabled={savingShiftRules}
              >
                {savingShiftRules ? (
                  <ActivityIndicator color={colors.onPrimary} />
                ) : (
                  <>
                    <Ionicons name="checkmark-circle-outline" size={18} color={colors.onPrimary} />
                    <Text style={styles.saveButtonText}>Update Shift Rules</Text>
                  </>
                )}
              </TouchableOpacity>
            </View>
          )}

          {/* TAB 3: ATTENDANCE & GEOFENCE */}
          {activeTab === "attendance" && (
            <View style={styles.card}>
              <View style={styles.cardHeader}>
                <Ionicons name="location" size={22} color={colors.primaryText} />
                <Text style={styles.cardHeaderTitle}>GPS Geofence & Facial Verification</Text>
              </View>

              <View style={styles.settingRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.settingRowTitle}>GPS Geofence Restriction</Text>
                  <Text style={styles.settingRowSub}>Limit check-in to office GPS radius</Text>
                </View>
                <Switch
                  value={geofenceEnabled}
                  onValueChange={(v) => handleToggleFeature("geo_enabled", v, setGeofenceEnabled)}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                  thumbColor={colors.onPrimary}
                />
              </View>

              {geofenceEnabled && (
                <>
                  <View style={styles.inputGroup}>
                    <Text style={styles.label}>GEOFENCE RADIUS (METERS)</Text>
                    <TextInput
                      style={styles.input}
                      value={geofenceRadius}
                      onChangeText={setGeofenceRadius}
                      keyboardType="numeric"
                    />
                  </View>

                  <View style={styles.twoCol}>
                    <View style={[styles.inputGroup, { flex: 1, marginRight: 8 }]}>
                      <Text style={styles.label}>LATITUDE</Text>
                      <TextInput
                        style={styles.input}
                        value={latitude}
                        onChangeText={setLatitude}
                      />
                    </View>
                    <View style={[styles.inputGroup, { flex: 1, marginLeft: 8 }]}>
                      <Text style={styles.label}>LONGITUDE</Text>
                      <TextInput
                        style={styles.input}
                        value={longitude}
                        onChangeText={setLongitude}
                      />
                    </View>
                  </View>
                </>
              )}

              <View style={styles.divider} />

              <View style={styles.settingRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.settingRowTitle}>Facial Recognition Matching</Text>
                  <Text style={styles.settingRowSub}>Verify employee selfie on check-in</Text>
                </View>
                <Switch
                  value={faceRecog}
                  onValueChange={(v) => handleToggleFeature("face_auth_enabled", v, setFaceRecog)}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                  thumbColor={colors.onPrimary}
                />
              </View>

              <View style={styles.settingRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.settingRowTitle}>QR Code Check-in</Text>
                  <Text style={styles.settingRowSub}>Employees scan their QR code to check in</Text>
                </View>
                <Switch
                  value={qrEnabled}
                  onValueChange={(v) => handleToggleFeature("qr_enabled", v, setQrEnabled)}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                  thumbColor={colors.onPrimary}
                />
              </View>

              <View style={styles.settingRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.settingRowTitle}>Fingerprint Check-in</Text>
                  <Text style={styles.settingRowSub}>Verify with the phone's fingerprint or the kiosk passkey</Text>
                </View>
                <Switch
                  value={fingerprintEnabled}
                  onValueChange={(v) => handleToggleFeature("fingerprint_enabled", v, setFingerprintEnabled)}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                  thumbColor={colors.onPrimary}
                />
              </View>

              <TouchableOpacity accessibilityRole="button"
                style={styles.saveButton}
                activeOpacity={0.8}
                onPress={handleSaveAttendance}
                disabled={savingAttendance}
              >
                {savingAttendance ? (
                  <ActivityIndicator color={colors.onPrimary} />
                ) : (
                  <>
                    <Ionicons name="checkmark-circle-outline" size={18} color={colors.onPrimary} />
                    <Text style={styles.saveButtonText}>Save Geofence Radius & Location</Text>
                  </>
                )}
              </TouchableOpacity>
            </View>
          )}

          {/* TAB 4: SECURITY */}
          {activeTab === "security" && (
            <View style={styles.card}>
              <View style={styles.cardHeader}>
                <Ionicons name="shield-checkmark" size={22} color={colors.primaryText} />
                <Text style={styles.cardHeaderTitle}>Security & Access Control</Text>
              </View>

              <View style={styles.inputGroup}>
                <Text style={styles.label}>SESSION INACTIVITY TIMEOUT (MINUTES)</Text>
                <Text style={styles.settingRowTitle}>{sessionTimeout ? `${sessionTimeout} minutes` : "--"}</Text>
                <Text style={styles.settingRowSub}>
                  Change it on the website: Settings, Security. It asks for your authenticator code first.
                </Text>
              </View>

              <View style={styles.divider} />

              <Text style={[styles.cardHeaderTitle, { fontSize: 16, marginBottom: 14 }]}>Change Admin Password</Text>

              <View style={styles.inputGroup}>
                <Text style={styles.label}>CURRENT PASSWORD</Text>
                <TextInput
                  style={styles.input}
                  secureTextEntry
                  value={currentPass}
                  onChangeText={setCurrentPass}
                  placeholder="••••••••"
                  placeholderTextColor={colors.placeholder}
                />
              </View>

              <View style={styles.inputGroup}>
                <Text style={styles.label}>NEW PASSWORD</Text>
                <TextInput
                  style={styles.input}
                  secureTextEntry
                  value={newPass}
                  onChangeText={setNewPass}
                  placeholder="••••••••"
                  placeholderTextColor={colors.placeholder}
                />
              </View>

              <View style={styles.inputGroup}>
                <Text style={styles.label}>CONFIRM NEW PASSWORD</Text>
                <TextInput
                  style={styles.input}
                  secureTextEntry
                  value={confirmPass}
                  onChangeText={setConfirmPass}
                  placeholder="••••••••"
                  placeholderTextColor={colors.placeholder}
                />
              </View>

              <TouchableOpacity accessibilityRole="button"
                style={styles.saveButton}
                activeOpacity={0.8}
                onPress={handleChangePassword}
                disabled={changingPassword}
              >
                {changingPassword ? (
                  <ActivityIndicator color={colors.onPrimary} />
                ) : (
                  <>
                    <Ionicons name="key-outline" size={18} color={colors.onPrimary} />
                    <Text style={styles.saveButtonText}>Update Admin Password</Text>
                  </>
                )}
              </TouchableOpacity>
            </View>
          )}

          {/* TAB 5: NOTIFICATIONS */}
          {activeTab === "notifications" && (
            <View style={styles.card}>
              <View style={styles.cardHeader}>
                <Ionicons name="notifications" size={22} color={colors.primaryText} />
                <Text style={styles.cardHeaderTitle}>Notification Preferences & Alerts</Text>
              </View>

              <Text style={{ fontSize: 12, color: colors.textSecondary, marginBottom: 4 }}>
                Choose which events send an email to admins. Each toggle saves immediately.
              </Text>

              <View style={styles.settingRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.settingRowTitle}>New Leave Request</Text>
                  <Text style={styles.settingRowSub}>When an employee submits a leave</Text>
                </View>
                <Switch
                  value={notifyLeave}
                  onValueChange={(v) => handleToggleFeature("notify_leave", v, setNotifyLeave)}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                  thumbColor={colors.onPrimary}
                />
              </View>

              <View style={styles.settingRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.settingRowTitle}>Payslip Sent</Text>
                  <Text style={styles.settingRowSub}>Confirmation when payslip is emailed</Text>
                </View>
                <Switch
                  value={notifyPayslip}
                  onValueChange={(v) => handleToggleFeature("notify_payslip", v, setNotifyPayslip)}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                  thumbColor={colors.onPrimary}
                />
              </View>

              <View style={styles.settingRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.settingRowTitle}>Resignation Submitted</Text>
                  <Text style={styles.settingRowSub}>New resignation request received</Text>
                </View>
                <Switch
                  value={notifyResignation}
                  onValueChange={(v) => handleToggleFeature("notify_resignation", v, setNotifyResignation)}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                  thumbColor={colors.onPrimary}
                />
              </View>

              <View style={styles.settingRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.settingRowTitle}>Document Expiry Alert</Text>
                  <Text style={styles.settingRowSub}>Before employee documents expire</Text>
                </View>
                <Switch
                  value={notifyDocExpiry}
                  onValueChange={(v) => handleToggleFeature("notify_doc_expiry", v, setNotifyDocExpiry)}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                  thumbColor={colors.onPrimary}
                />
              </View>
            </View>
          )}

          {/* TAB 6: PAYROLL RULES */}
          {activeTab === "payroll" && (
            <View style={styles.card}>
              <View style={styles.cardHeader}>
                <Ionicons name="wallet" size={22} color={colors.primaryText} />
                <Text style={styles.cardHeaderTitle}>Payroll & Compensation Rules</Text>
              </View>

              <View style={styles.twoCol}>
                <View style={[styles.inputGroup, { flex: 1, marginRight: 8 }]}>
                  <Text style={styles.label}>LATE DEDUCTION %</Text>
                  <TextInput
                    style={styles.input}
                    value={lateDeductionPct}
                    onChangeText={setLateDeductionPct}
                    keyboardType="numeric"
                  />
                </View>
                <View style={[styles.inputGroup, { flex: 1, marginLeft: 8 }]}>
                  <Text style={styles.label}>HALF-DAY DEDUCTION %</Text>
                  <TextInput
                    style={styles.input}
                    value={halfDayDeductionPct}
                    onChangeText={setHalfDayDeductionPct}
                    keyboardType="numeric"
                  />
                </View>
              </View>

              <View style={styles.inputGroup}>
                <Text style={styles.label}>HALF-DAY MINIMUM HOURS</Text>
                <TextInput
                  style={styles.input}
                  value={halfDayMinHours}
                  onChangeText={setHalfDayMinHours}
                  keyboardType="numeric"
                  placeholder="3"
                  placeholderTextColor={colors.placeholder}
                />
              </View>

              <View style={styles.settingRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.settingRowTitle}>Early Logout Deduction</Text>
                  <Text style={styles.settingRowSub}>Deduct whole hours missed at the hourly rate, after the grace minutes</Text>
                </View>
                <Switch
                  value={earlyLogoutHourly}
                  onValueChange={setEarlyLogoutHourly}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                  thumbColor={colors.onPrimary}
                />
              </View>

              <View style={styles.settingRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.settingRowTitle}>Pay for Holidays</Text>
                  <Text style={styles.settingRowSub}>Treat company holidays as paid days</Text>
                </View>
                <Switch
                  value={holidayPay === "paid"}
                  onValueChange={(v) => setHolidayPay(v ? "paid" : "unpaid")}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                  thumbColor={colors.onPrimary}
                />
              </View>

              <View style={styles.settingRow}>
                <View style={{ flex: 1 }}>
                  <Text style={styles.settingRowTitle}>Exclude Approved Leave</Text>
                  <Text style={styles.settingRowSub}>Off: mark approved leave days as absent</Text>
                </View>
                <Switch
                  value={leavePay === "exclude"}
                  onValueChange={(v) => setLeavePay(v ? "exclude" : "absent")}
                  trackColor={{ false: colors.borderStrong, true: colors.primary }}
                  thumbColor={colors.onPrimary}
                />
              </View>

              <TouchableOpacity accessibilityRole="button"
                style={styles.saveButton}
                activeOpacity={0.8}
                onPress={() => handleSaveSalaryRules(setSavingPayrollRules)}
                disabled={savingPayrollRules}
              >
                {savingPayrollRules ? (
                  <ActivityIndicator color={colors.onPrimary} />
                ) : (
                  <>
                    <Ionicons name="checkmark-circle-outline" size={18} color={colors.onPrimary} />
                    <Text style={styles.saveButtonText}>Save Payroll Rules</Text>
                  </>
                )}
              </TouchableOpacity>
            </View>
          )}

          {/* TAB 7: ADMIN PROFILE */}
          {activeTab === "profile" && (
            <>
              {/* Profile Top Banner Card */}
              <View style={styles.profileCard}>
                <LinearGradient
                  colors={colors.brandGradient}
                  style={styles.profileHeaderBanner}
                >
                  <View style={styles.avatarLarge}>
                    <Ionicons name="shield-checkmark-sharp" size={44} color={colors.onPrimary} />
                  </View>
                </LinearGradient>

                <View style={styles.profileBody}>
                  <Text style={styles.profileName}>{profileUsername || "..."}</Text>
                  <Text style={styles.profileEmail}>{profileEmail || "No email set"}</Text>

                  <View style={styles.roleBadgeRow}>
                    <View style={styles.roleBadge}>
                      <Ionicons name="star" size={12} color={colors.primaryText} />
                      <Text style={styles.roleText}>{profileRole === "hr" ? "HR" : profileRole.toUpperCase()}</Text>
                    </View>
                    <View style={styles.verifiedBadge}>
                      <Ionicons name="checkmark-circle" size={12} color={colors.successText} />
                      <Text style={styles.verifiedText}>ACTIVE</Text>
                    </View>
                  </View>

                  {!!profileCreatedAt && (
                    <View style={styles.statsRow}>
                      <View style={styles.statItem}>
                        <Text style={styles.statVal}>{profileCreatedAt.split(" ")[0]}</Text>
                        <Text style={styles.statLbl}>Account Created</Text>
                      </View>
                    </View>
                  )}
                </View>
              </View>

              {/* Admin Actions */}
              <View style={styles.card}>
                <Text style={[styles.cardHeaderTitle, { marginBottom: 14 }]}>Account Management & Actions</Text>

                <TouchableOpacity accessibilityRole="button"
                  style={styles.actionRow}
                  activeOpacity={0.7}
                  onPress={() => setActiveTab("security")}
                >
                  <View style={styles.actionIconBox}>
                    <Ionicons name="key-outline" size={20} color={colors.primaryText} />
                  </View>
                  <View style={{ flex: 1, marginLeft: 12 }}>
                    <Text style={styles.actionTitle}>Change Password</Text>
                    <Text style={styles.actionSub}>Update system access password</Text>
                  </View>
                  <Ionicons name="chevron-forward" size={18} color={colors.textLight} />
                </TouchableOpacity>

                <TouchableOpacity accessibilityRole="button"
                  style={styles.actionRow}
                  activeOpacity={0.7}
                  onPress={() => setActiveTab("company")}
                >
                  <View style={styles.actionIconBox}>
                    <Ionicons name="business-outline" size={20} color={colors.primaryText} />
                  </View>
                  <View style={{ flex: 1, marginLeft: 12 }}>
                    <Text style={styles.actionTitle}>Organization Info</Text>
                    <Text style={styles.actionSub}>Manage company profile & details</Text>
                  </View>
                  <Ionicons name="chevron-forward" size={18} color={colors.textLight} />
                </TouchableOpacity>

                <TouchableOpacity accessibilityRole="button"
                  style={styles.actionRow}
                  activeOpacity={0.7}
                  onPress={() => setActiveTab("notifications")}
                >
                  <View style={styles.actionIconBox}>
                    <Ionicons name="notifications-outline" size={20} color={colors.primaryText} />
                  </View>
                  <View style={{ flex: 1, marginLeft: 12 }}>
                    <Text style={styles.actionTitle}>Alert Preferences</Text>
                    <Text style={styles.actionSub}>Manage system notifications</Text>
                  </View>
                  <Ionicons name="chevron-forward" size={18} color={colors.textLight} />
                </TouchableOpacity>

                <TouchableOpacity accessibilityRole="button"
                  style={styles.logoutBtn}
                  activeOpacity={0.8}
                  onPress={signOut}
                >
                  <Ionicons name="log-out-outline" size={18} color={colors.dangerText} />
                  <Text style={styles.logoutBtnText}>Sign Out of Admin Portal</Text>
                </TouchableOpacity>
              </View>
            </>
          )}

          <View style={{ height: 110 }} />
        </ScrollView>

        {/* Modal: Add Shift */}
        <Modal
          visible={addShiftModal}
          transparent
          animationType="slide"
          onRequestClose={() => setAddShiftModal(false)}
        >
          <View style={styles.modalOverlay}>
            <View style={styles.modalCard}>
              <View style={styles.modalHeader}>
                <Text style={styles.modalTitle}>Create New Work Shift</Text>
                <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close" onPress={() => setAddShiftModal(false)}>
                  <Ionicons name="close" size={22} color={colors.textSecondary} />
                </TouchableOpacity>
              </View>

              <View style={styles.inputGroup}>
                <Text style={styles.label}>SHIFT NAME</Text>
                <TextInput
                  style={styles.input}
                  placeholder="e.g. Night Shift B"
                  placeholderTextColor={colors.placeholder}
                  value={newShiftName}
                  onChangeText={setNewShiftName}
                />
              </View>

              <View style={styles.twoCol}>
                <View style={[styles.inputGroup, { flex: 1, marginRight: 8 }]}>
                  <Text style={styles.label}>START TIME</Text>
                  <TextInput
                    style={styles.input}
                    value={newShiftStart}
                    onChangeText={setNewShiftStart}
                  />
                </View>
                <View style={[styles.inputGroup, { flex: 1, marginLeft: 8 }]}>
                  <Text style={styles.label}>END TIME</Text>
                  <TextInput
                    style={styles.input}
                    value={newShiftEnd}
                    onChangeText={setNewShiftEnd}
                  />
                </View>
              </View>

              <TouchableOpacity accessibilityRole="button"
                style={styles.saveButton}
                activeOpacity={0.8}
                onPress={handleAddShift}
              >
                <Text style={styles.saveButtonText}>Add Shift</Text>
              </TouchableOpacity>
            </View>
          </View>
        </Modal>

        {/* Pick a shift for one employee (Shifts tab, Assign list). */}
        <Modal visible={!!assignTarget} transparent animationType="fade" onRequestClose={() => setAssignTarget(null)}>
          <View style={styles.modalOverlay}>
            <View style={styles.modalCard}>
              <View style={styles.modalHeader}>
                <Text style={styles.modalTitle}>Shift for {assignTarget?.name}</Text>
                <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close" onPress={() => setAssignTarget(null)}>
                  <Ionicons name="close" size={22} color={colors.textSecondary} />
                </TouchableOpacity>
              </View>
              <TouchableOpacity accessibilityRole="button" style={styles.settingRow} onPress={() => handleAssignShift(null)}>
                <Text style={styles.settingRowTitle}>Default shift</Text>
              </TouchableOpacity>
              {shifts.map((s) => (
                <TouchableOpacity accessibilityRole="button" key={s.id} style={styles.settingRow}
                  onPress={() => handleAssignShift(s.id)}>
                  <View style={{ flex: 1 }}>
                    <Text style={styles.settingRowTitle}>{s.name}</Text>
                    <Text style={styles.settingRowSub}>{s.start} — {s.end}</Text>
                  </View>
                  {assignTarget?.shift_id === s.id ? (
                    <Ionicons name="checkmark" size={18} color={colors.primaryText} />
                  ) : null}
                </TouchableOpacity>
              ))}
            </View>
          </View>
        </Modal>
      </SafeAreaView>
    </LinearGradient>
  );
}


const makeStyles = (colors) => StyleSheet.create({
  container: { flex: 1 },

  // Horizontal Tab Bar
  appearanceRow: {
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 16,
    paddingVertical: 6,
    backgroundColor: colors.surface,
    borderBottomWidth: 1,
    borderBottomColor: colors.divider,
  },
  appearanceText: {
    flex: 1,
    marginLeft: 10,
    fontSize: 14,
    fontWeight: "600",
    color: colors.text,
  },
  tabBarContainer: {
    backgroundColor: colors.surface,
    borderBottomWidth: 1,
    borderBottomColor: colors.border,
    paddingVertical: 10,
    elevation: 2,
  },
  tabBarContent: {
    paddingHorizontal: 16,
    flexDirection: "row",
    alignItems: "center",
  },
  tabButton: {
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 20,
    backgroundColor: colors.surfaceAlt,
    marginRight: 8,
  },
  tabButtonActive: {
    backgroundColor: colors.primary,
  },
  tabText: {
    fontSize: 12,
    fontWeight: "700",
    color: colors.textSecondary,
    marginLeft: 6,
  },
  tabTextActive: {
    color: colors.onPrimary,
  },

  content: {
    paddingHorizontal: 18,
    paddingTop: 16,
  },

  // Base Card
  card: {
    backgroundColor: colors.card,
    borderRadius: 22,
    padding: 20,
    marginBottom: 16,
    borderWidth: 1,
    borderColor: colors.border,
    elevation: 3,
    shadowColor: colors.shadow,
    shadowOpacity: 0.06,
    shadowRadius: 10,
    shadowOffset: { width: 0, height: 4 },
  },
  cardHeader: {
    flexDirection: "row",
    alignItems: "center",
    marginBottom: 18,
  },
  cardHeaderBetween: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    marginBottom: 18,
  },
  cardHeaderTitle: {
    fontSize: 15,
    fontWeight: "800",
    color: colors.text,
    marginLeft: 8,
  },

  // Form Inputs
  inputGroup: {
    marginBottom: 14,
  },
  label: {
    fontSize: 11,
    fontWeight: "800",
    color: colors.textSecondary,
    letterSpacing: 0.6,
    marginBottom: 6,
  },
  input: {
    backgroundColor: colors.inputBg,
    borderWidth: 1.5,
    borderColor: colors.borderStrong,
    borderRadius: 12,
    paddingHorizontal: 14,
    paddingVertical: 10,
    fontSize: 13,
    fontWeight: "600",
    color: colors.text,
  },
  twoCol: {
    flexDirection: "row",
    justifyContent: "space-between",
  },
  daysToggleRow: {
    flexDirection: "row",
    gap: 8,
  },
  chipBtn: {
    flex: 1,
    paddingVertical: 10,
    borderRadius: 10,
    backgroundColor: colors.surfaceAlt,
    alignItems: "center",
    borderWidth: 1,
    borderColor: colors.borderStrong,
  },
  chipBtnActive: {
    backgroundColor: colors.primary,
    borderColor: colors.primary,
  },
  chipText: {
    fontSize: 12,
    fontWeight: "700",
    color: colors.textSecondary,
  },
  chipTextActive: {
    color: colors.onPrimary,
  },

  // Buttons
  saveButton: {
    backgroundColor: colors.primary,
    flexDirection: "row",
    justifyContent: "center",
    alignItems: "center",
    paddingVertical: 14,
    borderRadius: 14,
    marginTop: 10,
    elevation: 3,
  },
  saveButtonText: {
    color: colors.onPrimary,
    fontSize: 13,
    fontWeight: "800",
    marginLeft: 8,
  },

  // Setting Rows with Switch
  settingRow: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingVertical: 12,
    borderBottomWidth: 1,
    borderBottomColor: colors.divider,
  },
  settingRowTitle: {
    fontSize: 13,
    fontWeight: "700",
    color: colors.text,
  },
  settingRowSub: {
    fontSize: 12,
    color: colors.textSecondary,
    marginTop: 2,
  },
  divider: {
    height: 1,
    backgroundColor: colors.border,
    marginVertical: 14,
  },

  // Shifts Tab Specifics
  smallAddBtn: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.primaryLight,
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 12,
  },
  smallAddBtnText: {
    color: colors.primaryText,
    fontSize: 12,
    fontWeight: "700",
    marginLeft: 4,
  },
  shiftCardItem: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.background,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: 14,
    padding: 12,
    marginBottom: 10,
  },
  shiftIconBox: {
    width: 40,
    height: 40,
    borderRadius: 12,
    backgroundColor: colors.primaryLight,
    justifyContent: "center",
    alignItems: "center",
  },
  shiftName: {
    fontSize: 13,
    fontWeight: "700",
    color: colors.text,
  },
  shiftTiming: {
    fontSize: 12,
    color: colors.textSecondary,
    marginTop: 2,
  },
  activeTag: {
    backgroundColor: colors.greenBg,
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 10,
  },
  activeTagText: {
    color: colors.successText,
    fontSize: 11,
    fontWeight: "700",
  },

  // Security Box
  securityStatusBox: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.greenBg,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: 16,
    padding: 14,
    marginBottom: 16,
  },
  securityStatusIcon: {
    width: 44,
    height: 44,
    borderRadius: 14,
    backgroundColor: colors.greenBg,
    justifyContent: "center",
    alignItems: "center",
  },
  securityStatusTitle: {
    fontSize: 13,
    fontWeight: "800",
    color: colors.successText,
  },
  securityStatusSub: {
    fontSize: 12,
    color: colors.successText,
    marginTop: 2,
  },

  // Admin Profile Tab
  profileCard: {
    backgroundColor: colors.card,
    borderRadius: 24,
    marginBottom: 16,
    borderWidth: 1,
    borderColor: colors.border,
    overflow: "hidden",
    elevation: 3,
  },
  profileHeaderBanner: {
    height: 100,
    justifyContent: "flex-end",
    alignItems: "center",
    paddingBottom: 0,
  },
  avatarLarge: {
    width: 76,
    height: 76,
    borderRadius: 38,
    backgroundColor: colors.primary,
    borderWidth: 4,
    borderColor: colors.card,
    justifyContent: "center",
    alignItems: "center",
    marginBottom: -38,
    elevation: 4,
  },
  profileBody: {
    paddingTop: 46,
    paddingBottom: 20,
    paddingHorizontal: 20,
    alignItems: "center",
  },
  profileName: {
    fontSize: 18,
    fontWeight: "800",
    color: colors.text,
  },
  profileEmail: {
    fontSize: 13,
    color: colors.textSecondary,
    marginTop: 2,
  },
  roleBadgeRow: {
    flexDirection: "row",
    gap: 8,
    marginTop: 12,
  },
  roleBadge: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.primaryLight,
    paddingHorizontal: 12,
    paddingVertical: 5,
    borderRadius: 14,
  },
  roleText: {
    color: colors.primaryText,
    fontSize: 11,
    fontWeight: "800",
    marginLeft: 4,
  },
  verifiedBadge: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.greenBg,
    paddingHorizontal: 12,
    paddingVertical: 5,
    borderRadius: 14,
  },
  verifiedText: {
    color: colors.successText,
    fontSize: 11,
    fontWeight: "800",
    marginLeft: 4,
  },
  statsRow: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.background,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: 16,
    paddingVertical: 12,
    paddingHorizontal: 16,
    marginTop: 16,
    width: "100%",
  },
  statItem: {
    flex: 1,
    alignItems: "center",
  },
  statVal: {
    fontSize: 15,
    fontWeight: "800",
    color: colors.primaryText,
  },
  statLbl: {
    fontSize: 11,
    color: colors.textSecondary,
    marginTop: 2,
  },
  statSep: {
    width: 1,
    height: 24,
    backgroundColor: colors.borderStrong,
  },
  actionRow: {
    flexDirection: "row",
    alignItems: "center",
    paddingVertical: 14,
    borderBottomWidth: 1,
    borderBottomColor: colors.divider,
  },
  actionIconBox: {
    width: 38,
    height: 38,
    borderRadius: 12,
    backgroundColor: colors.primaryLight,
    justifyContent: "center",
    alignItems: "center",
  },
  actionTitle: {
    fontSize: 14,
    fontWeight: "700",
    color: colors.text,
  },
  actionSub: {
    fontSize: 12,
    color: colors.textSecondary,
    marginTop: 2,
  },
  logoutBtn: {
    flexDirection: "row",
    justifyContent: "center",
    alignItems: "center",
    backgroundColor: colors.redBg,
    borderWidth: 1,
    borderColor: colors.border,
    paddingVertical: 14,
    borderRadius: 14,
    marginTop: 16,
  },
  logoutBtnText: {
    color: colors.dangerText,
    fontSize: 14,
    fontWeight: "800",
    marginLeft: 8,
  },

  // Modal
  modalOverlay: {
    flex: 1,
    backgroundColor: colors.overlay,
    justifyContent: "center",
    paddingHorizontal: 20,
  },
  modalCard: {
    backgroundColor: colors.card,
    borderRadius: 22,
    padding: 20,
    elevation: 10,
  },
  modalHeader: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 16,
  },
  modalTitle: {
    fontSize: 17,
    fontWeight: "800",
    color: colors.text,
  },
});
