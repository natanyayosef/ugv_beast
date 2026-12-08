#!/usr/bin/env python3
"""
ugv_web_bridge - ROS2 side of the single-owner serial design (replaces ugv_bringup + ugv_driver).

The web backend (ugv_web/backend, host) is the ONLY process that opens the ESP32 UART (/dev/ttyAMA0).
It forwards every T:1001 feedback line here over UDP; this node republishes it with exactly the same
topics, message types, frames and scaling as ugv_bringup.py, so EKF / base_node_ekf / SLAM are unchanged:

  imu/data_raw   sensor_msgs/Imu              (frame base_imu_link)
  imu/mag        sensor_msgs/MagneticField    (frame base_imu_link)
  odom/odom_raw  std_msgs/Float32MultiArray   [left_m, right_m]
  voltage        std_msgs/Float32             (volts)

and sends back to the backend (which applies the E-Stop / manual-override safety gate):

  cmd_vel        geometry_msgs/Twist          -> {"type":"cmd_vel","x":..,"z":..}
  ugv/led_ctrl   std_msgs/Float32MultiArray   -> {"type":"led","io4":..,"io5":..}

plus a heartbeat every 0.5 s. Unlike ugv_bringup, a partial/garbled feedback line is skipped, never fatal.
Runs inside the ROS2 container (network_mode: host, so 127.0.0.1 is shared with the backend).
"""
import json
import math
import os
import socket
import time
from typing import Any, Dict, Optional, Tuple

FEEDBACK_PORT = int(os.environ.get("UGV_ROS_FEEDBACK_PORT", "5810"))  # backend -> bridge
CMD_PORT = int(os.environ.get("UGV_ROS_CMD_PORT", "5811"))            # bridge -> backend

G = 9.8
ACC_SCALE = 8192.0                    # LSB per g        (same constants as ugv_bringup.py)
GYRO_SCALE = 16.4 * 180.0 / math.pi   # LSB per rad/s
MAG_SCALE = 0.15
IMU_KEYS = ("ax", "ay", "az", "gx", "gy", "gz")
MAG_KEYS = ("mx", "my", "mz")


