# ugv_autonomy: mapping, 3D model and navigation

This document is for developers of the UGV Beast robot.

`ugv_autonomy` covers mapping, the 3D model and Nav2 navigation. It runs in the ROS 2 container next to the bringup (EKF, lidar, rf2o) and slam_toolbox.

`scripts/start_ros.sh` starts it in two steps:

1. Copies this folder to `/root/ugv_autonomy` in the container.
2. Runs `ugv_autonomy_node.py`.

```
OAK-D Lite ──depthai_ros_driver──► /oak/rgb, /oak/stereo (aligned depth)
                                      │
LD19 ─► /scan ─► slam_toolbox (mapping) │ or map_server + AMCL (saved map)
                     │ map->odom        ▼
EKF (rf2o) ─► odom->base_footprint   ugv_autonomy_node ──HTTP 127.0.0.1:5812──► ugv_web backend ──► browser
                                      │  * colored voxel map (3D model, map frame)       (images only)
                                      │  * renders: chase / top / iso views, 2D map PNG
                                      │  * saved maps: PGM+YAML, voxels.npz, waypoints
                                      │  * Nav2 goals, waypoints, looping patrol, cancel
                                      ▼
                       /oak/obstacle_points ─► Nav2 local costmap
Nav2 ─► /cmd_vel ─► ugv_web_bridge ─► web backend safety gate (E-Stop, joystick override, dead-man) ─► ESP32
```

## Files

| File | Purpose |
|---|---|
| `ugv_autonomy_node.py` | ROS node, HTTP API, and process supervision (slam / OAK / Nav2 / AMCL). |
| `voxel_map.py` | Sparse colored voxel map. Pure numpy and unit-testable without ROS. |
| `render.py` | Software point renderer (z-buffer splats), 2D map rendering, and PGM I/O. Pure numpy + OpenCV. |
| `nav2_params.yaml` | Nav2 Humble parameters for AMCL, DWB with rotation shim, costmaps (lidar + OAK depth) and the velocity smoother. |
| `oak_ros.yaml`, `oak_ros.launch.py` | OAK driver profile. Runs RGB at 640×360 and aligned depth at 15 fps, and fits on USB2. |

## Modes

- **Mapping.** slam_toolbox builds the 2D map, and every OAK depth frame is added to the 3D model.
  - A frame is added only after the robot moves at least 4 cm or turns at least 4°.
  - Frames are skipped while the robot spins faster than 0.9 rad/s.
- **Localization.** Starts when a saved map is loaded.
  - map_server and AMCL load that map's `map.yaml`.
  - The saved 3D model is shown read-only, and the live OAK frame is drawn on top of it.
  - Nav2 starts automatically.
  - AMCL assumes the robot starts where mapping started. Otherwise use **"קבע מיקום"** (set pose) in the UI.

Saved maps live in `/root/ugv_maps/<name>/` inside the container. They survive `docker restart` but not `docker rm`.

## HTTP API (localhost only)

`GET /status`, `GET /map2d.png?w=`, `GET /view3d.jpg?view=chase|top|iso&az=&w=&h=&zmax=&map=`,
`GET /oak.jpg`, `GET /maps`, `GET /maps/<id>/preview_iso.jpg|preview_2d.jpg`, and `POST /action {action, ...}`.

The `POST /action` actions are:
- `start_mapping{reset}`
- `save_map{name}`
- `load_map{id}`
- `delete_map{id}`
- `goto{x,y,yaw?}`
- `follow{points?,loop}`
- `cancel`
- `set_initial_pose{x,y,yaw_deg}`
- `set_waypoints{points}`
- `nav_start`
- `nav_stop`
- `oak_start`
- `oak_stop`
- `clear_3d`

## Logs (inside the container)

`/tmp/ugv_autonomy.log`, `/tmp/ugv_oak.log`, `/tmp/ugv_nav.log`, `/tmp/ugv_loc.log`, `/tmp/ugv_slam.log`

To check everything at once, run `scripts/verify_autonomy.sh` on the host. Add `--nav-test` to also run a short Nav2 drive.
