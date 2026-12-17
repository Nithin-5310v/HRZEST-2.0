// The website's employee profile page in the app's details popup: this
// month's attendance, leave used, pending leave, open tickets, shift,
// manager and HR, contact and personal details, and the ID / bank numbers
// (masked by the server unless you're the owner Administrator).
import React, { useEffect, useMemo, useState } from 'react';
import { View, Text, ScrollView, ActivityIndicator, StyleSheet } from 'react-native';

import { fetchEmployeeDetail } from '../../api/client';
import { errorMessage } from '../../api/errors';
import { useTheme } from '../../store/ThemeContext';

export function profileRows(emp) {
  if (!emp) return [];
  const rows = [
    ['Phone', emp.phone], ['Department', emp.department], ['Reports to', emp.manager_name],
    ['Shift', emp.shift_name], ['Work mode', emp.work_mode === 'wfh' ? 'Work from home' : 'Office'],
    ['Managed by (HR)', emp.assigned_hr_label], ['Gender', emp.gender], ['Date of birth', emp.dob],
    ['Blood group', emp.blood_group],
    ['Address', [emp.address, emp.city, emp.state, emp.pincode].filter(Boolean).join(', ')],
    ['Emergency contact', [emp.ec_name, emp.ec_rel, emp.ec_phone].filter(Boolean).join(' · ')],
    ['Aadhaar', emp.aadhar_number], ['PAN', emp.pan_number], ['UAN', emp.uan_number],
    ['Bank', [emp.bank_name, emp.bank_account, emp.bank_ifsc].filter(Boolean).join(' · ')],
  ];
  if (emp.salary_per_day != null) rows.push(['Daily pay', `₹${emp.salary_per_day}`]);
  return rows.filter(([, v]) => v !== undefined && v !== null && String(v).trim() !== '');
}

export default function EmployeeProfileSummary({ empId }) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const [data, setData] = useState(null);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let live = true;
    setLoading(true);
    setError('');
    fetchEmployeeDetail(empId)
      .then((res) => {
        if (!live) return;
        if (res?.data?.ok) setData(res.data);
        else setError(res?.data?.msg || 'Server error: the profile could not be loaded.');
      })
      .catch((e) => live && setError(errorMessage(e, 'Network error: the profile could not be loaded.')))
      .finally(() => live && setLoading(false));
    return () => { live = false; };
  }, [empId]);

  if (loading) return <ActivityIndicator color={colors.primaryText} style={{ marginVertical: 12 }} />;
  if (error) return <Text style={styles.error}>{error}</Text>;
  if (!data) return null;
  const m = data.month || {};
  const stats = [
    ['Present', m.present], ['Absent', m.absent], ['Late', m.late], ['Half days', m.half_days],
    ['Pending leave', data.pending_leaves], ['Open tickets', data.open_tickets],
  ];
  return (
    <ScrollView style={{ maxHeight: 300 }} nestedScrollEnabled>
      <Text style={styles.section}>THIS MONTH</Text>
      <View style={styles.statsRow}>
        {stats.map(([label, value]) => (
          <View key={label} style={styles.stat}>
            <Text style={styles.statValue}>{value ?? 0}</Text>
            <Text style={styles.statLabel}>{label}</Text>
          </View>
        ))}
      </View>
      {(data.leave_used || []).length > 0 && (
        <Text style={styles.line}>
          Leave this year: {data.leave_used.map((l) => `${l.type} ${l.days}`).join(' · ')}
        </Text>
      )}
      <Text style={styles.section}>DETAILS</Text>
      {profileRows(data.employee).map(([label, value]) => (
        <View key={label} style={styles.row}>
          <Text style={styles.rowLabel}>{label}</Text>
          <Text style={styles.rowValue}>{String(value)}</Text>
        </View>
      ))}
      {data.pii_masked && <Text style={styles.note}>ID and bank numbers are masked; only the Administrator sees them in full.</Text>}
    </ScrollView>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  section: { fontSize: 11, fontWeight: '800', color: colors.primaryText, marginTop: 10, marginBottom: 6 },
  statsRow: { flexDirection: 'row', flexWrap: 'wrap', gap: 6 },
  stat: { width: '31%', backgroundColor: colors.background, borderRadius: 10, padding: 8, alignItems: 'center' },
  statValue: { fontSize: 15, fontWeight: '800', color: colors.text },
  statLabel: { fontSize: 10, color: colors.textSecondary, marginTop: 2, textAlign: 'center' },
  line: { fontSize: 12, color: colors.textSecondary, marginTop: 8 },
  row: { flexDirection: 'row', paddingVertical: 4 },
  rowLabel: { width: 120, fontSize: 12, color: colors.textSecondary, fontWeight: '600' },
  rowValue: { flex: 1, fontSize: 12, color: colors.text, fontWeight: '600' },
  note: { fontSize: 11, color: colors.textSecondary, marginTop: 8, fontStyle: 'italic' },
  error: { fontSize: 12, color: colors.dangerText, marginVertical: 8 },
});