# --- Pure conversions (unit-testable without ROS) ---------------------------------------------
def _num(msg: Dict[str, Any], key: str) -> Optional[float]:
    try:
        v = float(msg[key])
    except (KeyError, TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def imu_from_feedback(msg: Dict[str, Any]) -> Optional[Tuple[Tuple[float, float, float], Tuple[float, float, float]]]:
    """((ax, ay, az) m/s^2, (gx, gy, gz) rad/s) or None if any field is missing/garbled."""
    vals = [_num(msg, k) for k in IMU_KEYS]
    if any(v is None for v in vals):
        return None
    ax, ay, az, gx, gy, gz = vals  # type: ignore[misc]
    return (
        (G * ax / ACC_SCALE, G * ay / ACC_SCALE, G * az / ACC_SCALE),
        (gx / GYRO_SCALE, gy / GYRO_SCALE, gz / GYRO_SCALE),
    )


def mag_from_feedback(msg: Dict[str, Any]) -> Optional[Tuple[float, float, float]]:
    vals = [_num(msg, k) for k in MAG_KEYS]
    if any(v is None for v in vals):
        return None
    return tuple(v * MAG_SCALE for v in vals)  # type: ignore[return-value]


def odom_from_feedback(msg: Dict[str, Any]) -> Optional[Tuple[float, float]]:
    odl, odr = _num(msg, "odl"), _num(msg, "odr")
    if odl is None or odr is None:
        return None
    return (odl / 100.0, odr / 100.0)  # cm -> m


def voltage_from_feedback(msg: Dict[str, Any]) -> Optional[float]:
    v = _num(msg, "v")
    return None if v is None else v / 100.0


def parse_feedback_packet(data: bytes) -> Optional[Dict[str, Any]]:
    try:
        pkt = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(pkt, dict) or pkt.get("type") != "feedback":
        return None
    msg = pkt.get("msg")
    if not isinstance(msg, dict) or msg.get("T") != 1001:
        return None
    return msg


# --- ROS node ------------------------------------------------------------------------------
def main() -> None:
    import rclpy
    from geometry_msgs.msg import Twist
    from rclpy.node import Node
    from sensor_msgs.msg import Imu, MagneticField
    from std_msgs.msg import Float32, Float32MultiArray, Header

    class UgvWebBridge(Node):
        def __init__(self) -> None:
            super().__init__("ugv_web_bridge")
            self.imu_pub = self.create_publisher(Imu, "imu/data_raw", 100)
            self.mag_pub = self.create_publisher(MagneticField, "imu/mag", 100)
            self.odom_pub = self.create_publisher(Float32MultiArray, "odom/odom_raw", 100)
            self.volt_pub = self.create_publisher(Float32, "voltage", 50)
            self.create_subscription(Twist, "cmd_vel", self.on_cmd_vel, 10)
            self.create_subscription(Float32MultiArray, "ugv/led_ctrl", self.on_led, 10)

            self.rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.rx.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self.rx.bind(("127.0.0.1", FEEDBACK_PORT))
            self.rx.setblocking(False)
            self.tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

            self.rx_count = 0
            self.bad_count = 0
            self.last_rx = 0.0
            self.create_timer(0.005, self.drain_feedback)   # feedback arrives at ~20 Hz; drain every 5 ms
            self.create_timer(0.5, self.send_heartbeat)
            self.create_timer(10.0, self.log_stats)
            self.get_logger().info(f"ugv_web_bridge up: feedback udp:{FEEDBACK_PORT} -> ROS, cmd_vel -> udp:{CMD_PORT}")

        def _send(self, payload: Dict[str, Any]) -> None:
            try:
                self.tx.sendto(json.dumps(payload).encode("utf-8"), ("127.0.0.1", CMD_PORT))
            except OSError:
                pass  # backend not running

        def drain_feedback(self) -> None:
            while True:
                try:
                    data, _ = self.rx.recvfrom(65535)
                except BlockingIOError:
                    return
                except OSError:
                    return
                msg = parse_feedback_packet(data)
                if msg is None:
                    self.bad_count += 1
                    continue
                self.rx_count += 1
                self.last_rx = time.time()
                self.publish_feedback(msg)

        def publish_feedback(self, msg: Dict[str, Any]) -> None:
            header = Header()
            header.stamp = self.get_clock().now().to_msg()
            header.frame_id = "base_imu_link"

            imu = imu_from_feedback(msg)
            if imu is not None:
                m = Imu()
                m.header = header
                (m.linear_acceleration.x, m.linear_acceleration.y, m.linear_acceleration.z), \
                    (m.angular_velocity.x, m.angular_velocity.y, m.angular_velocity.z) = imu
                self.imu_pub.publish(m)
            else:
                self.bad_count += 1

            mag = mag_from_feedback(msg)
            if mag is not None:
                m = MagneticField()
                m.header = header
                m.magnetic_field.x, m.magnetic_field.y, m.magnetic_field.z = mag
                self.mag_pub.publish(m)

            odom = odom_from_feedback(msg)
            if odom is not None:
                self.odom_pub.publish(Float32MultiArray(data=[float(odom[0]), float(odom[1])]))

            volt = voltage_from_feedback(msg)
            if volt is not None:
                self.volt_pub.publish(Float32(data=float(volt)))

        def on_cmd_vel(self, msg: "Twist") -> None:
            self._send({"type": "cmd_vel", "x": float(msg.linear.x), "z": float(msg.angular.z)})

        def on_led(self, msg: "Float32MultiArray") -> None:
            if len(msg.data) >= 2:
                self._send({"type": "led", "io4": int(msg.data[0]), "io5": int(msg.data[1])})

        def send_heartbeat(self) -> None:
            age = time.time() - self.last_rx if self.last_rx else None
            self._send({
                "type": "heartbeat",
                "feedback_rx": self.rx_count,
                "feedback_bad": self.bad_count,
                "feedback_age_sec": round(age, 2) if age is not None else None,
            })

        def log_stats(self) -> None:
            if not self.last_rx or time.time() - self.last_rx > 2.0:
                self.get_logger().warn("No ESP32 feedback from the web backend - is ugv_web (start_web.sh) running?")
            else:
                self.get_logger().info(f"feedback ok: rx={self.rx_count} skipped={self.bad_count}")

    rclpy.init()
    node = UgvWebBridge()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()
