import httpx

from jobpipe.sinks.sheets import GoogleSheetsStore, col_letter
from jobpipe.sinks.table import JOBS, SKIPPED, MemoryStore, TabbedSink, cell


def row(jid, **kw):
    base = {"job_id": jid, "company": "Acme", "title": "SWE", "fit_score": 70, "decision": "base"}
    base.update(kw)
    return base


def test_upserts_are_idempotent_and_keep_manual_columns():
    sink = TabbedSink(MemoryStore())
    sink.setup()
    assert sink.upsert_jobs([row("a"), row("b")]) == {"a": "inserted", "b": "inserted"}
    header = sink.store.read(JOBS)[0]
    rows = sink.store.read(JOBS)
    rows[1][header.index("status")] = "Reviewing"
    rows[1][header.index("notes")] = "call recruiter"
    sink.store.tabs[JOBS] = rows
    sink.upsert_jobs([row("a", fit_score=85)])
    sink.upsert_jobs([row("a", fit_score=85)])
    after = sink.store.read(JOBS)
    assert len(after) == 3  # header + 2, no duplicates
    a = dict(zip(header, after[1]))
    assert a["status"] == "Reviewing" and a["notes"] == "call recruiter" and a["fit_score"] == 85


def test_applied_jobs_are_frozen():
    sink = TabbedSink(MemoryStore())
    sink.setup()
    sink.upsert_jobs([row("a")])
    header = sink.store.read(JOBS)[0]
    sink.store.tabs[JOBS][1][header.index("status")] = "Applied"
    assert sink.upsert_jobs([row("a", fit_score=99)]) == {"a": "frozen"}
    assert dict(zip(header, sink.store.read(JOBS)[1]))["fit_score"] == 70


def test_applied_checkbox_freezes_a_row():
    sink = TabbedSink(MemoryStore())
    sink.setup()
    sink.upsert_jobs([row("a"), row("b")])
    header = sink.store.read(JOBS)[0]
    assert [r[header.index("applied")] for r in sink.store.read(JOBS)[1:]] == [False, False]  # unticked boxes
    sink.store.tabs[JOBS][1][header.index("applied")] = True  # Teja ticks the box
    assert sink.upsert_jobs([row("a", fit_score=99), row("b", fit_score=99)]) == {"a": "frozen", "b": "updated"}
    rows = [dict(zip(header, r)) for r in sink.store.read(JOBS)[1:]]
    assert rows[0]["fit_score"] == 70 and rows[0]["applied"] is True and rows[1]["applied"] is False
    seen = sink.load_seen()
    assert seen["a"]["frozen"] and not seen["b"]["frozen"]


def test_added_column_moves_next_to_its_neighbour():
    from jobpipe.sinks import sheets
    from jobpipe.sinks.table import COLUMNS
    live = [c for c in COLUMNS[JOBS] if c != "applied"]  # the old Sheet, before the column existed
    class Fake:
        reqs: list = []
        def read(self, tab):
            return [live]
        def update(self, tab, updates):
            live[:] = updates[0][2]  # the header row gains the column at the end
        def batch(self, reqs):
            self.reqs = self.reqs + reqs
    f = Fake()
    assert sheets._place_columns(f, 7) == COLUMNS[JOBS]
    move = f.reqs[0]["moveDimension"]
    assert move["source"]["startIndex"] == len(live) - 1 and move["destinationIndex"] == COLUMNS[JOBS].index("applied")
    f2 = Fake()
    f2.read = lambda tab: [COLUMNS[JOBS]]
    assert sheets._place_columns(f2, 7) == COLUMNS[JOBS] and f2.reqs == []  # already in place: no move


def test_header_by_name_survives_reordered_columns():
    store = MemoryStore()
    store.tabs[JOBS] = [["notes", "job_id", "status", "company"], ["mine", "a", "New", "Old Co"]]
    sink = TabbedSink(store)
    sink.upsert_jobs([row("a", company="New Co")])
    header = store.read(JOBS)[0]
    a = dict(zip(header, store.read(JOBS)[1]))
    assert a["notes"] == "mine" and a["company"] == "New Co" and "fit_score" in header


def test_seen_and_state_roundtrip():
    sink = TabbedSink(MemoryStore())
    sink.setup()
    sink.upsert_jobs([row("a", flags="screen_deferred")])
    sink.add_skipped([{"job_id": "s1"}, {"job_id": "s1"}])
    sink.write_state({"health:x": {"streak": 2}})
    seen = sink.load_seen()
    assert seen["a"]["flags"] == "screen_deferred" and seen["s1"]["tab"] == SKIPPED
    assert len(sink.store.read(SKIPPED)) == 2
    assert sink.read_state() == {"health:x": {"streak": 2}}


