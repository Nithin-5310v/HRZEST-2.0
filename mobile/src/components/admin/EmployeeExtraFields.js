// The rest of the website's Add / Edit Employee form in the app: work
// (department, manager, shift, work mode, assigned HR, salary), personal,
// emergency contact and -- when adding -- ID and bank numbers. Pickers are
// filled from GET /api/employees/form_options.
import React, { useMemo, useState } from 'react';
import { View, Text, TextInput, TouchableOpacity, StyleSheet } from 'react-native';
import { Ionicons } from '@expo/vector-icons';

import { useTheme } from '../../store/ThemeContext';
import { fieldsFor, GENDERS, BLOOD_GROUPS } from '../../utils/employeeForm';

function Chips({ items, value, onPick, styles, label }) {
  return (
    <View style={styles.chips}>
      {items.map((it) => {
        const active = String(value ?? '') === String(it.value);
        return (
          <TouchableOpacity key={String(it.value)} accessibilityRole="button"
            accessibilityState={{ selected: active }} accessibilityLabel={`${label}: ${it.label}`}
            style={[styles.chip, active && styles.chipOn]} onPress={() => onPick(active ? '' : String(it.value))}>
            <Text style={[styles.chipText, active && styles.chipTextOn]}>{it.label}</Text>
          </TouchableOpacity>
        );
      })}
    </View>
  );
}

// `hide`: keys the surrounding form already has a box for.
export default function EmployeeExtraFields({ mode = 'add', values, onChange, options, hide = [] }) {
  const { colors } = useTheme();
  const styles = useMemo(() => makeStyles(colors), [colors]);
  const [open, setOpen] = useState({ Work: true });
  const [managerSearch, setManagerSearch] = useState('');
  const set = (k) => (v) => onChange({ ...values, [k]: v });
  const opts = options || {};

  const managers = (opts.managers || []).filter((m) => {
    const q = managerSearch.trim().toLowerCase();
    return !q || m.name?.toLowerCase().includes(q) || m.employee_id?.toLowerCase().includes(q);
  }).slice(0, 8);
  const currentManager = (opts.managers || []).find((m) => m.employee_id === values.manager_id);

  const input = (key, label, extra = {}) => (
    <TextInput accessibilityLabel={label} style={styles.input} value={values[key] ?? ''}
      onChangeText={set(key)} placeholder={label} placeholderTextColor={colors.placeholder} {...extra} />
  );

  const renderField = ([key, label, kind]) => {
    switch (kind) {
      case 'department':
        return (
          <>
            {input(key, label)}
            {(opts.departments || []).length > 0 && (
              <Chips label={label} styles={styles} value={values[key]} onPick={set(key)}
                items={opts.departments.slice(0, 12).map((d) => ({ value: d, label: d }))} />
            )}
          </>
        );
      case 'manager':
        return (
          <>
            <Text style={styles.current}>
              {currentManager ? `${currentManager.name} (${currentManager.employee_id})` : 'No manager'}
            </Text>
            <TextInput accessibilityLabel="Search managers" style={styles.input} value={managerSearch}
              onChangeText={setManagerSearch} placeholder="Search name or ID" placeholderTextColor={colors.placeholder} />
            <Chips label={label} styles={styles} value={values[key]} onPick={set(key)}
              items={managers.map((m) => ({ value: m.employee_id, label: m.name || m.employee_id }))} />
          </>
        );
      case 'shift':
        return (
          <Chips label={label} styles={styles} value={values[key]} onPick={set(key)}
            items={(opts.shifts || []).map((s) => ({ value: s.id, label: s.name }))} />
        );
      case 'work_mode':
        return (
          <Chips label={label} styles={styles} value={values[key]} onPick={(v) => set(key)(v || 'office')}
            items={(opts.work_modes || [{ value: 'office', label: 'Office' }, { value: 'wfh', label: 'Work from home' }])} />
        );
      case 'hr':
        if (!opts.can_reassign_hr) return null;
        return (
          <Chips label={label} styles={styles} value={values[key]} onPick={set(key)}
            items={(opts.hr_options || []).map((h) => ({ value: h.username, label: h.label }))} />
        );
      case 'gender':
        return <Chips label={label} styles={styles} value={values[key]} onPick={set(key)}
          items={GENDERS.map((g) => ({ value: g, label: g }))} />;
      case 'blood':
        return <Chips label={label} styles={styles} value={values[key]} onPick={set(key)}
          items={BLOOD_GROUPS.map((g) => ({ value: g, label: g }))} />;
      case 'number':
        if (key === 'monthly_salary' && !opts.can_set_salary) return null;
        return input(key, label, { keyboardType: 'decimal-pad' });
      case 'digits':
        return input(key, label, { keyboardType: 'number-pad' });
      case 'phone':
        return input(key, label, { keyboardType: 'phone-pad' });
      case 'upper':
        return input(key, label, { autoCapitalize: 'characters' });
      case 'date':
        return input(key, label, { placeholder: 'YYYY-MM-DD' });
      default:
        return input(key, label);
    }
  };

  return (
    <View>
      {fieldsFor(mode).map((section) => (
        <View key={section.title} style={styles.section}>
          <TouchableOpacity accessibilityRole="button" accessibilityState={{ expanded: !!open[section.title] }}
            style={styles.sectionHead} onPress={() => setOpen((o) => ({ ...o, [section.title]: !o[section.title] }))}>
            <Text style={styles.sectionTitle}>{section.title.toUpperCase()}</Text>
            <Ionicons name={open[section.title] ? 'chevron-up' : 'chevron-down'} size={16} color={colors.textSecondary} />
          </TouchableOpacity>
          {open[section.title] && section.fields.filter((f) => !hide.includes(f[0])).map((f) => {
            const body = renderField(f);
            if (!body) return null;
            return (
              <View key={f[0]} style={{ marginTop: 8 }}>
                <Text style={styles.label}>{f[1].toUpperCase()}</Text>
                {body}
              </View>
            );
          })}
        </View>
      ))}
    </View>
  );
}

const makeStyles = (colors) => StyleSheet.create({
  section: { marginTop: 14, borderTopWidth: 1, borderTopColor: colors.divider, paddingTop: 10 },
  sectionHead: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center' },
  sectionTitle: { fontSize: 12, fontWeight: '800', color: colors.primaryText, letterSpacing: 0.5 },
  label: { fontSize: 11, fontWeight: '700', color: colors.textSecondary },
  input: { backgroundColor: colors.inputBg, borderWidth: 1, borderColor: colors.borderStrong, borderRadius: 10,
    padding: 10, marginTop: 4, color: colors.text },
  current: { fontSize: 12, color: colors.text, marginTop: 4 },
  chips: { flexDirection: 'row', flexWrap: 'wrap', gap: 6, marginTop: 6 },
  chip: { paddingHorizontal: 10, paddingVertical: 6, borderRadius: 14, borderWidth: 1, borderColor: colors.border,
    backgroundColor: colors.card },
  chipOn: { backgroundColor: colors.primary, borderColor: colors.primary },
  chipText: { fontSize: 12, color: colors.text, fontWeight: '600' },
  chipTextOn: { color: colors.onPrimary },
});
