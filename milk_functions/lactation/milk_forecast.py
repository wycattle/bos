''' milk_functions/lactation/milk_forecast.py '''
import sys
import os
import inspect
from pathlib import Path
import pandas as pd

from container import get_dependency


sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

class MilkForecast:

    def __init__(self):
        print(f"Forecast instantiated by: {inspect.stack()[1].filename}")
        
    def load(self):
        self.WL = get_dependency('weekly_lactations')
        self.L  = get_dependency('lactations')
        self.MB = get_dependency('milk_basics')
        self.IUB = get_dependency('insem_ultra_basics')

        self.process()

    def process(self):

        self.BD = self.MB.data['bd'].copy()

        #methods
        self.L1_adj, self.L1_max_sum_sorted = self.get_max_total_ratio()
        self.create_avg_lact_curve()
        

    def get_max_total_ratio(self):
        L1 = self.L.L1_weekly_sum
        self.L1_adj = L1.loc[:, L1.iloc[2] > 70]
        L1_adj_sum = self.L1_adj.sum(axis=0)
        L1_adj_max = self.L1_adj.max(axis=0)
        L1_adj_max_sum_ratio = pd.DataFrame((L1_adj_max / L1_adj_sum) * 100, columns=['ratio'])
        self.L1_max_sum_sorted = L1_adj_max_sum_ratio.sort_values(by='ratio')


        return self.L1_adj, self.L1_max_sum_sorted

    def get_start_max_ratio(self):
        L1 = self.L.L1_weekly_sum
        self.L1_adj = L1.loc[:, L1.iloc[2] > 70]
        L1_adj_sum = self.L1_adj.sum(axis=0)
        L1_adj_max = self.L1_adj.max(axis=0)
        L1_adj_max_sum_ratio = pd.DataFrame((L1_adj_max / L1_adj_sum) * 100, columns=['ratio'])
        self.L1_max_sum_sorted = L1_adj_max_sum_ratio.sort_values(by='ratio')


        return self.L1_adj, self.L1_max_sum_sorted


    def create_avg_lact_curve(self):
        return 
        


    def write_to_csv(self):
        output_dir = Path("/home/alanw/Documents/vsCode_output/milk/lactations")
        output_dir.mkdir(parents=True, exist_ok=True)

        self.L1_max_sum_sorted.to_csv(output_dir / "L1_max_sum_sorted.csv")
        self.L1_adj.to_csv(output_dir / "L1_adj.csv")







        




if __name__ == '__main__':
    obj=MilkForecast()
    obj.load()
    obj.write_to_csv()             