def test_cells_are_formula_safe():
    assert cell("=HYPERLINK(evil)") == "'=HYPERLINK(evil)"
    assert cell(5) == 5 and cell(True) == "yes" and cell(["a", "b"]) == "a; b"


def test_google_store_writes_raw_values():
    calls = []
    def handler(req):
        calls.append((req.method, req.url.path, req.content))
        if req.url.path.endswith(":append"):
            return httpx.Response(200, json={"updates": {"updatedRange": "'All Jobs'!A7:W7"}})
        return httpx.Response(200, json={"values": [["job_id"]]})
    class Creds:
        def request(self, method, url, **kw):
            client = httpx.Client(transport=httpx.MockTransport(handler))
            return client.request(method, url, **kw)
    store = GoogleSheetsStore(Creds(), "sheet123")
    assert store.append(JOBS, [["a"]]) == [7]
    store.update(JOBS, [(2, 3, ["x", "y"])])
    assert b'"valueInputOption": "RAW"' in calls[-1][2] or b'"valueInputOption":"RAW"' in calls[-1][2]
    assert col_letter(1) == "A" and col_letter(27) == "AA"


def test_new_rows_get_their_applied_checkbox():
    class CheckboxStore(MemoryStore):
        boxes: list = []
        def add_checkboxes(self, tab, col, first, last):
            self.boxes = self.boxes + [(tab, col, first, last)]
    sink = TabbedSink(CheckboxStore())
    sink.setup()
    sink.upsert_jobs([row("a"), row("b")])
    header = sink.store.read(JOBS)[0]
    assert sink.store.boxes == [(JOBS, header.index("applied"), 2, 3)]  # only the rows that hold jobs
    sink.upsert_jobs([row("a", fit_score=80)])
    assert len(sink.store.boxes) == 1  # updates add none


def test_sheet_row_deletes_go_bottom_up():
    store, sent = GoogleSheetsStore(None, "sheet"), []
    store.sheet_ids = lambda refresh=False: {JOBS: 7}
    store.batch = lambda reqs: sent.extend(reqs)
    store.delete_rows(JOBS, [3, 4, 9])  # 1-based rows; the API takes 0-based [start, end)
    assert [(r["deleteDimension"]["range"]["startIndex"], r["deleteDimension"]["range"]["endIndex"]) for r in sent] == [(8, 9), (2, 4)]


def test_old_tab_names_are_renamed_in_place(tmp_path):
    from jobpipe.pipeline.run import ReadOnlyStore
    from jobpipe.sinks.table import ANSWERS, RUNS, TOP, CsvStore
    old = MemoryStore()  # a Sheet made before the clearer names
    old.tabs = {"Jobs": [["job_id", "title"], ["j1", "SWE"]], "Skipped": [["job_id"], ["s1"]], "Top": [["x"]],
                "Answers": [["job_id"]], "Runs": [["run_id"], ["r1"]]}
    sink = TabbedSink(old)
    sink.setup()
    assert {"Jobs", "Skipped", "Top", "Answers", "Runs"}.isdisjoint(old.tabs)
    assert old.tabs[JOBS][1][:2] == ["j1", "SWE"] and old.tabs[SKIPPED][1] == ["s1"] and old.tabs[RUNS][1] == ["r1"]
    assert TOP in old.tabs and ANSWERS in old.tabs

    real = MemoryStore()
    real.tabs = {"Jobs": [["job_id"], ["j1"]]}
    dry = ReadOnlyStore(real)
    TabbedSink(dry).setup()
    assert dry.tabs[JOBS][1] == ["j1"] and "Jobs" in real.tabs  # the dry run reads the old tab; the real Sheet is untouched

    (tmp_path / "Jobs.csv").write_text("job_id\nj1\n")
    csv = CsvStore(tmp_path)
    TabbedSink(csv).setup()
    assert not (tmp_path / "Jobs.csv").exists() and "j1" in (tmp_path / f"{JOBS}.csv").read_text()


def test_sheet_tab_rename_runs_once():
    store, sent = GoogleSheetsStore(None, "sheet"), []
    ids = {"Jobs": 3}
    def sheet_ids(refresh=False):
        if refresh and sent:
            ids.pop("Jobs", None)
            ids[JOBS] = 3
        return ids
    store.sheet_ids = sheet_ids
    store.batch = lambda reqs: sent.extend(reqs)
    store.rename_tab("Jobs", JOBS)
    store.rename_tab("Jobs", JOBS)  # already renamed: nothing sent
    assert sent == [{"updateSheetProperties": {"properties": {"sheetId": 3, "title": JOBS}, "fields": "title"}}]


