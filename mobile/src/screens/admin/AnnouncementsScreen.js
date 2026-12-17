// The website's Announcements page in the app: what was posted (priority,
// audience, attachment), and -- with Announcements edit access -- a new
// announcement to everyone or to chosen employees (your team only), with a
// priority and an optional attachment; delete as on the website.
import React, { useCallback, useEffect, useState } from "react";
import {
  ScrollView, StyleSheet, View, Text, TouchableOpacity, RefreshControl, ActivityIndicator, Alert, Modal,
  TextInput,
} from "react-native";
import SafeAreaView from "../../components/SafeAreaView";
import { LinearGradient } from "expo-linear-gradient";
import { Ionicons } from "@expo/vector-icons";
import * as DocumentPicker from "expo-document-picker";

import AdminHeader from "../../components/admin/AdminHeader";
import {
  fetchAnnouncements, postAnnouncement, deleteAnnouncement, fetchAnnouncementAttachment, fetchEmployees,
} from "../../api/client";
import { errorMessage } from "../../api/errors";
import { useTheme } from "../../store/ThemeContext";
import { useAuth } from "../../store/AuthContext";
import { canAccess } from "../../utils/access";
import { shareBase64File } from "../../utils/fileShare";
import {
  PRIORITIES, priorityTone, audienceLabel, checkAnnouncement, matchEmployees,
} from "../../utils/announcements";

