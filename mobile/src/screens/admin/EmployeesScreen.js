import React, { useState, useEffect } from "react";
import {
  ScrollView,
  FlatList,
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
  RefreshControl,
  ActivityIndicator,
  Modal,
  TextInput,
  Alert,
  Image,
} from "react-native";
import SafeAreaView from "../../components/SafeAreaView";
import { DrawerActions } from "@react-navigation/native";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";

let ImagePicker;
try {
  ImagePicker = require("expo-image-picker");
} catch (_) {
  ImagePicker = null;
}

import AdminHeader from "../../components/admin/AdminHeader";
import AdminSearchBar from "../../components/admin/AdminSearchBar";
import {
  fetchEmployees, addEmployee, uploadPhotoForEmployee, getPhotoUrl, fetchBillingStatus,
  editEmployee, deleteEmployee, sendEmailBlast, fetchEmployeeDetail, fetchEmployeeFormOptions,
} from "../../api/client";
import { useTheme } from "../../store/ThemeContext";
import { useAuth } from "../../store/AuthContext";
import { canAccess } from "../../utils/access";
import EmployeeExtraFields from "../../components/admin/EmployeeExtraFields";
import EmployeeProfileSummary from "../../components/admin/EmployeeProfileSummary";
import {
  blankExtra, extraFromDetail, changedFields, addExtras, checkExtra, withManagerName,
} from "../../utils/employeeForm";

import SaasFilterSheet from "../../components/common/SaasFilterSheet";
import { localISODate } from "../../utils/dates";
import { reportError } from "../../utils/crashReporting";

