# -*- coding: utf-8 -*-
"""Professional Tax slabs: the state presets, and checking a company's own.

Professional Tax is a state tax, so its slabs differ by state (owner's
request, 2026-12-01). A company picks its state in Payroll Settings, which
fills in that state's monthly slabs, or enters its own ("Custom"). Every
slab stays editable: rates change, and a company knows its own registration.

A slab table is a list of (upto, amount) pairs in rising order: `amount`
is the month's PT when the month's gross pay is up to `upto` (inclusive);
the last pair's upto is None ("and above"). Some states take more in
February so the year adds up to the Rs.2,500 constitutional limit
(Article 276) -- `feb_amount` replaces the top slab's amount in February.
Maharashtra has its own slabs for women.

The presets are the published monthly slabs as of December 2026:
  Telangana, Andhra Pradesh: none up to 15,000; 150 up to 20,000; 200 above.
  Karnataka (Amendment Act 2025, from 1 April 2025): none below 25,000;
      200 from 25,000; 300 in February.
  Maharashtra: none up to 7,500; 175 up to 10,000; 200 above; 300 in
      February. Women: none up to 25,000 (2023 amendment), then as above.
  Gujarat: none up to 12,000; 200 above.
States that work out PT on half-yearly or yearly income (e.g. Tamil Nadu,
Kerala, Madhya Pradesh) and the other states are entered as "Custom".

Pure functions, no DB access (like utils/salary_utils).
"""
import json

# Article 276(2): no more than Rs.2,500 a year per person -- no single
# month's PT can exceed it either.
PT_MAX_MONTHLY = 2500.0
PT_MAX_SLABS = 12

TELANGANA_SLABS = [(15000.0, 0.0), (20000.0, 150.0), (None, 200.0)]

# key -> label, slabs, women's slabs (or None), February amount (or None).
PT_PRESETS = {
    "telangana": {"label": "Telangana", "slabs": TELANGANA_SLABS, "women": None, "feb": None},
    "andhra_pradesh": {"label": "Andhra Pradesh", "slabs": TELANGANA_SLABS, "women": None, "feb": None},
    "karnataka": {"label": "Karnataka", "slabs": [(24999.0, 0.0), (None, 200.0)], "women": None, "feb": 300.0},
    "maharashtra": {"label": "Maharashtra", "slabs": [(7500.0, 0.0), (10000.0, 175.0), (None, 200.0)],
                    "women": [(25000.0, 0.0), (None, 200.0)], "feb": 300.0},
    "gujarat": {"label": "Gujarat", "slabs": [(12000.0, 0.0), (None, 200.0)], "women": None, "feb": None},
    "none": {"label": "No Professional Tax", "slabs": [(None, 0.0)], "women": None, "feb": None},
}
CUSTOM = "custom"

_WOMEN = {"female", "f", "woman", "women"}


def is_woman(gender):
    """True for the gender values the employee form stores for women."""
    return (gender or "").strip().lower() in _WOMEN


def legacy_slabs(exempt_upto, mid_upto, mid_amount, top_amount):
    """The three-slab columns (pt_exempt_upto, pt_mid_upto, pt_mid_amount,
    professional_tax) as a slab table."""
    slabs = [(float(exempt_upto), 0.0)]
    if float(mid_upto) > float(exempt_upto):
        slabs.append((float(mid_upto), float(mid_amount)))
    slabs.append((None, float(top_amount)))
    return slabs


def slabs_from_json(text):
    """A stored slab table (JSON text), or None when unset or unreadable."""
    if not text:
        return None
    try:
        rows = json.loads(text)
        slabs = [(None if upto is None else float(upto), float(amount)) for upto, amount in rows]
    except (TypeError, ValueError):
        return None
    if not slabs or slabs[-1][0] is not None:
        return None
    return slabs


def slabs_to_json(slabs):
    return json.dumps([[upto, amount] for upto, amount in slabs]) if slabs else None


