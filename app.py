# -*- coding: utf-8 -*-
"""Mouse Breeding Planner v2 — multi-project.
is a single-project demand calculator: one genotype rate, one
retention rate, one age window and one demand table for everything. That
cannot represent the assignment's two projects (an in-house transgenic cross
and a Ordering-ordered wild-type line), and it never places litters inside the
birth window.

makes projects first-class:
  * any number of projects, each with its own source, genetics, age window,
    licence and demand table;
  * in-house: animals -> pups -> litters -> dams *inside each cohort window*;
  * Ordering: order-by date, arrival loss, no breeding;
  * summary: shared surgery load vs weekly capacity, licence usage, colony size.

Run:  streamlit run app.py
"""

import base64
from calendar import monthrange
from datetime import date, timedelta
from math import ceil
from pathlib import Path

import pandas as pd
import streamlit as st

import demand_import as di

st.set_page_config(page_title="Mouse Breeding Planner", page_icon="🐭", layout="wide")


# ------------------------------------------------------------------ defaults
def new_project(pid: str, name: str = None) -> dict:
    return {
        "name": name or f"Project {pid}",
        "source": "Ordering",
        "genotype": 100,
        "retention": 100,
        "litter": 4.5,
        "pregnacy": 21,
        "lag": 3,
        "lpdw": 1,
        "age_min": 8,
        "age_max": 10,
        "licence": 60,
        "lead_weeks": 6,
        "habituation_weeks": 2,
        "arrival_loss": 0,
        "buffer": 0,
    }


DEFAULT_PROJECTS = {
    "A": {
        **new_project("A", "Project A"),
        "source": "In-house cross",
        "genotype": 50,
        "retention": 80,
        "age_min": 8,
        "age_max": 10,
        "licence": 60,
        "buffer": 20,
    },
    "B": {
        **new_project("B", "Project B"),
        "source": "Ordering",
        "age_min": 8,
        "age_max": 12,
        "licence": 80,
    },
}

EMPTY_DEMAND = pd.DataFrame(
    {
        "Cohort": pd.Series(dtype="object"),
        "Surgery month": pd.Series(dtype="datetime64[ns]"),
        "Animals needed": pd.Series(dtype="float64"),
    }
)


def demand_for_editor(df: pd.DataFrame) -> pd.DataFrame:
    """Coerce the stored table to the dtypes the column_config expects.

    A new project starts empty; a session created before this fix can still
    hold strings. Both must reach st.data_editor as datetime / numeric,
    otherwise Streamlit raises "configured column type date is not compatible".
    """
    out = df.copy()
    if "Surgery month" not in out.columns:
        out["Surgery month"] = pd.Series(dtype="datetime64[ns]")
    if "Animals needed" not in out.columns:
        out["Animals needed"] = pd.Series(dtype="float64")
    if "Cohort" not in out.columns:
        out["Cohort"] = pd.Series(dtype="object")

    out["Surgery month"] = pd.to_datetime(out["Surgery month"], errors="coerce")
    out["Animals needed"] = pd.to_numeric(out["Animals needed"], errors="coerce")
    out["Cohort"] = out["Cohort"].astype("object")
    return out[["Cohort", "Surgery month", "Animals needed"]]

DEFAULT_DEMAND = {
    "A": pd.DataFrame(
        {
            "Cohort": ["September 2027", "October 2027", "November 2027", "December 2027"],
            "Surgery month": [date(2027, 9, 1), date(2027, 10, 1), date(2027, 11, 1), date(2027, 12, 1)],
            "Animals needed": [12, 4, 4, 4],
        }
    ),
    "B": pd.DataFrame(
        {
            "Cohort": ["July 2027", "August 2027", "September 2027",
                       "October 2027", "November 2027", "December 2027"],
            "Surgery month": [date(2027, 7, 1), date(2027, 8, 1), date(2027, 9, 1),
                              date(2027, 10, 1), date(2027, 11, 1), date(2027, 12, 1)],
            "Animals needed": [6, 6, 6, 6, 6, 6],
        }
    ),
}

if "projects" not in st.session_state:
    st.session_state.projects = {k: dict(v) for k, v in DEFAULT_PROJECTS.items()}
if "demand" not in st.session_state:
    st.session_state.demand = {k: v.copy() for k, v in DEFAULT_DEMAND.items()}
if "capacity_per_week" not in st.session_state:
    st.session_state.capacity_per_week = 4


# ------------------------------------------------------------------ maths
def month_bounds(d: date):
    return d, date(d.year, d.month, monthrange(d.year, d.month)[1])


