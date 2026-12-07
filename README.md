# UGV Beast Unified Repository

Unified repository for the **Waveshare UGV Beast** robot (Raspberry Pi + ROS 2 Humble).

## Repository Structure

```text
ugv_beast/
├── ugv_cont/   # Autonomous navigation (NBV), SLAM/EKF configs, Docker & control scripts
├── ugv_ws/     # ROS 2 Humble workspace (ugv_main & third-party ROS packages)
└── ugv_rpi/    # Raspberry Pi host controller, Flask camera web UI, and serial bridge
```

## Quick Start

```bash
cd /home/ws/ugv_beast/ugv_cont

# 1. Start ROS 2 nodes + EKF + SLAM inside the container
./start_ros.sh

# 2. (Optional) Launch RViz visualization
./rviz.sh

# 3. Run autonomous NBV exploration
python3 -m mission.simple_cost_nav --duration 300 --debug-marker
```

## Detailed Documentation

- [System Setup & Navigation Architecture](ugv_cont/README.md)
- [Container & Script Operations Manual](ugv_cont/MANUAL.md)
- [Container Usage Guide](ugv_cont/README_CONTAINER_USAGE.md)
- [LiDAR & Movement Calibration Guide](ugv_cont/tools/CALIBRATION_GUIDE.md)
- [ROS 2 Workspace Guide](ugv_ws/README.md)
- [Raspberry Pi Host Controller Guide](ugv_rpi/README.md)
