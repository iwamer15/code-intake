"""はりの応力を計算し、結果を表とレポートにまとめる。"""
import argparse
import subprocess
import sys

from pipeline.loader import load_cases
from pipeline.report import write_report
from pipeline.stress import StressModel


def run_solver(path):
    """C++で作ったソルバーを動かす。"""
    result = subprocess.run(["beam_solver.exe", path], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr)
    return result.stdout


def main():
    """全体の流れをまとめる。"""
    parser = argparse.ArgumentParser()
    parser.add_argument("input")
    parser.add_argument("--solver", action="store_true")
    args = parser.parse_args()

    cases = load_cases(args.input)
    if not cases:
        print("データがありません")
        sys.exit(1)

    model = StressModel(limit=250.0)
    results = []
    for case in cases:
        results.append(model.evaluate(case))

    if args.solver:
        run_solver(args.input)
    write_report(results, "report.csv")


if __name__ == "__main__":
    main()
