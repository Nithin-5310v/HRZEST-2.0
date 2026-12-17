import React, { useCallback, useEffect, useState } from "react";
import {
  ScrollView,
  StyleSheet,
  View,
  Text,
  TouchableOpacity,
  RefreshControl,
  ActivityIndicator,
  Modal,
  TextInput,
  Alert,
} from "react-native";
import SafeAreaView from "../../components/SafeAreaView";
import { DrawerActions } from "@react-navigation/native";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";
import * as ImagePicker from "expo-image-picker";
import { useTheme } from "../../store/ThemeContext";
import AdminHeader from "../../components/admin/AdminHeader";
import ExpiryDateField from "../../components/documents/ExpiryDateField";
import {
  fetchDocuments, fetchEmployees, uploadDocumentForEmployee, deleteDocument, fetchDocumentFile,
  fetchExpiringDocuments, uploadVerificationDocument, verifyDocument,
} from "../../api/client";
import { errorMessage } from "../../api/errors";
import { useAuth } from "../../store/AuthContext";
import { canAccess } from "../../utils/access";
import { shareBase64File } from "../../utils/fileShare";
import { verificationBadge, needsReview, expiryText, EXPIRY_WINDOWS } from "../../utils/documentsAdmin";

const DOC_TYPES = ["Aadhaar Card", "PAN Card", "Passport", "Offer Letter", "Degree Certificate", "Other"];