def test_apply_list_has_mark_boxes_and_its_view_starts_in_column_b(monkeypatch):
    import jobpipe.sinks.sheets as sheets
    from jobpipe.sinks.table import COLUMNS, TOP
    calls, batches = [], []
    class Creds:
        def request(self, method, url, **kw):
            calls.append((url, kw.get("json")))
            return type("Response", (), {"json": lambda self: {}})()
    store = sheets.GoogleSheetsStore(Creds(), "sheet")
    store.sheet_ids = lambda refresh=False: {JOBS: 1, TOP: 2}
    store.read = lambda tab: [COLUMNS[JOBS]] + [["j1"] + [""] * (len(COLUMNS[JOBS]) - 1)] * 3
    store.batch = lambda reqs: batches.append(reqs)
    monkeypatch.setattr(sheets, "_place_columns", lambda store, sid: list(COLUMNS[JOBS]))
    sheets.format_layout(store)
    data = {d["range"]: d["values"] for url, body in calls if url.endswith("values:batchUpdate") for d in body["data"]}
    assert data[f"'{TOP}'!A1:B1"][0][0] == "mark applied"
    view = data[f"'{TOP}'!B2"][0][0]
    assert view.startswith("=IFERROR(LET(f, FILTER('All Jobs'!")  # the view, from column B
    fit = COLUMNS[JOBS].index("fit_score") + 1  # scored jobs first, highest fit first; no fit score last
    assert f"SORT(f, ARRAYFORMULA(ISNUMBER(INDEX(f, 0, {fit}))), FALSE, INDEX(f, 0, {fit}), FALSE)" in view
    assert any(url.endswith(":clear") for url, _ in calls)  # the old view in column A is cleared first
    boxes = batches[-1][1]["setDataValidation"]
    assert boxes["range"] == {"sheetId": 2, "startRowIndex": 1, "endRowIndex": 4, "startColumnIndex": 0, "endColumnIndex": 1}


def test_every_write_resizes_the_mark_applied_column():
    from jobpipe.sinks.table import TOP
    sized = []
    class Store(MemoryStore):
        def size_mark_boxes(self, rows):
            sized.append(rows)
    old = Store()
    old.tabs = {"Shortlist": [["x"]]}  # the list's name before "Apply these first"
    sink = TabbedSink(old)
    sink.setup()
    assert TOP in old.tabs and "Shortlist" not in old.tabs
    sink.upsert_jobs([{"job_id": "a", "title": "SWE"}, {"job_id": "b", "title": "MLE"}])
    sink.upsert_jobs([{"job_id": "c", "title": "AI"}])
    assert sized == [2, 3]


def test_the_sync_script_names_the_real_tabs_and_columns():
    from jobpipe.sinks.table import COLUMNS, TOP
    from tests.conftest import ROOT
    script = (ROOT / "jobpipe" / "sinks" / "apply_list.gs").read_text()
    assert f"LIST = '{TOP}'" in script and f"JOBS = '{JOBS}'" in script
    assert {"job_id", "applied"} <= set(COLUMNS[JOBS]) and "'job_id'" in script and "'applied'" in script


def test_google_setup_removes_the_retired_dream_columns():
    import jobpipe.sinks.sheets as sheets
    from jobpipe.sinks.table import COLUMNS, RUNS
    old = {JOBS: COLUMNS[JOBS][:10] + ["dream"] + COLUMNS[JOBS][10:], SKIPPED: COLUMNS[SKIPPED][:6] + ["dream"] + COLUMNS[SKIPPED][6:],
           RUNS: COLUMNS[RUNS][:-1] + ["dream_min_fit"] + COLUMNS[RUNS][-1:]}
    batches = []
    store = sheets.GoogleSheetsStore(None, "sheet")
    store.sheet_ids = lambda refresh=False: {JOBS: 1, SKIPPED: 4, RUNS: 5}
    store.read = lambda tab: [old[tab]]
    store.batch = lambda reqs: batches.append(reqs)
    sheets._drop_retired_columns(store)
    dropped = [(r["deleteDimension"]["range"]["sheetId"], r["deleteDimension"]["range"]["startIndex"]) for reqs in batches for r in reqs]
    assert dropped == [(1, 10), (4, 6), (5, len(COLUMNS[RUNS]) - 1)]
    batches.clear()
    store.read = lambda tab: [COLUMNS[tab]]  # already gone: nothing to do
    sheets._drop_retired_columns(store)
    assert batches == []
