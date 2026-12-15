import React, { useEffect, useState } from "react";
import {
  View,
  Text,
  ScrollView,
  ActivityIndicator,
  RefreshControl,
} from "react-native";
import SafeAreaView from "../../components/SafeAreaView";

import { Ionicons } from "@expo/vector-icons";
import { useNavigation } from "@react-navigation/native";
import ProfileHeader from "../../components/profile/ProfileHeader";

import HeaderCard from "../../components/earnings/HeaderCard";
import SummaryCard from "../../components/earnings/SummaryCard";
import BreakdownRow from "../../components/earnings/BreakdownRow";
import PayslipCard from "../../components/earnings/PayslipCard";
import StatChip from "../../components/earnings/StatChip";

import { StyleSheet } from "react-native";
import { fetchEmployeeSalary } from "../../api/client";
import { useTheme } from "../../store/ThemeContext";

// Money as the website shows it: rupees, Indian digit grouping, paise only
// when there are any.
export const inr = (v) => `₹${Number(v || 0).toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
const days = (n) => `${n ?? "--"} ${Number(n) === 1 ? "Day" : "Days"}`;

export default function EarningsScreen() {
  const navigation = useNavigation();
  const { colors } = useTheme();
  const styles = React.useMemo(() => makeStyles(colors), [colors]);
  const today = new Date();
  const [month] = useState(today.getMonth() + 1);
  const [year] = useState(today.getFullYear());
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [earnings, setEarnings] = useState(null);
  const [error, setError] = useState("");

  const loadSalary = async () => {
    setError("");
    try {
      const res = await fetchEmployeeSalary(year, month);
      if (res?.data?.ok) {
        // API returns data nested under res.data.salary
        setEarnings(res.data.salary ?? res.data);
      } else {
        setError(res?.data?.msg || "Could not load salary data.");
      }
    } catch {
      setError("Unable to connect to server. Please try again.");
    }
    setLoading(false);
    setRefreshing(false);
  };

  useEffect(() => { loadSalary(); }, [month, year]);

  const monthName = new Date(year, month - 1).toLocaleString("en-IN", { month: "long" });

  if (loading) {
    return (
      <SafeAreaView style={[styles.container, { justifyContent: "center", alignItems: "center" }]}>
        <ActivityIndicator size="large" color={colors.primaryText} />
        <Text style={{ marginTop: 12, color: colors.textSecondary, fontWeight: "600" }}>Loading salary data…</Text>
      </SafeAreaView>
    );
  }

  return (
    <SafeAreaView style={styles.container}>
      <ProfileHeader title="Earnings" showBack={false} />

      <ScrollView
        showsVerticalScrollIndicator={false}
        contentContainerStyle={styles.content}
        refreshControl={
          <RefreshControl
            refreshing={refreshing}
            onRefresh={() => { setRefreshing(true); loadSalary(); }}
            colors={[colors.primary]}
          />
        }
      >
        {error ? (
          <View style={{ backgroundColor: colors.redBg, borderRadius: 12, padding: 16, marginBottom: 20, borderWidth: 1, borderColor: colors.redBg }}>
            <Text style={{ color: colors.dangerText, fontWeight: "600", textAlign: "center" }}>{error}</Text>
          </View>
        ) : null}

        {earnings ? (
          <>
            <HeaderCard
              month={monthName}
              year={String(year)}
              total={earnings.net ?? earnings.gross ?? 0}
              grossPay={earnings.gross ?? 0}
              incentives={Number(earnings.incentive ?? 0)}
              overtime={Number(earnings.ot_pay ?? 0)}
            />

            <View style={styles.chipContainer}>
              {/* A live estimate (/api/employee/salary), not a payment record. */}
              <StatChip label="Estimated from attendance" color={colors.warningText} background={colors.yellowBg} />
              <StatChip label="Payslip Available" color={colors.primaryText} background={colors.primaryLight} />
            </View>

            <Text style={styles.sectionTitle}>Salary Summary</Text>

            <SummaryCard icon="wallet-outline" title="Gross Pay" value={earnings.gross ?? 0} color={colors.primaryText} background={colors.primaryLight} />
            <SummaryCard icon="trophy-outline" title="Deductions" value={earnings.deduction ?? 0} color={colors.dangerText} background={colors.redBg} />
            <SummaryCard icon="cash-outline" title="Net Pay" value={earnings.net ?? 0} color={colors.successText} background={colors.greenBg} />

            <Text style={styles.sectionTitle}>Monthly Breakdown</Text>

            <View style={styles.breakdownCard}>
              <BreakdownRow icon="checkmark-circle-outline" label="Full Days" value={earnings.full_earn != null ? `${days(earnings.full_days)} · ${inr(earnings.full_earn)}` : days(earnings.full_days)} color={colors.successText} background={colors.greenBg} valueColor={colors.successText} />
              <BreakdownRow icon="alarm-outline" label="Late Days" value={earnings.late_earn != null ? `${days(earnings.late_days)} · ${inr(earnings.late_earn)}` : days(earnings.late_days)} color={colors.analytics} background={colors.yellowBg} valueColor={colors.analytics} />
              <BreakdownRow icon="remove-circle-outline" label="Half Days" value={earnings.half_earn != null ? `${days(earnings.half_days)} · ${inr(earnings.half_earn)}` : days(earnings.half_days)} color={colors.warningText} background={colors.yellowBg} valueColor={colors.warningText} />
              <BreakdownRow icon="close-circle-outline" label="Absent" value={days(earnings.absent)} color={colors.dangerText} background={colors.redBg} valueColor={colors.dangerText} />
              <BreakdownRow icon="calendar-outline" label="Approved Leaves" value={days(earnings.leave_days)} color={colors.purple} background={colors.purpleBg} valueColor={colors.purple} />
              <BreakdownRow icon="cash-outline" label="Daily Rate" value={earnings.spd ? inr(earnings.spd) : "--"} color={colors.primaryText} background={colors.primaryLight} valueColor={colors.primaryText} />
            </View>

            {/* Same deduction lines as the website's payslip breakdown. */}
            <Text style={styles.sectionTitle}>Deductions</Text>
            <View style={styles.breakdownCard} testID="earnings-deductions">
              <BreakdownRow icon="alarm-outline" label={earnings.late_pct ? `Late login (${earnings.late_pct})` : "Late login"} value={inr(earnings.late_ded)} color={colors.dangerText} background={colors.redBg} valueColor={colors.dangerText} />
              <BreakdownRow icon="exit-outline" label={earnings.early_days ? `Early logout (${earnings.early_days} ${Number(earnings.early_days) === 1 ? "day" : "days"}, ${earnings.early_hours} h)` : "Early logout"} value={inr(earnings.early_ded)} color={colors.dangerText} background={colors.redBg} valueColor={colors.dangerText} />
              <BreakdownRow icon="shield-checkmark-outline" label="Provident Fund (PF)" value={inr(earnings.pf)} color={colors.dangerText} background={colors.redBg} valueColor={colors.dangerText} />
              <BreakdownRow icon="business-outline" label="Professional Tax (PT)" value={inr(earnings.pt)} color={colors.dangerText} background={colors.redBg} valueColor={colors.dangerText} />
              <BreakdownRow icon="receipt-outline" label="Income Tax (TDS)" value={inr(earnings.tds)} color={colors.dangerText} background={colors.redBg} valueColor={colors.dangerText} />
            </View>

            {Array.isArray(earnings.incentive_details) && earnings.incentive_details.length > 0 ? (
              <>
                <Text style={styles.sectionTitle}>Incentives</Text>
                <View style={styles.breakdownCard} testID="earnings-incentives">
                  {earnings.incentive_details.map((inc, i) => (
                    <BreakdownRow
                      key={`${inc.title}-${i}`}
                      icon="trophy-outline"
                      label={inc.notes ? `${inc.title} (${inc.notes})` : inc.title}
                      value={inr(inc.amount)}
                      color={colors.successText}
                      background={colors.greenBg}
                      valueColor={colors.successText}
                    />
                  ))}
                </View>
              </>
            ) : null}

            {Number(earnings.ot_pay) > 0 ? (
              <Text style={styles.note}>
                Approved overtime pay ({inr(earnings.ot_pay)}) is listed for your records; it is not included in the net pay above.
              </Text>
            ) : null}

            <PayslipCard onViewPayslip={() => navigation.navigate("Payslips")} />
          </>
        ) : (
          <View style={{ backgroundColor: colors.card, borderRadius: 20, padding: 30, alignItems: "center", justifyContent: "center", borderWidth: 1, borderColor: colors.border, marginTop: 20 }}>
            <Ionicons name="wallet-outline" size={48} color={colors.textLight} />
            <Text style={{ fontSize: 16, fontWeight: "700", color: colors.text, marginTop: 12 }}>No Salary Record Published</Text>
            <Text style={{ fontSize: 13, color: colors.textSecondary, textAlign: "center", marginTop: 6 }}>
              Earnings details for {monthName} {year} will be displayed here once generated by payroll admin.
            </Text>
          </View>
        )}

        <View style={{ height: 40 }} />
      </ScrollView>
    </SafeAreaView>
  );
}
const makeStyles = (colors) => StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: colors.background,
  },

  content: {
    paddingHorizontal: 18,
    paddingBottom: 120,
  },

  chipContainer: {
    flexDirection: "row",
    flexWrap: "wrap",
    marginBottom: 22,
  },

  note: {
    fontSize: 12,
    lineHeight: 18,
    color: colors.textSecondary,
    marginTop: -10,
    marginBottom: 18,
  },

  sectionTitle: {
    fontSize: 14,
    fontWeight: "800",
    color: colors.text,
    marginBottom: 12,
    marginTop: 6,
  },

  breakdownCard: {
    backgroundColor: colors.card,

    borderRadius: 22,

    paddingHorizontal: 18,
    paddingVertical: 8,

    borderWidth: 1,
    borderColor: colors.border,

    shadowColor: colors.shadow,
    shadowOpacity: 0.04,
    shadowRadius: 10,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 2,

    marginBottom: 22,
  },

  card: {
    backgroundColor: colors.card,

    borderRadius: 20,

    padding: 18,

    borderWidth: 1,
    borderColor: colors.border,

    marginBottom: 18,

    shadowColor: colors.shadow,
    shadowOpacity: 0.04,
    shadowRadius: 10,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 2,
  },

  cardHeader: {
    flexDirection: "row",
    alignItems: "center",
    marginBottom: 14,
  },

  cardTitle: {
    marginLeft: 10,
    fontSize: 14,
    fontWeight: "800",
    color: colors.text,
  },

  row: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",

    paddingVertical: 10,

    borderBottomWidth: 1,
    borderBottomColor: colors.border,
  },

  rowLabel: {
    fontSize: 13,
    fontWeight: "600",
    color: colors.textSecondary,
  },

  rowValue: {
    fontSize: 16,
    fontWeight: "800",
    color: colors.primaryText,
  },

  infoCard: {
    backgroundColor: colors.primaryLight,

    borderRadius: 18,

    padding: 16,

    marginTop: 20,
    marginBottom: 18,

    borderLeftWidth: 4,
    borderLeftColor: colors.primary,
  },

  infoTitle: {
    fontSize: 16,
    fontWeight: "800",
    color: colors.primaryText,
    marginBottom: 8,
  },

  infoText: {
    fontSize: 14,
    lineHeight: 22,
    color: colors.textSecondary,
    fontWeight: "500",
  },

  divider: {
    height: 1,
    backgroundColor: colors.border,
    marginVertical: 18,
  },

  footerCard: {
    backgroundColor: colors.card,

    borderRadius: 20,

    padding: 18,

    borderWidth: 1,
    borderColor: colors.border,

    marginTop: 20,

    shadowColor: colors.shadow,
    shadowOpacity: 0.04,
    shadowRadius: 10,
    shadowOffset: {
      width: 0,
      height: 5,
    },

    elevation: 2,
  },

  footerTitle: {
    fontSize: 17,
    fontWeight: "800",
    color: colors.text,
    marginBottom: 10,
  },

  footerText: {
    fontSize: 14,
    lineHeight: 22,
    color: colors.textSecondary,
  },
});