#!/bin/bash
# verify_autonomy.sh - checks the mapping / 3D / navigation stack after start_ros.sh.
# Run on the robot (host, not inside the container) and paste the whole output.
#
#   ./verify_autonomy.sh            # read-only checks
#   ./verify_autonomy.sh --nav-test # ALSO drives: Nav2 goal 0.5 m straight ahead, then back (clear the area!)

C="ugv_rpi_ros_humble"
API="http://127.0.0.1:5812"
ROS="source /opt/ros/humble/setup.bash && source /root/ugv_ws/install/setup.bash"
NAV_TEST=false
[ "$1" = "--nav-test" ] && NAV_TEST=true

hr() { echo ""; echo "==== $1 ===="; }
rx() { timeout "${2:-15}" docker exec $C bash -c "$ROS && $1" 2>&1; }

hr "1. Container packages"
rx "ros2 pkg prefix nav2_bringup || echo MISSING nav2_bringup" 10
rx "ros2 pkg prefix depthai_ros_driver || echo MISSING depthai_ros_driver" 10
rx "ros2 pkg prefix slam_toolbox || echo MISSING slam_toolbox" 10
docker exec $C python3 -c "import numpy, cv2; print('numpy', numpy.__version__, 'cv2', cv2.__version__)" 2>&1

hr "2. Autonomy node API"
if curl -s -m 2 $API/status -o /tmp/ugv_status.json; then
    python3 - <<'EOF'
import json
s = json.load(open('/tmp/ugv_status.json'))
print('mode:', s['mode'], '| active_map:', s['active_map'], '| voxels:', s['voxels'])
print('pose:', s['pose'])
print('processes:', s['processes'])
print('topic ages (s):', s['topics'])
print('nav:', {k: s['nav'][k] for k in ('state', 'message')})
print('scan points:', len(s['scan_xy']), '| saved maps:', [m['id'] for m in s['saved_maps']])
print('errors:', s['errors'] or 'none')
EOF
else
    echo "API NOT REACHABLE - last log lines:"
    docker exec $C tail -25 /tmp/ugv_autonomy.log
fi

hr "3. Processes in the container"
docker exec $C bash -c "ps -eo pid,etimes,pcpu,rss,args --sort=-pcpu | grep -E 'ugv_autonomy|slam_toolbox|__node:=oak|component_container|amcl|map_server|controller_server|bt_navigator|rf2o|ekf_node|ldlidar' | grep -v grep | cut -c1-160"

hr "4. Topic rates (5 s each)"
for t in /scan /odom /map /oak/rgb/image_raw /oak/stereo/image_raw /oak/obstacle_points; do
    echo "--- $t"
    rx "timeout 6 ros2 topic hz $t 2>&1 | grep -m2 -E 'average rate|no new messages' || echo 'no messages'" 10
done

hr "5. Camera info + USB speed"
rx "timeout 5 ros2 topic echo --once /oak/stereo/camera_info 2>/dev/null | grep -E 'height|width|frame_id|^k:' -A0 | head -6" 8
docker exec $C bash -c "grep -a -m3 -iE 'usb speed|UsbSpeed|Device USB status' /tmp/ugv_oak.log" 2>/dev/null || echo "(no USB speed line in /tmp/ugv_oak.log)"
docker exec $C bash -c "grep -a -iE 'error|exception|fail' /tmp/ugv_oak.log | tail -5" 2>/dev/null

hr "6. TF (map -> base_footprint, base_footprint -> OAK optical)"
rx "timeout 3 ros2 run tf2_ros tf2_echo map base_footprint 2>&1 | grep -m2 -E 'Translation|Rotation: in RPY \\(degree\\)'" 8
rx "timeout 3 ros2 run tf2_ros tf2_echo base_footprint oak_rgb_camera_optical_frame 2>&1 | grep -m2 -E 'Translation|Rotation: in RPY \\(degree\\)'" 8

hr "7. Rendered images (sizes / timing)"
for q in "map2d.png?w=900" "view3d.jpg?view=chase&w=800&h=450" "view3d.jpg?view=iso&w=1280&h=720" "oak.jpg"; do
    curl -s -m 15 -o /dev/null -w "$q -> HTTP %{http_code}, %{size_download} bytes, %{time_total}s\n" "$API/$q"
done

hr "8. CPU / memory (host)"
top -bn1 | head -5
free -m | head -2

if [ "$NAV_TEST" = true ]; then
    hr "9. Nav2 test: 0.5 m forward, then back to the start"
    python3 - <<'EOF'
import json, math, time, urllib.request
API = "http://127.0.0.1:5812"
def st(): return json.load(urllib.request.urlopen(API + "/status", timeout=3))
def act(**b):
    req = urllib.request.Request(API + "/action", data=json.dumps(b).encode(), headers={"Content-Type": "application/json"})
    try: return json.load(urllib.request.urlopen(req, timeout=30))
    except urllib.error.HTTPError as e: return json.load(e)
s = st(); p = s["pose"]
if not p["valid"]:
    raise SystemExit("no pose (map->base_footprint) - cannot test")
yaw = math.radians(p["yaw_deg"])
for name, (x, y) in (("forward", (p["x"] + 0.5 * math.cos(yaw), p["y"] + 0.5 * math.sin(yaw))), ("back", (p["x"], p["y"]))):
    print(name, act(action="goto", x=x, y=y, yaw=p["yaw_deg"]))
    t0 = time.time()
    while time.time() - t0 < 90:
        n = st()["nav"]; time.sleep(1)
        print(f"  {time.time()-t0:4.0f}s {n['state']:<10} {n.get('distance_remaining')} {n.get('message','')}")
        if n["state"] in ("succeeded", "failed", "canceled"):
            break
    else:
        print(" timeout -> cancel", act(action="cancel"))
EOF
    docker exec $C bash -c "grep -a -iE 'error|abort|fail' /tmp/ugv_nav.log | tail -8"
fi
echo ""
echo "Done. Logs inside the container: /tmp/ugv_autonomy.log /tmp/ugv_oak.log /tmp/ugv_nav.log /tmp/ugv_loc.log /tmp/ugv_slam.log"