def pt_for_slabs(gross, slabs, feb_amount=None, month=None):
    """The month's PT for this gross pay under one slab table."""
    gross = float(gross or 0)
    for i, (upto, amount) in enumerate(slabs):
        if upto is None or gross <= upto:
            if month == 2 and feb_amount is not None and i == len(slabs) - 1 and amount > 0:
                return round(float(feb_amount), 2)
            return round(float(amount), 2)
    return round(float(slabs[-1][1]), 2)


def matching_preset(slabs, women, feb, preferred=None):
    """The preset key these slabs are, else CUSTOM. `preferred` wins when it
    matches too (Telangana and Andhra Pradesh share their slabs)."""
    def same(p):
        return p["slabs"] == slabs and p["women"] == (women or None) and p["feb"] == feb
    if preferred in PT_PRESETS and same(PT_PRESETS[preferred]):
        return preferred
    return next((key for key, p in PT_PRESETS.items() if same(p)), CUSTOM)


def presets_for_page():
    """The presets as plain lists for the settings page's script."""
    return {key: {"label": p["label"], "slabs": [list(s) for s in p["slabs"]],
                  "women": [list(s) for s in p["women"]] if p["women"] else None, "feb": p["feb"]}
            for key, p in PT_PRESETS.items()}


def _number(value, what):
    try:
        number = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number.") from None
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError(f"{what} must be a number.")
    return number


def parse_slab_rows(uptos, amounts, table="Professional Tax"):
    """A slab table from the settings form's rows ("Gross pay up to" and
    "PT"). Empty rows are skipped; the last row is "and above" whatever its
    limit says. Raises ValueError with the reason."""
    rows = []
    for i, amount in enumerate(amounts):
        upto = uptos[i] if i < len(uptos) else ""
        if not str(amount).strip() and not str(upto).strip():
            continue
        rows.append((upto, amount))
    if not rows:
        raise ValueError(f"{table}: enter at least one slab.")
    if len(rows) > PT_MAX_SLABS:
        raise ValueError(f"{table}: at most {PT_MAX_SLABS} slabs.")
    slabs = []
    previous = 0.0
    for n, (upto, amount) in enumerate(rows, start=1):
        amt = _number(amount if str(amount).strip() else 0, f"{table} slab {n}'s amount")
        if amt < 0 or amt > PT_MAX_MONTHLY:
            raise ValueError(f"{table} slab {n}'s amount must be between Rs.0 and Rs.{PT_MAX_MONTHLY:,.0f}.")
        if n == len(rows):
            slabs.append((None, amt))
            break
        limit = _number(upto, f"{table} slab {n}'s \"up to\" pay")
        if limit <= previous:
            raise ValueError(f"{table} slab {n}'s \"up to\" pay (Rs.{limit:,.0f}) must be more than "
                             + (f"the slab before it (Rs.{previous:,.0f})." if n > 1 else "Rs.0."))
        slabs.append((limit, amt))
        previous = limit
    return slabs


def parse_feb_amount(value):
    """The February amount from the form: None when blank."""
    if not str(value or "").strip():
        return None
    amt = _number(value, "The February amount")
    if amt < 0 or amt > PT_MAX_MONTHLY:
        raise ValueError(f"The February amount must be between Rs.0 and Rs.{PT_MAX_MONTHLY:,.0f}.")
    return amt


def legacy_columns(slabs):
    """(pt_exempt_upto, pt_mid_upto, pt_mid_amount, professional_tax) closest
    to a slab table, kept up to date for anything still reading the old
    three-slab columns."""
    top = slabs[-1][1]
    exempt = 0.0
    rest = list(slabs[:-1])
    while rest and rest[0][1] == 0:
        exempt = rest.pop(0)[0]
    if rest:
        mid_upto, mid_amount = rest[-1][0], min(rest[0][1], top)
    else:
        mid_upto, mid_amount = exempt, min(150.0, top)
    return exempt, mid_upto, mid_amount, top
