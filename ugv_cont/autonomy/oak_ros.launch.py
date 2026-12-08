"""
OAK-D Lite driver for mapping/navigation, started and supervised by ugv_autonomy_node.

Publishes (name 'oak'):
  /oak/rgb/image_raw, /oak/rgb/camera_info          640x360 RGB
  /oak/stereo/image_raw, /oak/stereo/camera_info    depth (uint16 mm) aligned to RGB
The camera TF tree hangs off URDF frame '3d_camera_link' (front-facing, level).
"""
import os

from ament_index_python.packages import get_package_share_directory
from launch import LaunchDescription
from launch.actions import IncludeLaunchDescription
from launch.launch_description_sources import PythonLaunchDescriptionSource

HERE = os.path.dirname(os.path.abspath(__file__))


def generate_launch_description():
    depthai_prefix = get_package_share_directory("depthai_ros_driver")
    return LaunchDescription([
        IncludeLaunchDescription(
            PythonLaunchDescriptionSource(os.path.join(depthai_prefix, "launch", "camera.launch.py")),
            launch_arguments={
                "name": "oak",
                "parent_frame": "3d_camera_link",
                "params_file": os.environ.get("UGV_OAK_PARAMS", os.path.join(HERE, "oak_ros.yaml")),
                "use_rviz": "False",
            }.items(),
        )
    ])
