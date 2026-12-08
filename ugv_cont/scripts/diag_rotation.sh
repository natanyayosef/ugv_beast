#!/bin/bash
# diag_rotation.sh - finds out WHICH rotation estimate is wrong when the 2D map "swirls".
#
# Usage (robot running start_ros.sh, area around the robot clear):
#   1. Mark the robot's heading on the floor (tape / a line on the wall).
#   2. Run:  bash ugv_cont/scripts/diag_rotation.sh
#   3. When it says GO: turn the robot in place with the joystick, SLOWLY, exactly ONE full turn to the
#      LEFT (counter-clockwise), and stop on the tape mark. It records for 60 s (Ctrl+C ends earlier).
#   4. Paste the whole output.
#
# A correct source reports ~ +360 deg. A source showing e.g. +250 or -360 is the culprit.

C="ugv_rpi_ros_humble"
DUR="${1:-60}"
ROS="source /opt/ros/humble/setup.bash && source /root/ugv_ws/install/setup.bash"

echo "==== Who publishes what ===="
docker exec $C bash -c "$ROS && ros2 topic info /odom_rf2o | grep -E 'Publisher count|Subscription count'; \
  echo '--- /odom'; ros2 topic info /odom | grep 'Publisher count'; \
  echo '--- rf2o processes:'; ps aux | grep -c '[r]f2o_laser_odometry_node'"
echo "--- TF authorities for odom->base_footprint and map->odom (5 s):"
docker exec $C bash -c "$ROS && timeout 6 ros2 run tf2_ros tf2_monitor odom base_footprint 2>/dev/null | grep -m6 -E 'Node:|Average Delay' ; \
  timeout 6 ros2 run tf2_ros tf2_monitor map odom 2>/dev/null | grep -m4 -E 'Node:'"
echo "--- scan rate / size:"
docker exec $C bash -c "$ROS && timeout 5 ros2 topic hz /scan 2>/dev/null | grep -m1 'average rate'; \
  timeout 4 ros2 topic echo --once /scan 2>/dev/null | grep -E '^angle_(min|max|increment)|^range_max'"

echo ""
echo "==== GO: turn the robot ONE full turn to the LEFT, slowly, now (${DUR}s) ===="
docker exec -i $C bash -c "$ROS && DUR=$DUR python3 -" <<'EOF'
import math, os, time
import rclpy
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from nav_msgs.msg import Odometry
from sensor_msgs.msg import Imu
from std_msgs.msg import Float32MultiArray
import tf2_ros

TRACK = 0.175  # m, approximate UGV Beast wheel track (only used for the wheel estimate)

def yaw_q(q):
    return math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))

class Unwrap:
    def __init__(self): self.last = None; self.total = 0.0
    def add(self, yaw):
        if self.last is not None:
            d = (yaw - self.last + math.pi) % (2 * math.pi) - math.pi
            self.total += d
        self.last = yaw

class Diag(Node):
    def __init__(self):
        super().__init__('ugv_diag_rotation')
        self.rf2o, self.ekf, self.slam = Unwrap(), Unwrap(), Unwrap()
        self.gyro = 0.0; self.gyro_t = None; self.gyro_n = 0; self.gyro_bias = []
        self.wheel0 = None; self.wheel = None
        self.create_subscription(Odometry, '/odom_rf2o', lambda m: self.rf2o.add(yaw_q(m.pose.pose.orientation)), 20)
        self.create_subscription(Odometry, '/odom', lambda m: self.ekf.add(yaw_q(m.pose.pose.orientation)), 20)
        self.create_subscription(Imu, '/imu/data_raw', self.on_imu, qos_profile_sensor_data)
        self.create_subscription(Float32MultiArray, '/odom/odom_raw', self.on_wheel, 20)
        self.tfb = tf2_ros.Buffer(); self.tfl = tf2_ros.TransformListener(self.tfb, self)
        self.create_timer(0.1, self.on_tf)
    def on_imu(self, m):
        t = m.header.stamp.sec + m.header.stamp.nanosec * 1e-9
        if t == 0: t = time.time()
        if self.gyro_t is not None and 0 < t - self.gyro_t < 0.5:
            self.gyro += m.angular_velocity.z * (t - self.gyro_t)
        self.gyro_t = t; self.gyro_n += 1
        if self.gyro_n <= 20: self.gyro_bias.append(m.angular_velocity.z)
    def on_wheel(self, m):
        if len(m.data) >= 2:
            if self.wheel0 is None: self.wheel0 = (m.data[0], m.data[1])
            self.wheel = (m.data[0], m.data[1])
    def on_tf(self):
        try:
            tf = self.tfb.lookup_transform('map', 'base_footprint', rclpy.time.Time())
            self.slam.add(yaw_q(tf.transform.rotation))
        except Exception:
            pass
    def wheel_deg(self):
        if not self.wheel or not self.wheel0: return None
        dl = self.wheel[0] - self.wheel0[0]; dr = self.wheel[1] - self.wheel0[1]
        return math.degrees((dr - dl) / TRACK), dl, dr

rclpy.init(); n = Diag()
dur = float(os.environ.get('DUR', '60')); t0 = time.time(); last = 0
fmt = lambda v: f"{v:+7.1f}" if v is not None else "   n/a"
print("   t |  rf2o  |  EKF /odom | slam map | IMU gyro | wheels(est)")
try:
    while time.time() - t0 < dur:
        rclpy.spin_once(n, timeout_sec=0.05)
        if time.time() - last > 2.0:
            last = time.time(); w = n.wheel_deg()
            print(f"{time.time()-t0:4.0f}s | {fmt(math.degrees(n.rf2o.total))} | {fmt(math.degrees(n.ekf.total))}    | "
                  f"{fmt(math.degrees(n.slam.total))}  | {fmt(math.degrees(n.gyro))}  | {fmt(w[0] if w else None)}", flush=True)
except KeyboardInterrupt:
    pass
w = n.wheel_deg()
print("\n==== TOTAL rotation (deg), expected about +360 ====")
print(f"rf2o (laser odometry)   : {math.degrees(n.rf2o.total):+.1f}")
print(f"EKF  (/odom)            : {math.degrees(n.ekf.total):+.1f}")
print(f"SLAM (map->base)        : {math.degrees(n.slam.total):+.1f}")
print(f"IMU gyro (integrated)   : {math.degrees(n.gyro):+.1f}   ({n.gyro_n} samples, still-bias {sum(n.gyro_bias)/max(1,len(n.gyro_bias)):+.4f} rad/s)")
if w: print(f"wheels (track {TRACK} m)  : {w[0]:+.1f}   (left {w[1]:+.3f} m, right {w[2]:+.3f} m)")
else: print("wheels                  : no /odom/odom_raw data")
EOF
