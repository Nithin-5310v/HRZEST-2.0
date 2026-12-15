"""Opening an uploaded .xlsx without letting the file exhaust the server.

An .xlsx is a zip of XML parts. Repeated bytes compress about 1000 to 1, so
an upload under the size limit can unpack into gigabytes, and openpyxl reads
the shared-strings part into memory whole even in read-only mode. The zip's
directory says how big each part is unpacked, and Python's zipfile never
inflates a part past that size (a part that claims less than it holds fails
its checksum), so the sizes are checked before openpyxl opens anything.

A sheet's declared size is the sender's to choose too: openpyxl pads every
row to the declared width and fills the gaps between row numbers. sheet_rows()
reads a bounded rectangle, so a sheet that claims 16,384 columns or jumps to
row 1,048,576 costs no more than an ordinary one.
"""
import io
import zipfile

# Unpacked, a sheet of a few thousand employees is a few megabytes.
MAX_UNZIPPED_BYTES = 40 * 1024 * 1024
MAX_SHARED_STRINGS_BYTES = 16 * 1024 * 1024
MAX_PARTS = 1000
# The widest import template (attendance) has 33 columns.
MAX_COLUMNS = 64


class WorkbookTooLarge(ValueError):
    """The upload would unpack past the limits above."""

    user_message = ("File too large once unpacked: this Excel file holds far more data than an import sheet. "
                    "Start from the template, or copy just the rows into a new sheet.")


def open_uploaded_xlsx(data):
    """A read-only, values-only openpyxl workbook for an uploaded .xlsx's
    bytes. Raises WorkbookTooLarge when it would unpack past the limits;
    anything that isn't an .xlsx raises zipfile's or openpyxl's own error."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        parts = zf.infolist()
    if len(parts) > MAX_PARTS:
        raise WorkbookTooLarge(f"{len(parts)} parts")
    total = sum(p.file_size for p in parts)
    if total > MAX_UNZIPPED_BYTES:
        raise WorkbookTooLarge(f"{total} bytes unpacked")
    shared = sum(p.file_size for p in parts if p.filename.lower().endswith("sharedstrings.xml"))
    if shared > MAX_SHARED_STRINGS_BYTES:
        raise WorkbookTooLarge(f"{shared} bytes of shared strings")
    from openpyxl import load_workbook
    return load_workbook(io.BytesIO(data), read_only=True, data_only=True)


def sheet_rows(ws, max_rows, max_columns=MAX_COLUMNS):
    """The sheet's rows as value tuples, at most `max_columns` wide, up to
    row max_rows + 1 and no further: the caller refuses the sheet when that
    extra row is not blank. Rows past it are not read."""
    return ws.iter_rows(values_only=True, max_col=max_columns, max_row=max_rows + 1)
