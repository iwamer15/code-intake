"""入力ファイルを読み込む。"""
import csv


def parse_row(row):
    """CSVの1行を数値に直す。"""
    return {"node": int(row["node"]), "moment": float(row["moment"]), "section": float(row["section"])}


def load_cases(path):
    """CSVから計算ケースを読み込む。"""
    cases = []
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            cases.append(parse_row(row))
    return cases
