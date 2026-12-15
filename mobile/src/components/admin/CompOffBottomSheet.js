import React, { useMemo } from "react";

import {
  Modal,
  View,
  Text,
  StyleSheet,
  TouchableOpacity,
  ScrollView,
} from "react-native";

import { Ionicons } from "@expo/vector-icons";

import { useTheme } from "../../store/ThemeContext";
import CompOffStatusChip from "./CompOffStatusChip";

export default function CompOffBottomSheet({
  visible,
  record,
  onClose,
  onApprove,
  onReject,
  actionLoading,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  if (!record) return null;
  const isPending = record.status === "Pending";

  return (
    <Modal
      visible={visible}
      transparent
      animationType="slide"
      onRequestClose={onClose}
    >
      <View style={styles.overlay}>

        <View style={styles.sheet}>

          {/* Handle */}

          <View style={styles.handle} />

          {/* Header */}

          <View style={styles.header}>

            <View>

              <Text style={styles.title}>
                Overtime Details
              </Text>

              <Text style={styles.subtitle}>
                Employee Record
              </Text>

            </View>

            <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close" onPress={onClose}>

              <Ionicons
                name="close"
                size={24}
                color={colors.text}
              />

            </TouchableOpacity>

          </View>

          <ScrollView
            showsVerticalScrollIndicator={false}
          >

            {/* Employee */}

            <View style={styles.employeeCard}>

              <View style={styles.avatar}>

                <Ionicons
                  name="person"
                  size={28}
                  color={colors.primaryText}
                />

              </View>

              <View style={{ flex: 1 }}>

                <Text style={styles.employeeName}>
                  {record.name}
                </Text>

                <Text style={styles.department}>
                  {record.department}
                </Text>

              </View>

              <CompOffStatusChip
                status={record.status}
              />

            </View>

            {/* Information */}

            <View style={styles.infoCard}>

              <InfoRow
                icon="calendar-outline"
                label="Date"
                value={record.date}
              />

              <InfoRow
                icon="time-outline"
                label="Working Hours"
                value={`${record.shift_end || "--"} - ${record.actual_logout || "--"}`}
              />

              <InfoRow
                icon="hourglass-outline"
                label="OT Hours"
                value={`${record.hours} Hours`}
              />

              <InfoRow
                icon="cash-outline"
                label="OT Pay"
                value={`₹${record.ot_pay}`}
              />

              {/* An employee's own From-To request (/api/overtime sends these). */}
              {record.self_requested ? (
                <InfoRow
                  icon="person-outline"
                  label="Requested by"
                  value="The employee"
                />
              ) : null}

              {record.start && record.end ? (
                <InfoRow
                  icon="swap-horizontal-outline"
                  label="Requested window"
                  value={`${record.start} - ${record.end}`}
                />
              ) : null}

              {record.requested_minutes ? (
                <InfoRow
                  icon="timer-outline"
                  label="Requested time"
                  value={`${Math.round((record.requested_minutes / 60) * 10) / 10} Hours`}
                />
              ) : null}

              {record.approver ? (
                <InfoRow
                  icon="shield-checkmark-outline"
                  label="Approver"
                  value={record.approver}
                />
              ) : null}

            </View>

            {!!record.reason && (
              <View style={styles.reasonCard}>

                <Text style={styles.sectionTitle}>
                  Employee's reason
                </Text>

                <Text style={styles.reason}>
                  {record.reason}
                </Text>

              </View>
            )}

            {/* Notes */}

            {!!record.notes && (
              <View style={styles.reasonCard}>

                <Text style={styles.sectionTitle}>
                  Notes
                </Text>

                <Text style={styles.reason}>
                  {record.notes}
                </Text>

              </View>
            )}

          </ScrollView>

          {/* Buttons */}

          <View style={styles.footer}>

            <TouchableOpacity accessibilityRole="button"
              style={isPending ? styles.secondaryButton : styles.wideSecondaryButton}
              onPress={onClose}
              disabled={actionLoading}
            >

              <Text style={styles.secondaryText}>
                Close
              </Text>

            </TouchableOpacity>

            {isPending && (
              <>
                <TouchableOpacity accessibilityRole="button"
                  style={styles.rejectButton}
                  onPress={onReject}
                  disabled={actionLoading}
                >
                  <Text style={styles.rejectText}>
                    Reject
                  </Text>
                </TouchableOpacity>

                <TouchableOpacity accessibilityRole="button"
                  style={styles.primaryButton}
                  onPress={onApprove}
                  disabled={actionLoading}
                >
                  <Ionicons
                    name="checkmark-circle-outline"
                    size={18}
                    color={colors.onPrimary}
                  />
                  <Text style={styles.primaryText}>
                    Approve
                  </Text>
                </TouchableOpacity>
              </>
            )}

          </View>

        </View>

      </View>

    </Modal>
  );
}

function InfoRow({
  icon,
  label,
  value,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <View style={styles.row}>

      <View style={styles.left}>

        <Ionicons
          name={icon}
          size={20}
          color={colors.primaryText}
        />

        <Text style={styles.label}>
          {label}
        </Text>

      </View>

      <Text style={styles.value}>
        {value}
      </Text>

    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({

  overlay: {
    flex: 1,
    justifyContent: "flex-end",
    backgroundColor: colors.overlay,
  },

  sheet: {
    backgroundColor: colors.surface,

    borderTopLeftRadius: 30,
    borderTopRightRadius: 30,

    padding: 22,

    maxHeight: "88%",
  },

  handle: {
    width: 60,
    height: 5,
    borderRadius: 10,
    backgroundColor: colors.borderStrong,
    alignSelf: "center",
    marginBottom: 18,
  },

  header: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 22,
  },

  title: {
    fontSize: 22,
    fontWeight: "800",
    color: colors.text,
  },

  subtitle: {
    marginTop: 4,
    color: colors.textSecondary,
    fontSize: 13,
  },

  employeeCard: {
    flexDirection: "row",
    alignItems: "center",
    backgroundColor: colors.surfaceAlt,
    borderRadius: 20,
    padding: 18,
    marginBottom: 20,
  },

  avatar: {
    width: 58,
    height: 58,
    borderRadius: 18,
    backgroundColor: colors.primaryLight,
    justifyContent: "center",
    alignItems: "center",
    marginRight: 14,
  },

  employeeName: {
    fontSize: 18,
    fontWeight: "800",
    color: colors.text,
  },

  department: {
    marginTop: 4,
    color: colors.textSecondary,
    fontSize: 13,
  },

  infoCard: {
    backgroundColor: colors.card,
    borderRadius: 20,
    borderWidth: 1,
    borderColor: colors.border,
    padding: 18,
    marginBottom: 20,
  },

  row: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    paddingVertical: 14,
    borderBottomWidth: 1,
    borderBottomColor: colors.divider,
  },

  left: {
    flexDirection: "row",
    alignItems: "center",
  },

  label: {
    marginLeft: 10,
    fontSize: 14,
    fontWeight: "600",
    color: colors.textSecondary,
  },

  value: {
    fontSize: 14,
    fontWeight: "700",
    color: colors.text,
  },

  reasonCard: {
    backgroundColor: colors.surfaceAlt,
    borderRadius: 20,
    padding: 18,
    marginBottom: 24,
  },

  sectionTitle: {
    fontSize: 16,
    fontWeight: "800",
    color: colors.text,
    marginBottom: 10,
  },

  reason: {
    fontSize: 14,
    lineHeight: 22,
    color: colors.textSecondary,
  },

  footer: {
    flexDirection: "row",
    justifyContent: "space-between",
    gap: 10,
    marginTop: 10,
  },

  secondaryButton: {
    flex: 1,
    height: 54,
    borderRadius: 16,
    backgroundColor: colors.divider,
    justifyContent: "center",
    alignItems: "center",
  },

  wideSecondaryButton: {
    flex: 1,
    height: 54,
    borderRadius: 16,
    backgroundColor: colors.divider,
    justifyContent: "center",
    alignItems: "center",
  },

  secondaryText: {
    fontWeight: "700",
    color: colors.text,
  },

  rejectButton: {
    flex: 1,
    height: 54,
    borderRadius: 16,
    backgroundColor: colors.redBg,
    justifyContent: "center",
    alignItems: "center",
  },

  rejectText: {
    fontWeight: "700",
    color: colors.dangerText,
  },

  primaryButton: {
    flex: 1.4,
    height: 54,
    borderRadius: 16,
    backgroundColor: colors.primary,
    flexDirection: "row",
    justifyContent: "center",
    alignItems: "center",
  },

  primaryText: {
    marginLeft: 8,
    color: colors.onPrimary,
    fontWeight: "800",
    fontSize: 15,
  },

});