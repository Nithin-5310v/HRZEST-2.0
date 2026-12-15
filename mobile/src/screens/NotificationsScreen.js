import React, { useMemo, useState, useEffect } from "react";
import {
  ScrollView,
  StyleSheet,
  RefreshControl,
  Alert,
  View,
  Text,
  TouchableOpacity,
  Modal,
  TextInput,
  ActivityIndicator,
} from "react-native";
import SafeAreaView from "../components/SafeAreaView";
import { Ionicons } from "@expo/vector-icons";
import ProfileHeader from "../components/profile/ProfileHeader";
import NotificationHeaderCard from "../components/notifications/NotificationHeaderCard";
import NotificationFilter from "../components/notifications/NotificationFilter";
import NotificationCard from "../components/notifications/NotificationCard";
import NotificationEmpty from "../components/notifications/NotificationEmpty";

import { useAuth } from "../store/AuthContext";
import { useTheme } from "../store/ThemeContext";
import {
  fetchNotifications,
  fetchEmployeeNotifications,
  markNotificationsRead,
  markEmployeeNotificationsRead,
  clearNotifications,
  clearEmployeeNotifications,
  broadcastNotification,
} from "../api/client";
import { canAccess } from "../utils/access";
import { errorMessage } from "../api/errors";
import { notificationFilters } from "../data/notificationsData";
import { reportError } from "../utils/crashReporting";

