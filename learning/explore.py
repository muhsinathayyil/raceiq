
import pandas as pd
import requests

response = requests.get(url = "https://api.openf1.org/v1/laps?session_key=9662")
data = response.json()
laps = pd.DataFrame(data)

print(len(laps))
print(laps.head())
table[table["driver_number"]]==4