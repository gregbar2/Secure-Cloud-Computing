import csv, json

columns = json.load(open("model/model.json"))["input_columns"]
row = next(csv.DictReader(open("model/holdout_set.csv")))
print(json.dumps({"features": {c: float(row[c]) for c in columns}}))
