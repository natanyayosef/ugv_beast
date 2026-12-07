#!/usr/bin/env python3
"""Convert /voltage (Float32) from ugv_bringup into /battery (sensor_msgs/BatteryState) for the web UI.
Battery: 3S Li-ion 18650 (12.6V full)."""
import rclpy
from rclpy.node import Node
from std_msgs.msg import Float32
from sensor_msgs.msg import BatteryState

CELLS = 3
# Approximate resting Li-ion curve: (volts per cell, fraction)
CURVE = [(3.00, 0.00), (3.30, 0.05), (3.50, 0.15), (3.60, 0.25), (3.70, 0.40),
         (3.80, 0.55), (3.90, 0.70), (4.00, 0.82), (4.10, 0.92), (4.20, 1.00)]


def percent(cell_v):
    if cell_v <= CURVE[0][0]:
        return 0.0
    for (v0, p0), (v1, p1) in zip(CURVE, CURVE[1:]):
        if cell_v <= v1:
            return p0 + (p1 - p0) * (cell_v - v0) / (v1 - v0)
    return 1.0


class BatteryNode(Node):
    def __init__(self):
        super().__init__("battery_state")
        self.pub = self.create_publisher(BatteryState, "battery", 10)
        self.create_subscription(Float32, "voltage", self.cb, 10)
        self.avg = None

    def cb(self, msg):
        v = msg.data
        if v < 1.0:  # no real reading yet
            return
        self.avg = v if self.avg is None else 0.9 * self.avg + 0.1 * v  # smooth motor-load dips
        cell = self.avg / CELLS
        out = BatteryState()
        out.header.stamp = self.get_clock().now().to_msg()
        out.voltage = float(self.avg)
        out.percentage = float(percent(cell))
        out.cell_voltage = [float(cell)] * CELLS
        out.current = float("nan")
        out.charge = float("nan")
        out.design_capacity = float("nan")
        out.present = True
        out.power_supply_technology = BatteryState.POWER_SUPPLY_TECHNOLOGY_LION
        out.power_supply_status = BatteryState.POWER_SUPPLY_STATUS_UNKNOWN
        self.pub.publish(out)


def main():
    rclpy.init()
    rclpy.spin(BatteryNode())


if __name__ == "__main__":
    main()
