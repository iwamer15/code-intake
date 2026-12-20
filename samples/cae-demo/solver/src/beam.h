#ifndef BEAM_H
#define BEAM_H

#include <string>
#include <vector>

namespace cae {

// 計算条件1つ分
struct Case {
    int node;
    double moment;
    double section;
};

// はりの計算
class BeamSolver {
public:
    explicit BeamSolver(double limit);
    std::vector<Case> load(const std::string& path) const;
    double stress(const Case& c) const;

private:
    double limit_;
};

}  // namespace cae

#endif
