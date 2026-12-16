"""The monthly attendance report as a PDF, for the app's Download PDF button.
Same figures and rows as the website's printable /my_attendance_pdf page --
both come from blueprints.payroll._attendance_report()."""
import html as _html
import io
import re

STATUS_COLOURS = {"Full Day": "#16a34a", "Late - Full Day": "#d97706", "Half Day": "#dc2626", "Present": "#d97706"}


def filename(rep):
    """attendance-EMP001-2026-12.pdf (only safe characters)."""
    emp = re.sub(r"[^A-Za-z0-9_-]", "", str(rep["employee_id"])) or "employee"
    return f"attendance-{emp}-{rep['year']}-{rep['month']:02d}.pdf"


def render_pdf(rep, company_name=""):
    """A4 PDF bytes: header, the six figures, then one row per recorded day."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    from utils.tax_invoice import _fonts
    regular, bold = _fonts()
    navy, slate, line = colors.HexColor("#1e3a8a"), colors.HexColor("#64748b"), colors.HexColor("#e2e8f0")
    esc = _html.escape

    def style(name, size=9, font=None, color=colors.HexColor("#0f172a"), **kw):
        return ParagraphStyle(name, fontName=font or regular, fontSize=size, leading=size * 1.35, textColor=color, **kw)

    s_title, s_sub = style("t", 16, bold, navy), style("s", 9, color=slate)
    s_num, s_lab = style("n", 15, bold, alignment=1), style("l", 7, color=slate, alignment=1)
    s_cell, s_head = style("c", 8.5), style("h", 8.5, bold, colors.white)

    story = [
        Paragraph("Attendance Report", s_title),
        Spacer(1, 3),
        Paragraph(f"{esc(rep['name'])} · {esc(str(rep['employee_id']))} · {esc(rep['role'])}", s_sub),
        Paragraph(f"{esc(rep['month_name'])}" + (f" · {esc(company_name)}" if company_name else "")
                  + f" · Generated {esc(rep['generated'])}", s_sub),
        Spacer(1, 10),
    ]
    stats = [
        (rep["full_days"], "Full days", "#16a34a"), (rep["late_days"], "Late days", "#d97706"),
        (rep["half_days"], "Half days", "#d97706"), (rep["absent_days"], "Absent", "#dc2626"),
        (f"{rep['pct']}%", "Attendance", "#2563eb"), (rep["total_hours"], "Total hours", "#2563eb"),
    ]
    width = A4[0] - 30 * mm
    stat_table = Table(
        [[Paragraph(f'<font color="{c}">{esc(str(v))}</font>', s_num) for v, _l, c in stats],
         [Paragraph(esc(lab), s_lab) for _v, lab, _c in stats]],
        colWidths=[width / 6] * 6)
    stat_table.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.5, line), ("INNERGRID", (0, 0), (-1, -1), 0.5, line),
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story += [stat_table, Spacer(1, 12)]

    data = [[Paragraph(h, s_head) for h in ("Date", "Day", "Login", "Logout", "Status")]]
    for r in rep["rows"]:
        colour = STATUS_COLOURS.get(r["status"], "#6b7280")
        data.append([
            Paragraph(r["date"].strftime("%d %b %Y"), s_cell), Paragraph(r["date"].strftime("%A"), s_cell),
            Paragraph(esc(r["login"]), s_cell), Paragraph(esc(r["logout"]), s_cell),
            Paragraph(f'<font color="{colour}"><b>{esc(r["status"])}</b></font>', s_cell),
        ])
    if len(data) == 1:
        data.append([Paragraph("No attendance recorded this month.", s_cell), "", "", "", ""])
    rows = Table(data, colWidths=[width * f for f in (0.22, 0.2, 0.14, 0.14, 0.3)], repeatRows=1)
    rows.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), navy),
        ("LINEBELOW", (0, 1), (-1, -1), 0.4, line),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(rows)

    def on_page(canv, doc):
        canv.setFont(regular, 7)
        canv.setFillColor(slate)
        canv.drawString(15 * mm, 10 * mm, f"HRzest.com · {rep['name']} · {rep['month_name']}")
        canv.drawRightString(A4[0] - 15 * mm, 10 * mm, f"Page {doc.page}")

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=15 * mm, bottomMargin=18 * mm,
                            title=f"Attendance Report - {rep['name']} - {rep['month_name']}")
    doc.build(story, onFirstPage=on_page, onLaterPages=on_page)
    return buf.getvalue()
