#!/bin/bash
# verify_serial_bridge.sh - Checks the single-owner serial design on the robot:
#   ugv_web (host) is the only process on /dev/ttyAMA0, and ROS still gets IMU / wheel odometry / voltage.
#
# Usage (after start_web.sh and start_ros.sh):
#   ./verify_serial_bridge.sh                # read-only checks
#   ./verify_serial_bridge.sh --motion-test  # ALSO turns the robot in place for 2 s via /cmd_vel (clear the area!)

C=ugv_rpi_ros_humble
R="source /opt/ros/humble/setup.bash;"

echo "== ttyAMA0 owners (expected: only the ugv_web python process)"
sudo fuser -v /dev/ttyAMA0 2>&1
for pid in $(sudo fuser /dev/ttyAMA0 2>/dev/null); do ps -o pid=,args= -p "$pid" | cut -c1-120; done

echo "== legacy serial nodes in container (expected: none)"
docker exec $C bash -c "ps aux | grep -E 'ugv_bringup/ugv_(bringup|driver)' | grep -v grep" || echo "none"

echo "== bridge log"
docker exec $C bash -c "grep -a -E 'ugv_web_bridge|feedback ok|No ESP32 feedback' /tmp/bringup.log | tail -5"

for t in /imu/data_raw /odom/odom_raw /voltage; do
    echo "== HZ $t (expected ~20 Hz)"
    docker exec $C bash -c "$R timeout 6 ros2 topic hz $t" 2>&1 | grep -E "average rate|does not appear" | tail -1
done

echo "== one voltage sample"
docker exec $C bash -c "$R timeout 5 ros2 topic echo /voltage --once" 2>&1 | head -2

echo "== EKF /odom (expected ~30 Hz)"
docker exec $C bash -c "$R timeout 6 ros2 topic hz /odom" 2>&1 | grep -E "average rate|does not appear" | tail -1

if [ "$1" = "--motion-test" ]; then
    echo "== MOTION TEST: turning in place at 0.4 rad/s for 2 s"
    docker exec $C bash -c "$R timeout 2 ros2 topic pub -r 10 /cmd_vel geometry_msgs/msg/Twist '{angular: {z: 0.4}}'" > /dev/null 2>&1
    docker exec $C bash -c "$R ros2 topic pub --once /cmd_vel geometry_msgs/msg/Twist '{}'" > /dev/null 2>&1
    echo "   -> the robot should have turned left ~45 deg and stopped."
    echo "   -> repeat while holding the joystick or with E-Stop on: it must NOT move (safety gate)."
fi
