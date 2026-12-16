"""Tab layout and idempotent upserts, shared by the Google Sheet, the local CSV fallback and dry runs.

Upserts match columns by header name, write only the columns jobpipe owns, and never touch `status` or `notes`.
Jobs marked Applied or Not interested are never resurfaced or reprocessed.
"""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

JOBS = "All Jobs"
TOP = "Apply these first"  # the to-do view; column A ticks a job applied (apply_list.gs)
ANSWERS = "Answer Drafts"
SKIPPED = "Skipped Jobs"
RUNS = "Run Log"
STATE = "_state"
# Old tab names (Teja, 2026-11-22: clearer names). An existing Sheet's tabs are renamed in place on the next run.
RENAMED = {"Jobs": JOBS, "Top": TOP, "Shortlist": TOP, "Answers": ANSWERS, "Skipped": SKIPPED, "Runs": RUNS}

COLUMNS = {
    JOBS: ["job_id", "date_found", "company", "title", "applied", "location", "remote", "source", "source_note", "url",
           "role_type", "fit_score", "decision", "matched", "missing", "flags", "reason", "resume_type", "resume_link",
           "questions_count", "status", "notes", "last_updated"],
    ANSWERS: ["job_id", "company", "title", "q_index", "question", "field_type", "required", "options", "drafted_answer",
              "answer_status", "note"],
    SKIPPED: ["job_id", "date", "company", "title", "location", "source", "stage", "fit_score", "reason", "url"],
    RUNS: ["run_id", "started", "finished", "mode", "fetched", "new", "filtered", "screened", "skipped", "base", "tailored",
           "deferred", "errors_count", "llm_calls", "input_tokens", "output_tokens", "est_cost_usd", "errors", "notes",
           "skip_threshold"],
    STATE: ["key", "value", "updated"],
}
MANUAL = {JOBS: {"status", "notes", "applied"}}  # Teja's columns: never overwritten
STATUS_OPTIONS = ["New", "Reviewing", "Applied", "Interviewing", "Rejected", "Not interested"]
FROZEN_STATUSES = {"Applied", "Not interested"}


def ticked(value: Any) -> bool:
    """The `applied` checkbox (TRUE), or a typed yes/x in a CSV."""
    return str(value).strip().lower() in ("true", "yes", "y", "x", "1")


def is_frozen(status: Any, applied: Any) -> bool:
    """Rows Teja applied to (checkbox or status) or ruled out are never reprocessed or overwritten."""
    return str(status) in FROZEN_STATUSES or ticked(applied)


def worked_on(row: dict) -> bool:
    """Teja changed the status, wrote notes or ticked applied: such a Jobs row is never deleted."""
    return (str(row.get("status") or "New") not in ("New", "") or bool(str(row.get("notes") or "").strip())
            or ticked(row.get("applied")))


