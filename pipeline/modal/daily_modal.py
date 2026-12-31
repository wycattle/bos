'''pipeline/modal/daily_modal.py'''

"""
Imported from two places that run in different filesystems:
the remote Modal function (run_modal_selector.py) and main() locally.
Each caller pushes the correct project root onto sys.path BEFORE
importing this module, so there is no sys.path.insert here.
"""

import time

from container import container, get_dependency
from pipeline.neon.format_for_neon import FormatForNeon
from pipeline.neon.neon_connect import get_engine, print_db_stats


class DailyModal:

    TABLE_NAMES = [
        "tenday",
        "halfday",
        "fullday",
        "wb_groups",
        "max_days_per_period",
        "lactation_totals_live",
        "fullday_stats",
        "daily_milk_vs_fullday",
    ]

    @classmethod
    def select_targets(cls):
        """Local-only interactive picker."""
        import questionary
        selected = questionary.checkbox(
            "Daily — which tables to refresh?",
            choices=cls.TABLE_NAMES,
        ).ask()
        return selected or []

    def __init__(self, targets=None, branch="production"):
        self.branch = branch
        self.targets = set(targets) if targets else set(self.TABLE_NAMES)
        unknown = self.targets - set(self.TABLE_NAMES)
        if unknown:
            raise ValueError(f"Unknown targets: {unknown}")
        print(f"DailyModal targets: {sorted(self.targets)} (branch={self.branch})")

        self.tenday_fmt = FormatForNeon(
            schema={"wy_id": "int", "avg": "float", "pct chg from avg": "percent"},
            positional_rules=[(1, 11, "int")],  # dynamic 10-day columns
        )
        self.halfday_fmt = FormatForNeon(
            schema={"wy_id": "int", "AM": "float", "PM": "float"},
            positional_rules=[(0, 1, "int")],   # wy_id column, whatever it's named today
        )
        self.fullday_fmt = FormatForNeon()      # has no schema and no positional rules and FormatForNeon() has no hardcoded columns, so the table gets whatever columns the fullday DataFrame has that day
        self.groups_fmt = FormatForNeon(
            schema={
                "wy_id": "int", "group_name": "text", "avg": "float",
                "days_milking": "int", "u_read": "text",
                "expected_bdate": "date", "exp_drydate": "date", "snapshot_date": "date",
            },
            sort_by=[("group_name", "asc"), ("avg", "desc")],
        )
        self.max_days_per_period_fmt = FormatForNeon(schema={
            "wy_id": "int", "H": "int",
            "W1": "int", "D1": "int", "W2": "int", "D2": "int",
            "W3": "int", "D3": "int", "W4": "int", "D4": "int",
            "W5": "int", "D5": "int", "W6": "int", "D6": "int",
            "total": "int", "wet_pct": "float",
        })
        self.lactation_totals_live_fmt = FormatForNeon(schema={
            "wy_id": "int",
            "l1_liters": "float", "l2_liters": "float", "l3_liters": "float",
            "l4_liters": "float", "l5_liters": "float", "l6_liters": "float",
            "total_liters": "float",
        })
        self.fullday_stats_fmt = FormatForNeon(schema={
            "wy_id": "int", "liters": "float", "count": "int", "avg": "float",
        })
        self.daily_milk_vs_fullday_fmt = FormatForNeon(schema={
            "datex": "timestamp", "milkings": "int", "wy": "float",
            "heldback": "float", "wy_heldback": "float", "cp_adj": "float",
            "cp_actual": "float", "wy_minus_cp": "float",
        })

    def load_and_process(self):
        t_start = time.perf_counter()
        if {"tenday", "halfday"} & self.targets:
            self.MA = get_dependency('milk_aggregates')
        if {"fullday", "fullday_stats"} & self.targets:
            self.MAB = get_dependency('milk_aggregates_basic')
        if "wb_groups" in self.targets:
            self.WG = get_dependency('whiteboard_groups')
        if "max_days_per_period" in self.targets:
            self.WD = get_dependency('wet_dry')
        if "lactation_totals_live" in self.targets:
            self.L = get_dependency('lactations')
        if "daily_milk_vs_fullday" in self.targets:
            self.DMVF = get_dependency('daily_milk_vs_fullday')

        t_load = time.perf_counter()
        print_db_stats("after load")

        self.createDailyData()
        self.write_to_neon(get_engine(branch=self.branch))
        t_end = time.perf_counter()
        print_db_stats("after write")
        self.print_timing_summary(t_load - t_start, t_end - t_load, t_end - t_start)

    @staticmethod
    def print_timing_summary(load_s, write_s, total_s):
        """Last thing printed, so it is visible in the terminal window at 'Press Enter to exit'."""
        print("\n" + "=" * 60)
        print(f"[timing] SUMMARY   load {load_s:.1f}s   write {write_s:.1f}s   TOTAL {total_s:.1f}s")
        container.print_timing_summary()
        print("[timing] table writes:")
        for table, shape, secs, recreated in FormatForNeon.write_log:
            print(f"[timing]   {table:<36} {secs:6.1f}s   {str(shape):<14} "
                  f"{'recreated' if recreated else 'truncate+load'}")
        print_db_stats("overall")
        print("=" * 60)

    def createDailyData(self):
        """Pull raw dataframes only. Dtype coercion happens in FormatForNeon at write time."""
        if "tenday" in self.targets:
            self.tenday_formatted = self.MA.tenday.copy()
        if "halfday" in self.targets:
            self.halfday_formatted = self.MA.halfday.copy()
        if "fullday" in self.targets:
            self.fullday_formatted = self.MAB.fullday.copy()
        if "wb_groups" in self.targets:
            self.wb_groups_formatted = self.WG.whiteboard_groups_tenday.copy()
        if "max_days_per_period" in self.targets:
            self.max_days_per_period_formatted = self.WD.max_days_per_period.copy()
        if "lactation_totals_live" in self.targets:
            self.lactation_totals_live_formatted = self.L.lactation_totals_live.copy()
        if "fullday_stats" in self.targets:
            self.fullday_stats_formatted = self.MAB.fullday_stats.copy()
        if "daily_milk_vs_fullday" in self.targets:
            self.daily_milk_vs_fullday_formatted = self.DMVF.daily_milk_vs_fullday.copy()

    def write_to_neon(self, engine):
        # (target, formatter, dataframe, table, extra write options) -- all selected
        # targets are written together by FormatForNeon.write_many, which batches the
        # column check and TRUNCATE for every table into single statements.
        plan = [
            ("tenday",                 self.tenday_fmt,                 "tenday_formatted",                 dict(pk_col='wy_id')),
            ("halfday",                self.halfday_fmt,                "halfday_formatted",                {}),
            ("fullday",                self.fullday_fmt,                "fullday_formatted",                dict(indexed_date=True)),
            ("wb_groups",              self.groups_fmt,                 "wb_groups_formatted",              dict(pk_col='wy_id')),
            ("max_days_per_period",    self.max_days_per_period_fmt,    "max_days_per_period_formatted",    dict(pk_col='wy_id')),
            ("lactation_totals_live",  self.lactation_totals_live_fmt,  "lactation_totals_live_formatted",  dict(pk_col='wy_id')),
            ("fullday_stats",          self.fullday_stats_fmt,          "fullday_stats_formatted",          dict(pk_col='wy_id')),
            ("daily_milk_vs_fullday",  self.daily_milk_vs_fullday_fmt,  "daily_milk_vs_fullday_formatted",  dict(pk_col='datex')),
        ]
        jobs = [dict(fmt=fmt, df=getattr(self, table_name), table_name=table_name, **opts)
                for target, fmt, table_name, opts in plan if target in self.targets]
        with engine.begin() as conn:
            FormatForNeon.write_many(jobs, conn)


if __name__ == "__main__":
    print("Starting daily_modal.py")
    try:
        modal = DailyModal()
        modal.load_and_process()
        print("Completed load_and_process")
    except Exception as e:
        print(f"Error: {e}")