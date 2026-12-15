import React, { useMemo } from "react";
import {
  Modal,
  View,
  Text,
  TouchableOpacity,
  StyleSheet,
  ScrollView,
} from "react-native";
import { Ionicons } from "@expo/vector-icons";
import { useTheme } from "../../store/ThemeContext";

export default function SaasFilterSheet({
  visible = false,
  title = "Filter & Refine",
  statusOptions = [],
  selectedStatus = "All",
  onSelectStatus,
  deptOptions = [],
  selectedDept = "All",
  onSelectDept,
  sortOptions = [],
  selectedSort = "Default",
  onSelectSort,
  dateOptions = [],
  selectedDate = "All Time",
  onSelectDate,
  onApply,
  onReset,
  onClose,
}) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  return (
    <Modal
      visible={visible}
      transparent
      animationType="slide"
      onRequestClose={onClose}
    >
      <View style={styles.overlay}>
        <View style={styles.sheet}>
          {/* Top Grab Handle */}
          <View style={styles.handle} />

          {/* Header */}
          <View style={styles.header}>
            <View style={{ flexDirection: "row", alignItems: "center" }}>
              <Ionicons name="options" size={22} color={colors.primaryText} />
              <Text style={styles.title}>{title}</Text>
            </View>
            <TouchableOpacity accessibilityRole="button" accessibilityLabel="Close" onPress={onClose} style={styles.closeBtn}>
              <Ionicons name="close" size={20} color={colors.text} />
            </TouchableOpacity>
          </View>

          <ScrollView showsVerticalScrollIndicator={false}>
            {/* Status Section */}
            {statusOptions.length > 0 && (
              <View style={styles.section}>
                <Text style={styles.sectionTitle}>Status</Text>
                <View style={styles.chipsContainer}>
                  {statusOptions.map((status) => {
                    const active = selectedStatus === status;
                    return (
                      <TouchableOpacity accessibilityRole="button"
                        key={status}
                        activeOpacity={0.8}
                        style={[styles.chip, active && styles.chipActive]}
                        onPress={() => onSelectStatus && onSelectStatus(status)}
                      >
                        <Text style={[styles.chipText, active && styles.chipTextActive]}>
                          {status}
                        </Text>
                      </TouchableOpacity>
                    );
                  })}
                </View>
              </View>
            )}

            {/* Department / Category Section */}
            {deptOptions.length > 0 && (
              <View style={styles.section}>
                <Text style={styles.sectionTitle}>Department / Category</Text>
                <View style={styles.chipsContainer}>
                  {deptOptions.map((dept) => {
                    const active = selectedDept === dept;
                    return (
                      <TouchableOpacity accessibilityRole="button"
                        key={dept}
                        activeOpacity={0.8}
                        style={[styles.chip, active && styles.chipActive]}
                        onPress={() => onSelectDept && onSelectDept(dept)}
                      >
                        <Text style={[styles.chipText, active && styles.chipTextActive]}>
                          {dept}
                        </Text>
                      </TouchableOpacity>
                    );
                  })}
                </View>
              </View>
            )}

            {/* Sort Options */}
            {sortOptions.length > 0 && (
              <View style={styles.section}>
                <Text style={styles.sectionTitle}>Sort By</Text>
                <View style={styles.chipsContainer}>
                  {sortOptions.map((sort) => {
                    const active = selectedSort === sort;
                    return (
                      <TouchableOpacity accessibilityRole="button"
                        key={sort}
                        activeOpacity={0.8}
                        style={[styles.chip, active && styles.chipActive]}
                        onPress={() => onSelectSort && onSelectSort(sort)}
                      >
                        <Text style={[styles.chipText, active && styles.chipTextActive]}>
                          {sort}
                        </Text>
                      </TouchableOpacity>
                    );
                  })}
                </View>
              </View>
            )}

            {/* Date Range Section */}
            {dateOptions.length > 0 && (
              <View style={styles.section}>
                <Text style={styles.sectionTitle}>Time Frame</Text>
                <View style={styles.chipsContainer}>
                  {dateOptions.map((dateOpt) => {
                    const active = selectedDate === dateOpt;
                    return (
                      <TouchableOpacity accessibilityRole="button"
                        key={dateOpt}
                        activeOpacity={0.8}
                        style={[styles.chip, active && styles.chipActive]}
                        onPress={() => onSelectDate && onSelectDate(dateOpt)}
                      >
                        <Text style={[styles.chipText, active && styles.chipTextActive]}>
                          {dateOpt}
                        </Text>
                      </TouchableOpacity>
                    );
                  })}
                </View>
              </View>
            )}
          </ScrollView>

          {/* Action Footer */}
          <View style={styles.footer}>
            <TouchableOpacity accessibilityRole="button" style={styles.resetBtn} onPress={onReset}>
              <Text style={styles.resetText}>Reset All</Text>
            </TouchableOpacity>

            <TouchableOpacity accessibilityRole="button" style={styles.applyBtn} onPress={onApply || onClose}>
              <Text style={styles.applyText}>Apply Filters</Text>
            </TouchableOpacity>
          </View>
        </View>
      </View>
    </Modal>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  overlay: {
    flex: 1,
    backgroundColor: colors.overlay,
    justifyContent: "flex-end",
  },
  sheet: {
    backgroundColor: colors.surface,
    borderTopLeftRadius: 28,
    borderTopRightRadius: 28,
    paddingHorizontal: 22,
    paddingTop: 14,
    paddingBottom: 28,
    maxHeight: "82%",
  },
  handle: {
    width: 50,
    height: 5,
    borderRadius: 3,
    backgroundColor: colors.borderStrong,
    alignSelf: "center",
    marginBottom: 16,
  },
  header: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    marginBottom: 18,
    paddingBottom: 12,
    borderBottomWidth: 1,
    borderBottomColor: colors.border,
  },
  title: {
    fontSize: 18,
    fontWeight: "800",
    color: colors.text,
    marginLeft: 10,
  },
  closeBtn: {
    width: 34,
    height: 34,
    borderRadius: 17,
    backgroundColor: colors.surfaceAlt,
    justifyContent: "center",
    alignItems: "center",
  },
  section: {
    marginBottom: 18,
  },
  sectionTitle: {
    fontSize: 14,
    fontWeight: "700",
    color: colors.textSecondary,
    marginBottom: 10,
  },
  chipsContainer: {
    flexDirection: "row",
    flexWrap: "wrap",
  },
  chip: {
    paddingHorizontal: 16,
    paddingVertical: 9,
    borderRadius: 24,
    backgroundColor: colors.surfaceAlt,
    borderWidth: 1,
    borderColor: colors.border,
    marginRight: 8,
    marginBottom: 8,
  },
  chipActive: {
    backgroundColor: colors.primary,
    borderColor: colors.primary,
  },
  chipText: {
    fontSize: 13,
    fontWeight: "600",
    color: colors.textSecondary,
  },
  chipTextActive: {
    color: colors.onPrimary,
    fontWeight: "700",
  },
  footer: {
    flexDirection: "row",
    justifyContent: "space-between",
    marginTop: 14,
    paddingTop: 12,
    borderTopWidth: 1,
    borderTopColor: colors.border,
  },
  resetBtn: {
    width: "32%",
    height: 50,
    borderRadius: 14,
    backgroundColor: colors.surfaceAlt,
    borderWidth: 1,
    borderColor: colors.border,
    justifyContent: "center",
    alignItems: "center",
  },
  resetText: {
    fontSize: 14,
    fontWeight: "700",
    color: colors.textSecondary,
  },
  applyBtn: {
    width: "64%",
    height: 50,
    borderRadius: 14,
    backgroundColor: colors.primary,
    justifyContent: "center",
    alignItems: "center",
  },
  applyText: {
    fontSize: 15,
    fontWeight: "800",
    color: colors.onPrimary,
  },
});
