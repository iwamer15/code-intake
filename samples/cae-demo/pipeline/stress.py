"""応力の計算。単位は N, mm, MPa。"""


class StressModel:
    """曲げ応力を求め、許容値と比べる。"""

    def __init__(self, limit):
        self.limit = limit

    # 曲げモーメントを断面係数で割る
    def calc_stress(self, case):
        return case["moment"] / case["section"]

    def evaluate(self, case):
        """1ケースを計算し、合否を付ける。"""
        stress = self.calc_stress(case)
        if stress > self.limit:
            status = "NG"
        else:
            status = "OK"
        return {"node": case["node"], "stress": stress, "status": status}
