"""Convenções de exportação para planilhas e para a CLI."""

import csv
from collections.abc import Iterable, Sequence
from decimal import Decimal
from io import StringIO

DEFAULT_DECIMAL = ","
DELIMITERS = {",": ";", ".": ","}


def csv_bytes(columns: Sequence[str], rows: Iterable[dict], decimal_mark: str) -> bytes:
    buf = StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=columns, delimiter=DELIMITERS[decimal_mark])
    writer.writeheader()
    for row in rows:
        writer.writerow({key: format(value, "f").replace(".", decimal_mark) if isinstance(value, Decimal) else value
                         for key, value in row.items()})
    return buf.getvalue().encode("utf-8-sig")