import { checkPickedPhoto } from "../../utils/photoRules";
export default function EmployeesScreen({ navigation, route }) {
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const [search, setSearch] = useState(route?.params?.search || "");
  // The dashboard's search opens this list on the employee it found.
  const searchParam = route?.params?.search;
  React.useEffect(() => {
    if (searchParam) setSearch(searchParam);
  }, [searchParam]);
  const [selectedDept, setSelectedDept] = useState("All");
  const [selectedStatus, setSelectedStatus] = useState("All");
  const [selectedSort, setSelectedSort] = useState("Name (A-Z)");
  const [filterModalVisible, setFilterModalVisible] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [loading, setLoading] = useState(true);
  const [employees, setEmployees] = useState([]);
  const [selectedEmp, setSelectedEmp] = useState(null);
  // Same paid_employee_slots cap the web app's employees.html banner shows
  // -- surfaced here too so Admin/HR see it right where they'd try to add
  // someone, not just after being blocked (see SeatsBillingScreen).
  const [billingStatus, setBillingStatus] = useState(null);

  // Add Employee Form State
  const [addModalVisible, setAddModalVisible] = useState(false);
  // The rest of the website's form (utils/employeeForm), its pickers, and
  // the employee's current values when editing (only changes are sent).
  const { user } = useAuth();
  const canEditStaff = canAccess(user, "employees", "edit", true);
  const [formOptions, setFormOptions] = useState(null);
  const [addExtra, setAddExtra] = useState(blankExtra());
  const [editExtra, setEditExtra] = useState(blankExtra());
  const [editPhone, setEditPhone] = useState("");
  const [editOriginal, setEditOriginal] = useState(null);
  const [editLoading, setEditLoading] = useState(false);
  const loadFormOptions = async () => {
    if (formOptions) return formOptions;
    try {
      const res = await fetchEmployeeFormOptions();
      if (res?.data?.ok) {
        setFormOptions(res.data);
        return res.data;
      }
    } catch {
      // Older server or offline: the pickers stay empty; typed fields still work.
    }
    return null;
  };
  const openAddModal = () => {
    setAddModalVisible(true);
    loadFormOptions();
  };
  const [newEmpId, setNewEmpId] = useState("");
  const [newEmpName, setNewEmpName] = useState("");
  const [newEmpRole, setNewEmpRole] = useState("");
  const [newEmpDept, setNewEmpDept] = useState("");
  const [newEmpEmail, setNewEmpEmail] = useState("");
  const [newEmpPhone, setNewEmpPhone] = useState("");
  const [newEmpDoj, setNewEmpDoj] = useState(localISODate());
  const [newEmpPassword, setNewEmpPassword] = useState("");
  const [newEmpPhoto, setNewEmpPhoto] = useState(null);

  // Edit Employee Form State -- mirrors blueprints/employees.py's
  // api_edit_employee(), which only accepts name/email/role/date_of_joining.
  const [editModalVisible, setEditModalVisible] = useState(false);
  const [editEmpId, setEditEmpId] = useState("");
  const [editEmpName, setEditEmpName] = useState("");
  const [editEmpEmail, setEditEmpEmail] = useState("");
  const [editEmpRole, setEditEmpRole] = useState("");
  const [editEmpDoj, setEditEmpDoj] = useState("");
  const [editSubmitting, setEditSubmitting] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  // Email Blast Form State
  const [blastModalVisible, setBlastModalVisible] = useState(false);
  const [blastTargetType, setBlastTargetType] = useState("all");
  const [blastTargetValue, setBlastTargetValue] = useState("");
  const [blastSubject, setBlastSubject] = useState("");
  const [blastBody, setBlastBody] = useState("");
  const [sendingBlast, setSendingBlast] = useState(false);

  const handleSendBlast = async () => {
    if (!blastSubject.trim() || !blastBody.trim()) {
      Alert.alert("Validation Error", "Subject and message body are required.");
      return;
    }
    if (blastTargetType !== "all" && !blastTargetValue.trim()) {
      Alert.alert("Validation Error", blastTargetType === "department" ? "Select a department." : "Enter an employee ID.");
      return;
    }
    setSendingBlast(true);
    let res;
    try {
      res = await sendEmailBlast(blastTargetType, blastTargetValue.trim(), blastSubject.trim(), blastBody.trim());
    } catch (e) {
      res = e?.response;
    }
    setSendingBlast(false);
    if (!res?.data?.ok) {
      Alert.alert("Send Failed", res?.data?.msg || "Could not send the broadcast email.");
      return;
    }
    setBlastModalVisible(false);
    setBlastSubject("");
    setBlastBody("");
    setBlastTargetValue("");
    setBlastTargetType("all");
    Alert.alert("Queued", res.data.msg);
  };

  const handleAutoGenerateId = () => {
    const nextSeq = 1001 + (employees ? employees.length : 0);
    setNewEmpId(`EMP-${nextSeq}`);
  };

  const handleQuickFill = () => {
    const nextSeq = 1001 + (employees ? employees.length : 0);
    const empId = `EMP-${nextSeq}`;
    setNewEmpId(empId);
    setNewEmpName("Ravi Kumar");
    setNewEmpEmail("ravikumar@company.com");
    setNewEmpPhone("9876543210");
    setNewEmpDoj(localISODate());
    setNewEmpDept("Engineering");
    setNewEmpRole("Senior Software Engineer");
    setNewEmpPassword("welcome123");
  };

  const handlePickPhoto = async () => {
    try {
      if (!ImagePicker) {
        Alert.alert("Module Initializing", "Photo library module is initializing. Please try again.");
        return;
      }
      const permission = await ImagePicker.requestMediaLibraryPermissionsAsync();
      if (!permission.granted) {
        Alert.alert("Permission Denied", "Permission to access media library is required to pick an employee photo.");
        return;
      }
      const result = await ImagePicker.launchImageLibraryAsync({
        mediaTypes: ImagePicker.MediaTypeOptions.Images,
        allowsEditing: true,
        aspect: [1, 1],
        quality: 0.8,
      });
      if (!result.canceled && result.assets && result.assets.length > 0) {
        // Too large or too small: say so now, with its size, not after uploading.
        const problem = checkPickedPhoto(result.assets[0]);
        if (problem) {
          Alert.alert(problem.title, problem.message);
          return;
        }
        setNewEmpPhoto(result.assets[0].uri);
      }
    } catch {
      Alert.alert("Error", "Could not pick photo.");
    }
  };

  const handleTakePhoto = async () => {
    try {
      if (!ImagePicker) {
        Alert.alert("Module Initializing", "Camera module is initializing. Please try again.");
        return;
      }
      const permission = await ImagePicker.requestCameraPermissionsAsync();
      if (!permission.granted) {
        Alert.alert("Permission Denied", "Permission to access camera is required to capture an employee photo.");
        return;
      }
      const result = await ImagePicker.launchCameraAsync({
        allowsEditing: true,
        aspect: [1, 1],
        quality: 0.8,
      });
      if (!result.canceled && result.assets && result.assets.length > 0) {
        // Too large or too small: say so now, with its size, not after uploading.
        const problem = checkPickedPhoto(result.assets[0]);
        if (problem) {
          Alert.alert(problem.title, problem.message);
          return;
        }
        setNewEmpPhoto(result.assets[0].uri);
      }
    } catch {
      Alert.alert("Error", "Could not capture photo.");
    }
  };

  const loadData = async () => {
    try {
      const res = await fetchEmployees();
      let rawList = [];
      if (res && res.data) {
        if (Array.isArray(res.data.employees)) {
          rawList = res.data.employees;
        } else if (Array.isArray(res.data)) {
          rawList = res.data;
        } else if (Array.isArray(res.data.data)) {
          rawList = res.data.data;
        }
      }
      // Missing fields stay empty: the edit form is filled from these and
      // saves them back, so a made-up email, role or joining date here
      // would end up in the employee's real record.
      const formattedList = rawList.map((emp) => ({
        id: emp.employee_id || emp.id,
        employee_id: emp.employee_id || emp.id,
        name: emp.name || emp.employee_id || "Staff Member",
        email: emp.email || "",
        role: emp.role || emp.designation || "",
        department: emp.department || "",
        status: emp.status || "Active",
        phone: emp.phone || "",
        date_of_joining: emp.date_of_joining || emp.doj || "",
        // An older server doesn't say; treat that as "has a photo", as before.
        has_photo: emp.has_photo !== false,
      }));

      // The server's list is the only source: a phone-side copy kept
      // employees deleted on the website and miscounted the staff.
      setEmployees(formattedList);
    } catch {
      // Offline or a server error: keep the list already on screen.
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  const loadBillingStatus = async () => {
    try {
      const res = await fetchBillingStatus();
      if (res?.data?.ok) setBillingStatus(res.data);
    } catch {
      // Non-critical -- the banner just doesn't render without it.
    }
  };

  useEffect(() => {
    loadData();
    loadBillingStatus();
  }, []);

  const onRefresh = () => {
    setRefreshing(true);
    loadData();
    loadBillingStatus();
  };

  const handleAddEmployeeSubmit = async () => {
    const empIdTrim = newEmpId.trim().toUpperCase();
    const empNameTrim = newEmpName.trim();
    const empPassTrim = newEmpPassword.trim();
    if (!empIdTrim || !empNameTrim) {
      Alert.alert("Input Required", "Validation error: Employee ID and Full Name are required.");
      return;
    }
    const extraProblem = checkExtra(addExtra);
    if (extraProblem) {
      Alert.alert("Check the details", extraProblem);
      return;
    }
    setSubmitting(true);
    const payload = {
      employee_id: empIdTrim,
      name: empNameTrim,
      password: empPassTrim,
      role: newEmpRole.trim() || "Employee",
      department: newEmpDept.trim(),
      email: newEmpEmail.trim(),
      phone: newEmpPhone.trim() || "",
      date_of_joining: newEmpDoj.trim(),
      extra: addExtras(withManagerName(addExtra, formOptions?.managers), {
        canSetSalary: !!formOptions?.can_set_salary, canReassignHr: !!formOptions?.can_reassign_hr,
      }),
    };

    // Real API call first -- only treat this as a success (and only cache
    // locally / show the success alert) once the server actually confirms
    // the account was created. Previously this added the employee to local
    // state and showed "Staff Registered" unconditionally, before the API
    // call was even awaited -- a failed signup (duplicate ID, validation
    // error) still left a phantom employee in the directory forever.
    let res;
    try {
      res = await addEmployee(payload);
    } catch (e) {
      res = e?.response;
    }

    if (!res?.data?.ok) {
      Alert.alert("Registration Failed", res?.data?.msg || "Could not register this employee. Check the details and try again.");
      setSubmitting(false);
      return;
    }

    // A taken numbered ID steps to the next free one, as on the website.
    const savedId = res.data.employee_id || empIdTrim;
    const newStaffObj = {
      id: savedId,
      employee_id: savedId,
      name: empNameTrim,
      email: payload.email,
      role: payload.role,
      department: payload.department,
      status: "Active",
      phone: payload.phone,
      date_of_joining: payload.date_of_joining,
      has_photo: !!newEmpPhoto,
    };
    // Shown at once; loadData() below replaces it with the server's record.
    setEmployees((prev) => [newStaffObj, ...prev.filter((e) => (e.employee_id || e.id) !== savedId)]);

    let photoFailed = null;
    if (newEmpPhoto) {
      try {
        const formData = new FormData();
        formData.append("employee_id", savedId);
        formData.append("photo", {
          uri: newEmpPhoto,
          name: `${savedId}.jpg`,
          type: "image/jpeg",
        });
        const up = await uploadPhotoForEmployee(savedId, formData).catch((e) => e?.response || null);
        if (!up?.data?.ok) {
          photoFailed = up?.data?.msg ||
            "Photo not uploaded: couldn't reach the server. Check your connection and try again.";
        }
      } catch (e) {
        photoFailed = "The photo couldn't be uploaded.";
        reportError(e, { where: "EmployeesScreen.addPhoto" });
      }
    }

    await loadData();

    Alert.alert(
      "Staff Registered 🎉",
      `Employee '${empNameTrim}' (${savedId}) registered successfully!`
        + (res.data.initial_password
          ? `\n\nStarting password: ${res.data.initial_password}\nThey'll be asked to change it at first sign-in.`
          : `\n\nStarting password: the one you typed.`)
        + (photoFailed ? `\n\nPhoto not saved: ${photoFailed} Add it from the employee's profile.` : "")
    );
    setAddModalVisible(false);
    setNewEmpId("");
    setNewEmpName("");
    setNewEmpRole("");
    setNewEmpDept("");
    setNewEmpEmail("");
    setNewEmpPhone("");
    setNewEmpDoj(localISODate());
    setNewEmpPassword("");
    setNewEmpPhoto(null);
    setAddExtra(blankExtra());
    setSubmitting(false);
  };

  const openEditModal = async (emp) => {
    const id = emp.employee_id || emp.id;
    setEditEmpId(id);
    setEditEmpName(emp.name || "");
    setEditEmpEmail(emp.email || "");
    setEditEmpRole(emp.role || "");
    setEditEmpDoj(emp.date_of_joining || "");
    setEditPhone(emp.phone || "");
    setEditExtra(blankExtra());
    setEditOriginal(null);
    setSelectedEmp(null);
    setEditModalVisible(true);
    setEditLoading(true);
    loadFormOptions();
    try {
      const res = await fetchEmployeeDetail(id);
      const d = res?.data?.employee;
      if (d) {
        const basics = { name: d.name || "", email: d.email || "", role: d.role || "",
          date_of_joining: d.date_of_joining || "", phone: d.phone || "" };
        const extra = extraFromDetail(d);
        setEditEmpName(basics.name);
        setEditEmpEmail(basics.email);
        setEditEmpRole(basics.role);
        setEditEmpDoj(basics.date_of_joining);
        setEditPhone(basics.phone);
        setEditExtra(extra);
        setEditOriginal({ ...basics, ...extra });
      }
    } catch {
      // Older server: only the basics can be edited (as before).
    } finally {
      setEditLoading(false);
    }
  };

  const handleEditEmployeeSubmit = async () => {
    const nameTrim = editEmpName.trim();
    if (!nameTrim) {
      Alert.alert("Input Required", "Full Name is required.");
      return;
    }
    const extraProblem = checkExtra(editExtra);
    if (extraProblem) {
      Alert.alert("Check the details", extraProblem);
      return;
    }
    const basics = { name: nameTrim, email: editEmpEmail.trim(), role: editEmpRole.trim(),
      date_of_joining: editEmpDoj.trim() };
    let payload;
    if (editOriginal) {
      payload = withManagerName(changedFields(editOriginal, { ...basics, ...editExtra, phone: editPhone }),
        formOptions?.managers);
      if (!formOptions?.can_reassign_hr) delete payload.assigned_hr_username;
      if (!Object.keys(payload).length) {
        Alert.alert("Nothing to save", "Nothing was changed.");
        return;
      }
    } else {
      payload = basics;
    }
    setEditSubmitting(true);

    let res;
    try {
      res = await editEmployee(editEmpId, payload);
    } catch (e) {
      res = e?.response;
    }

    if (!res?.data?.ok) {
      Alert.alert("Update Failed", res?.data?.msg || "Could not update this employee. Please try again.");
      setEditSubmitting(false);
      return;
    }

    setEmployees((prev) =>
      prev.map((e) =>
        (e.employee_id || e.id) === editEmpId ? { ...e, ...payload } : e
      )
    );

    setEditSubmitting(false);
    setEditModalVisible(false);
    Alert.alert("Updated", `${nameTrim}'s details were updated.`);
  };

  const handleDeleteEmployee = (emp) => {
    const empId = emp.employee_id || emp.id;
    Alert.alert(
      "Remove Staff Member",
      `Remove ${emp.name || empId}? This permanently deletes their attendance, salary, leave, resignation, and ticket history. This cannot be undone.`,
      [
        { text: "Cancel", style: "cancel" },
        {
          text: "Remove",
          style: "destructive",
          onPress: async () => {
            setDeleting(true);
            let res;
            try {
              res = await deleteEmployee(empId);
            } catch (e) {
              res = e?.response;
            }
            setDeleting(false);
            if (!res?.data?.ok) {
              Alert.alert("Removal Failed", res?.data?.msg || "Could not remove this employee. Please try again.");
              return;
            }
            setEmployees((prev) => prev.filter((e) => (e.employee_id || e.id) !== empId));
            setSelectedEmp(null);
            Alert.alert("Removed", `${emp.name || empId} has been removed.`);
          },
        },
      ]
    );
  };

  const departments = [
    "All",
    ...[...new Set(employees.map((emp) => emp.department).filter(Boolean))].sort(),
  ];
  const statuses = ["All", "Active", "On Leave", "Inactive"];
  const sortOptions = ["Name (A-Z)", "Name (Z-A)", "Role"];

  const hasActiveFilter = selectedDept !== "All" || selectedStatus !== "All" || selectedSort !== "Name (A-Z)";

  const filteredEmployees = employees
    .filter((emp) => {
      const empName = emp.name || emp.employee_id || "";
      const matchesSearch =
        !search ||
        empName.toLowerCase().includes(search.toLowerCase()) ||
        (emp.employee_id && emp.employee_id.toLowerCase().includes(search.toLowerCase())) ||
        (emp.role && emp.role.toLowerCase().includes(search.toLowerCase()));

      const empDept = emp.department || "";
      const matchesDept = selectedDept === "All" || empDept.toLowerCase() === selectedDept.toLowerCase();

      const empStatus = emp.status || "Active";
      const matchesStatus =
        selectedStatus === "All" ||
        empStatus.toLowerCase() === selectedStatus.toLowerCase() ||
        (selectedStatus === "On Leave" && (empStatus === "leave" || empStatus === "on leave"));

      return matchesSearch && matchesDept && matchesStatus;
    })
    .sort((a, b) => {
      if (selectedSort === "Name (Z-A)") return (b.name || "").localeCompare(a.name || "");
      if (selectedSort === "Role") return (a.role || "").localeCompare(b.role || "");
      return (a.name || "").localeCompare(b.name || "");
    });

  return (
    <LinearGradient colors={colors.screenGradient} style={styles.container}>
      <SafeAreaView style={{ flex: 1 }}>
        <AdminHeader
          title="Staff Directory"
          onMenu={() => navigation.dispatch(DrawerActions.openDrawer())}
        />

        {/* A FlatList, so only the rows on screen are drawn: a big staff
            list used to render every row at once. */}
        <FlatList
          data={loading ? [] : filteredEmployees}
          keyExtractor={(emp) => String(emp.id || emp.employee_id)}
          initialNumToRender={15}
          windowSize={7}
          showsVerticalScrollIndicator={false}
          contentContainerStyle={styles.content}
          keyboardShouldPersistTaps="handled"
          refreshControl={
            <RefreshControl
              refreshing={refreshing}
              onRefresh={onRefresh}
              colors={[colors.primary]}
            />
          }
          ListHeaderComponent={
            <View>
            {/* Summary Hero Card */}
            <View style={styles.heroCard}>
              <View style={styles.heroRow}>
                <View>
                  <Text style={styles.heroNumber}>{employees.length}</Text>
                  <Text style={styles.heroTitle}>Total Employees</Text>
                </View>
                <View style={styles.heroIconBadge}>
                  <Ionicons name="people" size={28} color={colors.onBrand} />
                </View>
              </View>
              <Text style={styles.heroSubtitle}>
                {employees.filter((e) => e.status === "Active").length} Active •{" "}
                {employees.filter((e) => e.status === "On Leave" || e.status === "Leave").length} On Leave
              </Text>
            </View>

            {/* Seat-limit banner -- same data as web's employees.html banner */}
            {billingStatus && billingStatus.paid_employee_slots != null && (
              <TouchableOpacity accessibilityRole="button"
                style={[
                  styles.seatBanner,
                  billingStatus.employee_count >= billingStatus.paid_employee_slots && styles.seatBannerDanger,
                ]}
                onPress={() => navigation.navigate("SeatsBilling")}
                activeOpacity={0.85}
              >
                <Ionicons
                  name={billingStatus.employee_count >= billingStatus.paid_employee_slots ? "lock-closed" : "people"}
                  size={16}
                  color={billingStatus.employee_count >= billingStatus.paid_employee_slots ? colors.dangerText : colors.primaryText}
                />
                <Text
                  style={[
                    styles.seatBannerText,
                    billingStatus.employee_count >= billingStatus.paid_employee_slots && { color: colors.dangerText },
                  ]}
                >
                  Seats: {billingStatus.employee_count} / {billingStatus.paid_employee_slots} used
                  {billingStatus.employee_count >= billingStatus.paid_employee_slots ? " — tap to buy more" : ""}
                </Text>
                <Ionicons name="chevron-forward" size={16} color={colors.textLight} />
              </TouchableOpacity>
            )}

            {/* Search & Filter */}
            <AdminSearchBar
              value={search}
              onChangeText={setSearch}
              placeholder="Search by name, ID, or role..."
              onFilterPress={() => setFilterModalVisible(true)}
              hasActiveFilter={hasActiveFilter}
              onClear={() => setSearch("")}
            />

            {/* Department Filter Chips */}
            <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.chipScroll}>
              {departments.map((dept) => (
                <TouchableOpacity accessibilityRole="button"
                  key={dept}
                  style={[
                    styles.chip,
                    selectedDept === dept && styles.chipActive,
                  ]}
                  onPress={() => setSelectedDept(dept)}
                >
                  <Text
                    style={[
                      styles.chipText,
                      selectedDept === dept && styles.chipTextActive,
                    ]}
                  >
                    {dept}
                  </Text>
                </TouchableOpacity>
              ))}
            </ScrollView>

            <View style={styles.sectionHeader}>
              <Text style={styles.sectionTitle}>Employee List</Text>
              <Text style={styles.sectionBadge}>{filteredEmployees.length} Results</Text>
            </View>
            </View>
          }
          ListEmptyComponent={
            loading ? (
              <ActivityIndicator size="large" color={colors.primaryText} style={{ marginTop: 30 }} />
            ) : (
              <View style={{ padding: 32, alignItems: "center", justifyContent: "center", backgroundColor: colors.card, borderRadius: 16, marginTop: 12, borderWidth: 1, borderColor: colors.border }}>
                <Ionicons name="people-outline" size={48} color={colors.textLight} />
                <Text style={{ fontSize: 16, fontWeight: "700", color: colors.textSecondary, marginTop: 12 }}>
                  No Staff Members Found
                </Text>
                <Text style={{ fontSize: 13, color: colors.textSecondary, textAlign: "center", marginTop: 4, marginBottom: 16 }}>
                  Your directory is currently empty. Tap below to register your first staff member.
                </Text>
                <TouchableOpacity accessibilityRole="button"
                  style={{ backgroundColor: colors.primary, paddingHorizontal: 20, paddingVertical: 11, borderRadius: 12 }}
                  onPress={openAddModal}
                >
                  <Text style={{ color: colors.onPrimary, fontWeight: "700", fontSize: 14 }}>+ Add First Staff Member</Text>
                </TouchableOpacity>
              </View>
            )
          }
          ListFooterComponent={<View style={{ height: 110 }} />}
          renderItem={({ item: emp }) => (
              <TouchableOpacity accessibilityRole="button"
                key={emp.id || emp.employee_id}
                style={styles.employeeCard}
                activeOpacity={0.8}
                onPress={() => setSelectedEmp(emp)}
              >
                {emp.photo || emp.has_photo ? (
                  <Image
                    source={{ uri: getPhotoUrl(emp.employee_id) }}
                    style={{ width: 48, height: 48, borderRadius: 24, borderWidth: 1.5, borderColor: colors.border }}
                  />
                ) : (
                  <View style={styles.avatar}>
                    <Text style={styles.avatarText}>
                      {emp.name ? emp.name.charAt(0) : "E"}
                    </Text>
                  </View>
                )}

                <View style={styles.employeeInfo}>
                  <Text style={styles.employeeName}>{emp.name}</Text>
                  <Text style={styles.employeeId}>{emp.employee_id}</Text>
                  <Text style={styles.employeeRole}>
                    {emp.role} • {emp.department}
                  </Text>
                </View>

                <View style={styles.rightSection}>
                  <View
                    style={[
                      styles.statusBadge,
                      emp.status === "Active"
                        ? styles.statusActive
                        : emp.status === "Inactive"
                        ? styles.statusInactive
                        : styles.statusLeave,
                    ]}
                  >
                    <Text
                      style={[
                        styles.statusText,
                        emp.status === "Active"
                          ? styles.statusTextActive
                          : emp.status === "Inactive"
                          ? styles.statusTextInactive
                          : styles.statusTextLeave,
                      ]}
                    >
                      {emp.status}
                    </Text>
                  </View>
                  <Ionicons name="chevron-forward" size={18} color={colors.textLight} style={{ marginTop: 8 }} />
                </View>
              </TouchableOpacity>
          )}
        />

        {/* Comprehensive Employee Detail Modal */}
        <Modal visible={!!selectedEmp} transparent animationType="fade" onRequestClose={() => setSelectedEmp(null)}>
          <View style={styles.modalOverlay}>
            <View style={[styles.modalCard, { padding: 22 }]}>
              {selectedEmp && (
                <>
                  <View style={styles.modalHeader}>
                    <View style={[styles.modalAvatar, { backgroundColor: colors.primary }]}>
                      <Text style={[styles.modalAvatarText, { color: colors.onPrimary, fontWeight: "900" }]}>
                        {(selectedEmp.name || "E").charAt(0).toUpperCase()}
                      </Text>
                    </View>
                    <Text style={styles.modalName}>{selectedEmp.name}</Text>
                    <Text style={styles.modalRole}>
                      {selectedEmp.role || "Staff Member"} • {selectedEmp.department || "General"}
                    </Text>
                    <Text style={styles.modalEmpId}>ID: {selectedEmp.employee_id}</Text>
                  </View>

                  <View style={styles.modalDivider} />

                  <View style={{ gap: 10, marginVertical: 6 }}>
                    <View style={{ flexDirection: "row", alignItems: "center" }}>
                      <Ionicons name="mail-outline" size={16} color={colors.primaryText} />
                      <Text style={{ fontSize: 13, color: colors.textSecondary, marginLeft: 8, fontWeight: "600" }}>Email:</Text>
                      <Text style={{ fontSize: 13, color: colors.text, marginLeft: 6, fontWeight: "700" }}>
                        {selectedEmp.email || "Not set"}
                      </Text>
                    </View>

                    <View style={{ flexDirection: "row", alignItems: "center" }}>
                      <Ionicons name="calendar-outline" size={16} color={colors.primaryText} />
                      <Text style={{ fontSize: 13, color: colors.textSecondary, marginLeft: 8, fontWeight: "600" }}>Joined:</Text>
                      <Text style={{ fontSize: 13, color: colors.text, marginLeft: 6, fontWeight: "700" }}>
                        {selectedEmp.joining_date || selectedEmp.date_of_joining || "Recently"}
                      </Text>
                    </View>

                    <View style={{ flexDirection: "row", alignItems: "center" }}>
                      <Ionicons name="shield-checkmark-outline" size={16} color={colors.primaryText} />
                      <Text style={{ fontSize: 13, color: colors.textSecondary, marginLeft: 8, fontWeight: "600" }}>Status:</Text>
                      <View style={{ backgroundColor: selectedEmp.status === "Active" ? colors.greenBg : colors.yellowBg, paddingHorizontal: 8, paddingVertical: 2, borderRadius: 10, marginLeft: 6 }}>
                        <Text style={{ fontSize: 12, fontWeight: "700", color: selectedEmp.status === "Active" ? colors.successText : colors.warningText }}>
                          {selectedEmp.status || "Active"}
                        </Text>
                      </View>
                    </View>
                  </View>

                  <EmployeeProfileSummary empId={selectedEmp.employee_id} />

                  <View style={{ flexDirection: "row", gap: 10, marginTop: 18 }}>
                    <TouchableOpacity accessibilityRole="button"
                      style={{ flex: 1, backgroundColor: colors.greenBg, borderWidth: 1, borderColor: colors.border, borderRadius: 12, paddingVertical: 10, alignItems: "center" }}
                      onPress={() => {
                        const emp = selectedEmp;
                        setSelectedEmp(null);
                        navigation.navigate("IdCard", { empId: emp.employee_id, empName: emp.name });
                      }}
                    >
                      <Text style={{ color: colors.successText, fontWeight: "700", fontSize: 13 }}>ID Card</Text>
                    </TouchableOpacity>

                    {canEditStaff && (
                    <TouchableOpacity accessibilityRole="button"
                      style={{ flex: 1, backgroundColor: colors.blueBg, borderWidth: 1, borderColor: colors.border, borderRadius: 12, paddingVertical: 10, alignItems: "center" }}
                      onPress={() => openEditModal(selectedEmp)}
                    >
                      <Text style={{ color: colors.primaryText, fontWeight: "700", fontSize: 13 }}>Edit</Text>
                    </TouchableOpacity>
                    )}

                    <TouchableOpacity accessibilityRole="button"
                      style={{ flex: 1, backgroundColor: colors.danger, borderRadius: 12, paddingVertical: 10, alignItems: "center" }}
                      onPress={() => handleDeleteEmployee(selectedEmp)}
                      disabled={deleting}
                    >
                      {deleting ? (
                        <ActivityIndicator size="small" color={colors.onPrimary} />
                      ) : (
                        <Text style={{ color: colors.onPrimary, fontWeight: "700", fontSize: 13 }}>Remove</Text>
                      )}
                    </TouchableOpacity>

                    <TouchableOpacity accessibilityRole="button"
                      style={{ flex: 1, backgroundColor: colors.primary, borderRadius: 12, paddingVertical: 10, alignItems: "center" }}
                      onPress={() => setSelectedEmp(null)}
                    >
                      <Text style={{ color: colors.onPrimary, fontWeight: "700", fontSize: 13 }}>Close</Text>
                    </TouchableOpacity>
                  </View>
                </>
              )}
            </View>
          </View>
        </Modal>

        {/* Edit Employee Modal -- the website's Edit Employee form: the
            basics, phone and the extra fields (EmployeeExtraFields), filled
            from GET /api/employees/<id>; only changed fields are sent
            (manage.save_employee_edit on the server). */}
        <Modal visible={editModalVisible} transparent animationType="slide" onRequestClose={() => setEditModalVisible(false)}>
          <View style={{ flex: 1, backgroundColor: colors.overlay, justifyContent: "flex-end" }}>
            <View style={{ backgroundColor: colors.card, borderTopLeftRadius: 28, borderTopRightRadius: 28, padding: 20, maxHeight: "90%" }}>
              <View style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginBottom: 14, paddingBottom: 10, borderBottomWidth: 1, borderBottomColor: colors.divider }}>
                <View style={{ flexDirection: "row", alignItems: "center" }}>
                  <Ionicons name="create-outline" size={20} color={colors.primaryText} style={{ marginRight: 8 }} />
                  <Text style={{ fontSize: 18, fontWeight: "800", color: colors.text }}>Edit {editEmpId}</Text>
                </View>
                <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close" onPress={() => setEditModalVisible(false)}>
                  <Ionicons name="close-circle" size={26} color={colors.textSecondary} />
                </TouchableOpacity>
              </View>

              <ScrollView showsVerticalScrollIndicator={false} contentContainerStyle={{ paddingBottom: 30 }}>
                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 4 }}>FULL NAME *</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 4, color: colors.text }}
                  value={editEmpName}
                  onChangeText={setEditEmpName}
                />

                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 10 }}>EMAIL ADDRESS</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 4, color: colors.text }}
                  value={editEmpEmail}
                  onChangeText={setEditEmpEmail}
                  keyboardType="email-address"
                  autoCapitalize="none"
                />

                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 10 }}>JOB ROLE / DESIGNATION</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 4, color: colors.text }}
                  value={editEmpRole}
                  onChangeText={setEditEmpRole}
                />

                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 10 }}>DATE OF JOINING</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 4, color: colors.text }}
                  placeholder="YYYY-MM-DD"
                  placeholderTextColor={colors.placeholder}
                  value={editEmpDoj}
                  onChangeText={setEditEmpDoj}
                />

                {editLoading ? (
                  <ActivityIndicator color={colors.primaryText} style={{ marginTop: 16 }} />
                ) : editOriginal ? (
                  <>
                    <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 10 }}>PHONE</Text>
                    <TextInput
                      accessibilityLabel="Phone"
                      style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 4, color: colors.text }}
                      keyboardType="phone-pad"
                      value={editPhone}
                      onChangeText={setEditPhone}
                    />
                    <EmployeeExtraFields mode="edit" values={editExtra} onChange={setEditExtra} options={formOptions} />
                  </>
                ) : null}

                <TouchableOpacity accessibilityRole="button"
                  style={{ backgroundColor: colors.primary, borderRadius: 14, paddingVertical: 14, alignItems: "center", marginTop: 20, marginBottom: 10 }}
                  onPress={handleEditEmployeeSubmit}
                  disabled={editSubmitting}
                >
                  {editSubmitting ? (
                    <ActivityIndicator color={colors.onPrimary} />
                  ) : (
                    <Text style={{ color: colors.onPrimary, fontWeight: "800", fontSize: 14 }}>Save Changes</Text>
                  )}
                </TouchableOpacity>
              </ScrollView>
            </View>
          </View>
        </Modal>

        {/* Floating Add Employee Button */}
        <TouchableOpacity accessibilityRole="button"
          activeOpacity={0.88}
          style={{
            position: "absolute",
            right: 20,
            bottom: 75,
            backgroundColor: colors.primary,
            width: 56,
            height: 56,
            borderRadius: 28,
            justifyContent: "center",
            alignItems: "center",
            elevation: 8,
            shadowColor: colors.primary,
            shadowOpacity: 0.4,
            shadowRadius: 10,
            shadowOffset: { width: 0, height: 4 },
          }}
          onPress={openAddModal}
          accessibilityLabel="Add employee"
        >
          <Ionicons name="person-add" size={24} color={colors.onPrimary} />
        </TouchableOpacity>

        {/* Floating Email Blast Button */}
        <TouchableOpacity accessibilityRole="button"
          activeOpacity={0.88}
          style={{
            position: "absolute",
            right: 20,
            bottom: 141,
            backgroundColor: colors.info,
            width: 48,
            height: 48,
            borderRadius: 24,
            justifyContent: "center",
            alignItems: "center",
            elevation: 8,
            shadowColor: colors.info,
            shadowOpacity: 0.4,
            shadowRadius: 10,
            shadowOffset: { width: 0, height: 4 },
          }}
          onPress={() => setBlastModalVisible(true)}
        >
          <Ionicons name="mail" size={20} color={colors.onPrimary} />
        </TouchableOpacity>

        {/* Add Employee Modal */}
        <Modal visible={addModalVisible} transparent animationType="slide" onRequestClose={() => setAddModalVisible(false)}>
          <View style={{ flex: 1, backgroundColor: colors.overlay, justifyContent: "flex-end" }}>
            <View style={{ backgroundColor: colors.card, borderTopLeftRadius: 28, borderTopRightRadius: 28, padding: 20, maxHeight: "90%" }}>
              <View style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginBottom: 14, paddingBottom: 10, borderBottomWidth: 1, borderBottomColor: colors.divider }}>
                <View style={{ flexDirection: "row", alignItems: "center" }}>
                  <Ionicons name="person-add" size={20} color={colors.primaryText} style={{ marginRight: 8 }} />
                  <Text style={{ fontSize: 18, fontWeight: "800", color: colors.text }}>Add New Staff Member</Text>
                </View>
                <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close" onPress={() => setAddModalVisible(false)}>
                  <Ionicons name="close-circle" size={26} color={colors.textSecondary} />
                </TouchableOpacity>
              </View>

              <ScrollView showsVerticalScrollIndicator={false} contentContainerStyle={{ paddingBottom: 30 }}>
                {/* 1-Tap Quick Fill Demo Preset -- dev convenience only */}
                {__DEV__ && (
                  <TouchableOpacity accessibilityRole="button"
                    style={{ flexDirection: "row", justifyContent: "center", alignItems: "center", backgroundColor: colors.yellowBg, borderWidth: 1, borderColor: colors.border, paddingVertical: 10, borderRadius: 12, marginBottom: 14 }}
                    onPress={handleQuickFill}
                  >
                    <Ionicons name="flash" size={15} color={colors.warningText} style={{ marginRight: 6 }} />
                    <Text style={{ fontSize: 12, fontWeight: "800", color: colors.warningText }}>⚡ Quick Fill Demo Staff Preset (dev only)</Text>
                  </TouchableOpacity>
                )}

                {/* Face Photo Registration Box */}
                <View style={{ alignItems: "center", marginBottom: 16, backgroundColor: colors.background, padding: 16, borderRadius: 18, borderWidth: 2, borderColor: colors.border, borderStyle: "dashed" }}>
                  <Text style={{ fontSize: 11, fontWeight: "800", color: colors.primaryText, letterSpacing: 0.8, marginBottom: 10, alignSelf: "flex-start" }}>
                    FACE PHOTO REGISTRATION *
                  </Text>
                  
                  {newEmpPhoto ? (
                    <View style={{ position: "relative" }}>
                      <Image source={{ uri: newEmpPhoto }} style={{ width: 84, height: 84, borderRadius: 42, borderWidth: 3, borderColor: colors.success }} />
                      <View style={{ position: "absolute", bottom: 0, right: 0, backgroundColor: colors.success, width: 22, height: 22, borderRadius: 11, justifyContent: "center", alignItems: "center", borderWidth: 2, borderColor: colors.card }}>
                        <Ionicons name="checkmark" size={14} color={colors.onPrimary} />
                      </View>
                    </View>
                  ) : (
                    <View style={{ width: 84, height: 84, borderRadius: 42, backgroundColor: colors.blueBg, borderWidth: 2, borderColor: colors.border, justifyContent: "center", alignItems: "center" }}>
                      <Ionicons name="camera" size={32} color={colors.primaryText} />
                    </View>
                  )}

                  <Text style={{ fontSize: 11, fontWeight: "600", color: colors.textSecondary, marginTop: 8 }}>
                    {newEmpPhoto ? "Photo Attached Successfully" : "No face photo selected yet"}
                  </Text>

                  <View style={{ flexDirection: "row", gap: 12, marginTop: 12 }}>
                    <TouchableOpacity accessibilityRole="button"
                      style={{ flexDirection: "row", alignItems: "center", backgroundColor: colors.primary, paddingHorizontal: 14, paddingVertical: 8, borderRadius: 12, elevation: 2 }}
                      onPress={handleTakePhoto}
                    >
                      <Ionicons name="camera-outline" size={16} color={colors.onPrimary} style={{ marginRight: 6 }} />
                      <Text style={{ fontSize: 12, fontWeight: "800", color: colors.onPrimary }}>📷 Camera</Text>
                    </TouchableOpacity>
                    <TouchableOpacity accessibilityRole="button"
                      style={{ flexDirection: "row", alignItems: "center", backgroundColor: colors.blueBg, paddingHorizontal: 14, paddingVertical: 8, borderRadius: 12, borderWidth: 1, borderColor: colors.border }}
                      onPress={handlePickPhoto}
                    >
                      <Ionicons name="image-outline" size={16} color={colors.primaryText} style={{ marginRight: 6 }} />
                      <Text style={{ fontSize: 12, fontWeight: "800", color: colors.primaryText }}>🖼 Upload</Text>
                    </TouchableOpacity>
                  </View>
                </View>

                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 4 }}>FULL NAME *</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 4, color: colors.text }}
                  placeholder="Ravi Kumar"
                  placeholderTextColor={colors.placeholder}
                  value={newEmpName}
                  onChangeText={setNewEmpName}
                />

                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 10 }}>EMPLOYEE ID *</Text>
                <View style={{ flexDirection: "row", gap: 8, alignItems: "center", marginTop: 4 }}>
                  <TextInput
                    style={{ flex: 1, backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, fontWeight: "800", letterSpacing: 0.5, color: colors.text }}
                    placeholder="EMP-1006"
                    placeholderTextColor={colors.placeholder}
                    value={newEmpId}
                    onChangeText={setNewEmpId}
                    autoCapitalize="characters"
                  />
                  <TouchableOpacity accessibilityRole="button"
                    style={{ backgroundColor: colors.blueBg, borderWidth: 1, borderColor: colors.border, paddingHorizontal: 12, paddingVertical: 11, borderRadius: 10 }}
                    onPress={handleAutoGenerateId}
                  >
                    <Text style={{ fontSize: 12, fontWeight: "700", color: colors.primaryText }}>🔄 Generate</Text>
                  </TouchableOpacity>
                </View>

                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 10 }}>EMAIL ADDRESS *</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 4, color: colors.text }}
                  placeholder="employee@company.com"
                  placeholderTextColor={colors.placeholder}
                  value={newEmpEmail}
                  onChangeText={setNewEmpEmail}
                  keyboardType="email-address"
                  autoCapitalize="none"
                />

                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 10 }}>PHONE NUMBER</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 4, color: colors.text }}
                  placeholder="9876543210"
                  placeholderTextColor={colors.placeholder}
                  value={newEmpPhone}
                  onChangeText={setNewEmpPhone}
                  keyboardType="phone-pad"
                />

                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 10 }}>DATE OF JOINING</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 4, color: colors.text }}
                  placeholder="YYYY-MM-DD"
                  placeholderTextColor={colors.placeholder}
                  value={newEmpDoj}
                  onChangeText={setNewEmpDoj}
                />

                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 10 }}>DEPARTMENT</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 4, color: colors.text }}
                  placeholder="Engineering"
                  placeholderTextColor={colors.placeholder}
                  value={newEmpDept}
                  onChangeText={setNewEmpDept}
                />

                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 10 }}>JOB ROLE / DESIGNATION</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 4, color: colors.text }}
                  placeholder="Software Engineer"
                  placeholderTextColor={colors.placeholder}
                  value={newEmpRole}
                  onChangeText={setNewEmpRole}
                />

                <EmployeeExtraFields mode="add" values={addExtra} onChange={setAddExtra} options={formOptions}
                  hide={["department"]} />

                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 14 }}>STARTING PASSWORD (OPTIONAL)</Text>
                <TextInput
                  accessibilityLabel="Starting password"
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 4, color: colors.text }}
                  placeholder="Blank = a random one they change at first sign-in"
                  placeholderTextColor={colors.placeholder}
                  value={newEmpPassword}
                  onChangeText={setNewEmpPassword}
                  secureTextEntry
                />

                <TouchableOpacity accessibilityRole="button"
                  style={{ backgroundColor: colors.primary, borderRadius: 14, paddingVertical: 14, alignItems: "center", marginTop: 20, marginBottom: 10 }}
                  onPress={handleAddEmployeeSubmit}
                  disabled={submitting}
                >
                  {submitting ? (
                    <ActivityIndicator color={colors.onPrimary} />
                  ) : (
                    <Text style={{ color: colors.onPrimary, fontWeight: "800", fontSize: 15 }}>Create Staff Profile</Text>
                  )}
                </TouchableOpacity>
              </ScrollView>
            </View>
          </View>
        </Modal>

        {/* Email Blast Compose Modal -- Bearer twin of blueprints/email_blast.py's
            api_email_blast, previously session-only and unreachable from mobile. */}
        <Modal visible={blastModalVisible} transparent animationType="slide" onRequestClose={() => setBlastModalVisible(false)}>
          <View style={{ flex: 1, backgroundColor: colors.overlay, justifyContent: "flex-end" }}>
            <View style={{ backgroundColor: colors.card, borderTopLeftRadius: 24, borderTopRightRadius: 24, padding: 20, maxHeight: "85%" }}>
              <View style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginBottom: 16 }}>
                <Text style={{ fontSize: 17, fontWeight: "800", color: colors.text }}>Broadcast Email</Text>
                <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close" onPress={() => setBlastModalVisible(false)}>
                  <Ionicons name="close" size={22} color={colors.textSecondary} />
                </TouchableOpacity>
              </View>

              <ScrollView showsVerticalScrollIndicator={false}>
                <Text style={{ fontSize: 11, fontWeight: "800", color: colors.textSecondary, letterSpacing: 0.6, marginBottom: 8 }}>SEND TO</Text>
                <View style={{ flexDirection: "row", gap: 8, marginBottom: 14 }}>
                  {[
                    { key: "all", label: "All Staff" },
                    { key: "department", label: "Department" },
                    { key: "individual", label: "One Employee" },
                  ].map((opt) => (
                    <TouchableOpacity accessibilityRole="button"
                      key={opt.key}
                      style={{
                        flex: 1, paddingVertical: 10, borderRadius: 10, alignItems: "center",
                        backgroundColor: blastTargetType === opt.key ? colors.primary : colors.surfaceAlt,
                        borderWidth: 1, borderColor: blastTargetType === opt.key ? colors.primary : colors.border,
                      }}
                      onPress={() => { setBlastTargetType(opt.key); setBlastTargetValue(""); }}
                    >
                      <Text style={{ fontSize: 11, fontWeight: "700", color: blastTargetType === opt.key ? colors.onPrimary : colors.textSecondary }}>
                        {opt.label}
                      </Text>
                    </TouchableOpacity>
                  ))}
                </View>

                {blastTargetType === "department" && (
                  <View style={{ marginBottom: 14 }}>
                    <Text style={{ fontSize: 11, fontWeight: "800", color: colors.textSecondary, letterSpacing: 0.6, marginBottom: 8 }}>DEPARTMENT</Text>
                    <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8 }}>
                      {[...new Set(employees.map((e) => e.department).filter(Boolean))].map((dept) => (
                        <TouchableOpacity accessibilityRole="button"
                          key={dept}
                          style={{
                            paddingHorizontal: 14, paddingVertical: 8, borderRadius: 10,
                            backgroundColor: blastTargetValue === dept ? colors.primary : colors.surfaceAlt,
                            borderWidth: 1, borderColor: blastTargetValue === dept ? colors.primary : colors.border,
                          }}
                          onPress={() => setBlastTargetValue(dept)}
                        >
                          <Text style={{ fontSize: 12, fontWeight: "700", color: blastTargetValue === dept ? colors.onPrimary : colors.textSecondary }}>
                            {dept}
                          </Text>
                        </TouchableOpacity>
                      ))}
                    </View>
                  </View>
                )}

                {blastTargetType === "individual" && (
                  <View style={{ marginBottom: 14 }}>
                    <Text style={{ fontSize: 11, fontWeight: "800", color: colors.textSecondary, letterSpacing: 0.6, marginBottom: 8 }}>EMPLOYEE ID</Text>
                    <TextInput
                      style={{ backgroundColor: colors.inputBg, borderWidth: 1.5, borderColor: colors.borderStrong, borderRadius: 12, paddingHorizontal: 14, paddingVertical: 10, fontSize: 13, fontWeight: "600", color: colors.text }}
                      placeholder="e.g. GZT001"
                      placeholderTextColor={colors.placeholder}
                      value={blastTargetValue}
                      onChangeText={setBlastTargetValue}
                      autoCapitalize="characters"
                    />
                  </View>
                )}

                <Text style={{ fontSize: 11, fontWeight: "800", color: colors.textSecondary, letterSpacing: 0.6, marginBottom: 8 }}>SUBJECT</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1.5, borderColor: colors.borderStrong, borderRadius: 12, paddingHorizontal: 14, paddingVertical: 10, fontSize: 13, fontWeight: "600", color: colors.text, marginBottom: 14 }}
                  placeholder="Announcement subject"
                  placeholderTextColor={colors.placeholder}
                  value={blastSubject}
                  onChangeText={setBlastSubject}
                />

                <Text style={{ fontSize: 11, fontWeight: "800", color: colors.textSecondary, letterSpacing: 0.6, marginBottom: 8 }}>MESSAGE</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1.5, borderColor: colors.borderStrong, borderRadius: 12, paddingHorizontal: 14, paddingVertical: 10, fontSize: 13, fontWeight: "600", color: colors.text, minHeight: 100, textAlignVertical: "top", marginBottom: 18 }}
                  placeholder="Write your message..."
                  placeholderTextColor={colors.placeholder}
                  value={blastBody}
                  onChangeText={setBlastBody}
                  multiline
                />

                <TouchableOpacity accessibilityRole="button"
                  style={{ backgroundColor: colors.primary, flexDirection: "row", justifyContent: "center", alignItems: "center", paddingVertical: 14, borderRadius: 14 }}
                  onPress={handleSendBlast}
                  disabled={sendingBlast}
                >
                  {sendingBlast ? (
                    <ActivityIndicator color={colors.onPrimary} />
                  ) : (
                    <>
                      <Ionicons name="send" size={16} color={colors.onPrimary} />
                      <Text style={{ color: colors.onPrimary, fontSize: 13, fontWeight: "800", marginLeft: 8 }}>Send Broadcast</Text>
                    </>
                  )}
                </TouchableOpacity>
              </ScrollView>
            </View>
          </View>
        </Modal>

        {/* Professional SaaS Filter Modal */}
        <SaasFilterSheet
          visible={filterModalVisible}
          title="Filter Staff Directory"
          statusOptions={statuses}
          selectedStatus={selectedStatus}
          onSelectStatus={setSelectedStatus}
          deptOptions={departments}
          selectedDept={selectedDept}
          onSelectDept={setSelectedDept}
          sortOptions={sortOptions}
          selectedSort={selectedSort}
          onSelectSort={setSelectedSort}
          onApply={() => setFilterModalVisible(false)}
          onReset={() => {
            setSelectedDept("All");
            setSelectedStatus("All");
            setSelectedSort("Name (A-Z)");
          }}
          onClose={() => setFilterModalVisible(false)}
        />
      </SafeAreaView>
    </LinearGradient>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: { flex: 1 },
  content: { paddingHorizontal: 20, paddingTop: 10 },
  heroCard: {
    backgroundColor: colors.primaryDark,
    borderRadius: 24,
    padding: 20,
    marginBottom: 16,
    elevation: 4,
  },
  heroRow: { flexDirection: "row", justifyContent: "space-between", alignItems: "center" },
  heroNumber: { fontSize: 22, fontWeight: "800", color: colors.onBrand },
  heroTitle: { fontSize: 14, fontWeight: "700", color: colors.onBrandMuted, marginTop: 2 },
  heroSubtitle: { fontSize: 12, color: colors.onBrandMuted, marginTop: 8 },
  seatBanner: {
    flexDirection: "row",
    alignItems: "center",
    gap: 8,
    backgroundColor: colors.blueBg,
    borderWidth: 1,
    borderColor: colors.border,
    borderRadius: 12,
    paddingVertical: 10,
    paddingHorizontal: 12,
    marginTop: 12,
  },
  seatBannerDanger: { backgroundColor: colors.redBg, borderColor: colors.border },
  seatBannerText: { flex: 1, fontSize: 12, fontWeight: "700", color: colors.primaryText },
  heroIconBadge: {
    width: 48,
    height: 48,
    borderRadius: 24,
    backgroundColor: "rgba(255,255,255,0.15)",
    justifyContent: "center",
    alignItems: "center",
  },
  chipScroll: { marginVertical: 12 },
  chip: {
    paddingHorizontal: 16,
    paddingVertical: 8,
    borderRadius: 20,
    backgroundColor: colors.card,
    marginRight: 8,
    borderWidth: 1,
    borderColor: colors.border,
  },
  chipActive: { backgroundColor: colors.primary, borderColor: colors.primary },
  chipText: { fontSize: 12, fontWeight: "600", color: colors.textSecondary },
  chipTextActive: { color: colors.onPrimary, fontWeight: "700" },
  sectionHeader: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginVertical: 12 },
  sectionTitle: { fontSize: 14, fontWeight: "800", color: colors.text },
  sectionBadge: { fontSize: 12, fontWeight: "700", color: colors.primaryText },
  employeeCard: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.card,
    borderRadius: 20,
    padding: 16,
    marginBottom: 10,
    elevation: 2,
    borderWidth: 1,
    borderColor: colors.border,
  },
  avatar: {
    width: 48,
    height: 48,
    borderRadius: 24,
    backgroundColor: colors.primaryLight,
    justifyContent: "center",
    alignItems: "center",
  },
  avatarText: { fontSize: 15, fontWeight: "800", color: colors.primaryText },
  employeeInfo: { flex: 1, marginLeft: 14 },
  employeeName: { fontSize: 13, fontWeight: "700", color: colors.text },
  employeeId: { fontSize: 11, color: colors.textLight, marginTop: 2 },
  employeeRole: { fontSize: 12, color: colors.textSecondary, marginTop: 2 },
  rightSection: { alignItems: "flex-end" },
  statusBadge: { paddingHorizontal: 10, paddingVertical: 4, borderRadius: 12 },
  statusActive: { backgroundColor: colors.greenBg },
  statusInactive: { backgroundColor: colors.redBg },
  statusLeave: { backgroundColor: colors.yellowBg },
  statusText: { fontSize: 11, fontWeight: "700" },
  statusTextActive: { color: colors.successText },
  statusTextInactive: { color: colors.dangerText },
  statusTextLeave: { color: colors.warningText },
  modalOverlay: { flex: 1, backgroundColor: colors.overlay, justifyContent: "center", alignItems: "center", padding: 20 },
  modalCard: { width: "100%", backgroundColor: colors.card, borderRadius: 24, padding: 24, alignItems: "center", elevation: 10 },
  modalHeader: { alignItems: "center" },
  modalAvatar: { width: 64, height: 64, borderRadius: 32, backgroundColor: colors.primaryLight, justifyContent: "center", alignItems: "center", marginBottom: 12 },
  modalAvatarText: { fontSize: 24, fontWeight: "800", color: colors.primaryText },
  modalName: { fontSize: 20, fontWeight: "800", color: colors.text },
  modalRole: { fontSize: 14, color: colors.textSecondary, marginTop: 4 },
  modalEmpId: { fontSize: 12, color: colors.textLight, marginTop: 2 },
  modalDivider: { width: "100%", height: 1, backgroundColor: colors.divider, marginVertical: 16 },
  modalRow: { flexDirection: "row", alignItems: "center", marginBottom: 16 },
  modalLabel: { fontSize: 14, fontWeight: "600", color: colors.textSecondary, marginLeft: 8 },
  modalValue: { fontSize: 14, fontWeight: "700", color: colors.text, marginLeft: 6 },
  closeBtn: { width: "100%", backgroundColor: colors.primary, paddingVertical: 14, borderRadius: 16, alignItems: "center", marginTop: 10 },
  closeBtnText: { color: colors.onPrimary, fontSize: 15, fontWeight: "700" },
});