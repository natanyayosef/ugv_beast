# UGV Beast Unified Repository

Unified repository for the **Waveshare UGV Beast** fire-detection & rescue robot (Raspberry Pi 5 + ROS 2 Humble + Unified Web PWA + Silent Offboard RTX AI Service).

## Repository Structure

```text
ugv_beast/
├── ugv_web/        # Unified Flask + Socket.IO backend (:5000), React PWA UI, DetectionHub & ThermalWifiClient (:3333)
├── ugv_ai_worker/  # Silent Windows background AI service (YOLO11s FP16 CUDA + Thermal Hotspots + Gimbal FOV Fusion)
├── ugv_cont/       # Autonomous navigation (NBV), SLAM/EKF configs, Docker & ROS bridge scripts
├── ugv_ws/         # ROS 2 Humble workspace (ugv_main & third-party ROS packages)
└── ugv_rpi/        # Raspberry Pi hardware drivers (ESP32 serial bridge, Picamera2 CV, audio)
```

## Implementation Status Overview

### Implemented & Active
- **Unified Web & Mobile PWA (`ugv_web`)**: Real-time driving, Pan/Tilt gimbal, E-Stop safety gate, 2D SLAM & 3D Voxel maps, dual RGB streams (`top` CSI + `bottom` OAK-D Lite), AI source selector (`off` / `top` / `bottom`), and live `<canvas>` bounding-box & temperature overlay.
- **Silent Web-Controlled PC AI Service (`ugv_ai_worker`)**: Runs silently in the background on Windows (`pythonw.exe` startup service — zero terminal window). No GPU compute while `AI כבוי` is selected (0 MB VRAM until the first activation; after an unload only the ~150 MB CUDA context remains). Auto-discovers the robot (`127.0.0.1:5055/wake` + `UDP :5005`) and lazily loads `YOLO11s` (`FP16` CUDA) onto the laptop GPU when activated from the Web UI (~11 s on first activation, ~0.2 s afterwards; ~16 ms per frame, emitted at up to 20 Hz). Verified locally on the PC only; not yet tested end-to-end against the robot.
- **Thermal & Pump Software Pipeline**: `ThermalWifiClient` (`TCP :3333`), Inferno MJPEG encoder, `/api/cameras/thermal/raw?format=f32`, E-Stop-protected `/api/cameras/thermal/pump`, `ThermalHotspotDetector` (`28–42°C` living & `≥100°C` fire), `GimbalFovFusion`, and `UGV_MOCK_THERMAL=1` simulation mode.

### Pending Deployment & Field Testing
- **Robot deployment**: `git pull` on the Raspberry Pi and `sudo systemctl restart ugv-web.service`, then an end-to-end AI test against the real cameras.
- **Browser wake bridge**: confirm the browser allows the call to `127.0.0.1:5055` (recent Chrome/Edge may show a local-network-access permission prompt) and that `UDP :5005` discovery works on the university network.

### Pending Physical Hardware Arrival
- **Waveshare Thermal-45 (`ESP32-S3` 80×62 LWIR)**: Flashing ESP32-S3 firmware to stream `THRM` packets to `:3333` and drive GPIO PWM for the MOSFET pump module.
- **Fire Suppression Hardware**: Physical assembly of the auxiliary 3S Li-ion power rail (5A fuse + 12V→5V Buck), `YYNMOS-1` MOSFET driver, `R385` water pump, 250ml tank, and fixed nozzle.
- **Physical Gimbal FOV Calibration**: Measuring lens offset (`offset_x_norm`, `offset_y_norm` in `ugv_ai_worker/calibration.json`) after co-mounting the thermal camera on the gimbal, and exposing the pump spray button in the Web UI.

## Quick Start

### 1. Raspberry Pi Web & ROS 2 Stack
```bash
# Unified Web & PWA Server (port 5000; auto-started via systemd ugv-web.service)
./ugv_web/scripts/start_web.sh

# ROS 2 Humble container (LiDAR, EKF, SLAM, 3D Voxel, Nav2)
cd /home/ws/ugv_beast/ugv_cont && ./start_ros.sh
```

### 2. PC Offboard AI Service (One-Time Silent Startup Install on Windows)
```powershell
cd ugv_ai_worker
powershell -ExecutionPolicy Bypass -File .\install_autostart_windows.ps1
```
Once installed, no terminal is ever needed: open `http://<ROBOT_IP>:5000` in any browser and click **`AI עליונה`** or **`AI תחתונה`** directly in the Web UI.

## Detailed Documentation

- [System Architecture Specification (PDF)](UGV_Beast_System_Architecture.pdf)
- [Offboard Silent AI Service Guide](ugv_ai_worker/README.md)
- [System Setup & Navigation Architecture](ugv_cont/README.md)
- [Container & Script Operations Manual](ugv_cont/MANUAL.md)
- [Container Usage Guide](ugv_cont/README_CONTAINER_USAGE.md)
- [ROS 2 Workspace Guide](ugv_ws/README.md)
- [Raspberry Pi Host Controller Guide](ugv_rpi/README.md)
