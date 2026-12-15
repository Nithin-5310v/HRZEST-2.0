// Helpers for /api/employee/portal_summary, the website portal's own figures
// (blueprints/employee_portal/portal.py api_employee_portal_summary).

// The website's "Upcoming holidays" widget, as the dashboard's event cards.
export function holidayEvents(holidays) {
  return (holidays || []).map((h) => {
    const d = new Date(`${h.date}T00:00:00`);
    const valid = !Number.isNaN(d.getTime());
    return {
      title: h.name,
      subtitle: valid ? d.toLocaleDateString('en-IN', { weekday: 'long' }) : 'Holiday',
      date: valid ? d.toLocaleDateString('en-IN', { day: '2-digit', month: 'short' }) : h.date,
      icon: 'sunny-outline',
    };
  });
}