export default function AnnouncementsScreen() {
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const { user } = useAuth();
  const canEdit = canAccess(user, "announcements", "edit", true);

  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [busyId, setBusyId] = useState(null);

  const [composing, setComposing] = useState(false);
  const [title, setTitle] = useState("");
  const [message, setMessage] = useState("");
  const [priority, setPriority] = useState("Normal");
  const [audience, setAudience] = useState("all"); // 'all' | 'chosen'
  const [employees, setEmployees] = useState([]);
  const [search, setSearch] = useState("");
  const [chosen, setChosen] = useState([]);
  const [attachment, setAttachment] = useState(null);
  const [sending, setSending] = useState(false);

  const load = useCallback(async () => {
    setError("");
    try {
      const res = await fetchAnnouncements();
      if (res?.data?.ok) setItems(res.data.announcements || []);
      else setError(res?.data?.msg || "Server error: announcements could not be loaded.");
    } catch (e) {
      setError(errorMessage(e, "Network error: announcements could not be loaded."));
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const openComposer = async () => {
    setTitle(""); setMessage(""); setPriority("Normal"); setAudience("all");
    setSearch(""); setChosen([]); setAttachment(null);
    setComposing(true);
    if (!employees.length) {
      try {
        const res = await fetchEmployees();
        setEmployees(res?.data?.employees || []);
      } catch {
        // Without the list only "Everyone" can be chosen.
      }
    }
  };

  const pickAttachment = async () => {
    const result = await DocumentPicker.getDocumentAsync({
      type: ["application/pdf", "image/jpeg", "image/png", "application/msword",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.ms-excel", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"],
      copyToCacheDirectory: true,
    });
    if (!result.canceled && result.assets?.[0]) {
      const a = result.assets[0];
      setAttachment({ uri: a.uri, name: a.name || "attachment.pdf", type: a.mimeType || "application/pdf" });
    }
  };

  const send = async () => {
    const problem = checkAnnouncement({ title, message, audience, employeeIds: chosen });
    if (problem) {
      Alert.alert("Check the announcement", problem);
      return;
    }
    setSending(true);
    try {
      const res = await postAnnouncement({
        title: title.trim(), message: message.trim(), priority,
        employeeIds: audience === "chosen" ? chosen : [], attachment,
      });
      if (res?.data?.ok) {
        setComposing(false);
        Alert.alert("Posted", res.data.msg || "Announcement posted.");
        load();
      } else {
        Alert.alert("Not posted", res?.data?.msg || "Server error: the announcement was not posted.");
      }
    } catch (e) {
      Alert.alert("Not posted", errorMessage(e, "Network error: the announcement was not posted."));
    } finally {
      setSending(false);
    }
  };

  const remove = (a) => {
    Alert.alert("Delete announcement", `Delete "${a.title}"?`, [
      { text: "Cancel", style: "cancel" },
      {
        text: "Delete", style: "destructive",
        onPress: async () => {
          setBusyId(a.id);
          try {
            const res = await deleteAnnouncement(a.id);
            if (res?.data?.ok) setItems((prev) => prev.filter((x) => x.id !== a.id));
            else Alert.alert("Not deleted", res?.data?.msg || "Server error: not deleted.");
          } catch (e) {
            Alert.alert("Not deleted", errorMessage(e, "Network error: not deleted."));
          } finally {
            setBusyId(null);
          }
        },
      },
    ]);
  };

  const download = async (a) => {
    setBusyId(a.id);
    try {
      const res = await fetchAnnouncementAttachment(a.id);
      if (!res?.data?.ok) {
        Alert.alert("Download failed", res?.data?.msg || "Server error: the attachment could not be loaded.");
        return;
      }
      await shareBase64File(res.data.filename || a.attachment_name, res.data.data, res.data.mime);
    } catch (e) {
      Alert.alert("Download failed", errorMessage(e, "Network error: the attachment could not be loaded."));
    } finally {
      setBusyId(null);
    }
  };

  const toneColor = (p) => ({ danger: colors.dangerText, warning: colors.warningText }[priorityTone(p)] || colors.textSecondary);

  return (
    <LinearGradient colors={colors.screenGradient} style={styles.container}>
      <SafeAreaView style={{ flex: 1 }}>
        <AdminHeader title="Announcements" subtitle="COMPANY" />
        <ScrollView contentContainerStyle={styles.content}
          refreshControl={<RefreshControl refreshing={refreshing} colors={[colors.primary]} tintColor={colors.primaryText}
            onRefresh={() => { setRefreshing(true); load(); }} />}>
          {canEdit && (
            <TouchableOpacity accessibilityRole="button" style={styles.newBtn} onPress={openComposer}>
              <Ionicons name="megaphone" size={18} color={colors.onPrimary} />
              <Text style={styles.newBtnText}>New announcement</Text>
            </TouchableOpacity>
          )}
          {loading ? (
            <ActivityIndicator size="large" color={colors.primaryText} style={{ marginTop: 30 }} />
          ) : error ? (
            <Text style={styles.error}>{error}</Text>
          ) : items.length === 0 ? (
            <View style={styles.empty}>
              <Ionicons name="megaphone-outline" size={40} color={colors.textSecondary} />
              <Text style={styles.emptyText}>No announcements yet.</Text>
            </View>
          ) : items.map((a) => (
            <View key={a.id} style={styles.card}>
              <View style={styles.cardHead}>
                <Text style={styles.cardTitle}>{a.title}</Text>
                {a.priority !== "Normal" && (
                  <Text style={[styles.badge, { color: toneColor(a.priority), borderColor: toneColor(a.priority) }]}>
                    {a.priority}
                  </Text>
                )}
              </View>
              <Text style={styles.meta}>{audienceLabel(a)} · {(a.created_at || "").replace("T", " ").slice(0, 16)}</Text>
              <Text style={styles.body}>{a.content}</Text>
              <View style={styles.actions}>
                {a.attachment_name ? (
                  <TouchableOpacity accessibilityRole="button" accessibilityLabel={`Download ${a.attachment_name}`}
                    onPress={() => download(a)} disabled={busyId === a.id} style={styles.action}>
                    <Ionicons name="attach" size={16} color={colors.primaryText} />
                    <Text style={styles.actionText} numberOfLines={1}>{a.attachment_name}</Text>
                  </TouchableOpacity>
                ) : <View />}
                {canEdit && (
                  <TouchableOpacity accessibilityRole="button" accessibilityLabel={`Delete ${a.title}`}
                    onPress={() => remove(a)} disabled={busyId === a.id}>
                    {busyId === a.id ? <ActivityIndicator size="small" color={colors.dangerText} />
                      : <Ionicons name="trash-outline" size={18} color={colors.dangerText} />}
                  </TouchableOpacity>
                )}
              </View>
            </View>
          ))}
          <View style={{ height: 100 }} />
        </ScrollView>

        <Modal visible={composing} transparent animationType="slide" onRequestClose={() => setComposing(false)}>
          <View style={styles.sheetBg}>
            <View style={styles.sheet}>
              <ScrollView keyboardShouldPersistTaps="handled">
                <Text style={styles.sheetTitle}>New announcement</Text>
                <Text style={styles.label}>TITLE</Text>
                <TextInput accessibilityLabel="Title" style={styles.input} value={title} onChangeText={setTitle}
                  maxLength={255} placeholder="e.g. Office closed on Friday" placeholderTextColor={colors.placeholder} />
                <Text style={styles.label}>MESSAGE</Text>
                <TextInput accessibilityLabel="Message" style={[styles.input, { minHeight: 90 }]} multiline
                  value={message} onChangeText={setMessage} placeholderTextColor={colors.placeholder} />
                <Text style={styles.label}>PRIORITY</Text>
                <View style={styles.chips}>
                  {PRIORITIES.map((p) => (
                    <TouchableOpacity key={p} accessibilityRole="button" accessibilityState={{ selected: priority === p }}
                      style={[styles.chip, priority === p && styles.chipOn]} onPress={() => setPriority(p)}>
                      <Text style={[styles.chipText, priority === p && styles.chipTextOn]}>{p}</Text>
                    </TouchableOpacity>
                  ))}
                </View>
                <Text style={styles.label}>SEND TO</Text>
                <View style={styles.chips}>
                  {[["all", "Everyone"], ["chosen", "Chosen employees"]].map(([k, l]) => (
                    <TouchableOpacity key={k} accessibilityRole="button" accessibilityState={{ selected: audience === k }}
                      style={[styles.chip, audience === k && styles.chipOn]} onPress={() => setAudience(k)}>
                      <Text style={[styles.chipText, audience === k && styles.chipTextOn]}>{l}</Text>
                    </TouchableOpacity>
                  ))}
                </View>
                {audience === "chosen" && (
                  <>
                    <TextInput accessibilityLabel="Search employees" style={styles.input} value={search}
                      onChangeText={setSearch} placeholder="Search name or ID" placeholderTextColor={colors.placeholder} />
                    <View style={styles.chips}>
                      {matchEmployees(employees, search).map((e) => {
                        const on = chosen.includes(e.employee_id);
                        return (
                          <TouchableOpacity key={e.employee_id} accessibilityRole="checkbox" accessibilityState={{ checked: on }}
                            accessibilityLabel={`Send to ${e.name}`} style={[styles.chip, on && styles.chipOn]}
                            onPress={() => setChosen((prev) => (on ? prev.filter((x) => x !== e.employee_id) : [...prev, e.employee_id]))}>
                            <Text style={[styles.chipText, on && styles.chipTextOn]}>{e.name || e.employee_id}</Text>
                          </TouchableOpacity>
                        );
                      })}
                    </View>
                    <Text style={styles.meta}>{chosen.length} chosen</Text>
                  </>
                )}
                <TouchableOpacity accessibilityRole="button" style={styles.attachBtn} onPress={pickAttachment}>
                  <Ionicons name="attach" size={16} color={colors.primaryText} />
                  <Text style={styles.actionText} numberOfLines={1}>{attachment ? attachment.name : "Attach a file (optional)"}</Text>
                </TouchableOpacity>
                <View style={styles.sheetBtns}>
                  <TouchableOpacity accessibilityRole="button" onPress={() => setComposing(false)} style={{ padding: 10 }}>
                    <Text style={styles.cancelText}>Cancel</Text>
                  </TouchableOpacity>
                  <TouchableOpacity accessibilityRole="button" onPress={send} disabled={sending} style={styles.sendBtn}>
                    {sending ? <ActivityIndicator color={colors.onPrimary} size="small" /> : <Text style={styles.sendText}>Post</Text>}
                  </TouchableOpacity>
                </View>
              </ScrollView>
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
  newBtn: { flexDirection: "row", alignItems: "center", justifyContent: "center", backgroundColor: colors.primary,
    borderRadius: 14, paddingVertical: 12, marginBottom: 12 },
  newBtnText: { color: colors.onPrimary, fontWeight: "800", marginLeft: 8 },
  error: { color: colors.dangerText, marginTop: 20 },
  empty: { alignItems: "center", marginTop: 40 },
  emptyText: { color: colors.textSecondary, marginTop: 8 },
  card: { backgroundColor: colors.card, borderRadius: 16, padding: 14, marginBottom: 12, borderWidth: 1, borderColor: colors.border },
  cardHead: { flexDirection: "row", alignItems: "center", justifyContent: "space-between" },
  cardTitle: { flex: 1, fontSize: 14, fontWeight: "800", color: colors.text },
  badge: { fontSize: 11, fontWeight: "800", borderWidth: 1, borderRadius: 10, paddingHorizontal: 8, paddingVertical: 2, marginLeft: 8 },
  meta: { fontSize: 11, color: colors.textSecondary, marginTop: 4 },
  body: { fontSize: 13, color: colors.text, marginTop: 8 },
  actions: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", marginTop: 10 },
  action: { flexDirection: "row", alignItems: "center", flex: 1, marginRight: 10 },
  actionText: { color: colors.primaryText, fontWeight: "700", fontSize: 12, marginLeft: 4, flexShrink: 1 },
  sheetBg: { flex: 1, backgroundColor: colors.overlay, justifyContent: "flex-end" },
  sheet: { backgroundColor: colors.card, borderTopLeftRadius: 24, borderTopRightRadius: 24, padding: 20, maxHeight: "92%" },
  sheetTitle: { fontSize: 17, fontWeight: "800", color: colors.text, marginBottom: 6 },
  label: { fontSize: 11, fontWeight: "700", color: colors.textSecondary, marginTop: 12 },
  input: { backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10, padding: 10,
    marginTop: 4, color: colors.text },
  chips: { flexDirection: "row", flexWrap: "wrap", gap: 6, marginTop: 6 },
  chip: { paddingHorizontal: 10, paddingVertical: 6, borderRadius: 14, borderWidth: 1, borderColor: colors.border, backgroundColor: colors.card },
  chipOn: { backgroundColor: colors.primary, borderColor: colors.primary },
  chipText: { fontSize: 12, color: colors.text, fontWeight: "600" },
  chipTextOn: { color: colors.onPrimary },
  attachBtn: { flexDirection: "row", alignItems: "center", marginTop: 14, paddingVertical: 10 },
  sheetBtns: { flexDirection: "row", justifyContent: "flex-end", alignItems: "center", gap: 10, marginTop: 12 },
  cancelText: { color: colors.textSecondary, fontWeight: "700" },
  sendBtn: { backgroundColor: colors.primary, borderRadius: 10, paddingHorizontal: 18, paddingVertical: 10 },
  sendText: { color: colors.onPrimary, fontWeight: "800" },
});