def row_ranges(idx: list[int]) -> list[tuple[int, int]]:
    """Sorted 0-based row indexes -> [start, end) runs, last run first (so deletes don't shift later ones)."""
    out: list[tuple[int, int]] = []
    for i in sorted(set(idx)):
        if out and out[-1][1] == i:
            out[-1] = (out[-1][0], i + 1)
        else:
            out.append((i, i + 1))
    return sorted(out, reverse=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def cell(value: Any) -> Any:
    """Sheet-safe value: numbers stay numbers; text that could start a formula is neutralised."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else ""
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (list, tuple)):
        value = "; ".join(str(v) for v in value)
    s = str(value)
    if s[:1] in ("=", "+", "-", "@") and not s[1:2].isdigit():
        s = "'" + s
    return s[:49000]


class Store(Protocol):
    def ensure_tab(self, tab: str, header: list[str], hidden: bool = False) -> None: ...
    def read(self, tab: str) -> list[list[Any]]: ...
    def update(self, tab: str, updates: list[tuple[int, int, list[Any]]]) -> None: ...  # (row, col, values), 1-based
    def append(self, tab: str, rows: list[list[Any]]) -> list[int]: ...  # returns new row numbers
    def delete_rows(self, tab: str, rows: list[int]) -> None: ...  # 1-based row numbers
    def rename_tab(self, old: str, new: str) -> None: ...  # only when `old` exists and `new` doesn't


class MemoryStore:
    def __init__(self) -> None:
        self.tabs: dict[str, list[list[Any]]] = {}
        self.hidden: set[str] = set()

    def ensure_tab(self, tab: str, header: list[str], hidden: bool = False) -> None:
        rows = self.tabs.setdefault(tab, [])
        if not rows:
            rows.append(list(header))
        if hidden:
            self.hidden.add(tab)

    def read(self, tab: str) -> list[list[Any]]:
        return [list(r) for r in self.tabs.get(tab, [])]

    def update(self, tab: str, updates: list[tuple[int, int, list[Any]]]) -> None:
        rows = self.tabs[tab]
        for r, c, values in updates:
            while len(rows) < r:
                rows.append([])
            row = rows[r - 1]
            while len(row) < c - 1 + len(values):
                row.append("")
            row[c - 1: c - 1 + len(values)] = values

    def append(self, tab: str, rows: list[list[Any]]) -> list[int]:
        existing = self.tabs.setdefault(tab, [])
        start = len(existing) + 1
        existing.extend(list(r) for r in rows)
        return list(range(start, start + len(rows)))

    def delete_rows(self, tab: str, rows: list[int]) -> None:
        for r in sorted(set(rows), reverse=True):
            del self.tabs[tab][r - 1]

    def rename_tab(self, old: str, new: str) -> None:
        if old in self.tabs and new not in self.tabs:
            self.tabs[new] = self.tabs.pop(old)
            if old in self.hidden:
                self.hidden.discard(old)
                self.hidden.add(new)


class CsvStore(MemoryStore):
    """Local fallback when Google isn't set up: one CSV per tab under out/sheet/."""

    def __init__(self, folder: Path) -> None:
        super().__init__()
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        for p in folder.glob("*.csv"):
            with open(p, newline="", encoding="utf-8") as f:
                self.tabs[p.stem] = [row for row in csv.reader(f)]

    def _save(self, tab: str) -> None:
        with open(self.folder / f"{tab}.csv", "w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows(self.tabs[tab])

    def ensure_tab(self, tab: str, header: list[str], hidden: bool = False) -> None:
        super().ensure_tab(tab, header, hidden)
        self._save(tab)

    def update(self, tab: str, updates: list[tuple[int, int, list[Any]]]) -> None:
        super().update(tab, updates)
        self._save(tab)

    def append(self, tab: str, rows: list[list[Any]]) -> list[int]:
        out = super().append(tab, rows)
        self._save(tab)
        return out

    def delete_rows(self, tab: str, rows: list[int]) -> None:
        super().delete_rows(tab, rows)
        self._save(tab)

    def rename_tab(self, old: str, new: str) -> None:
        if old in self.tabs and new not in self.tabs:
            super().rename_tab(old, new)
            (self.folder / f"{old}.csv").rename(self.folder / f"{new}.csv")


def _owned_runs(header: list[str], owned: set[str]) -> list[tuple[int, int]]:
    """Contiguous runs of owned column indexes (0-based start, length)."""
    runs, start = [], None
    for i, name in enumerate(header + [None]):  # type: ignore[list-item]
        if name in owned:
            start = i if start is None else start
        elif start is not None:
            runs.append((start, i - start))
            start = None
    return runs


class TabbedSink:
    """The Sheet layout on top of any Store."""

    def __init__(self, store: Store, link_base: str | None = None) -> None:
        self.store = store
        self.link_base = link_base
        self.row_of: dict[str, int] = {}
        self._headers: dict[str, list[str]] = {}

    def setup(self) -> None:
        for old, new in RENAMED.items():  # a Sheet made before the clearer names keeps its rows
            self.store.rename_tab(old, new)
        for tab, cols in COLUMNS.items():
            self.store.ensure_tab(tab, cols, hidden=(tab == STATE))

    def _header(self, tab: str) -> list[str]:
        if tab not in self._headers:
            rows = self.store.read(tab)
            header = [str(h) for h in rows[0]] if rows else []
            missing = [c for c in COLUMNS[tab] if c not in header]
            if missing:
                header = header + missing
                self.store.update(tab, [(1, 1, header)])
            self._headers[tab] = header
        return self._headers[tab]

    def _rows(self, tab: str) -> tuple[list[str], list[list[Any]]]:
        header = self._header(tab)
        rows = self.store.read(tab)[1:]
        return header, rows

    @staticmethod
    def _get(header: list[str], row: list[Any], col: str) -> str:
        i = header.index(col) if col in header else -1
        return str(row[i]) if 0 <= i < len(row) else ""

    # -- reads --------------------------------------------------------------------------------
    def load_seen(self) -> dict[str, dict]:
        """job_id -> {tab, status, flags, row}. Rows flagged *_deferred are returned too; callers reprocess them."""
        seen: dict[str, dict] = {}
        header, rows = self._rows(JOBS)
        for n, row in enumerate(rows, start=2):
            jid = self._get(header, row, "job_id")
            if jid:
                status = self._get(header, row, "status")
                seen[jid] = {"tab": JOBS, "status": status, "flags": self._get(header, row, "flags"), "row": n,
                             "decision": self._get(header, row, "decision"), "fit_score": self._get(header, row, "fit_score"),
                             "frozen": is_frozen(status, self._get(header, row, "applied"))}
                self.row_of[jid] = n
        header, rows = self._rows(SKIPPED)
        for row in rows:
            jid = self._get(header, row, "job_id")
            if jid and jid not in seen:
                seen[jid] = {"tab": SKIPPED, "status": "", "flags": "", "row": None,
                                     "stage": self._get(header, row, "stage")}
        return seen

    def jobs_with_status(self, status: str) -> list[dict]:
        header, rows = self._rows(JOBS)
        return [dict(zip(header, row)) for row in rows if self._get(header, row, "status") == status]

    def answered_job_ids(self) -> set[str]:
        header, rows = self._rows(ANSWERS)
        return {self._get(header, r, "job_id") for r in rows}

    def read_state(self) -> dict[str, Any]:
        header, rows = self._rows(STATE)
        out = {}
        for row in rows:
            k = self._get(header, row, "key")
            if k:
                try:
                    out[k] = json.loads(self._get(header, row, "value"))
                except json.JSONDecodeError:
                    pass
        return out

    # -- writes -------------------------------------------------------------------------------
    def upsert_jobs(self, rows: list[dict]) -> dict[str, str]:
        """Returns job_id -> 'inserted' | 'updated' | 'frozen'."""
        header, existing = self._rows(JOBS)
        index = {self._get(header, r, "job_id"): (n, r) for n, r in enumerate(existing, start=2)}
        owned = set(COLUMNS[JOBS]) - MANUAL[JOBS]
        updates: list[tuple[int, int, list[Any]]] = []
        appends: list[list[Any]] = []
        append_ids: list[str] = []
        result: dict[str, str] = {}
        for data in rows:
            data = {**data, "last_updated": now_iso()}
            jid = data["job_id"]
            if jid in index:
                n, current = index[jid]
                if is_frozen(self._get(header, current, "status"), self._get(header, current, "applied")):
                    result[jid] = "frozen"
                    continue
                data.pop("date_found", None)  # keep the first-seen date
                for start, length in _owned_runs(header, owned):
                    cols = header[start: start + length]
                    values = [cell(data[c]) if c in data else (current[start + i] if start + i < len(current) else "")
                              for i, c in enumerate(cols)]
                    updates.append((n, start + 1, values))
                result[jid] = "updated"
            else:
                full = {"status": "New", "notes": "", **data}
                appends.append([False if c == "applied" else cell(full.get(c, "")) for c in header])  # an unticked box
                append_ids.append(jid)
                result[jid] = "inserted"
        if updates:
            self.store.update(JOBS, updates)
        if appends:
            new_rows = self.store.append(JOBS, appends)
            for jid, n in zip(append_ids, new_rows):
                self.row_of[jid] = n
            if new_rows and hasattr(self.store, "add_checkboxes"):  # Google Sheet: the applied box on each new row
                self.store.add_checkboxes(JOBS, header.index("applied"), min(new_rows), max(new_rows))
        if hasattr(self.store, "size_mark_boxes"):  # Google Sheet: a "mark applied" box for every row the list can show
            self.store.size_mark_boxes(len(index) + len(appends))
        return result

    def drop_jobs(self, job_ids: set[str]) -> set[str]:
        """Delete the Jobs rows, and their answers, of jobs a later run skipped (they're in Skipped now).
        Returns the ids kept because Teja worked on the row."""
        header, rows = self._rows(JOBS)
        drop, gone, kept = [], set(), set()
        for n, row in enumerate(rows, start=2):
            jid = self._get(header, row, "job_id")
            if jid in job_ids:
                if worked_on(dict(zip(header, row))):
                    kept.add(jid)
                else:
                    drop.append(n)
                    gone.add(jid)
        if drop:
            self.store.delete_rows(JOBS, drop)
            a_header, a_rows = self._rows(ANSWERS)
            orphans = [n for n, r in enumerate(a_rows, start=2) if self._get(a_header, r, "job_id") in gone]
            if orphans:
                self.store.delete_rows(ANSWERS, orphans)
            header, rows = self._rows(JOBS)  # deletes shift the rows below
            self.row_of = {self._get(header, r, "job_id"): n for n, r in enumerate(rows, start=2)}
        return kept

    def _insert_only(self, tab: str, rows: list[dict], key: tuple[str, ...]) -> int:
        header, existing = self._rows(tab)
        have = {tuple(self._get(header, r, k) for k in key) for r in existing}
        new = []
        for data in rows:
            k = tuple(str(data.get(c, "")) for c in key)
            if k not in have:
                have.add(k)
                new.append([cell(data.get(c, "")) for c in header])
        if new:
            self.store.append(tab, new)
        return len(new)

    def add_answers(self, rows: list[dict]) -> int:
        return self._insert_only(ANSWERS, rows, ("job_id", "q_index"))

    def add_skipped(self, rows: list[dict]) -> int:
        return self._insert_only(SKIPPED, rows, ("job_id",))

    def add_run(self, row: dict) -> None:
        header = self._header(RUNS)
        self.store.append(RUNS, [[cell(row.get(c, "")) for c in header]])

    def write_state(self, items: dict[str, Any]) -> None:
        header, existing = self._rows(STATE)
        index = {self._get(header, r, "key"): n for n, r in enumerate(existing, start=2)}
        updates, appends = [], []
        for k, v in sorted(items.items()):
            values = [k, json.dumps(v, default=str)[:45000], now_iso()]
            if k in index:
                updates.append((index[k], 1, values))
            else:
                appends.append(values)
        if updates:
            self.store.update(STATE, updates)
        if appends:
            self.store.append(STATE, appends)

    def row_link(self, job_id: str) -> str | None:
        n = self.row_of.get(job_id)
        if not n or not self.link_base:
            return None
        return f"{self.link_base}&range=A{n}"
