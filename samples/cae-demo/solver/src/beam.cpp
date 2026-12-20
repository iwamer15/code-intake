#include "beam.h"

#include <fstream>
#include <sstream>

namespace cae {

BeamSolver::BeamSolver(double limit) : limit_(limit) {}

// CSVを読み込む。1行目は見出しなので飛ばす
std::vector<Case> BeamSolver::load(const std::string& path) const {
    std::ifstream in(path);
    std::vector<Case> cases;
    std::string line;
    std::getline(in, line);
    while (std::getline(in, line)) {
        std::stringstream ss(line);
        Case c{};
        char comma;
        ss >> c.node >> comma >> c.moment >> comma >> c.section;
        cases.push_back(c);
    }
    return cases;
}

// 曲げ応力 = モーメント / 断面係数
double BeamSolver::stress(const Case& c) const {
    return c.moment / c.section;
}

}  // namespace cae
