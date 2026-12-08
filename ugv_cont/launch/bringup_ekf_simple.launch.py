"""
Simple EKF bringup launch file for UGV
Uses EKF to fuse RF2O laser odometry with IMU data
Does NOT require imu_complementary_filter package

Serial ownership (web_bridge, default true):
  true  -> the web backend (ugv_web) is the ONLY owner of /dev/ttyAMA0. ugv_web_bridge republishes its
           ESP32 feedback as imu/data_raw, imu/mag, odom/odom_raw, voltage and sends cmd_vel back to it.
  false -> legacy: ugv_bringup + ugv_driver open /dev/ttyAMA0 themselves (only when ugv_web is NOT running,
           otherwise two readers corrupt the stream).
"""
import os
from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, ExecuteProcess, IncludeLaunchDescription
from launch.conditions import IfCondition, UnlessCondition
from launch.substitutions import LaunchConfiguration
from launch_ros.actions import Node
from ament_index_python.packages import get_package_share_directory
from launch.launch_description_sources import PythonLaunchDescriptionSource

def generate_launch_description():
    # Declare launch arguments
    pub_odom_tf_arg = DeclareLaunchArgument(
        'pub_odom_tf', default_value='false',  # EKF publishes odom->base_footprint
        description='Whether base_node publishes odom TF (false when using EKF)'
    )

    use_rviz_arg = DeclareLaunchArgument(
        'use_rviz', default_value='false',
        description='Whether to launch RViz2'
    )

    rviz_config_arg = DeclareLaunchArgument(
        'rviz_config', default_value='bringup',
        description='Choose which rviz configuration to use'
    )

    web_bridge_arg = DeclareLaunchArgument(
        'web_bridge', default_value='true',
        description='true: web backend owns the ESP32 serial (ugv_web_bridge). false: legacy ugv_bringup/ugv_driver'
    )
    web_bridge = LaunchConfiguration('web_bridge')

    # Include the robot state launch from the ugv_description package
    robot_state_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            os.path.join(get_package_share_directory('ugv_description'), 'launch', 'display.launch.py')
        ),
        launch_arguments={
            'use_rviz': LaunchConfiguration('use_rviz'),
            'rviz_config': LaunchConfiguration('rviz_config'),
        }.items()
    )

    # UGV bringup node
    bringup_node = Node(
        package='ugv_bringup',
        executable='ugv_bringup',
        condition=UnlessCondition(web_bridge),
    )

    # UGV driver node
    driver_node = Node(
        package='ugv_bringup',
        executable='ugv_driver',
        condition=UnlessCondition(web_bridge),
    )

    # Single-owner bridge (copied into the container by start_ros.sh)
    web_bridge_node = ExecuteProcess(
        cmd=['python3', '/root/ugv_web_bridge/ugv_web_bridge.py'],
        name='ugv_web_bridge',
        output='screen',
        condition=IfCondition(web_bridge),
    )

    # LiDAR node - launch directly instead of including ldlidar.launch.py
    # This avoids the static transform conflict (ldlidar.launch.py publishes identity transform
    # but URDF has -90° rotation for base_lidar_link)
    ldlidar_node = Node(
        package='ldlidar',
        executable='ldlidar_node',
        name='LD19',
        output='screen',
        parameters=[
            {'product_name': 'LDLiDAR_LD19'},
            {'topic_name': 'scan'},
            {'frame_id': 'base_lidar_link'},
            {'port_name': '/dev/ttyACM0'},
            {'port_baudrate': 230400},
            {'laser_scan_dir': True},
            {'enable_angle_crop_func': True},
            {'angle_crop_min': 225.0},
            {'angle_crop_max': 315.0}
        ]
    )
    # NOTE: Do NOT include base_footprint_to_base_laser_ld19 static transform
    # The robot_state_publisher (URDF) already publishes base_link->base_lidar_link
    # with the correct -90° rotation

    # Include RF2O laser odometry - publishes to /odom_rf2o
    rf2o_laser_odometry_launch = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            os.path.join(get_package_share_directory('rf2o_laser_odometry'), 'launch', 'rf2o_laser_odometry.launch.py')
        )
    )

    # Base node with EKF-compatible settings
    # pub_odom_tf=false because EKF will publish the odom->base_footprint transform
    base_node = Node(
        package='ugv_base_node',
        executable='base_node_ekf',  # Use EKF-compatible base node
        parameters=[{'pub_odom_tf': LaunchConfiguration('pub_odom_tf')}]
    )

    # EKF node for sensor fusion
    # Fuses RF2O laser odometry with IMU data
    ekf_config = os.path.join(
        get_package_share_directory('ugv_bringup'),
        'param',
        'ekf.yaml'
    )

    ekf_node = Node(
        package='robot_localization',
        executable='ekf_node',
        name='ekf_filter_node',
        output='screen',
        parameters=[ekf_config],
        remappings=[('/odometry/filtered', '/odom')]  # Remap to /odom for compatibility
    )

    # Return the launch description with all defined actions
    return LaunchDescription([
        pub_odom_tf_arg,
        use_rviz_arg,
        rviz_config_arg,
        web_bridge_arg,
        robot_state_launch,
        bringup_node,
        driver_node,
        web_bridge_node,
        ldlidar_node,  # Direct node instead of laser_bringup_launch
        rf2o_laser_odometry_launch,
        base_node,
        ekf_node
    ])
