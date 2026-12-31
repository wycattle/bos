'''Lactations.py'''
import inspect
import pandas as pd
from datetime import datetime
from pathlib import Path
from container import get_dependency


class Lactations:
    def __init__(self):
        print(f"Lactations instantiated by: {inspect.stack()[1].filename}")
        

    def load(self):

        self.LB     = get_dependency('lactation_basics')
        self.SD     = get_dependency('StatusData')
        self.IUB    = get_dependency('insem_ultra_basics')
        self.IUD    = get_dependency('insem_ultra_data')
        self.MB     = get_dependency('milk_basics')
        self.WD     = get_dependency('wet_dry')

        self.process()
        
    def process(self):

        self.all_ids        = self.LB.headers #wy_ids - str
        alive_ids1  = self.SD.alive_ids_today_list
        self.alive_ids = [str(x) for x in alive_ids1]
        status = self.SD.status_col
        self.milking_status = status == 'milking'
        self.milking_ids = [
            str(cow_id)
            for cow_id in self.milking_status[self.milking_status].index
            if str(cow_id) in self.alive_ids
        ]
        self.current_lactation1 = self.WD.period_weekly.iloc[-1,:].copy()

        #methods
       
        [self.L1,self.L2,self.L3,
        self.L4,self.L5,self.L6,
        self.L1_total_liters,
        self.L2_total_liters,
        self.L3_total_liters,
        self.L4_total_liters,
        self.L5_total_liters,
        self.L6_total_liters] = self. create_separate_lactations()

        (self.L1_weekly_sum, self.L2_weekly_sum, self.L3_weekly_sum,
         self.L4_weekly_sum, self.L5_weekly_sum, self.L6_weekly_sum) = self.create_all_cows_lactations_weekly()
        
        [self.live_L1, self.live_L2 , self.live_L3,
        self.live_L4, self.live_L5, self.live_L6] = self.create_live_lactations()
        
        (self.live_L1_weekly_avg, self.live_L2_weekly_avg, self.live_L3_weekly_avg,
        self.live_L4_weekly_avg, self.live_L5_weekly_avg, self.live_L6_weekly_avg, 
        self.live_L1_weekly_sum, self.live_L2_weekly_sum, self.live_L3_weekly_sum,
        self.live_L4_weekly_sum, self.live_L5_weekly_sum, self.live_L6_weekly_sum
        ) =     self.create_live_lactations_weekly()
        
        [self.lactation_totals_all, 
        self.lactation_totals_live]          = self.create_lactation_totals()
        
        self.milking_weekly = self.create_milking()
        self.write_to_csv()
        
    
    def create_separate_lactations(self):

        headers = self.all_ids
        
        L = self.LB.lactations_array # all wy_ids -- 1000 rows each
        print('L.shape', L.shape)
        
        #3rd dimension is the lactations dim
        self.L1 = pd.DataFrame(L[:,:,0], columns=headers)
        self.L2 = pd.DataFrame(L[:,:,1], columns=headers)
        self.L3 = pd.DataFrame(L[:,:,2], columns=headers)
        self.L4 = pd.DataFrame(L[:,:,3], columns=headers)
        self.L5 = pd.DataFrame(L[:,:,4], columns=headers)
        self.L6 = pd.DataFrame(L[:,:,5], columns=headers)
        
        self.L1_total_liters = self.L1.sum(axis=0)
        self.L2_total_liters = self.L2.sum(axis=0)
        self.L3_total_liters = self.L3.sum(axis=0)
        self.L4_total_liters = self.L4.sum(axis=0)
        self.L5_total_liters = self.L5.sum(axis=0)
        self.L6_total_liters = self.L6.sum(axis=0)
       
        return [self.L1,self.L2,self.L3,
                self.L4,self.L5,self.L6,
                self.L1_total_liters,
        self.L2_total_liters,
        self.L3_total_liters,
        self.L4_total_liters,
        self.L5_total_liters,
        self.L6_total_liters]

    def create_all_cows_lactations_weekly(self):

        all_cows_frames = [
            self.L1, self.L2, self.L3,
            self.L4, self.L5, self.L6,
        ]
        weekly_sum = [
            df.where(df != 0)
              .groupby(df.index // 7)
              .sum()
              .fillna(0)
              .head(52)     #one lact = 52 wks milking + 8 wks dry = 14 months
            for df in all_cows_frames
        ]

        (self.L1_weekly_sum, self.L2_weekly_sum, self.L3_weekly_sum,
         self.L4_weekly_sum, self.L5_weekly_sum, self.L6_weekly_sum
        ) = weekly_sum

        # Filter each weekly average dataframe to keep only columns whose first row > 0
        for lact_num, df in zip(range(1, 7), [
            self.L1_weekly_sum,
            self.L2_weekly_sum,
            self.L3_weekly_sum,
            self.L4_weekly_sum,
            self.L5_weekly_sum,
            self.L6_weekly_sum,
        ]):
            # Keep columns where the first row value is > 0
            filtered = df.loc[:, df.iloc[0] > 0]
            # Store the filtered version as a new attribute, e.g., self.L1_filtered_weekly
            setattr(self, f"L{lact_num}_weekly_sum", filtered)



        return (self.L1_weekly_sum, self.L2_weekly_sum, self.L3_weekly_sum,
         self.L4_weekly_sum, self.L5_weekly_sum, self.L6_weekly_sum)
    

    def create_live_lactations(self):
        
        alive_ids = [str(x) for x in self.alive_ids]
        self.live_L1 = self.L1.loc[:,alive_ids]
        self.live_L2 = self.L2.loc[:,alive_ids]
        self.live_L3 = self.L3.loc[:,alive_ids]
        self.live_L4 = self.L4.loc[:,alive_ids]
        self.live_L5 = self.L5.loc[:,alive_ids]
        self.live_L6 = self.L6.loc[:,alive_ids]

        return [self.live_L1, self.live_L2 , self.live_L3,
                   self.live_L4, self.live_L5, self.live_L6]


    def create_live_lactations_weekly(self):
        """Convert daily live-lactation frames to weekly avg and sum ."""
        live_frames = [
            self.live_L1, self.live_L2, self.live_L3,
            self.live_L4, self.live_L5, self.live_L6,
        ]

        weekly_avg = [
            df.where(df != 0)
              .groupby(df.index // 7)
              .mean()
              .fillna(0)
              .head(45)
            for df in live_frames
        ]


        weekly_sum = [
            df.where(df != 0)
              .groupby(df.index // 7)
              .sum()
              .fillna(0)
              .head(45)
            for df in live_frames
        ]


        (self.live_L1_weekly_avg, self.live_L2_weekly_avg, self.live_L3_weekly_avg,
         self.live_L4_weekly_avg, self.live_L5_weekly_avg, self.live_L6_weekly_avg
        ) = weekly_avg

        (self.live_L1_weekly_sum, self.live_L2_weekly_sum, self.live_L3_weekly_sum,
         self.live_L4_weekly_sum, self.live_L5_weekly_sum, self.live_L6_weekly_sum
        ) = weekly_sum


        return (
        self.live_L1_weekly_avg, self.live_L2_weekly_avg, self.live_L3_weekly_avg,
        self.live_L4_weekly_avg, self.live_L5_weekly_avg, self.live_L6_weekly_avg, 
        self.live_L1_weekly_sum, self.live_L2_weekly_sum, self.live_L3_weekly_sum,
        self.live_L4_weekly_sum, self.live_L5_weekly_sum, self.live_L6_weekly_sum
        )

        return weekly_avg, weekly_sum
        
    def create_lactation_totals(self):
        # all cows
        cols_all = [str(c) for c in self.all_ids]

        all_totals = pd.DataFrame({
            "L1_liters": self.L1_total_liters,
            "L2_liters": self.L2_total_liters,
            "L3_liters": self.L3_total_liters,
            "L4_liters": self.L4_total_liters,
            "L5_liters": self.L5_total_liters,
            "L6_liters": self.L6_total_liters,
        }).reindex(cols_all)
        all_totals['total_liters'] = all_totals.sum(axis=1)
        all_totals.index.name = 'wy_id'
        all_totals = all_totals.reset_index()

        # live slice (no recompute — just filter)
        cols_live = [str(c) for c in self.alive_ids]
        live_totals = (
            all_totals.set_index('wy_id')
                      .reindex(cols_live)
                      .reset_index()
        )

        self.lactation_totals_all  = all_totals
        self.lactation_totals_live = live_totals  
        return self.lactation_totals_all, self.lactation_totals_live

    
    def create_milking(self):
        """Build a DataFrame of each cow's current ongoing lactation."""
        lact_dfs = {
            1: self.L1, 2: self.L2, 3: self.L3,
            4: self.L4, 5: self.L5, 6: self.L6
        }

        # --- Build current lactation mapping from status strings ---
        current_lactation = {}
        status_series = self.current_lactation1  # Series with index = cow ids, values like "W2", "D1"

        for cow_str in self.milking_ids:
            # Get status for this cow; try both string and int index just in case
            status = status_series.get(cow_str, None)
            if status is None:
                # maybe index is int
                status = status_series.get(int(cow_str), None)

            lact_num = None
            if isinstance(status, str) and status.startswith("W"):
                # Extract the number after "W"
                try:
                    lact_num = int(status[1:])
                except ValueError:
                    lact_num = None

            # Fallback: if not determined, try ongoing_lactations (if available)
            if lact_num is None and self.LB.ongoing_lactations is not None:
                lact_num = self.LB.ongoing_lactations.get(int(cow_str), None)

            if lact_num is not None and lact_num in lact_dfs:
                current_lactation[cow_str] = lact_num

        # --- Build the milking DataFrame ---
        milking1 = pd.DataFrame(0.0, index=self.L1.index, columns=self.L1.columns)
        milking2 = milking1[self.milking_ids]

        for cow_str in self.milking_ids:
            if cow_str in current_lactation:
                lact_num = current_lactation[cow_str]
                lact_df = lact_dfs[lact_num]
                milking2[cow_str] = lact_df[cow_str]

        # --- Weekly aggregation (same as before) ---
        milking_weekly1 = (
            milking2.where(milking2 != 0)
                .groupby(milking2.index // 7)
                .mean()
                .fillna(0)
                .head(45)
        )
        milking_weekly1.index.name = 'week#'
        milking_weeklyT = milking_weekly1.T.sort_index()
        self.milking_weekly = milking_weeklyT.T

        return self.milking_weekly


    def write_to_csv(self):
        output_dir = Path("/home/alanw/Documents/vsCode_output/milk/lactations")
        output_dir.mkdir(parents=True, exist_ok=True)


        L1_filtered = self.L1_weekly_sum.loc[:,self.L1_weekly_sum.iloc[0] > 0]


        L1_filtered                 .to_csv(output_dir / "L1_filtered_weekly.csv", index=True)
        self.live_L1_weekly_sum     .to_csv(output_dir / "live_L1_weekly_sum.csv", index=False)
        self.lactation_totals_all   .to_csv(output_dir / "lactation_totals_all.csv", index=False)
        self.lactation_totals_live  .to_csv(output_dir / "lactation_totals_live.csv", index=False)
        self.milking_weekly         .to_csv(output_dir / "milking_weekly.csv", index=True) #index is the week#


if __name__ == "__main__":
    obj=Lactations()
    obj.load()     