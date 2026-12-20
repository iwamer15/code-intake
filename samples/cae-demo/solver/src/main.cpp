#include <iostream>

#include "beam.h"

int main(int argc, char** argv) {
    if (argc < 2) {
        std::cerr << "usage: beam_solver input.csv" << std::endl;
        return 1;
    }
    cae::BeamSolver solver(250.0);
    for (const auto& c : solver.load(argv[1])) {
        std::cout << c.node << "," << solver.stress(c) << std::endl;
    }
    return 0;
}
