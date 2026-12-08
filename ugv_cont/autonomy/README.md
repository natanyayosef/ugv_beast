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
                                      │  * 2D layers: cleaned map + vector walls/furniture   (vectors, PNG,
                                      │  * 3D scene: TSDF objects + floor texture             mesh blocks)
                                      │  * saved maps: PGM+YAML, layers, scene, waypoints
                                      │  * Nav2 goals, waypoints, looping patrol, cancel
                                      ▼
                       /oak/obstacle_points ─► Nav2 local costmap
Nav2 ─► /cmd_vel ─► ugv_web_bridge ─► web backend safety gate (E-Stop, joystick override, dead-man) ─► ESP32
```

## Files

| File | Purpose |
|---|---|
| `ugv_autonomy_node.py` | ROS node, HTTP API, and process supervision (slam / OAK / Nav2 / AMCL). |
| `map2d.py` | 2D display layers from `/map`: cleaning, vector walls (Manhattan-snapped), wall vs furniture split, frontiers. Pure numpy + OpenCV. |
| `scene3d.py` | 3D scene: frame-gate helpers, block TSDF + surface meshing, floor texture, height columns, binary block format, keyframes and re-fusion. Pure numpy + OpenCV. |
| `voxel_map.py` | Key packing and depth/transform helpers used by the modules above. |
| `render.py` | Server-side fallback renderer (saved-map thumbnails, legacy JPEG views) and PGM I/O. |
| `nav2_params.yaml` | Nav2 Humble parameters for AMCL, DWB with rotation shim, costmaps (lidar + OAK depth) and the velocity smoother. |
| `oak_ros.yaml`, `oak_ros.launch.py` | OAK driver profile. Runs RGB at 640×360 and aligned depth at 15 fps, and fits on USB2. |

## How the 3D model is built

The model is layered: the skeleton comes from the lidar, the details from the camera.

- **Walls** are not reconstructed from depth. They are the vector polygons of the cleaned 2D map, extruded by the browser to `UGV_WALL_HEIGHT` (0.3 m: a clear floor plan that hides nothing). So they are always straight and always agree with the lidar map.
- **Floor** depth points only paint a top-down colour texture (5 cm cells).
- **Objects** (everything else, up to 2.2 m) are fused into a TSDF on sparse 8×8×8 blocks of 5 cm voxels. Surfaces are extracted per changed block (surface nets), and only changed blocks are sent.
- **Wall or furniture?** A height histogram per floor cell records camera hits and free space. A lidar obstacle with free space observed above it is furniture: it gets a footprint, and its real shape comes from the TSDF.

Each depth frame passes a gate before it is fused. It is rejected when any of these holds:
- its RGB frame is more than 50 ms away;
- there is no TF at its exact stamp;
- the robot turns faster than `UGV_MAX_SPIN` (0.5 rad/s);
- its points near lidar height are more than `UGV_MAX_LIDAR_RESIDUAL` (7 cm, median) away from the lidar map.

Only depth up to `UGV_DEPTH_MAX` (2.5 m) is used.

Accepted frames are also kept as keyframes in `/root/ugv_maps/.session`. When a map is saved, a background job does two things:
1. It registers each keyframe's lidar scan against the final map and re-fuses the model with the corrected poses.
2. It replaces the saved scene and sets `scene_refined` in `meta.json`.

## Modes

- **Mapping.** slam_toolbox builds the 2D map, and every OAK depth frame is added to the 3D model.
  - A frame is added only after the robot moves at least 4 cm or turns at least 4°, and only if it passes the frame gate above.
- **Localization.** Starts when a saved map is loaded.
  - map_server and AMCL load that map's `map.yaml`.
  - The saved 3D model and layers are served read-only. The wall/furniture split is kept from the saved `masks.npz`.
  - Nav2 starts automatically.
  - AMCL assumes the robot starts where mapping started. Otherwise use **"קבע מיקום"** (set pose) in the UI.

Saved maps live in `/root/ugv_maps/<name>/` inside the container. They survive `docker restart` but not `docker rm`.

## HTTP API (localhost only)

Scene data for the browser renderer (`map=` selects a saved map; without it you get the live model, or the loaded map in localization):

- `GET /scene/layers.json?since=` returns vector walls, furniture and frontiers, plus the floor meta and the scene epoch/version. It returns `{unchanged: true}` when `since` is the current version.
- `GET /scene/raster.png` returns the cleaned map classes: 0 unknown, 128 free, 192 furniture, 255 wall.
- `GET /scene/floor.png` returns the floor texture (RGBA).
- `GET /scene/blocks.bin?since=&epoch=` returns the gzip'ed `UGS1` mesh blocks changed after `since`, or all of them when `epoch` differs. The format is described in `scene3d.py`.

Other endpoints:
- `GET /status`
- `GET /oak.jpg`
- `GET /maps`
- `GET /maps/<id>/preview_iso.jpg|preview_2d.jpg`
- `POST /action {action, ...}`
- `GET /map2d.png` and `GET /view3d.jpg` are kept as server-side fallbacks.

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
