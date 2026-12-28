"""Load every Billboard Hot 100 chart into the database.

Run it again whenever you want the newest charts.
Data: https://github.com/utdata/rwd-billboard-data
"""
import csv
import io

import requests

from database import connect, create_tables

URL = (
    "https://raw.githubusercontent.com/utdata/rwd-billboard-data/"
    "main/data-out/hot-100-current.csv"
)


def read_rows(text):
    """Return a set of (chart_date, rank, title, artist) from the CSV text."""
    rows = set()
    for row in csv.DictReader(io.StringIO(text)):
        week = row["chart_week"]
        if week == "2018-01-03":  # an extra copy of a chart in the file
            continue
        if week == "1976-07-04":  # dated Sunday in the file, not Saturday
            week = "1976-07-03"
        rows.add((week, int(row["current_week"]), row["title"], row["performer"]))
    return rows


if __name__ == "__main__":
    create_tables()

    print("Downloading the charts...")
    response = requests.get(URL, timeout=120)
    response.raise_for_status()
    response.encoding = "utf-8"
    rows = read_rows(response.text)
    if len(rows) < 300_000:
        raise SystemExit("The file looks incomplete, so nothing was changed.")

    print(f"Saving {len(rows):,} rows...")
    with connect() as conn, conn.cursor() as cur:
        cur.execute("TRUNCATE chart_songs")
        with cur.copy(
            "COPY chart_songs (chart_date, rank, title, artist) FROM STDIN"
        ) as copy:
            for row in rows:
                copy.write_row(row)
        cur.execute("REFRESH MATERIALIZED VIEW chart_hits")

    print("Done! Newest chart:", max(row[0] for row in rows))