// Admin-facing twin of blueprints/documents.py's session-only /documents
// page -- there was no mobile UI for this at all before (blueprints/
// documents.py's api_documents_list/upload/delete are the new Bearer routes).
export default function DocumentsScreen({ navigation }) {
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const [docs, setDocs] = useState([]);
  const [employees, setEmployees] = useState([]);
  const [selectedEmpId, setSelectedEmpId] = useState("");
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [deletingId, setDeletingId] = useState(null);

  const [uploadModalVisible, setUploadModalVisible] = useState(false);
  const [uploadEmpId, setUploadEmpId] = useState("");
  const [docType, setDocType] = useState(DOC_TYPES[0]);
  const [photoUri, setPhotoUri] = useState(null);
  const [expiryDate, setExpiryDate] = useState("");
  const [uploading, setUploading] = useState(false);
  // Roles & Access, like the website: Employees view lists and downloads;
  // edit uploads, deletes and reviews ID / address proofs.
  const { user } = useAuth();
  const canEdit = canAccess(user, "employees", "edit", true);
  const [tab, setTab] = useState("all"); // 'all' | 'expiring'
  const [expiryDays, setExpiryDays] = useState(30);
  const [expiring, setExpiring] = useState(null);
  const [kinds, setKinds] = useState([]);
  const [proofKind, setProofKind] = useState(""); // '' = an ordinary document
  const [reviewDoc, setReviewDoc] = useState(null); // the proof being rejected
  const [rejectReason, setRejectReason] = useState("");
  const [busyId, setBusyId] = useState(null);

  const load = useCallback(async (empId) => {
    try {
      const [docsRes, empRes] = await Promise.all([
        fetchDocuments(empId),
        employees.length ? Promise.resolve(null) : fetchEmployees().catch(() => null),
      ]);
      setDocs(docsRes?.data?.ok && Array.isArray(docsRes.data.documents) ? docsRes.data.documents : []);
      if (Array.isArray(docsRes?.data?.verification_kinds)) setKinds(docsRes.data.verification_kinds);
      if (empRes) {
        const list = empRes?.data?.employees || (Array.isArray(empRes?.data) ? empRes.data : []);
        setEmployees(list);
      }
    } catch {
      setDocs([]);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [employees.length]);

  useEffect(() => {
    load(selectedEmpId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedEmpId]);

  const loadExpiring = useCallback(async (days) => {
    try {
      const res = await fetchExpiringDocuments(days);
      setExpiring(res?.data?.ok ? res.data : { expired: [], expiring: [], error: res?.data?.msg });
    } catch (e) {
      setExpiring({ expired: [], expiring: [], error: errorMessage(e, "Network error: the report could not be loaded.") });
    } finally {
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    if (tab === "expiring") loadExpiring(expiryDays);
  }, [tab, expiryDays, loadExpiring]);

  const onRefresh = () => {
    setRefreshing(true);
    if (tab === "expiring") loadExpiring(expiryDays);
    else load(selectedEmpId);
  };

  // The file, through the phone's share sheet (save, open, send).
  const handleDownload = async (doc) => {
    setBusyId(doc.id);
    try {
      const res = await fetchDocumentFile(doc.id);
      if (!res?.data?.ok) {
        Alert.alert("Download failed", res?.data?.msg || "Server error: the document could not be loaded.");
        return;
      }
      await shareBase64File(res.data.filename || doc.original_name, res.data.data, res.data.mime);
    } catch (e) {
      Alert.alert("Download failed", errorMessage(e, "Network error: the document could not be loaded."));
    } finally {
      setBusyId(null);
    }
  };

  const decide = async (doc, action, reason = "") => {
    setBusyId(doc.id);
    try {
      const res = await verifyDocument(doc.id, action, reason);
      if (!res?.data?.ok) {
        Alert.alert("Not saved", res?.data?.msg || "Server error: the decision was not saved.");
        return false;
      }
      setDocs((prev) => prev.map((d) => (d.id === doc.id
        ? { ...d, verification_status: action === "approve" ? "approved" : "rejected", rejection_reason: reason || null }
        : d)));
      return true;
    } catch (e) {
      Alert.alert("Not saved", errorMessage(e, "Network error: the decision was not saved."));
      return false;
    } finally {
      setBusyId(null);
    }
  };

  const submitReject = async () => {
    if (!rejectReason.trim()) {
      Alert.alert("Reason needed", "Validation error: say why the document is rejected.");
      return;
    }
    if (await decide(reviewDoc, "reject", rejectReason.trim())) {
      setReviewDoc(null);
      setRejectReason("");
    }
  };

  const openUploadModal = () => {
    setUploadEmpId(selectedEmpId || (employees[0]?.employee_id || employees[0]?.id || ""));
    setDocType(DOC_TYPES[0]);
    setPhotoUri(null);
    setExpiryDate("");
    setProofKind("");
    setUploadModalVisible(true);
  };

  const handlePickPhoto = async () => {
    const perm = await ImagePicker.requestMediaLibraryPermissionsAsync();
    if (!perm.granted) {
      Alert.alert("Permission Required", "Photo library access is needed to attach a document photo.");
      return;
    }
    const result = await ImagePicker.launchImageLibraryAsync({ mediaTypes: ImagePicker.MediaTypeOptions.Images, quality: 0.85 });
    if (!result.canceled && result.assets?.[0]?.uri) setPhotoUri(result.assets[0].uri);
  };

  const handleUpload = async () => {
    if (!uploadEmpId) {
      Alert.alert("Employee Required", "Please choose which employee this document belongs to.");
      return;
    }
    if (!photoUri) {
      Alert.alert("Photo Required", "Please attach a photo of the document.");
      return;
    }
    setUploading(true);
    const formData = new FormData();
    formData.append("employee_id", uploadEmpId);
    const label = proofKind ? (kinds.find((k) => k.kind === proofKind)?.label || proofKind) : docType;
    formData.append("document", { uri: photoUri, name: `${label.replace(/\s+/g, "_")}.jpg`, type: "image/jpeg" });
    if (proofKind) {
      formData.append("doc_kind", proofKind);
    } else {
      formData.append("doc_type", docType);
      if (expiryDate) formData.append("expiry_date", expiryDate);
    }

    let res;
    try {
      res = proofKind ? await uploadVerificationDocument(formData) : await uploadDocumentForEmployee(formData);
    } catch (e) {
      res = e?.response;
    }
    setUploading(false);
    if (!res?.data?.ok) {
      Alert.alert("Upload Failed", res?.data?.msg || "Could not upload this document.");
      return;
    }
    setUploadModalVisible(false);
    Alert.alert("Uploaded", `${label} uploaded for ${uploadEmpId}.`);
    load(selectedEmpId);
  };

  const handleDelete = (doc) => {
    Alert.alert("Delete Document", `Remove "${doc.original_name}" (${doc.employee_name})?`, [
      { text: "Cancel", style: "cancel" },
      {
        text: "Delete",
        style: "destructive",
        onPress: async () => {
          setDeletingId(doc.id);
          let res;
          try {
            res = await deleteDocument(doc.id);
          } catch (e) {
            res = e?.response;
          }
          setDeletingId(null);
          if (!res?.data?.ok) {
            Alert.alert("Delete Failed", res?.data?.msg || "Could not delete this document.");
            return;
          }
          setDocs((prev) => prev.filter((d) => d.id !== doc.id));
        },
      },
    ]);
  };

  return (
    <LinearGradient colors={colors.screenGradient} style={styles.container}>
      <SafeAreaView style={{ flex: 1 }}>
        <AdminHeader title="Employee Documents" onMenu={() => navigation.dispatch(DrawerActions.openDrawer())} />

        <ScrollView
          showsVerticalScrollIndicator={false}
          contentContainerStyle={styles.content}
          refreshControl={<RefreshControl refreshing={refreshing} onRefresh={onRefresh} colors={[colors.primary]} tintColor={colors.primaryText} />}
        >
          <View style={styles.sectionHeader}>
            <Text style={styles.sectionTitle}>{selectedEmpId ? `Documents for ${selectedEmpId}` : `All Documents (${docs.length})`}</Text>
            {canEdit && (
              <TouchableOpacity accessibilityRole="button" style={styles.addBtn} onPress={openUploadModal}>
                <Ionicons name="add" size={18} color={colors.onPrimary} />
                <Text style={styles.addBtnText}>Upload</Text>
              </TouchableOpacity>
            )}
          </View>

          <View style={styles.tabsRow}>
            {[["all", "All documents"], ["expiring", "Expiring"]].map(([key, label]) => (
              <TouchableOpacity key={key} accessibilityRole="button" accessibilityState={{ selected: tab === key }}
                style={[styles.filterChip, tab === key && styles.filterChipActive]} onPress={() => setTab(key)}>
                <Text style={[styles.filterChipText, tab === key && styles.filterChipTextActive]}>{label}</Text>
              </TouchableOpacity>
            ))}
          </View>

          {tab === "expiring" ? (
            <View>
              <View style={styles.tabsRow}>
                {EXPIRY_WINDOWS.map((d) => (
                  <TouchableOpacity key={d} accessibilityRole="button" accessibilityLabel={`Within ${d} days`}
                    style={[styles.filterChip, expiryDays === d && styles.filterChipActive]} onPress={() => setExpiryDays(d)}>
                    <Text style={[styles.filterChipText, expiryDays === d && styles.filterChipTextActive]}>{d} days</Text>
                  </TouchableOpacity>
                ))}
              </View>
              {!expiring ? (
                <ActivityIndicator size="large" color={colors.primaryText} style={{ marginTop: 24 }} />
              ) : expiring.error ? (
                <Text style={styles.docMeta}>{expiring.error}</Text>
              ) : [...(expiring.expired || []), ...(expiring.expiring || [])].length === 0 ? (
                <View style={styles.emptyCard}>
                  <Ionicons name="checkmark-circle-outline" size={44} color={colors.successText} />
                  <Text style={styles.emptyTitle}>Nothing expiring</Text>
                  <Text style={styles.emptySub}>No documents expired or expiring within {expiryDays} days.</Text>
                </View>
              ) : (
                [...(expiring.expired || []), ...(expiring.expiring || [])].map((d) => (
                  <View key={`x${d.id}`} style={styles.docCard}>
                    <View style={styles.docIcon}>
                      <Ionicons name={d.days_left < 0 ? "alert-circle" : "time-outline"} size={22}
                        color={d.days_left < 0 ? colors.dangerText : colors.warningText} />
                    </View>
                    <View style={{ flex: 1, marginLeft: 12 }}>
                      <Text style={styles.docType}>{d.doc_type} — {d.employee_name}</Text>
                      <Text style={styles.docName} numberOfLines={1}>{d.filename}</Text>
                      <Text style={[styles.docMeta, { color: d.days_left < 0 ? colors.dangerText : colors.warningText }]}>
                        {expiryText(d)} ({d.expiry_date})
                      </Text>
                    </View>
                  </View>
                ))
              )}
            </View>
          ) : (
          <>

          <ScrollView horizontal showsHorizontalScrollIndicator={false} style={{ marginBottom: 14 }}>
            <TouchableOpacity accessibilityRole="button"
              style={[styles.filterChip, !selectedEmpId && styles.filterChipActive]}
              onPress={() => setSelectedEmpId("")}
            >
              <Text style={[styles.filterChipText, !selectedEmpId && styles.filterChipTextActive]}>All</Text>
            </TouchableOpacity>
            {employees.map((e) => {
              const eid = e.employee_id || e.id;
              return (
                <TouchableOpacity accessibilityRole="button"
                  key={eid}
                  style={[styles.filterChip, selectedEmpId === eid && styles.filterChipActive]}
                  onPress={() => setSelectedEmpId(eid)}
                >
                  <Text style={[styles.filterChipText, selectedEmpId === eid && styles.filterChipTextActive]}>{e.name || eid}</Text>
                </TouchableOpacity>
              );
            })}
          </ScrollView>

          {loading ? (
            <ActivityIndicator size="large" color={colors.primaryText} style={{ marginTop: 24 }} />
          ) : docs.length === 0 ? (
            <View style={styles.emptyCard}>
              <Ionicons name="document-text-outline" size={44} color={colors.textLight} />
              <Text style={styles.emptyTitle}>No Documents</Text>
              <Text style={styles.emptySub}>Upload compliance documents for employees using the button above.</Text>
            </View>
          ) : (
            docs.map((doc) => (
              <View key={doc.id} style={styles.docCard}>
                <View style={styles.docIcon}>
                  <Ionicons name="document-text" size={22} color={colors.primaryText} />
                </View>
                <View style={{ flex: 1, marginLeft: 12 }}>
                  <Text style={styles.docType}>{doc.doc_type} — {doc.employee_name}</Text>
                  <Text style={styles.docName} numberOfLines={1}>{doc.original_name}</Text>
                  <Text style={styles.docMeta}>
                    Uploaded {doc.uploaded_at ? doc.uploaded_at.split(" ")[0] : "--"} by {doc.uploaded_by}
                    {doc.expiry_date ? ` • Expires ${doc.expiry_date}` : ""}
                  </Text>
                  {(() => {
                    const badge = verificationBadge(doc);
                    if (!badge) return null;
                    const tone = { success: colors.successText, danger: colors.dangerText, warning: colors.warningText }[badge.tone];
                    return <Text style={[styles.docMeta, { color: tone, fontWeight: "700" }]}>{badge.label}</Text>;
                  })()}
                  {canEdit && needsReview(doc) && (
                    <View style={{ flexDirection: "row", gap: 8, marginTop: 8 }}>
                      <TouchableOpacity accessibilityRole="button" accessibilityLabel={`Approve ${doc.doc_type}`}
                        style={[styles.reviewBtn, { backgroundColor: colors.success }]} disabled={busyId === doc.id}
                        onPress={() => decide(doc, "approve")}>
                        <Text style={styles.reviewBtnText}>Approve</Text>
                      </TouchableOpacity>
                      <TouchableOpacity accessibilityRole="button" accessibilityLabel={`Reject ${doc.doc_type}`}
                        style={[styles.reviewBtn, { backgroundColor: colors.danger }]} disabled={busyId === doc.id}
                        onPress={() => { setReviewDoc(doc); setRejectReason(""); }}>
                        <Text style={styles.reviewBtnText}>Reject</Text>
                      </TouchableOpacity>
                    </View>
                  )}
                </View>
                <View style={{ alignItems: "center", gap: 14 }}>
                  <TouchableOpacity accessibilityRole="button" accessibilityLabel={`Download ${doc.original_name}`}
                    onPress={() => handleDownload(doc)} disabled={busyId === doc.id} hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}>
                    {busyId === doc.id ? <ActivityIndicator size="small" color={colors.primaryText} /> : <Ionicons name="download-outline" size={20} color={colors.primaryText} />}
                  </TouchableOpacity>
                  {canEdit && (
                    <TouchableOpacity accessibilityRole="button" accessibilityLabel="Delete" onPress={() => handleDelete(doc)} disabled={deletingId === doc.id} hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}>
                      {deletingId === doc.id ? <ActivityIndicator size="small" color={colors.dangerText} /> : <Ionicons name="trash-outline" size={20} color={colors.dangerText} />}
                    </TouchableOpacity>
                  )}
                </View>
              </View>
            ))
          )}
          </>
          )}

          <View style={{ height: 100 }} />
        </ScrollView>

        <Modal visible={!!reviewDoc} transparent animationType="fade" onRequestClose={() => setReviewDoc(null)}>
          <View style={{ flex: 1, backgroundColor: colors.overlay, justifyContent: "center", padding: 20 }}>
            <View style={{ backgroundColor: colors.card, borderRadius: 20, padding: 20 }}>
              <Text style={{ fontSize: 16, fontWeight: "800", color: colors.text }}>Reject {reviewDoc?.doc_type}</Text>
              <Text style={{ fontSize: 12, color: colors.textSecondary, marginTop: 4 }}>{reviewDoc?.employee_name} sees this reason.</Text>
              <TextInput accessibilityLabel="Reason" value={rejectReason} onChangeText={setRejectReason} maxLength={500} multiline
                placeholder="e.g. The photo is blurred" placeholderTextColor={colors.placeholder}
                style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10, marginTop: 12, color: colors.text, minHeight: 70 }} />
              <View style={{ flexDirection: "row", justifyContent: "flex-end", gap: 10, marginTop: 16 }}>
                <TouchableOpacity accessibilityRole="button" onPress={() => setReviewDoc(null)} style={{ padding: 10 }}>
                  <Text style={{ color: colors.textSecondary, fontWeight: "700" }}>Cancel</Text>
                </TouchableOpacity>
                <TouchableOpacity accessibilityRole="button" onPress={submitReject} disabled={busyId === reviewDoc?.id}
                  style={{ backgroundColor: colors.danger, borderRadius: 10, paddingHorizontal: 16, paddingVertical: 10 }}>
                  <Text style={{ color: colors.onPrimary, fontWeight: "800" }}>Reject</Text>
                </TouchableOpacity>
              </View>
            </View>
          </View>
        </Modal>

        <Modal visible={uploadModalVisible} transparent animationType="slide" onRequestClose={() => setUploadModalVisible(false)}>
          <View style={{ flex: 1, backgroundColor: colors.overlay, justifyContent: "flex-end" }}>
            <View style={{ backgroundColor: colors.card, borderTopLeftRadius: 28, borderTopRightRadius: 28, padding: 20, maxHeight: "85%" }}>
              <View style={{ flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginBottom: 14, paddingBottom: 10, borderBottomWidth: 1, borderBottomColor: colors.divider }}>
                <Text style={{ fontSize: 18, fontWeight: "800", color: colors.text }}>Upload Document</Text>
                <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close" onPress={() => setUploadModalVisible(false)}>
                  <Ionicons name="close-circle" size={26} color={colors.textSecondary} />
                </TouchableOpacity>
              </View>

              <ScrollView showsVerticalScrollIndicator={false}>
                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginBottom: 6 }}>EMPLOYEE ID *</Text>
                <TextInput
                  style={{ backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, color: colors.text, borderRadius: 10, padding: 10, marginBottom: 16 }}
                  placeholder="EMP-1001"
                  placeholderTextColor={colors.placeholder}
                  value={uploadEmpId}
                  onChangeText={setUploadEmpId}
                  autoCapitalize="characters"
                />

                {kinds.length > 0 && (
                  <>
                    <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginBottom: 6 }}>FOR VERIFICATION?</Text>
                    <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8, marginBottom: 14 }}>
                      {[{ kind: "", label: "No, a regular document" }, ...kinds].map((k) => (
                        <TouchableOpacity key={k.kind || "none"} accessibilityRole="button" accessibilityState={{ selected: proofKind === k.kind }}
                          onPress={() => setProofKind(k.kind)}
                          style={[styles.filterChip, proofKind === k.kind && styles.filterChipActive]}>
                          <Text style={[styles.filterChipText, proofKind === k.kind && styles.filterChipTextActive]}>{k.label}</Text>
                        </TouchableOpacity>
                      ))}
                    </View>
                  </>
                )}
                {!proofKind && (<>
                <Text style={{ fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginBottom: 6 }}>DOCUMENT TYPE</Text>
                <View style={{ flexDirection: "row", flexWrap: "wrap", gap: 8, marginBottom: 16 }}>
                  {DOC_TYPES.map((t) => (
                    <TouchableOpacity accessibilityRole="button"
                      key={t}
                      onPress={() => setDocType(t)}
                      style={{ paddingHorizontal: 12, paddingVertical: 8, borderRadius: 10, backgroundColor: docType === t ? colors.primary : colors.surfaceAlt }}
                    >
                      <Text style={{ fontSize: 12, fontWeight: "700", color: docType === t ? colors.onPrimary : colors.textSecondary }}>{t}</Text>
                    </TouchableOpacity>
                  ))}
                </View>

                <ExpiryDateField value={expiryDate} onChange={setExpiryDate} colors={colors} />
                </>)}

                <TouchableOpacity accessibilityRole="button"
                  onPress={handlePickPhoto}
                  style={{ backgroundColor: colors.background, borderWidth: 2, borderColor: colors.borderStrong, borderStyle: "dashed", borderRadius: 14, padding: 20, alignItems: "center", marginBottom: 16 }}
                >
                  <Ionicons name={photoUri ? "checkmark-circle" : "image-outline"} size={32} color={photoUri ? colors.successText : colors.primaryText} />
                  <Text style={{ fontSize: 12, fontWeight: "700", color: colors.textSecondary, marginTop: 8 }}>
                    {photoUri ? "Photo Attached — Tap to Change" : "Tap to Attach a Photo"}
                  </Text>
                </TouchableOpacity>

                <TouchableOpacity accessibilityRole="button"
                  style={{ backgroundColor: colors.primary, borderRadius: 14, paddingVertical: 14, alignItems: "center", marginBottom: 10 }}
                  onPress={handleUpload}
                  disabled={uploading}
                >
                  {uploading ? <ActivityIndicator color={colors.onPrimary} /> : <Text style={{ color: colors.onPrimary, fontWeight: "800", fontSize: 14 }}>Upload</Text>}
                </TouchableOpacity>
              </ScrollView>
            </View>
          </View>
        </Modal>
      </SafeAreaView>
    </LinearGradient>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  tabsRow: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginBottom: 12 },
  reviewBtn: { paddingHorizontal: 14, paddingVertical: 6, borderRadius: 10 },
  reviewBtnText: { color: colors.onPrimary, fontWeight: "800", fontSize: 12 },
  container: { flex: 1 },
  content: { paddingHorizontal: 20, paddingTop: 10 },
  sectionHeader: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginBottom: 14 },
  sectionTitle: { fontSize: 15, fontWeight: "800", color: colors.text },
  addBtn: { flexDirection: "row", alignItems: "center", backgroundColor: colors.primary, paddingHorizontal: 12, paddingVertical: 8, borderRadius: 10 },
  addBtnText: { color: colors.onPrimary, fontWeight: "700", fontSize: 12, marginLeft: 4 },
  filterChip: { paddingHorizontal: 14, paddingVertical: 8, borderRadius: 20, backgroundColor: colors.card, marginRight: 8 },
  filterChipActive: { backgroundColor: colors.primary },
  filterChipText: { fontSize: 12, fontWeight: "700", color: colors.textSecondary },
  filterChipTextActive: { color: colors.onPrimary },
  emptyCard: { backgroundColor: colors.card, borderRadius: 20, padding: 32, alignItems: "center", borderWidth: 1, borderColor: colors.border },
  emptyTitle: { fontSize: 15, fontWeight: "700", color: colors.textSecondary, marginTop: 10 },
  emptySub: { fontSize: 12, color: colors.textSecondary, textAlign: "center", marginTop: 4 },
  docCard: { flexDirection: "row", alignItems: "center", backgroundColor: colors.card, borderRadius: 16, padding: 14, marginBottom: 10, borderWidth: 1, borderColor: colors.border },
  docIcon: { width: 40, height: 40, borderRadius: 12, backgroundColor: colors.primaryLight, justifyContent: "center", alignItems: "center" },
  docType: { fontSize: 13, fontWeight: "700", color: colors.text },
  docName: { fontSize: 12, color: colors.textSecondary, marginTop: 2 },
  docMeta: { fontSize: 11, color: colors.textLight, marginTop: 4 },
});