export default function NotificationsScreen() {
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  // Broadcast follows Roles & Access (announcements, edit) like the website;
  // until the levels arrive from /api/admin/me only the owner admin sees it.
  const canBroadcast = canAccess(user, "announcements", "edit", user?.adminRole === "admin");

  const [notificationsList, setNotificationsList] = useState([]);
  const [selectedFilter, setSelectedFilter] = useState("All");
  const [refreshing, setRefreshing] = useState(false);
  const [loading, setLoading] = useState(true);

  // Broadcast Modal State (Admin)
  const [broadcastVisible, setBroadcastVisible] = useState(false);
  const [broadcastTitle, setBroadcastTitle] = useState("");
  const [broadcastMessage, setBroadcastMessage] = useState("");
  const [broadcasting, setBroadcasting] = useState(false);

  const loadNotifications = async () => {
    try {
      const apiCall = isAdmin ? fetchNotifications : fetchEmployeeNotifications;
      const res = await apiCall();
      if (res?.data?.notifications && Array.isArray(res.data.notifications)) {
        setNotificationsList(res.data.notifications);
      } else if (res?.data?.ok && Array.isArray(res.data.data)) {
        setNotificationsList(res.data.data);
      } else {
        setNotificationsList([]);
      }
    } catch (_) {
      setNotificationsList([]);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    loadNotifications();
  }, []);

  const onRefresh = () => {
    setRefreshing(true);
    loadNotifications();
  };

  const handleMarkAllRead = async () => {
    try {
      if (isAdmin) {
        await markNotificationsRead();
      } else {
        await markEmployeeNotificationsRead();
      }
    } catch (e) { reportError(e, { where: "NotificationsScreen" }); }
    setNotificationsList((prev) =>
      prev.map((item) => ({ ...item, unread: false }))
    );
    Alert.alert("Success", "All notifications marked as read.");
  };

  // "Clear all", as on the website's bell: removes every notification in
  // this feed (the shared admin/HR feed, or this employee's own).
  const doClearAll = async () => {
    try {
      await (isAdmin ? clearNotifications() : clearEmployeeNotifications());
      setNotificationsList([]);
    } catch (e) {
      Alert.alert("Clear failed", errorMessage(e, "Server error: couldn't clear notifications. Try again."));
    }
  };

  const handleClearAll = () => {
    Alert.alert(
      "Clear all notifications?",
      isAdmin
        ? "This removes every notification on the admin bell, for all admin and HR sign-ins."
        : "This removes all your notifications.",
      [
        { text: "Cancel", style: "cancel" },
        { text: "Clear all", style: "destructive", onPress: doClearAll },
      ],
    );
  };

  const handleSendBroadcast = async () => {
    const titleTrim = broadcastTitle.trim();
    const messageTrim = broadcastMessage.trim();
    if (!titleTrim || !messageTrim) {
      Alert.alert("Input Required", "Title and message are both required.");
      return;
    }
    setBroadcasting(true);
    let res;
    try {
      res = await broadcastNotification(titleTrim, messageTrim, "all");
    } catch (e) {
      res = e?.response;
    }
    setBroadcasting(false);
    if (!res?.data?.ok) {
      Alert.alert("Broadcast Failed", res?.data?.msg || "Could not send this announcement. Please try again.");
      return;
    }
    setBroadcastVisible(false);
    setBroadcastTitle("");
    setBroadcastMessage("");
    Alert.alert("Sent", "Your announcement was broadcast to all active employees.");
    loadNotifications();
  };

  const filteredNotifications = useMemo(() => {
    switch (selectedFilter) {
      case "Unread":
        return notificationsList.filter((item) => item.unread);
      case "HR":
        return notificationsList.filter((item) => item.type === "HR");
      case "Attendance":
        return notificationsList.filter((item) => item.type === "Attendance");
      case "Leave":
        return notificationsList.filter((item) => item.type === "Leave");
      default:
        return notificationsList;
    }
  }, [selectedFilter, notificationsList]);

  const unreadCount = notificationsList.filter((item) => item.unread).length;

  const handleNotificationPress = (notification) => {
    Alert.alert(notification.title, notification.message);
  };

  return (
    <SafeAreaView style={styles.container}>
      <ProfileHeader
        title="Alerts & Announcements"
        subtitle={isAdmin ? (user?.company || "Admin Portal").toUpperCase() : undefined}
        showBack={false}
      />

      <ScrollView
        showsVerticalScrollIndicator={false}
        contentContainerStyle={styles.content}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={onRefresh}
            colors={[colors.primary]}
            tintColor={colors.primaryText}
          />
        }
      >
        <NotificationHeaderCard total={notificationsList.length} unread={unreadCount} />

        {/* Action Row */}
        <View style={styles.actionRow}>
          {unreadCount > 0 && (
            <TouchableOpacity accessibilityRole="button" style={styles.markReadBtn} onPress={handleMarkAllRead}>
              <Ionicons name="checkmark-done" size={16} color={colors.infoText} style={{ marginRight: 4 }} />
              <Text style={styles.markReadText}>Mark all as read</Text>
            </TouchableOpacity>
          )}

          {notificationsList.length > 0 && (
            <TouchableOpacity accessibilityRole="button" testID="notifications-clear-all"
              style={styles.markReadBtn} onPress={handleClearAll}>
              <Ionicons name="trash-outline" size={16} color={colors.dangerText} style={{ marginRight: 4 }} />
              <Text style={[styles.markReadText, { color: colors.dangerText }]}>Clear all</Text>
            </TouchableOpacity>
          )}

          {canBroadcast && (
            <TouchableOpacity accessibilityRole="button" style={styles.broadcastBtn} onPress={() => setBroadcastVisible(true)}>
              <Ionicons name="megaphone-outline" size={16} color={colors.onPrimary} style={{ marginRight: 6 }} />
              <Text style={styles.broadcastBtnText}>Send Broadcast</Text>
            </TouchableOpacity>
          )}
        </View>

        <NotificationFilter
          filters={notificationFilters}
          selectedFilter={selectedFilter}
          onSelectFilter={setSelectedFilter}
        />

        {loading ? (
          <ActivityIndicator size="large" color={colors.primaryText} style={{ marginVertical: 30 }} />
        ) : filteredNotifications.length > 0 ? (
          filteredNotifications.map((notification) => (
            <NotificationCard
              key={notification.id}
              notification={notification}
              onPress={handleNotificationPress}
            />
          ))
        ) : (
          <NotificationEmpty />
        )}

        <View style={{ height: 100 }} />
      </ScrollView>

      {/* Admin Broadcast Modal */}
      <Modal visible={broadcastVisible} animationType="slide" transparent>
        <View style={styles.modalOverlay}>
          <View style={styles.modalContent}>
            <View style={styles.modalHeader}>
              <Ionicons name="megaphone" size={22} color={colors.primaryText} style={{ marginRight: 8 }} />
              <Text style={styles.modalTitle}>Broadcast Announcement</Text>
            </View>

            <Text style={styles.inputLabel}>Announcement Title</Text>
            <TextInput
              style={styles.input}
              placeholder="e.g. Office Holiday Notice / Townhall"
              placeholderTextColor={colors.placeholder}
              value={broadcastTitle}
              onChangeText={setBroadcastTitle}
            />

            <Text style={styles.inputLabel}>Message Content</Text>
            <TextInput
              style={[styles.input, { minHeight: 90, textAlignVertical: "top" }]}
              multiline
              placeholder="Enter announcement details for all employees..."
              placeholderTextColor={colors.placeholder}
              value={broadcastMessage}
              onChangeText={setBroadcastMessage}
            />

            <View style={styles.modalBtnRow}>
              <TouchableOpacity accessibilityRole="button"
                style={styles.cancelBtn}
                onPress={() => setBroadcastVisible(false)}
              >
                <Text style={styles.cancelBtnText}>Cancel</Text>
              </TouchableOpacity>

              <TouchableOpacity accessibilityRole="button"
                style={styles.submitBtn}
                disabled={broadcasting}
                onPress={handleSendBroadcast}
              >
                {broadcasting ? (
                  <ActivityIndicator size="small" color={colors.onPrimary} />
                ) : (
                  <Text style={styles.submitBtnText}>Broadcast Now</Text>
                )}
              </TouchableOpacity>
            </View>
          </View>
        </View>
      </Modal>
    </SafeAreaView>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: colors.background,
  },
  content: {
    paddingHorizontal: 20,
    paddingTop: 18,
    paddingBottom: 30,
  },
  actionRow: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 12,
  },
  markReadBtn: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.blueBg,
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 14,
  },
  markReadText: {
    fontSize: 12,
    fontWeight: "700",
    color: colors.infoText,
  },
  broadcastBtn: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.primary,
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 14,
    marginLeft: "auto",
  },
  broadcastBtnText: {
    fontSize: 13,
    fontWeight: "800",
    color: colors.onPrimary,
  },
  modalOverlay: {
    flex: 1,
    backgroundColor: colors.overlay,
    justifyContent: "center",
    alignItems: "center",
    paddingHorizontal: 20,
  },
  modalContent: {
    width: "100%",
    backgroundColor: colors.card,
    borderRadius: 20,
    padding: 20,
    elevation: 8,
  },
  modalHeader: {
    flexDirection: "row",
    alignItems: "center",
    marginBottom: 16,
  },
  modalTitle: {
    fontSize: 18,
    fontWeight: "800",
    color: colors.text,
  },
  inputLabel: {
    fontSize: 12,
    fontWeight: "700",
    color: colors.textSecondary,
    marginBottom: 6,
  },
  input: {
    backgroundColor: colors.inputBg,
    borderWidth: 1,
    borderColor: colors.borderStrong,
    borderRadius: 12,
    paddingHorizontal: 14,
    paddingVertical: 10,
    fontSize: 14,
    color: colors.text,
    marginBottom: 14,
  },
  modalBtnRow: {
    flexDirection: "row",
    justifyContent: "flex-end",
    gap: 10,
    marginTop: 8,
  },
  cancelBtn: {
    paddingHorizontal: 16,
    paddingVertical: 10,
    borderRadius: 12,
    backgroundColor: colors.surfaceAlt,
  },
  cancelBtnText: {
    fontSize: 14,
    fontWeight: "700",
    color: colors.textSecondary,
  },
  submitBtn: {
    paddingHorizontal: 18,
    paddingVertical: 10,
    borderRadius: 12,
    backgroundColor: colors.primary,
  },
  submitBtnText: {
    fontSize: 14,
    fontWeight: "800",
    color: colors.onPrimary,
  },
});

