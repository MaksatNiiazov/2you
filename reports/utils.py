from datetime import date, datetime, time

from django.http import HttpResponse
from django.utils import timezone
from openpyxl import Workbook
from openpyxl.utils import get_column_letter


def _excel_safe_value(value):
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            # Excel does not support timezone-aware datetime values.
            return timezone.make_naive(timezone.localtime(value))
        return value
    if isinstance(value, time):
        if value.tzinfo is not None:
            return value.replace(tzinfo=None)
        return value
    if isinstance(value, date):
        return value
    return value


def build_workbook(title, headers, rows):
    wb = Workbook()
    ws = wb.active
    ws.title = title
    ws.append(headers)
    for row in rows:
        ws.append([_excel_safe_value(cell) for cell in row])

    for col_idx, _ in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = 20

    return wb


def workbook_response(workbook, filename):
    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = f"attachment; filename={filename}"
    workbook.save(response)
    return response
