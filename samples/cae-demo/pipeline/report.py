"""結果を書き出す。"""
import csv


def write_report(results, path):
    """結果をCSVに保存する。"""
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["node", "stress", "status"])
        writer.writeheader()
        writer.writerows(results)
    print(f"{path} に保存しました")
