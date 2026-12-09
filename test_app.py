# -*- coding: utf-8 -*-
"""Smoke tests for the multi-project planner (app.py).

Run from this folder:
    python -m pytest test_app.py -q
"""

from streamlit.testing.v1 import AppTest


def run_app():
    return AppTest.from_file("app.py", default_timeout=40).run()


def metric(at, label):
    return [m.value for m in at.metric if m.label == label]


def test_app_renders_without_exception():
    at = run_app()
    assert not at.exception


def test_project_a_numbers():
    at = run_app()
    assert metric(at, "Animals needed")[0] == "24"
    assert metric(at, "Pups planned")[0] == "76.5"        # 17 litters × 4.5
    assert metric(at, "Litters (sum of cohorts)")[0] == "17"  # 8 + 3 + 3 + 3
    assert metric(at, "Peak dams")[0] == "8"              # September cohort


def test_project_b_is_ordered_not_bred():
    at = run_app()
    assert metric(at, "Animals to order")[0] == "36"
    # 6-week vendor lead + 2-week habituation before the first surgery month
    assert metric(at, "First order by")[0] == "06 May 2027"
    assert metric(at, "First arrive by")[0] == "17 Jun 2027"
    assert metric(at, "Peak dams")[1] == "—"
    cols = list(at.dataframe[3].value.columns)
    assert "Arrive by" in cols and "Order by" in cols


def test_september_capacity_is_flagged():
    at = run_app()
    messages = " ".join(e.value for e in at.error)
    assert "Sep 2027" in messages
    assert "18 surgeries" in messages


def test_licence_usage():
    at = run_app()
    lic = next(df.value for df in at.dataframe
               if {"Used", "Limit"} <= set(df.value.columns))
    assert lic.iloc[0]["Used"] == 24 and lic.iloc[0]["Limit"] == 60
    assert lic.iloc[1]["Used"] == 36 and lic.iloc[1]["Limit"] == 80


def test_add_project():
    at = run_app()
    [b for b in at.button if b.label == "Add project"][0].click().run()
    assert not at.exception
    labels = [t.label for t in at.tabs]
    assert labels[:3] == ["Project A", "Project B", "Project C"]
    assert labels[-2:] == ["Summary", "Maintenance"]
    assert any("Add at least one cohort" in i.value for i in at.info)


def test_empty_project_has_datetime_column():
    """Regression: a new project's empty table must be datetime, not string."""
    at = run_app()
    [b for b in at.button if b.label == "Add project"][0].click().run()
    assert not at.exception
    dtype = str(at.session_state["demand"]["C"]["Surgery month"].dtype)
    assert dtype.startswith("datetime64"), dtype


def test_legacy_string_demand_is_coerced():
    """Regression: a session saved with string dates must not crash the editor."""
    import pandas as pd

    at = run_app()
    at.session_state["demand"]["A"] = pd.DataFrame(
        {"Cohort": ["September 2027"],
         "Surgery month": ["2027-09-01"],
         "Animals needed": ["12"]}
    )
    at.run()
    assert not at.exception
    dtype = str(at.session_state["demand"]["A"]["Surgery month"].dtype)
    assert dtype.startswith("datetime64"), dtype
    assert metric(at, "Animals needed")[0] == "12"


def test_setup_window_is_shifted_by_gestation_and_lag():
    at = run_app()
    plan = at.dataframe[1].value
    sep = plan[plan["Cohort"] == "September 2027"].iloc[0]
    # DOB 23 Jun – 05 Aug, gestation 21 d, mating lag 3 d
    assert sep["Setup window"] == "02 Jun – 12 Jul 2027"
    assert sep["Set up by"] == "12 Jul 2027"
    assert metric(at, "First set-up by")[0] == "12 Jul 2027"


def test_demand_import_detects_columns_and_dates():
    import demand_import as di
    from datetime import date

    tsv = "Group\tMonth\tN\nAlpha cohort\tSeptember 2027\t12\nBeta cohort\t01.10.2027\t4\n"
    df = di.read_table(tsv, "paste.tsv")
    mapping = di.detect_columns(df)
    assert mapping == {"cohort": "Group", "month": "Month", "animals": "N"}
    demand, errors = di.parse_demand(df, mapping)
    assert errors == []
    assert len(demand) == 2
    assert demand.iloc[0]["Surgery month"] == date(2027, 9, 1)
    assert demand.iloc[1]["Surgery month"] == date(2027, 10, 1)


def test_demand_import_reads_excel_and_headerless():
    import io
    from datetime import date

    import pandas as pd

    import demand_import as di

    buf = io.BytesIO()
    pd.DataFrame({"Cohort": ["Sep"], "Surgery month": ["2027-09-01"],
                  "Animals needed": [12]}).to_excel(buf, index=False)
    buf.seek(0)
    frame = di.read_table(buf, "demand.xlsx")
    demand, errors = di.parse_demand(frame, di.detect_columns(frame))
    assert errors == [] and demand.iloc[0]["Surgery month"] == date(2027, 9, 1)

    headerless = di.read_table("A-SEP27\t2027-09-01\t12\n", "paste.tsv", has_header=False)
    mapping = di.detect_columns(headerless)
    assert list(mapping.values()) == ["0", "1", "2"]


def test_demand_import_reports_bad_rows():
    import demand_import as di

    df = di.read_table("Cohort,Date,Animals\nX,not a month,3\n", "bad.csv")
    demand, errors = di.parse_demand(df, di.detect_columns(df))
    assert demand.empty
    assert errors and "cannot read the surgery month" in errors[0]


def test_maintenance_line_numbers():
    from app import maintenance_line

    cre = maintenance_line(dict(pairs=2, replace_months=8, litter=4.5, survival=90,
                                genotype=50, scheme="Cre/+ x WT", wt=True))
    assert cre["target"] == 4
    assert 17.5 < cre["pups"] < 18.0
    assert 3.9 < cre["litters"] < 4.0
    assert cre["cages"] == 7

    ai = maintenance_line(dict(pairs=2, replace_months=8, litter=4.5, survival=90,
                               genotype=100, scheme="hom x hom", wt=False))
    assert 8.8 < ai["pups"] < 9.0
    assert ai["cages"] == 5


def test_maintenance_calendar_stops_at_horizon():
    from app import maintenance_events

    cfg = dict(pairs=2, replace_months=8, litter=4.5, survival=90, genotype=50, scheme="x", wt=True)
    events = maintenance_events(cfg, months=24)
    assert 0 in events and max(events) <= 24
    assert "set up 2 pairs" in events[0]
    assert any("retire" in e for e in events[8])