def birth_window(surgery: date, age_min: int, age_max: int):
    start, end = month_bounds(surgery)
    return start - timedelta(days=age_max * 7), end - timedelta(days=age_min * 7)


def pups_needed(animals: int, genotype: float, retention: float) -> int:
    if animals <= 0:
        return 0
    p = genotype * retention
    if p <= 0:
        raise ValueError("genotype × retention must be > 0")
    return ceil(animals / p)


def litters_needed(pups: int, litter: float) -> int:
    return ceil(pups / litter) if pups > 0 else 0


def dams_needed(litters: int, litters_per_dam: int) -> int:
    return ceil(litters / litters_per_dam) if litters > 0 else 0


def fmt_window(a: date, b: date) -> str:
    if a.year == b.year:
        return f"{a:%d %b} – {b:%d %b %Y}"
    return f"{a:%d %b %Y} – {b:%d %b %Y}"


def weeks_in_month(d: date) -> float:
    return monthrange(d.year, d.month)[1] / 7.0


def clean_demand(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["Surgery month"] = pd.to_datetime(df["Surgery month"], errors="raise").dt.date
    df["Animals needed"] = pd.to_numeric(df["Animals needed"], errors="raise").fillna(0).astype(int)
    df = df.dropna(subset=["Cohort"])
    df = df[df["Cohort"].astype(str).str.strip() != ""]
    df = df[df["Animals needed"] >= 0]
    return df.reset_index(drop=True)


def plan_project(cfg: dict, demand: pd.DataFrame) -> pd.DataFrame:
    rows = []
    in_house = cfg["source"] == "In-house cross"
    p = cfg["genotype"] / 100.0
    r = cfg["retention"] / 100.0
    arrival = 1 - cfg["arrival_loss"] / 100.0

    for _, row in demand.iterrows():
        n = int(row["Animals needed"])
        surgery = row["Surgery month"]
        dob_start, dob_end = birth_window(surgery, cfg["age_min"], cfg["age_max"])

        setup_start = dob_start - timedelta(days=cfg["pregnacy"])
        setup_end = dob_end - timedelta(days=cfg["pregnacy"] + cfg["lag"])
        narrow = setup_end < setup_start
        if narrow:
            setup_end = setup_start

        out = {
            "Cohort": row["Cohort"],
            "Surgery month": surgery,
            "Animals needed": n,
            "DOB window": fmt_window(dob_start, dob_end),
            "Setup window": fmt_window(setup_start, setup_end),
            "Set up by": f"{setup_end:%d %b %Y}",
            "Setup start": setup_start.isoformat(),
            "Setup end": setup_end.isoformat(),
            "Setup narrow": narrow,
        }

        if in_house:
            planning = n * (1 + cfg["buffer"] / 100)
            pups = pups_needed(planning, p, r)
            litters = litters_needed(pups, cfg["litter"])
            dams = dams_needed(litters, cfg["lpdw"])
            expected = litters * cfg["litter"] * p * r
            out.update({
                "Planning target": round(planning, 1),
                "Litters": litters,
                "Pups planned": round(litters * cfg["litter"], 1),
                "Dams": dams,
                "Expected usable": round(expected, 1),
                "Expected / sex": round(expected / 2, 1),
                "Sex OK": "yes" if expected / 2 >= n / 2 else "RISK",
            })
        else:
            arrive_by = surgery - timedelta(weeks=cfg["habituation_weeks"])
            order_by = arrive_by - timedelta(weeks=cfg["lead_weeks"])
            out.update({
                "Arrive by": f"{arrive_by:%d %b %Y}",
                "Order by": f"{order_by:%d %b %Y}",
                "Arrive date": arrive_by.isoformat(),
                "Order date": order_by.isoformat(),
                "Animals to order": n,
                "Litters": 0,
                "Dams": 0,
                "Expected usable": round(n * arrival, 1),
                "Expected / sex": round(n * arrival / 2, 1),
                "Sex OK": "yes" if n * arrival / 2 >= n / 2 else "RISK",
                "Setup window": "—",
                "Set up by": "—",
                "Setup start": None,
                "Setup end": None,
                "Setup narrow": False,
            })
        rows.append(out)

    return pd.DataFrame(rows)


IN_HOUSE_COLS = ["Cohort", "Surgery month", "Animals needed", "Planning target", "DOB window",
                 "Setup window", "Set up by", "Litters", "Pups planned", "Dams",
                 "Expected usable", "Expected / sex", "Sex OK"]
Ordering_COLS = ["Cohort", "Surgery month", "Animals needed", "DOB window", "Arrive by",
                 "Order by", "Animals to order", "Expected usable", "Expected / sex"]


def next_pid() -> str:
    for letter in "CDEFGHIJ":
        if letter not in st.session_state.projects:
            return letter
    return ""


# ------------------------------------------------------------------ sidebar
with st.sidebar:
    st.header("Shared resources")
    st.session_state.capacity_per_week = st.number_input(
        "Surgery capacity per week", min_value=1, max_value=20,
        value=st.session_state.capacity_per_week, step=1, key="cap"
    )
    st.caption("Shared by every project; checked in the Summary tab.")
    st.divider()

    if st.button("Add project", width="stretch"):
        pid = next_pid()
        if pid:
            st.session_state.projects[pid] = new_project(pid)
            st.session_state.demand[pid] = EMPTY_DEMAND.copy()
            st.rerun()

    if st.button("Reset to assignment defaults", width="stretch"):
        st.session_state.projects = {k: dict(v) for k, v in DEFAULT_PROJECTS.items()}
        st.session_state.demand = {k: v.copy() for k, v in DEFAULT_DEMAND.items()}
        for key in list(st.session_state.keys()):
            if key not in ("projects", "demand", "capacity_per_week", "cap"):
                del st.session_state[key]
        st.rerun()

    st.caption(f"{len(st.session_state.projects)} project(s)")

HEADER_IMAGE = Path(__file__).parent / "assets" / "header.jpg"

HERO_CSS = """
<style>
.lab-hero {
    position: relative;
    border-radius: 14px;
    overflow: hidden;
    padding: 34px 36px 30px 36px;
    margin: 0 0 14px 0;
    background-size: cover;
    background-position: center 45%;
    box-shadow: 0 6px 22px rgba(20, 45, 50, 0.18);
}
.lab-hero:before {
    content: "";
    position: absolute;
    inset: 0;
    background: linear-gradient(90deg,
        rgba(18, 42, 47, 0.92) 0%,
        rgba(18, 42, 47, 0.72) 42%,
        rgba(18, 42, 47, 0.18) 100%);
}
.lab-hero > div { position: relative; z-index: 1; }
.lab-hero-title {
    font-family: Arial, Helvetica, sans-serif;
    font-size: 34px;
    font-weight: 700;
    color: #ffffff;
    letter-spacing: 0.2px;
    margin: 0 0 6px 0;
}
.lab-hero-sub {
    font-family: Arial, Helvetica, sans-serif;
    font-size: 15px;
    color: rgba(255, 255, 255, 0.88);
    margin: 0;
}
.lab-hero-tag {
    display: inline-block;
    font-family: Arial, Helvetica, sans-serif;
    font-size: 11px;
    letter-spacing: 1.4px;
    text-transform: uppercase;
    color: #e9dcb6;
    margin-bottom: 10px;
}
</style>
"""


def header_banner():
    if HEADER_IMAGE.exists():
        encoded = base64.b64encode(HEADER_IMAGE.read_bytes()).decode("ascii")
        background = f'linear-gradient(90deg, rgba(18,42,47,0.55), rgba(18,42,47,0.15)), url("data:image/jpeg;base64,{encoded}")'
    else:
        background = "linear-gradient(135deg, #2E5961, #66ABB7)"
    st.markdown(HERO_CSS, unsafe_allow_html=True)
    st.markdown(
        f"""
        <div class="lab-hero" style="background-image: {background};">
          <div>
            <span class="lab-hero-tag">HNO Animal facility · Tübingen</span>
            <div class="lab-hero-title">Mouse Breeding Planner</div>
            <div class="lab-hero-sub">
              Projects → cohorts → birth and set-up windows → litters and dams (in-house)
              or arrival and order dates (ordering) → shared surgery load and licence check.
            </div>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


header_banner()

plans = {}
project_ids = list(st.session_state.projects.keys())
tabs = st.tabs([st.session_state.projects[k]["name"] for k in project_ids] + ["Summary", "Maintenance"])

# ------------------------------------------------------------------ project tabs
for tab, pid in zip(tabs[:-2], project_ids):
    cfg = st.session_state.projects[pid]
    with tab:
        head1, head2 = st.columns([2, 3])
        cfg["name"] = head1.text_input("Project name", cfg["name"], key=f"{pid}_name")
        cfg["source"] = head2.radio(
            "Animal source", ["In-house cross", "Ordering"],
            index=["In-house cross", "Ordering"].index(cfg["source"]),
            horizontal=True, key=f"{pid}_source",
        )

        with st.expander("Parameters", expanded=True):
            if cfg["source"] == "In-house cross":
                a, b, c, d, e, f = st.columns(6)
                cfg["genotype"] = a.slider("Target genotype (%)", 1, 100, cfg["genotype"], key=f"{pid}_geno")
                cfg["retention"] = b.slider("Usable retention (%)", 10, 100, cfg["retention"], step=5, key=f"{pid}_ret")
                cfg["litter"] = c.number_input("Litter size", 1.0, 20.0, cfg["litter"], 0.5, key=f"{pid}_lit")
                cfg["pregnacy"] = d.number_input("Pregnacy (d)", 18, 24, cfg["pregnacy"], key=f"{pid}_gest")
                cfg["lpdw"] = e.number_input(
                    "Litters / dam in window", 1, 6, cfg["lpdw"], key=f"{pid}_lpdw",
                    help="A dam kindles once in a 6-week window: 21 d pregnacy + weaning at P21.",
                )
                cfg["buffer"] = f.number_input(
                    "Safety buffer (%)", 0, 100, cfg["buffer"], step=5, key=f"{pid}_buf",
                    help="Plan for more than the minimum; 20% turns 12 animals into a 14.4 planning target.",
                )
            else:
                a, b, c = st.columns(3)
                cfg["lead_weeks"] = a.number_input("Order lead time (weeks)", 1, 16, cfg["lead_weeks"], key=f"{pid}_lead")
                cfg["habituation_weeks"] = b.number_input(
                    "Habituation (weeks)", 0, 6, cfg["habituation_weeks"], key=f"{pid}_acclim",
                    help="Time in the home cage after arrival, before surgery. Two weeks is the "
                         "facility's habituation period.",
                )
                cfg["arrival_loss"] = c.slider("Arrival loss (%)", 0, 50, cfg["arrival_loss"], step=5, key=f"{pid}_arr")

            if cfg["source"] == "In-house cross":
                x, y, z, w = st.columns(4)
            else:
                x, y, z = st.columns(3)
            cfg["age_min"] = x.number_input("Min surgery age (weeks)", 1, 30, cfg["age_min"], key=f"{pid}_amin")
            cfg["age_max"] = y.number_input("Max surgery age (weeks)", 1, 30, cfg["age_max"], key=f"{pid}_amax")
            cfg["licence"] = z.number_input("Licence limit (12 months)", 0, 2000, cfg["licence"], key=f"{pid}_lic")
            if cfg["source"] == "In-house cross":
                cfg["lag"] = w.number_input(
                    "Mating lag (d)", 0, 10, cfg["lag"], key=f"{pid}_lag",
                    help="Days allowed between pairing and conception. The setup window is narrowed by "
                         "this amount so that births stay inside the DOB window.",
                )

            if cfg["age_max"] < cfg["age_min"]:
                st.error("Maximum age must be ≥ minimum age — this project is skipped.")
                continue

        st.subheader("Demand")
        with st.expander("Paste or upload a demand table"):
            st.caption(
                "The table below pastes into one cell at a time. Copy a block from Excel into the box, "
                "or upload a file: columns and values are detected, and nothing is applied until you confirm."
            )
            left, right = st.columns([3, 2])
            pasted = left.text_area(
                "Paste from Excel (tab-separated)",
                key=f"{pid}_paste", height=130,
                placeholder="Cohort\tSurgery month\tAnimals needed\n"
                            "September 2027\t2027-09-01\t12",
            )
            upload = right.file_uploader(
                "or upload CSV / TSV / Excel",
                type=["csv", "tsv", "txt", "xlsx", "xlsm"],
                key=f"{pid}_upload",
            )
            right.download_button(
                "Download a template",
                "Cohort,Surgery month,Animals needed\nSeptember 2027,2027-09-01,12\n",
                file_name="demand_template.csv", mime="text/csv",
                key=f"{pid}_template",
            )
            has_header = st.checkbox("First row contains column names", value=True,
                                     key=f"{pid}_has_header")

            raw, source_name = None, None
            if upload is not None:
                try:
                    raw = di.read_table(upload, upload.name, has_header)
                    source_name = upload.name
                except Exception as error:
                    st.error(f"Could not read {upload.name}: {error}")
            elif pasted.strip():
                try:
                    raw = di.read_table(pasted, "pasted.tsv", has_header)
                    source_name = "pasted block"
                except Exception as error:
                    st.error(f"Could not read the pasted block: {error}")

            if raw is not None and raw.empty:
                st.info("The table is empty.")

            if raw is not None and not raw.empty:
                detected = di.detect_columns(raw)
                columns = [str(c) for c in raw.columns]
                signature = abs(hash(tuple(columns))) % 10**8

                def default_index(field):
                    return columns.index(detected[field]) if detected.get(field) in columns else 0

                m1, m2, m3 = st.columns(3)
                mapping = {
                    "cohort": m1.selectbox("Cohort column", columns, index=default_index("cohort"),
                                           key=f"{pid}_map_cohort_{signature}"),
                    "month": m2.selectbox("Surgery month column", columns, index=default_index("month"),
                                          key=f"{pid}_map_month_{signature}"),
                    "animals": m3.selectbox("Animals column", columns, index=default_index("animals"),
                                            key=f"{pid}_map_animals_{signature}"),
                }
                imported, errors = di.parse_demand(raw, mapping)
                st.caption(f"{source_name}: {len(raw)} rows read, {len(imported)} usable.")
                if len(imported):
                    st.dataframe(imported, hide_index=True, width="stretch")
                if errors:
                    shown = "; ".join(errors[:4]) + (f" … (+{len(errors) - 4} more)" if len(errors) > 4 else "")
                    st.warning("Skipped rows — " + shown)

                c1, c2 = st.columns([2, 1])
                mode = c1.radio("When applying", ["Replace demand", "Append to demand"],
                                horizontal=True, key=f"{pid}_mode_{signature}")
                if c2.button("Apply to demand", type="primary",
                             key=f"{pid}_apply_{signature}", disabled=imported.empty):
                    merged = di.merge_demand(
                        st.session_state.demand[pid], imported,
                        "replace" if mode.startswith("Replace") else "append",
                    )
                    st.session_state.demand[pid] = merged
                    st.session_state.pop(f"{pid}_demand", None)
                    st.rerun()

        edited = st.data_editor(
            demand_for_editor(st.session_state.demand[pid]),
            key=f"{pid}_demand",
            num_rows="dynamic",
            hide_index=True,
            width="stretch",
            column_config={
                "Cohort": st.column_config.TextColumn("Cohort", required=True),
                "Surgery month": st.column_config.DateColumn("Surgery month", format="YYYY-MM-DD", required=True),
                "Animals needed": st.column_config.NumberColumn("Animals needed", min_value=0, step=1, required=True),
            },
        )
        st.session_state.demand[pid] = demand_for_editor(edited)

        try:
            demand = clean_demand(edited)
        except Exception as error:
            st.error(f"Please correct the demand table: {error}")
            continue

        if demand.empty:
            st.info("Add at least one cohort.")
            continue

        plan = plan_project(cfg, demand)
        plans[pid] = plan

        total = int(plan["Animals needed"].sum())
        if cfg["source"] == "In-house cross":
            first_start = min(pd.to_datetime(plan["Setup start"]).dt.date)
            first_deadline = min(pd.to_datetime(plan["Setup end"]).dt.date)
            m1, m2, m3, m4, m5, m6 = st.columns(6)
            m1.metric("Animals needed", total)
            m2.metric("Licence used", f"{total} / {cfg['licence']}")
            m3.metric("Pups planned", round(float(plan["Pups planned"].sum()), 1))
            m4.metric("Litters (sum of cohorts)", int(plan["Litters"].sum()))
            m5.metric("Peak dams", int(plan["Dams"].max()))
            m6.metric("First set-up by", f"{first_deadline:%d %b %Y}", help="Earliest pairing deadline")
        else:
            m1, m2, m3, m4, m5, m6 = st.columns(6)
            m1.metric("Animals needed", total)
            m2.metric("Licence used", f"{total} / {cfg['licence']}")
            m3.metric("Animals to order", int(plan["Animals to order"].sum()))
            m4.metric("First order by", min(pd.to_datetime(plan["Order date"]).dt.date).strftime("%d %b %Y"))
            m5.metric("First arrive by", min(pd.to_datetime(plan["Arrive date"]).dt.date).strftime("%d %b %Y"))
            m6.metric("Peak dams", "—")

        shown = plan[IN_HOUSE_COLS if cfg["source"] == "In-house cross" else Ordering_COLS].copy()
        shown["Surgery month"] = shown["Surgery month"].map(lambda d: f"{d:%b %Y}")
        st.dataframe(shown, hide_index=True, width="stretch")

        if cfg["source"] == "Ordering":
            arrival_age_min = max(cfg["age_min"] - cfg["habituation_weeks"], 0)
            arrival_age_max = max(cfg["age_max"] - cfg["habituation_weeks"], 0)
            st.caption(
                f"Order {cfg['lead_weeks']} weeks before arrival. Animals arrive "
                f"{cfg['habituation_weeks']} weeks before surgery and stay in the home cage for "
                f"habituation, so surgery lands at {cfg['age_min']}–{cfg['age_max']} weeks "
                f"(arrival age about {arrival_age_min}–{arrival_age_max} weeks). "
                "Confirm that the vendor can deliver at that age."
            )
            if arrival_age_min < 6:
                st.warning(
                    f"Arrival age would be {arrival_age_min} weeks, below the usual 6-week vendor "
                    "minimum. Reduce the habituation period or raise the minimum surgery age."
                )
        else:
            st.caption(
                f"Pair animals from {first_start:%d %b %Y}. The earliest deadline is "
                f"{first_deadline:%d %b %Y}; \n'Set up by' is the latest pairing date per cohort. "
                f"\nThe window already allows {cfg['lag']} d between pairing and conception — "
                "setup is not conception, so check plugs every morning."
            )
            narrow = plan[plan["Setup narrow"]]
            if not narrow.empty:
                st.warning(
                    "The setup window is very short for: " + ", ".join(narrow["Cohort"]) +
                    ". Reduce the mating lag or widen the surgery age range."
                )

        if total > cfg["licence"]:
            st.error(f"Licence exceeded: {total} animals needed, limit {cfg['licence']}.")
        elif cfg["licence"] and total > 0.8 * cfg["licence"]:
            st.warning(f"Licence at {total / cfg['licence']:.0%} — plan the next 12 months before ordering more.")

        if cfg["source"] == "In-house cross":
            risky = plan[plan["Sex OK"] == "RISK"]
            if not risky.empty:
                st.warning(
                    "Sex-balance risk in: " + ", ".join(risky["Cohort"]) +
                    ". Expected usable per sex is below half the cohort — add a litter or split the cohort."
                )

        st.download_button(
            "Download this plan (CSV)",
            plan.to_csv(index=False).encode("utf-8"),
            file_name=f"plan_{pid}.csv",
            mime="text/csv",
            key=f"{pid}_dl",
        )

# ------------------------------------------------------------------ summary
with tabs[-2]:
    st.subheader("Shared surgery load")
    cap_week = st.session_state.capacity_per_week
    st.caption(f"Capacity {cap_week} surgeries per week; a 30-day month has about 17 slots.")

    month_rows = {}
    for pid, plan in plans.items():
        for _, row in plan.iterrows():
            key = row["Surgery month"].replace(day=1)
            bucket = month_rows.setdefault(key, {"Month": key, "Total": 0})
            bucket[pid] = bucket.get(pid, 0) + int(row["Animals needed"])
            bucket["Total"] += int(row["Animals needed"])

    if month_rows:
        load = pd.DataFrame(sorted(month_rows.values(), key=lambda r: r["Month"]))
        load["Capacity"] = [round(weeks_in_month(m) * cap_week, 1) for m in load["Month"]]
        load["Utilisation"] = (load["Total"] / load["Capacity"]).map(lambda v: f"{v:.0%}")
        load["Check"] = ["OVER" if t > c else "ok" for t, c in zip(load["Total"], load["Capacity"])]
        for p in project_ids:
            if p in load.columns:
                load[p] = load[p].fillna(0).astype(int)
        load["Total"] = load["Total"].astype(int)
        load["Month"] = load["Month"].map(lambda d: f"{d:%b %Y}")
        ordered = ["Month"] + [p for p in project_ids if p in load.columns] + ["Total", "Capacity", "Utilisation", "Check"]

        st.dataframe(load[ordered], hide_index=True, width="stretch")

        over = load[load["Check"] == "OVER"]
        if over.empty:
            st.success(f"Every month fits: {len(load)} months checked, no month above capacity.")
        else:
            for _, row in over.iterrows():
                gap = ceil(row["Total"] - row["Capacity"])
                st.error(
                    f"{row['Month']}: {row['Total']} surgeries vs {row['Capacity']} slots — "
                    f"move {gap} animal{'s' if gap > 1 else ''} to an adjacent month."
                )

    st.subheader("Licences")
    lic = []
    for pid, plan in plans.items():
        cfg = st.session_state.projects[pid]
        used = int(plan["Animals needed"].sum())
        lic.append({
            "Project": cfg["name"],
            "Used": used,
            "Limit": cfg["licence"],
            "Remaining": cfg["licence"] - used,
            "Use": f"{used / cfg['licence']:.0%}" if cfg["licence"] else "—",
        })
    if lic:
        st.dataframe(pd.DataFrame(lic), hide_index=True, width="stretch")

    st.subheader("Colony load")
    breeding = {pid: p for pid, p in plans.items()
                if st.session_state.projects[pid]["source"] == "In-house cross"}
    if breeding:
        rows = []
        for pid, plan in breeding.items():
            rows.append({
                "Project": st.session_state.projects[pid]["name"],
                "Total litters": int(plan["Litters"].sum()),
                "Peak dams (worst cohort)": int(plan["Dams"].max()),
                "Dams if cohorts overlapped": int(plan["Dams"].sum()),
            })
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption(
            "Peak dams is the colony size needed for the worst cohort. Sequential cohorts reuse the same "
            "dams; overlapping cohorts add up. Cage counts are not modelled."
        )
    else:
        st.info("No in-house breeding project — every project is ordered.")

    with st.expander("How the numbers are computed"):
        st.markdown(
            """
            **In-house, per cohort**

            1. `planning target = animals × (1 + safety buffer)`
            2. `pups = ceil(planning target / (genotype × retention))`
            3. `litters = ceil(pups / litter size)`
            4. `dams = ceil(litters / litters per dam in the window)`
            5. `expected usable = litters × litter size × genotype × retention`
            6. `DOB window = [first surgery − max age, last surgery − min age]`
            7. `setup window = [DOB start − pregnacy, DOB end − pregnacy − mating lag]`
            8. `set up by = the latest pairing date that keeps births inside the DOB window`

            **Ordering, per cohort**

            `order by = surgery month start − lead time`; animals to order = animals needed.

            **Known limits**

            - The DOB window assumes surgery is spread across the whole month.
            - One litter per dam per window is the default; change it only with colony data.
            - Sex is assumed 50:50, so per-sex yield is half the expected yield.
            - No cage, staff or Ordering-capacity model; no licence-counting rules for surplus.
            """
        )

st.divider()
st.caption(f"All calculations run locally. Nothing is uploaded.\nThis is a small tool powered by Jeff")

# ------------------------------------------------------------------ maintenance
MAINTENANCE_DEFAULTS = {
    "Cre": dict(pairs=2, replace_months=8, litter=4.5, survival=90,
                genotype=50, scheme="Cre/+ \u00d7 WT", wt=True),
    "Ai162": dict(pairs=2, replace_months=8, litter=4.5, survival=90,
                  genotype=100, scheme="Ai162+/+ \u00d7 Ai162+/+", wt=False),
}


def maintenance_line(cfg: dict) -> dict:
    """Steady-state numbers for keeping one line alive."""
    pairs = cfg["pairs"]
    months = cfg["replace_months"]
    genotype = cfg["genotype"] / 100.0
    survival = cfg["survival"] / 100.0
    sex = 0.5
    target = 2 * pairs                      # one male + one female per pair
    pups = target / max(genotype * sex * survival, 1e-9)
    litters = pups / cfg["litter"]
    surplus = max(pups - target - 2, 0)     # two spare breeders
    cages = pairs + ceil(pups / 5) + 1      # breeding + holding + one spare
    per_year = 12 / months
    return {
        "target": target,
        "pups": pups,
        "litters": litters,
        "surplus": surplus,
        "cages": cages,
        "pups_year": pups * per_year,
        "litters_year": litters * per_year,
    }


def maintenance_events(cfg: dict, months: int = 24) -> dict:
    """Month -> list of actions, for one replacement cycle repeated."""
    pairs = cfg["pairs"]
    cycle = cfg["replace_months"]
    events = {}

    def add(month, text):
        if month <= months:
            events.setdefault(month, []).append(text)

    start = 0
    while start <= months:
        if start == 0:
            add(start, f"set up {pairs} pairs")
        else:
            add(start, f"retire old pairs · set up {pairs} new pairs")
        add(start + 1, "litters born")
        add(start + 2, "wean · genotype")
        add(start + cycle - 2, "mating for replacements")
        add(start + cycle - 1, "replacement litters born")
        start += cycle
    return events


with tabs[-1]:
    st.subheader("Maintenance: keeping the two lines alive")
    st.caption(
        "A production plan buys animals. Maintenance keeps the lines going: replace breeders before they age out, "
        "keep a WT partner supply for the Cre line, and count cages. Two pairs per line is the minimum for redundancy."
    )

    c1, c2 = st.columns(2)
    with c1:
        st.markdown("**Slc17a7-Cre line** · Cre/+ × WT")
        cre_pairs = st.number_input("Cre breeding pairs", 1, 10,
                                    MAINTENANCE_DEFAULTS["Cre"]["pairs"], key="mt_cre_pairs")
        cre_replace = st.number_input("Replace Cre pairs every (months)", 4, 18,
                                      MAINTENANCE_DEFAULTS["Cre"]["replace_months"], key="mt_cre_replace")
        cre_litter = st.number_input("Cre litter size", 2.0, 10.0,
                                     MAINTENANCE_DEFAULTS["Cre"]["litter"], 0.5, key="mt_cre_litter")
        cre_survival = st.slider("Cre survival to weaning (%)", 50, 100,
                                 MAINTENANCE_DEFAULTS["Cre"]["survival"], 5, key="mt_cre_survival")
    with c2:
        st.markdown("**Ai162 line** · hom × hom")
        ai_pairs = st.number_input("Ai162 breeding pairs", 1, 10,
                                   MAINTENANCE_DEFAULTS["Ai162"]["pairs"], key="mt_ai_pairs")
        ai_replace = st.number_input("Replace Ai162 pairs every (months)", 4, 18,
                                     MAINTENANCE_DEFAULTS["Ai162"]["replace_months"], key="mt_ai_replace")
        ai_litter = st.number_input("Ai162 litter size", 2.0, 10.0,
                                    MAINTENANCE_DEFAULTS["Ai162"]["litter"], 0.5, key="mt_ai_litter")
        ai_survival = st.slider("Ai162 survival to weaning (%)", 50, 100,
                                MAINTENANCE_DEFAULTS["Ai162"]["survival"], 5, key="mt_ai_survival")

    cre_cfg = dict(MAINTENANCE_DEFAULTS["Cre"], pairs=cre_pairs, replace_months=cre_replace,
                   litter=cre_litter, survival=cre_survival)
    ai_cfg = dict(MAINTENANCE_DEFAULTS["Ai162"], pairs=ai_pairs, replace_months=ai_replace,
                  litter=ai_litter, survival=ai_survival)

    cre_stats = maintenance_line(cre_cfg)
    ai_stats = maintenance_line(ai_cfg)

    rows = []
    for name, cfg, stats in (("Slc17a7-Cre", cre_cfg, cre_stats), ("Ai162", ai_cfg, ai_stats)):
        rows.append({
            "Line": name,
            "Scheme": cfg["scheme"],
            "Pairs": cfg["pairs"],
            "Pups / cycle": round(stats["pups"], 1),
            "Litters / cycle": round(stats["litters"], 1),
            "Surplus / cycle": round(stats["surplus"], 1),
            "WT partners / cycle": cfg["pairs"] if cfg["wt"] else 0,
            "Cages": stats["cages"],
            "Pups / year": round(stats["pups_year"], 1),
        })
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")

    st.caption(
        f"Cycle = replacement interval. Cre line: {cre_stats['pups_year']:.1f} pups and "
        f"{cre_stats['litters_year']:.1f} litters per year to replace {cre_pairs} pairs; "
        f"Ai162: {ai_stats['pups_year']:.1f} pups and {ai_stats['litters_year']:.1f} litters per year. "
        "Surplus is the difference between what the litters give and the two breeders plus two spares."
    )

    if cre_pairs < 2 or ai_pairs < 2:
        st.warning(
            "With fewer than two pairs, one failed litter ends the line. Keep two pairs per line, "
            "or a pair plus a cryopreserved backup."
        )
    if cre_stats["surplus"] > 2 * cre_stats["target"]:
        st.info(
            "The Cre line produces well above replacement needs: one pair breeding once per cycle covers it. "
            "Keep the second pair as backup, or use the surplus for training where the licence covers it."
        )

    st.subheader("Replacement calendar")
    cre_events = maintenance_events(cre_cfg)
    ai_events = maintenance_events(ai_cfg)
    months = sorted(set(cre_events) | set(ai_events))
    calendar = pd.DataFrame({
        "Month": [f"M{m}" for m in months],
        "Slc17a7-Cre": [" · ".join(cre_events.get(m, [])) for m in months],
        "Ai162": [" · ".join(ai_events.get(m, [])) for m in months],
    })
    calendar = calendar[(calendar["Slc17a7-Cre"] != "") | (calendar["Ai162"] != "")]
    st.dataframe(calendar, hide_index=True, width="stretch")
    st.caption(
        "M0 = today. Replacement litters are timed so the new pairs are weaned in the month the old pairs retire. "
        "Keep 2M + 2F of the target genotype per line as replacement candidates."
    )

    st.info(
        "WT partners for the Cre line: one C57BL/6J per Cre pair, every replacement cycle. "
        "Buy them with the replacement order, or keep a small WT breeding pair so the supply is internal."
    )
