"""Google Sheets store (REST API v4) plus one-time layout: tabs, header formatting, status dropdown, applied
checkboxes, Top view.

The app creates its own spreadsheet (drive.file scope), so it can only see files it made.
Values are written RAW, so text from job postings is never evaluated as a formula.
"""

from __future__ import annotations

import urllib.parse
from typing import Any

from jobpipe.config import Config
from jobpipe.log import get_logger
from jobpipe.sinks.google_auth import GoogleCreds
from jobpipe.sinks.table import COLUMNS, JOBS, RUNS, SKIPPED, STATUS_OPTIONS, TOP, TabbedSink, row_ranges

log = get_logger(__name__)
API = "https://sheets.googleapis.com/v4/spreadsheets"
DRIVE = "https://www.googleapis.com/drive/v3/files"


def col_letter(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _q(tab: str) -> str:
    return urllib.parse.quote(f"'{tab}'", safe="")


class GoogleSheetsStore:
    def __init__(self, creds: GoogleCreds, spreadsheet_id: str) -> None:
        self.creds = creds
        self.id = spreadsheet_id
        self._sheet_ids: dict[str, int] | None = None

    # -- metadata -----------------------------------------------------------------------------
    def sheet_ids(self, refresh: bool = False) -> dict[str, int]:
        if self._sheet_ids is None or refresh:
            data = self.creds.request("GET", f"{API}/{self.id}", params={"fields": "sheets.properties"}).json()
            self._sheet_ids = {s["properties"]["title"]: s["properties"]["sheetId"] for s in data.get("sheets", [])}
        return self._sheet_ids

    def batch(self, requests: list[dict]) -> dict:
        return self.creds.request("POST", f"{API}/{self.id}:batchUpdate", json={"requests": requests}).json()

    def add_checkboxes(self, tab: str, col: int, first_row: int, last_row: int) -> None:
        """Checkboxes on rows that hold a job only: a checkbox cell reads as FALSE, so a whole-column rule would
        fill the grid and push appended rows to its end. col is 0-based, rows 1-based."""
        self.batch([{"setDataValidation": {
            "range": {"sheetId": self.sheet_ids()[tab], "startRowIndex": first_row - 1, "endRowIndex": last_row,
                      "startColumnIndex": col, "endColumnIndex": col + 1},
            "rule": {"condition": {"type": "BOOLEAN"}, "showCustomUi": True}}}])

    def ensure_tab(self, tab: str, header: list[str], hidden: bool = False) -> None:
        if tab not in self.sheet_ids():
            props: dict[str, Any] = {"title": tab, "gridProperties": {"frozenRowCount": 1}}
            if hidden:
                props["hidden"] = True
            self.batch([{"addSheet": {"properties": props}}])
            self.sheet_ids(refresh=True)
        if not self.read(tab):
            self.update(tab, [(1, 1, header)])

    # -- values -------------------------------------------------------------------------------
    def read(self, tab: str) -> list[list[Any]]:
        resp = self.creds.request("GET", f"{API}/{self.id}/values/{_q(tab)}",
                                  params={"valueRenderOption": "UNFORMATTED_VALUE"})
        return resp.json().get("values", [])

    def update(self, tab: str, updates: list[tuple[int, int, list[Any]]]) -> None:
        data = [{"range": f"'{tab}'!{col_letter(c)}{r}:{col_letter(c + len(v) - 1)}{r}", "values": [v]} for r, c, v in updates]
        for i in range(0, len(data), 500):
            self.creds.request("POST", f"{API}/{self.id}/values:batchUpdate",
                               json={"valueInputOption": "RAW", "data": data[i:i + 500]})

    def append(self, tab: str, rows: list[list[Any]]) -> list[int]:
        resp = self.creds.request("POST", f"{API}/{self.id}/values/{_q(tab)}!A1:append",
                                  params={"valueInputOption": "RAW", "insertDataOption": "INSERT_ROWS"},
                                  json={"values": rows})
        rng = resp.json().get("updates", {}).get("updatedRange", "")
        try:
            start = int("".join(ch for ch in rng.split("!")[1].split(":")[0] if ch.isdigit()))
        except (IndexError, ValueError):
            return []
        return list(range(start, start + len(rows)))

    def size_mark_boxes(self, rows: int) -> None:
        """The "mark applied" column (A) of the list tab: a checkbox for each row the list can show, none below."""
        sid = self.sheet_ids().get(TOP)
        if sid is None:
            return
        column = {"sheetId": sid, "startRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": 1}
        self.batch([{"setDataValidation": {"range": column}},
                    {"setDataValidation": {"range": {**column, "endRowIndex": rows + 1},
                                           "rule": {"condition": {"type": "BOOLEAN"}, "showCustomUi": True}}}])

    def rename_tab(self, old: str, new: str) -> None:
        ids = self.sheet_ids()
        if old in ids and new not in ids:
            self.batch([{"updateSheetProperties": {"properties": {"sheetId": ids[old], "title": new}, "fields": "title"}}])
            self.sheet_ids(refresh=True)  # Sheets rewrites formulas that point at the old name

    def delete_rows(self, tab: str, rows: list[int]) -> None:
        sid = self.sheet_ids(refresh=True)[tab]
        reqs = [{"deleteDimension": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": a, "endIndex": b}}}
                for a, b in row_ranges([r - 1 for r in rows])]
        for k in range(0, len(reqs), 400):
            self.batch(reqs[k:k + 400])


def find_or_create_spreadsheet(creds: GoogleCreds, title: str) -> str:
    q = f"name = '{title}' and mimeType = 'application/vnd.google-apps.spreadsheet' and trashed = false"
    files = creds.request("GET", DRIVE, params={"q": q, "fields": "files(id,name)", "spaces": "drive"}).json().get("files", [])
    if files:
        return files[0]["id"]
    data = creds.request("POST", API, json={"properties": {"title": title},
                                            "sheets": [{"properties": {"title": JOBS, "gridProperties": {"frozenRowCount": 1}}}]}).json()
    log.info("created spreadsheet %s", title)
    return data["spreadsheetId"]


ADDED_COLUMNS = ("applied",)  # added after the live Sheet was made; other columns stay where Teja keeps them
# Columns jobpipe no longer writes (dream companies were dropped 2026-12-15): google-setup deletes them once.
RETIRED_COLUMNS = {JOBS: ("dream",), SKIPPED: ("dream",), RUNS: ("dream_min_fit",)}


def _drop_retired_columns(store: GoogleSheetsStore) -> None:
    ids = store.sheet_ids(refresh=True)
    for tab, names in RETIRED_COLUMNS.items():
        if tab not in ids:
            continue
        header = [str(h) for h in (store.read(tab) or [[]])[0]]
        drop = sorted((header.index(n) for n in names if n in header), reverse=True)  # right to left keeps indexes valid
        if drop:
            store.batch([{"deleteDimension": {"range": {"sheetId": ids[tab], "dimension": "COLUMNS", "startIndex": i,
                                                        "endIndex": i + 1}}} for i in drop])
            log.info("%s: removed retired columns %s", tab, [header[i] for i in drop])


def _place_columns(store: GoogleSheetsStore, sid: int) -> list[str]:
    """A column added since the Sheet was made lands at the end; move it next to its neighbour in COLUMNS (writes
    go by header name, so moving is safe). Returns the header after the moves."""
    header = [str(h) for h in (store.read(JOBS) or [COLUMNS[JOBS]])[0]]
    missing = [c for c in COLUMNS[JOBS] if c not in header]
    if missing:  # added at the end first, as TabbedSink does
        header += missing
        store.update(JOBS, [(1, 1, header)])
    for name in ADDED_COLUMNS:
        prev = COLUMNS[JOBS][COLUMNS[JOBS].index(name) - 1]
        if name not in header or prev not in header:
            continue
        at, dest = header.index(name), header.index(prev) + 1
        if at != dest:
            store.batch([{"moveDimension": {"source": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": at,
                                                        "endIndex": at + 1}, "destinationIndex": dest}}])
            header.insert(dest if dest < at else dest - 1, header.pop(at))
    return header


def format_layout(store: GoogleSheetsStore) -> None:
    """Bold headers, status dropdown, applied checkboxes, and the "Apply these first" tab: column A holds "mark
    applied" boxes (apply_list.gs copies a tick to All Jobs), and from column B a formula view of All Jobs, highest fit
    first and jobs without a fit score last, without the applied or ruled-out ones."""
    _drop_retired_columns(store)
    ids = store.sheet_ids(refresh=True)
    header = _place_columns(store, ids[JOBS])
    col = {name: i for i, name in enumerate(header)}
    requests: list[dict] = []
    for tab, sid in ids.items():
        requests.append({"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1},
                                        "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                                        "fields": "userEnteredFormat.textFormat.bold"}})
    status_i = col["status"]
    requests.append({"setDataValidation": {
        "range": {"sheetId": ids[JOBS], "startRowIndex": 1, "startColumnIndex": status_i, "endColumnIndex": status_i + 1},
        "rule": {"condition": {"type": "ONE_OF_LIST", "values": [{"userEnteredValue": s} for s in STATUS_OPTIONS]},
                 "showCustomUi": True, "strict": False}}})
    applied_i, jid_i, rows = col["applied"], col["job_id"], store.read(JOBS)
    last_row = max((n for n, r in enumerate(rows, start=1) if n > 1 and len(r) > jid_i and str(r[jid_i]).strip()), default=1)
    below = {"sheetId": ids[JOBS], "startRowIndex": last_row, "startColumnIndex": applied_i, "endColumnIndex": applied_i + 1}
    requests += [{"setDataValidation": {"range": below}},  # no checkboxes (and no FALSE cells) below the jobs
                 {"updateCells": {"range": below, "fields": "userEnteredValue"}}]
    if last_row > 1:
        requests.append({"setDataValidation": {
            "range": {**below, "startRowIndex": 1, "endRowIndex": last_row},
            "rule": {"condition": {"type": "BOOLEAN"}, "showCustomUi": True}}})
    if TOP not in ids:
        requests.append({"addSheet": {"properties": {"title": TOP, "index": 0, "gridProperties": {"frozenRowCount": 1}}}})
    store.batch(requests)
    store.sheet_ids(refresh=True)
    store.creds.request("POST", f"{API}/{store.id}/values/{_q(TOP)}!A1:ZZ:clear", json={})  # the view moves to column B
    store.size_mark_boxes(max(last_row - 1, 1))
    last = col_letter(len(header))
    s = col_letter(col["status"] + 1)
    a = col_letter(col["applied"] + 1)
    j = f"'{JOBS}'"
    fit = col["fit_score"] + 1
    rows_wanted = (f"FILTER({j}!A2:{last}, {j}!A2:A<>\"\", {j}!{a}2:{a}<>TRUE, {j}!{s}2:{s}<>\"Applied\", "
                   f"{j}!{s}2:{s}<>\"Not interested\", {j}!{s}2:{s}<>\"Rejected\")")
    # Scored jobs first, highest fit first; jobs without a fit score (unreadable postings) after them.
    formula = (f"=IFERROR(LET(f, {rows_wanted}, SORT(f, ARRAYFORMULA(ISNUMBER(INDEX(f, 0, {fit}))), FALSE, "
               f"INDEX(f, 0, {fit}), FALSE)), \"\")")
    store.creds.request("POST", f"{API}/{store.id}/values:batchUpdate", json={
        "valueInputOption": "USER_ENTERED",
        "data": [{"range": f"'{TOP}'!A1:B1", "values": [["mark applied", f"={{{j}!A1:{last}1}}"]]},
                 {"range": f"'{TOP}'!B2", "values": [[formula]]}],
    })


def open_sheet(cfg: Config, creds: GoogleCreds) -> tuple[TabbedSink, str]:
    sheet_id = cfg.google.sheet_id or find_or_create_spreadsheet(creds, cfg.google.sheet_title)
    store = GoogleSheetsStore(creds, sheet_id)
    gid = store.sheet_ids().get(JOBS, 0)
    sink = TabbedSink(store, link_base=f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit#gid={gid}")
    return sink, sheet_id
