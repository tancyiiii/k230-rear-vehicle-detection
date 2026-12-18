# KITTI and Argoverse 2 training splits, fitted for the 320x320 road model.
# Class ID -> (intercept, height scale, width scale, half depth, danger margin, attention margin)
RANGE_COEFFICIENTS = {
    0: (5.1080003, 2.9783801, 0.2616147, 5.6104, 0.1692101, 0.038359),
    1: (2.0442104, 1.4429813, 0.1294894, 1.9247029, 0.0560313, 0.0487276),
    3: (0.8347045, 1.0906326, 0.3056426, 0.7946365, 0.1429078, 0.061182),
    4: (3.1347327, 1.6934204, 0.3663268, 2.3729209, 0.117443, 0.0491643),
    5: (5.2801509, 2.467633, 0.8705648, 5.406149, 0.0925097, 0.12997),
}

# Person distance remains on the geometric estimate because rear-view holdout
# data did not show a consistent improvement from the learned correction.
PREFERRED_ROAD_SIZE = 320
